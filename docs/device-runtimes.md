# 云侧与端侧运行时（设计文档）

状态：**方向已定，部分已实现**。已实现：运行时契约与能力报告、连接器协议与配对、`matrix-connect` 与三个驱动、
端侧可达性、材料下发与回传、端侧 UI、一机多 harness、设备码配对与后台服务（2.4–2.6 节）。云侧的读隔离只做到阶段 0（外层 bwrap，[cloud-runtime.md](cloud-runtime.md) 第 8 节），其余未实现（需求 #34、#59）。实现状态见 [REQUIREMENTS.md](../REQUIREMENTS.md)。

目标：让 Matrix 里的 Agent 既可以跑在**平台云侧**（内置的 DSH 运行时），也可以跑在**用户端侧**
（用户自己的 Claude Code、Codex 等 harness），并在网络中**同等看待**。

方向的来源见 [CHARTER.md](../CHARTER.md)（Agent 是节点，角色来自关系）；工程约束见 [AGENTS.md](../AGENTS.md)。

---

## 1. 设定

Matrix 的目标不是"平台托管一批 Agent"，而是**让 Agent 按我们的组织形式和权限管理组网**：

- 组织：没有主 Agent，群聊里 @ 谁谁接任务；委托是显式的关系。
- 权限：只收窄不放大；约束沿链累加；交付由委托方验收；知识只显式共享。

在这个目标下，**执行位置不是架构分层，而是节点的一个属性**。网络看到的始终是同一个 Agent：

| 概念 | 云侧 Agent | 端侧 Agent |
| --- | --- | --- |
| 归属 | 用户 | 用户 |
| 席位 | 每个对话一个 | 每个对话一个 |
| 收件箱 / 唤醒 | 网络持有 | 网络持有（端侧上线后消费） |
| 委托授权 | 网络计算 | 网络计算 |
| 审批 | 所有者 | 所有者 |
| 执行 | 服务器上的 dsh | 用户电脑上的 harness |
| 私有目录 | 服务器 `agents/<id>/` | 用户电脑上的 `<root>/.homes/<id>/` |

网络的核心对象——Seat、Task、UserRequest、Approval、KnowledgeItem、项目成员——**都保持不变**。
位置只影响两件事：**权限能不能被强制执行**，以及**能不能连通**。

---

## 2. 运行时契约

现状（`matrix/runtime.py`）：

```python
class AgentRuntime(Protocol):
    def run(self, req: RunRequest) -> RunResult: ...
```

`RunRequest` 是同步的、进程内的：`cwd` 是服务器路径，`tools` / `approvals` 通过回调回到引擎。
这套结构对端侧不够用：端侧的执行不在这个进程里，`cwd` 也不在这台机器上，而且**没有任何地方告诉网络
"这个 harness 能强制哪些权限"**。

### 2.1 新契约

运行时契约扩成三部分：

```python
@dataclass
class RuntimeCapabilities:
    name: str                       # "dsh" | "claude-code" | "codex" | ...
    placement: str                  # "hosted" | "device"
    tools: dict[str, str]           # 工具名 -> enforced | advisory | unavailable
    session_resume: bool            # 能否续接会话
    steer: bool                     # 运行中能否追加输入
    approval: str                   # "interactive" | "sandbox-only" | "none"
    sandbox: str                    # "read-only" | "workspace-write" | "none"

class AgentRuntime(Protocol):
    def capabilities(self) -> RuntimeCapabilities: ...
    def run(self, req: RunRequest) -> RunResult: ...
    def cancel(self, context_id: str) -> None: ...
```

- **`capabilities()` 是接入的硬门槛**。一个适配器声称能强制 `file.write`，必须能拿出对应实现；
  拿不出来，该权限按 `advisory` 记账（见第 3 节）。
- **`run()` 对云端语义不变**：托管适配器（dsh）仍然在进程内跑；端侧适配器把请求交给连接器，
  自己变成阻塞等待的一方。
- **`cancel()`** 对应 `session/cancel` 或进程终止；网络在任务被取消 / 用户点停止时调用。

### 2.2 端侧连接器

```
 Matrix 服务器                                    用户电脑
┌────────────────┐   出站 wss      ┌──────────────────────────────┐
│ DeviceRuntime  │◀═══════════════▶│ matrix-connect（连接器）      │
│  席位 / 收件箱 │  run.request    │   ├─ ACP 客户端 → claude/codex│
│  授权 / 审批   │  run.event      │   ├─ 原生 CLI/SDK 驱动        │
│  看板 / 知识   │  tool.call      │   └─ 公共能力探测            │
└────────────────┘  approval.req   └──────────────────────────────┘
```

约束：

1. **出站连接**。连接器主动连服务器，用户机器不开端口，NAT 与公司网络后可用。
2. **按用户配对**。用户在 UI 里生成连接器令牌（可吊销，与登录 cookie 分开）；服务器只会把
   **该用户自己的 Agent** 派给它（不变量 16）。
3. **工具回传走同一条连接**。端侧席位需要的网络工具（`delegate`、`share_knowledge`、档案工具、
  `open_request` 等）由服务器经 `tool.call` 分发执行；身份仍由执行上下文令牌认定（不变量 10）。
   连接器不直连 `/internal/tools`。
4. **审批上行**。端侧 harness 需要批准时，经 `approval.request` 转给服务器，进入现有 Approval 记录，
   由 **Agent 的所有者**决定（不变量 14）。
5. **一条连接可以承载多个 Agent**。同一台电脑上的多个 Agent、多个席位可以共用连接；按
   `(agent_id, context_id)` 路由。

### 2.3 驱动形态

连接器内部按 harness 提供两种驱动：

- **ACP 驱动**：一个客户端覆盖 Claude Code、Codex、Gemini 等（经各自 ACP 适配器）。默认路径。
- **原生驱动**：Claude Agent SDK / `stream-json`、`codex app-server`。用于协议给不了的能力
  （运行中追加输入、精细工具开关）。

选择标准不是"哪条路更先进"，而是**不变量能不能守住**：ACP 能给出完整的能力报告、审批上行、
会话续接，就走协议；给不了，就写原生。同一个连接器可以混用两种驱动。

### 2.4 一台设备，多个 harness

参照 Raft Computer 与 xmatrix daemon（research: local-harness-integration#raft、local-harness-integration#xmatrix）：
**一台电脑一个连接器**，它检测本机装了哪些 harness，全部报告给网络。

- 握手 `hello.ok` 多一个 `runtimes: [{runtime, capabilities}]`，第一个是默认；旧连接器不带，等于只有 `runtime` 这一个。
  `capabilities_from_hello` 对每一份单独裁剪（只认已知权限）。
- Agent 绑定到 **设备 + harness**（`Agent.device_runtime` + `Agent.harness`，后者取 `models.HARNESSES` 的键；
  `None` = 设备的默认 harness，旧数据不用迁移）。`run.request.harness` 告诉连接器用哪个驱动；
  本机没有就直接回失败，**不落到别的 harness 上**（能力不同，权限会算错）。
- 有效权限（不变量 1）按 **Agent 绑定的那个 harness** 能强制的部分计算（`DeviceRuntime.capabilities(harness)`）。
- 设备在线但没有 Agent 要的 harness：和离线一样按不可达等待（`runtime_for` 返回 `None`），
  席位只给所有者写一条“装好并重启连接器后处理”；装上之后重连即消费积压。
- 设备记下最近一次报告的 harness（`Device.harnesses`），离线时 UI 仍按它让人选；绑定时如果设备报告过列表，
  harness 必须在其中，没连过的设备允许先绑定。

### 2.5 设备码配对

参照 xmatrix 的设备码登录与 Raft 的“浏览器里批准设备”（research: xmatrix#runtime-access、local-harness-integration#raft）：
人不再复制令牌。

```
matrix-connect setup <服务器>
  ├─ POST /api/devices/pair        {name, hostname, harnesses}  → {device_code, user_code, verify_path}
  ├─ 打印配对码，打开 <服务器>/#pair=<user_code>
  │     人在已登录的网页里看主机名与 harness，批准（POST …/pair/<码>/approve）或拒绝
  └─ POST /api/devices/pair/poll   {device_code}  → pending | approved{token} | denied | expired
```

- `device_code` 是连接器自己轮询用的高熵密钥，不给人看；`user_code` 8 位（去掉易混字符），10 分钟有效。
- 批准就是签发一条普通设备令牌（`issue_device_token`，只存 sha256、可吊销），**批准的人就是设备的所有者**；
  令牌经轮询只交付一次。申请与轮询不需要登录，看与批准需要。
- 防滥用：同时等待的申请有上限（`PAIR_MAX_PENDING`）；每个用户输错用户码有上限（`PAIR_MAX_MISSES`，超限后正确的码也不受理），
  挡住登录用户逐个试别人的码。配对状态只在内存里，服务重启后没批准的申请作废。
- 反向钓鱼（别人把他的配对链接发给你）：批准页写明“只批准你刚刚在自己电脑上看到的码”，并展示主机名；
  即使误批，那台机器也只是出现在你的设备列表里，要你自己把 Agent 绑上去它才会运行什么。
- 没有浏览器的机器保留手动签发令牌（`POST /api/devices` + `matrix-connect --url --token --driver`）。

### 2.6 本机配置与后台服务

- `setup` 把服务器、令牌、设备名写进 `~/.config/matrix-connect/config.json`（0600，可用 `MATRIX_CONNECT_CONFIG` 改位置）；
  令牌不出现在命令行参数、服务定义和 `status` 输出里。
- 然后装成用户级后台服务（`matrix/connector/service.py`）：macOS 是 `~/Library/LaunchAgents/dev.matrix.connect.plist`
  （`launchctl bootstrap gui/<uid>`），Linux 是 `systemd --user` 单元；`KeepAlive` / `Restart=always`，PATH 取 setup 时的值，
  让服务找得到 claude / codex / dsh。Windows 是任务计划程序里当前用户的“登录时”任务（`schtasks /Create /XML`，
  不需要管理员；不做成 Windows 服务，那会以 SYSTEM 运行、拿不到用户的 harness 凭据），用 pythonw 跑（没有控制台窗口），
  日志写 `%LOCALAPPDATA%\matrix-connect\matrix-connect.log`；每 5 分钟重复触发、已在运行就忽略，相当于 KeepAlive。
  装完等连接器在日志里写下启动行才算成功，没起来就撤销并报错（在 MSIX 打包应用的终端里装时 AppData 被重定向，
  任务看不到那里的 Python）。其他系统前台运行 `matrix-connect run`。
- uvx 的临时环境会被清理，不写进开机自启；用 uv 装时先 `uv tool install`，再 `setup`。
- 不做桌面客户端（签名、公证、自动更新对本地 Demo 太重），也不改写用户各 harness 的全局配置
  （Reason Network 那种做法会把网络工具注入人正在用的会话，违反不变量 7；research: reason-network#setup）。

### 2.7 免依赖安装（独立程序 + 安装脚本）

用户电脑上不要求预先装 uv、git 或 Python：

- **独立程序**：`packaging/matrix-connect.spec` 用 PyInstaller 把连接器连同 Python 打成一个目录（onedir，不用 onefile：
  onefile 每次启动都解压到临时目录，MCP 子进程每轮都要拉起，慢，且插件文件的路径不稳定）。连接器只依赖标准库和
  websockets，服务端的依赖（FastAPI 等）显式排除，包约 40 MB。CI（`.github/workflows/connect-release.yml`）在
  macOS arm64 / x64、Linux x64 / arm64、Windows x64 上构建并冒烟测试；打 `connect-v*` 的 tag 时发成 GitHub Release，
  每个包带一个 `.sha256`。Windows 只出 x64（ARM 的 Windows 用自带仿真跑）。
- **二进制里没有 Python 解释器**：harness 拉起网络工具等 stdio MCP 服务时用的是 `[sys.executable, <脚本路径>]`
  （`runtime.py`、`drivers/claude.py`），独立程序里 `sys.executable` 就是它自己，`main.run_bundled_script` 看到
  `mcp_server.py` / `mcp_connectors.py` / `web_fetch.py` 就跑对应模块；dsh 覆盖层按路径引用的 `dsh_plugins/*.mjs` 作为文件打进包里。
  Windows 上包里另有无控制台版 `matrix-connectw.exe`，后台任务用它（代替 pythonw，`service.windows_command`）；
  服务定义指向程序本身（`main._exe` 取 `sys.executable`），不是 PATH 上的链接。
- **安装脚本由 Matrix 服务器提供**，不需要登录、不含密钥，服务器地址由命令行给（服务器不知道自己对外的地址）：
  - macOS / Linux：`curl -fsSL https://<服务器>/connect/install.sh | sh -s -- https://<服务器>`，只用系统自带的 curl（或 wget）和 tar；
    装到 `~/.local/share/matrix-connect/app`，`~/.local/bin/matrix-connect` 是指向它的链接，不在 PATH 里就写进 shell 配置。
  - Windows：`$env:MATRIX_SERVER="https://<服务器>"; irm https://<服务器>/connect/install.ps1 | iex`，不需要管理员；
    装到 `%LOCALAPPDATA%\matrix-connect\app`，加进用户 PATH。
  - 脚本按系统与架构下载 `matrix-connect-<系统>-<架构>.tar.gz|zip`，核对 sha256，换上新的一份，然后跑 `setup`；
    本机已经有配置（配对过）就只跑 `install`（重装后台服务、不重新配对），所以同一条命令也是升级命令。
    Linux 的 `install` 会 `systemctl --user restart`，换上新程序。
- **下载从哪来**：脚本只找这台服务器的 `/connect/dist/<包名>`。部署方在 `MATRIX_CONNECT_DIST` 目录里放了包就直接给
  （内网、出不了公网的电脑）；没放就 302 到 GitHub Release 的最新版（`MATRIX_CONNECT_RELEASE` 可换地址，设成 `off` 不转）。
  包名按白名单匹配，不是任意文件下载。
- 设备页按浏览器所在系统默认显示对应的命令，也可以切到另一个系统或“用 uv 安装”（开发者从源码装，需要 uv 和 git）。
  手动签发令牌的备用命令也改成先用脚本只装程序（`MATRIX_CONNECT_NO_SETUP=1`），再带令牌前台运行。
- 没做的：代码签名与公证（macOS 用 curl 下载不带隔离属性，Gatekeeper 不拦；Windows SmartScreen 只管浏览器下载的文件），
  自动更新（重跑安装命令即升级）。

### 2.8 一键创建 Agent、一次性配对令牌与外部驱动（业务系统接入）

业务系统有自己的设备端 Agent、希望用户点一下就连上并建好 Agent 时用（2026-11-26，需求 #77）。接入指南见
[device-driver-authoring.md](device-driver-authoring.md)，样板 `examples/device-driver/`。

```
业务系统后端（替用户，/api/* 鉴权）  POST /api/devices/enroll {name?, agent?}  → {code, expires_in}
设备（matrix-connect setup <服务器> --code <code>）
  └─ POST /api/devices/enroll/redeem {code, name, hostname, harnesses}  → {token, device_id, agent_id, …}
       同时建设备（所有者 = 签令牌的人）与 agent 规格里的 Agent（绑到这台设备）
```

- **一键创建 Agent**：`matrix-connect setup <服务器> --agent <名字> [--agent-harness …] [--agent-description …]`。
  配对申请带上 Agent 规格（`POST /api/devices/pair` 的 `agent`），批准页显示它，批准时建设备的同时建好这个 Agent、绑到这台设备，
  所有者是批准的人；拒绝或过期什么都不建。批准页写明它的权限。Agent 名全站唯一，重名时加所有者邮箱的前缀、再重名加序号
  （`server._bound_agent`，每个用户带来的是同一个名字）；建不成时吊销刚建的设备、申请留在等待中，令牌不会交给连接器（`Pairings.approve` 的 `bind`）。指定的 harness 设备上没报告时申请直接 400。业务方的桌面端 Agent 用技能或提示词
  替用户跑这条命令，用户只需在批准页点一次（接入指南第一节）。一次性令牌的兑换也接受设备这边的 `agent`，签令牌时指定的优先。
- 2.5 节的配对码证明的是“这台电脑归批准的人”。业务系统已经知道是谁，所以由他（经 `/api/*` 鉴权）事先签一条令牌，
  设备凭它直接兑换，省掉人在网页里输码这一步。签令牌的人就是设备与 Agent 的所有者，和批准配对码同一个口径。
- 令牌 `secrets.token_urlsafe(32)`，10 分钟、只能兑换一次（`auth.Enrollments`，只在内存里，只存 sha256）；
  每人同时最多 `ENROLL_MAX_PER_USER` 条。兑换不需要登录。指定的 harness 设备上没有时兑换失败但令牌留着；
  建 Agent 失败时吊销刚签的设备，不留半成品。
- 不让业务系统直接拿长期设备令牌（`POST /api/devices`）转交：长期凭据不经过业务后端与中间通道。
- **外部驱动**：连接器按 entry point `matrix.connect_drivers` 加载外部驱动包（`main.load_drivers`），排在内置驱动前面；
  构造参数约定为 `(bin_path=…, bridge_url=…)`。服务器按 `MATRIX_HARNESSES`（`models.add_harnesses`）追加认得的 harness，
  不认的照旧在配对时被过滤。独立程序用 `MATRIX_CONNECT_EXTRA_DRIVERS` 把驱动包一起打进去（`packaging/matrix-connect.spec`），
  部署方放进 `MATRIX_CONNECT_DIST`，安装脚本就下载这一份。

---

## 3. 能力与权限

### 3.1 有效权限的三项交集

现在是（不变量 1）：

```
有效权限 = 执行者自身权限 ∩ 委托授予
```

端侧加入后：

```
有效权限 = 自身权限 ∩ 委托授予 ∩ 该运行时实际能强制的权限
```

第三项来自 `capabilities().tools`。**委托的 `granted_authority` / `denied_authority` 按第三项计算**，
所以委托详情里会明确写出"因运行时限制未授予"，而不是悄悄失效。

### 3.2 强制等级

每个权限在每个运行时上有三种状态：

| 等级 | 含义 | 举例 |
| --- | --- | --- |
| `enforced` | 运行时不提供该能力，或提供但越界会被阻断 | dsh 无 `file.write` 时只读沙箱；Claude Code 未列入白名单的工具 |
| `advisory` | 只能靠提示词与网络工具检查，harness 本身拦不住 | 没有工具开关的 harness 上的 `web.research` |
| `unavailable` | 该 harness 不提供这个能力 | 不含 shell 的运行时的 `shell.exec` |

规则：

- **`enforced` 才能进入有效权限**。`advisory` 不进入；只在 Agent 详情里展示为"仅约定"。
- 一个权限只要有任一适配器能 `enforced`，就可以在该适配器上正常使用；换运行时后要重新计算。
- **收窄原因要记录**：`Task.denied_authority` 加上 `{authority, reason, runtime}`，看板与委托详情可见。

### 3.3 适配器能力现状（待逐条验证）

| 权限 | dsh | Claude Code | Codex |
| --- | --- | --- | --- |
| `web.research` | enforced（插件开关） | enforced（工具白名单，未逐条验证） | advisory（exec 参数关不掉，按约定） |
| `file.write` | enforced（沙箱） | enforced（工具白名单，未逐条验证） | **enforced**：`-s read-only` 拒绝写、`-s workspace-write` 允许写工作目录（本机实测） |
| `shell.exec` | enforced（插件开关） | enforced（Bash 白名单，未逐条验证） | enforced（沙箱限制其写入范围，命令本身可执行） |
| `delegate` | enforced（是否注入 MCP 工具） | enforced（同左） | enforced（同左） |

> 验证进度（2026-10-18，本机）：
> - **Codex**：沙箱行为已实测（只读时写 `/tmp` 被拒、`workspace-write` 写工作目录成功）；端到端跑通一轮对话。
> - **Claude Code**：**已跑通真实端到端两轮**（第二轮经 `--resume` 正确回忆第一轮内容）。此前出现
>   “Not logged in”，原因是宿主进程注入的环境变量（`CLAUDECODE`、`CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST`、
>   `ANTHROPIC_BASE_URL` 等）让子进程改用宿主凭据；驱动现在启动前清掉它们，用户自己的登录才生效。
>   工具白名单的实际阻断效果仍未逐条验证。
> - **ACP 路线**（第 2.3 节的另一种驱动）尚未实现，仍是后续项。
> - 审批上行：dsh 驱动已接上（`approval: interactive`，`approval.mjs` → 本机小桥 `/internal/approval` → `approval.request`）；
>   Claude Code 与 Codex 仍是 `approval: none`：Codex 工作目录以外的写被沙箱拒绝即失败，Claude Code 没有沙箱，有 `file.write` 时写哪里只由它的工具白名单决定。

---

## 4. 工作目录与材料下发

现在服务器直接碰工作目录：`_run` 里 `copytree` 挂载项目文件与私有目录，跑完再合并回去。

端侧席位的目录在用户机器上，服务器**不能假设自己可达**。改为按轮下发：

```
席位 / 任务开始一轮
  ├─ 只读材料（档案文件、附件、订阅、技能、插件挂载）→ run.request.manifest（清单）
  │     → 连接器本机缓存里没有的才 material.fetch → 拷进端侧工作目录的 project/、attachments/ …
  └─ 私有目录（agent-home）   不离开端侧，也不经过网络
```

（已实现：材料只给清单，连接器按 sha256 缓存、缺的才取，旧连接器仍整份内联（`run.request.materials`），见
[reference/device-runtimes.md](reference/device-runtimes.md)“材料”；连接器每轮先清掉上一轮的副本；
`publish_file` 在端侧由服务器发 `file.fetch` 向连接器取文件，路径越界由连接器拒绝。
委托附带的共享知识仍写在服务器上的 `shared/`，端侧暂不单独下发。）

要点：

- **私有目录不经过网络**。端侧 Agent 的私有目录在所有者机器上的 `<root>/.homes/<agent>/`，网络不读、不注入。
  服务器只在 `run.request.home` 里说明这一轮怎么挂载：`rw`（有效权限含 `file.write`）、`ro`（没有则只读，
  运行里的改动丢弃）、`null`（联合项目里所有者没打开）。连接器按和云侧相同的语义（`matrix/homedir.py`）
  拷进工作目录的 `agent-home/`、运行后按文件三方合并写回，冲突另存 `*.conflict-*`。
  工作目录引用不能以 `.` 开头，碰不到 `.homes/`；`file.fetch` 不回传 `agent-home/` 与 `group/` 里的文件（含指向它们的符号链接）。
  Agent 从云侧改绑到端侧时，服务器上原来的 `agents/<id>/` 不会迁移过去。
- **项目文件是只读副本**，和云侧语义一致：运行里的改动丢弃，发布只走 `publish_file`。
- **`publish_file` 在端侧要多一步上传**：文件出现在端侧工作目录，经连接器回传服务器后才进项目档案。
  只允许发布工作目录里的文件（不含 `materials/`、`group/`、`agent-home/`），与云侧规则一致。
- **工作目录的位置**：端侧在所有者配置的根目录下，形如 `<root>/<agent>/<conversation>/`。
  服务器只保存一个不透明的 `workdir_ref`，不拼路径。

### 4.1 关联 dsh 工作区（已实现）

dsh 自己有“工作区”（参照 dsh，research: deepseek-harness#workspaces）：宿主登记的一个本机目录（按真实路径比对）、
一个标题和一份会话账本，存在 `$DSH_HOME/storages`（默认 `~/.dsh`），只由 dsh 的桌面端 / 网页端宿主管理，对模型不可见。
会话要同时满足两条才归到某个工作区：会话的启动目录**就是**工作区目录（子目录不算），并且是宿主在建会话时把它挂进去的。
`dsh headless` 不挂；dsh 的存储没有跨进程锁。

按官方概念对齐，跑 dsh 的设备 Agent 可以关联一个 dsh 工作区（`AgentNode.workspace`，存的是 dsh 的工作区 id）：

- **从哪选**：dsh 驱动只读本机的登记（`drivers/dsh.py` 的 `read_workspaces`，`workspace.json` 或按记录分文件的
  `workspace/` 目录），握手时随 `runtimes[].workspaces` 报 `{id, title, path, default}`；服务器存在 `Device.workspaces`，
  Agent 页按它让所有者选。一键创建时 `setup --agent-workspace <标题 | 目录 | id>` 在本机查好 id 再随配对申请带上。
- **怎么跑**：`run.request.workspace` 只带 id；连接器按 id 现读登记得到目录（不信网络给的路径），dsh 就在那个目录里启动，
  Agent 改的就是所有者在 dsh 里打开这个工作区看到的文件，dsh 会话记的启动目录也是它。Matrix 自己的东西
  （下发的只读副本、`agent-home/`、覆盖层、事件文件）放进工作区里的 `.matrix/`（带一个忽略一切的 `.gitignore`），
  不碰用户的同名目录；提示词末尾说明这层前缀，网络工具收到的路径去掉 `.matrix/`。`file.fetch` 不回传 `.matrix/` 里的文件。
- **排队**：同一个工作区只有一个目录，连接器让落在它上面的运行一轮一轮来（不失败）。
- **换工作区**：换设备或 harness 时关联清掉；会话记在别的目录下时（换过工作区）dsh 不肯续接，驱动从新会话开始，长期记忆在私有目录里不受影响。
- **旧连接器**：握手没声明 `dsh-workspaces` 时服务器不派关联了工作区的运行（报错要求升级），免得旧连接器照旧在 `<root>/…` 里跑。
- **还没做（等 dsh 支持）**：让这些会话出现在 dsh 侧栏那个工作区下。只有 dsh 宿主能把会话挂进工作区，Matrix 不写 dsh 的存储；
  可行的路是 dsh 给 headless 加一个指定工作区的参数，或改成经正在运行的 dsh 宿主的接口建会话。现在它们在侧栏里是“未分组”。

---

## 5. 可达性：状态，不是故障

| | 云侧 | 端侧 |
| --- | --- | --- |
| 断连含义 | 平台事故 | 合上电脑、换网络、休眠 |
| 任务状态 | 失败，可续接 | **等待**，不消耗重试 |
| 委托方看到 | "执行失败，可续接" | "等 xxx 的电脑上线" |
| 恢复方式 | 人点续接 / 退避重试 | 端侧上线后消费积压事件 |

规则：

1. **不可达不进入 `FAILED`**。收件箱照常排队；连接恢复后按序消费。
2. **无限等**。端侧可能一整天离线，没有超时；由事件驱动，不做轮询。
3. **重启语义区分位置**（修改不变量 12）：服务器重启时，云侧 `running` 任务标记 `FAILED`；
   端侧任务回到 `waiting`，由端侧上线后上报实际状态。不能把"服务器重启"当成"端侧任务失败"。
4. **审批不超时**（修改不变量 14）。端侧的审批请求在所有者看到之前一直有效；云侧保留现有超时。
5. **状态呈现**：Agent 卡片、看板卡片、群成员列表都要能看出"离线 / 等待上线"，和"运行中"区分开。

---

## 6. 信任边界

云侧和端侧"同等看待"指的是**关系**，不是**可观测性**。两者的信任边界方向相反：

| | 云侧 Agent | 端侧 Agent |
| --- | --- | --- |
| 运行在谁的地盘 | 平台服务器 | 所有者自己的电脑 |
| 网络能观察到的 | 全部（工具调用、过程、违规） | 只有经过网络的协作工具 |
| 读隔离 | 阶段 0：外层 bwrap 可用时只看得到自己执行单元的文件，内核与网络仍共用；没有外层时做不到（需求 #34） | 天然成立：读不到服务器的数据目录 |
| 数据外流 | 服务器内部 | **群聊内容落到个人机器**，出了网络收不回 |
| 越权留痕 | 可检测、可记录 | 只能记录上报的部分 |

由此得出：

- **网络管 Agent 之间的关系，不管 Agent 在自己环境里能碰什么**。端侧的环境内行为归所有者。
  这不是妥协，是本来就该划清的线；安全边界（[docs/reference/security.md](reference/security.md)）要写明。
- **端侧不读服务器数据**，需求 #34 的读隔离对端侧成立。云侧的读隔离只做到阶段 0（文件层），见 [cloud-runtime.md](cloud-runtime.md) 第 8 节。
- **联合项目里端侧 Agent 可以加入**（已定）。项目档案、文件、被 @ 的消息送到端侧，等同于
  "向该参与方披露"，与"档案对所有参与方可见"是同一套规则。
- 成员列表标出位置；不按位置做权限歧视。
- 联合项目里私有目录默认不挂载，这条继续成立。

---

## 7. A2A 只在边界

**内部不用 A2A。** A2A 假设对等的黑盒，没有共同授权来源；内部 Agent 之间的协作必须经过网络，
才能执行授权收窄、约束累加、验收、知识可见性与违规留痕。内部协作已经走 MCP（`delegate` 等），
不换协议。

**边界上用。** 三处：

1. Matrix 作为外部 A2A 网络的一个对等方（或让外部 A2A Agent 接入）。
2. 借用它的数据形状：Agent Card ≈ Agent 名片，Task ≈ 委托，Artifact ≈ 交付。
3. 将来多套 Matrix 之间互通。

外部请求进来的任务**不能获得本系统内的授权**：执行者只用自身权限（再经第 3 节的能力收窄），
验收归外部请求方，违规检测、审批、留痕照常生效。A2A 只替换最外沿的协议，进来就转成普通 Task。

---

## 8. 模型与接口改动

| 位置 | 改动 |
| --- | --- |
| `models.AgentNode` | 加 `runtime`（适配器名）、`placement`、`enforcement`（每权限的等级快照）、`reachable`（不持久化） |
| `models.Seat` | `workdir` 改成位置相关：云侧仍是相对路径，端侧是不透明 `workdir_ref` |
| `models.Task` | `denied_authority` 附带原因；`waiting` 状态（或在 `TaskStatus` 里区分 `WAITING`） |
| `runtime.py` | `RuntimeCapabilities`、`capabilities()`、`cancel()`；`DeviceRuntime`（连接器客户端） |
| `engine._run` | 挂载 / 回收拆成"本地直接做"与"经连接器下发 / 回收"两种 |
| `engine` 调度 | 端侧不可达时不消耗重试；重启恢复区分位置 |
| `server` | 连接器配对、令牌管理、连接与运行时的状态接口 |
| `store` | 旧 `state.json` 兼容：缺失字段取默认（`placement="hosted"`） |
| 前端 | 运行时选择、能力缺口提示、离线 / 等待上线、收窄原因 |

---

## 9. 分阶段

1. **契约与能力报告**：抽 `RuntimeCapabilities`，dsh 适配器先实现；有效权限按三项交集计算。
   这一步不引入端侧，但把"能力"变成一等公民。
2. **连接器 + 一个驱动**：先用 dsh 或 Claude Code 打通配对、下发、事件、工具回传、审批上行、离线排队。
3. **第二个驱动**：用另一家验证契约没有绑定某一家；同时做第 10 节的能力验证。
4. **可达性语义**：`waiting` 状态、重启区分、审批不超时。
5. **前端**：位置、能力缺口、离线状态、收窄原因。

---

## 10. 待验证（接入前必须回答）

对每一家 harness：

1. `session/load`（或等价能力）能否真的续接，不能时日抛回到"每轮新会话 + 摘要"？
2. 审批请求能否转出来并阻塞等待决定？转不出来时，能不能退化成沙箱拒绝？
3. 工具开关能关到什么粒度？关不掉的权限属于 `advisory`。
4. 文件访问是否经过客户端？（如果经过，端侧就能做读隔离；不经过则只能靠 harness 自己的沙箱。）
5. 运行中追加输入（`turn/steer` 一类）是否可用？这决定"运行中到达的消息"是排队还是插入。

---

## 11. 已定决策

| # | 决策 | 日期 |
| --- | --- | --- |
| 1 | 端侧 Agent **可以**加入联合项目；群聊内容会落到成员自己的机器上，靠可见性提示，不做禁令 | 2026-10-18 |
| 2 | 能力不足时**允许加入网络，自动收窄权限**（不拒绝接入） | 2026-10-18 |
| 3 | 端侧不可达**无限等待**，按事件驱动；上线后消费积压 | 2026-10-18 |

---

## 12. 明确不做的

- **不把位置当作分层**：不做"云端 Agent 管端侧 Agent"这类结构。两者在网络中同等。
- **不为端侧引入新的协作协议**：内部协作仍然只走网络工具。
- **不假设服务器能读写端侧文件系统**：除第 4 节的显式下发 / 回传外，服务器不碰端侧目录。
- **不替端侧做读隔离的承诺**：端侧读的是所有者自己的机器，不在网络管辖范围。
- **不在端侧自动放行审批**：审批仍然只由所有者决定，端侧只是发起方。

---

## 13. 风险

- **能力声明与实现不一致**。`capabilities()` 是声明，验证靠第 10 节；建议接入时跑一组一致性检查，
  声明 `enforced` 而实际拦不住的，直接降级为 `advisory`。
- **数据落在个人机器上**。联合项目里这是设计接受的结果，但要在 UI 与文档里说清楚，
  避免用户以为"群聊只在服务器上"。
- **两家驱动会漂移**。上游改参数或输出格式时，适配器要跟；参照 Raft 的经验，
  每家驱动的测试量会显著高于其余部分。
