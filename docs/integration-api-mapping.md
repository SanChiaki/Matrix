# 接口映射：从外部应用、项目服务迁到 `/api/*`

外部应用（`mat_` 令牌、`/open/v1/*`、`/svc/*`）和项目服务（`/api/services*`、`/api/projects/{id}/services*`）已经移除。
业务系统改调 `/api/*`，每次请求**替某个用户**做。本文给出：鉴权怎么换、对象字段怎么对上、每个旧接口的请求体与响应体和对应的新接口、
哪些能力没有了、换完怎么验收。

- 为什么这么改、概念怎么换、升级时已有数据怎么处理：[integration-project-sessions.md](integration-project-sessions.md)（从“概念怎么换”起）。
- 新接口的完整说明：会话相关的看 [conversation-api.md](conversation-api.md)，其余看 [api-for-business-systems.md](api-for-business-systems.md)。

表里的写法：**位置**是 `路径` / `查询` / `体`（JSON 请求体）/ `原始体`（请求体就是文件内容）；长度是字符数，列表写条数。
“替谁调”指新接口请求头里的那个用户（第一节）。示例里的 `$OLD` 是旧的令牌请求头，`$AUTH` 是新的三个请求头。

## 一、鉴权

### 1.1 请求头

| 旧 | 新 |
|---|---|
| `Authorization: Bearer mat_…`（应用令牌） | `X-Matrix-Key: <部署方发的共享密钥>` |
| | `X-Matrix-User: <这次替谁调：公司里唯一、不会变的 user_id>` |
| | `X-Matrix-User-Email: <他的邮箱>`（每次都带；没账号时靠它建） |
| | 或：`Authorization: Bearer <用户自己的登录凭据>`（部署方接好登录驱动的 `verify` 以后，代替上面三个） |

```bash
# 旧
curl https://matrix.corp.example/open/v1/projects -H "Authorization: Bearer mat_9f2c…"
# 新
curl https://matrix.corp.example/api/network \
  -H "X-Matrix-Key: $EXPENSE_MATRIX_KEY" -H "X-Matrix-User: 8f3a2c01" -H "X-Matrix-User-Email: wang@corp.example"
```

### 1.2 身份与授权

| 项 | 旧 | 新 | 换法 |
|---|---|---|---|
| 令牌代表谁 | 应用：业务系统账号（`<应用 id>@apps.matrix`），或授权它的那个人 | 请求头里的那个用户本人 | 每一步按“这件事替谁做”填用户：建项目、配成员、邀请替**主持人**；开会话、发消息替**终端用户** |
| 授权 | 令牌的 scope（`agents.read`、`projects.write`、`services.publish`、`services.call`）∩ 授权人的权限 ∩ 令牌限定的项目 | 没有 scope：这个用户在网页上能做的 | 原来靠 scope 挡的，现在靠“替谁调”挡：只替有权限的人调 |
| 主持人 | 系统账号，真人负责人代管 | 一个真实用户 | 升级时项目已转给原来的负责人；之后建项目替那个人调 |
| 返回范围 | 只给配置与用量，不给对话内容 | 这个用户看得到的全部 | 不要把返回原样透给别人 |
| 限频 | 每把令牌每分钟 600 次，超了 429 | 没有接口级限频 | 业务系统自己控制并发 |

### 1.3 scope 对照

| 旧 scope | 能调的旧接口 | 新接口替谁调 |
|---|---|---|
| `agents.read` | `GET /open/v1/agents`、`GET /open/v1/blueprints` | 任何用户 |
| `projects.write` | `/open/v1/projects*`（建、改、删项目，成员、资料、可见范围、技能、插件） | 主持人（加成员也可以是那个 Agent 的所有者） |
| `services.publish` | `/open/v1/projects/{id}/services*`，以及读项目 | 主持人（没有服务这一层，见 3.3） |
| `services.call` | `/svc/*` | 终端用户（项目的参与者） |

### 1.4 错误码

| 状态码 | 旧 | 新 |
|---|---|---|
| 401 | 令牌无效、已撤销、应用已停用 | 没认出是谁：密钥不对、没带 `X-Matrix-User`、建不了账号等 |
| 403 | scope 不够，或超出令牌的项目 | 只用于 `/api/admin/*` |
| 404 | 不存在 | 不存在**或这个用户看不到**（`detail` 以 `unknown ` 开头） |
| 409 | 业务冲突 | 业务冲突，**以及权限不够**（`detail` 是原因） |
| 409 + `confirm` | `{confirm, digest}`：原样再调一次并带上 `digest` 就执行 | `{detail, confirm, digest}`：再调一次带上 **`confirm: true`**（建议同时带回 `digest`） |
| 413 | — | 文件、附件太大 |
| 422 | 参数不对 | 参数不对 |
| 429 | 太频繁 | 只有设备配对的数量限制会返回 |

## 二、对象字段

旧接口返回的每个对象，字段在新接口里落在哪。

### 2.1 Agent 名片（`GET /open/v1/agents`）→ Agent 对象（`GET /api/network` 的 `agents`）、公共 Agent 目录（`GET /api/public-agents`）

| 旧字段 | 类型 | 新字段 | 说明 |
|---|---|---|---|
| `id` | string | `id` | |
| `name` | string | `name` | |
| `description` | string | `description` | |
| `capabilities` | string[] | `capabilities` | |
| `authority` | string[] | `authority`；另有 `effective_authority` | 旧的对公共 Agent 返回批准时冻结的权限，新的 `authority` 是 Agent 自己的；实际生效的看 `effective_authority` |
| `kind: "public"` | string | `public: true` | 或出现在 `GET /api/public-agents` 里 |
| `kind: "mine"` | | `mine: true` | |
| `kind: "opened"` | | 没有 | 见第四节“开放给应用的个人 Agent” |
| `owner` | string（邮箱） | `owner_email`；另有 `owner_id` | |
| `connectors` | string[] | `GET /api/public-agents` 的 `connectors: [{id, name, ready}]` | 只有公共 Agent 有；`ready` 是这个用户连上没有 |
| `where: "cloud"` | | `device_runtime: null` 且 `remote: null` | |
| `where: "device"` | | `device_runtime: "dev-…"` | |
| `where: "remote"` | | `remote: {platform, …}` | |
| `platform` | string?（平台显示名） | `remote.platform`（平台 id） | 由 id 变显示名的，查部署方的平台目录 |
| `online` | boolean | `device_online` | 只对端侧有意义；云侧、外部平台不看它 |
| — | | `chat_enabled`、`model_preset`、`harness`、`timeout_s`、`max_delegations`、`status`、`created_at` | 新增，按需用 |

### 2.2 模板（`GET /open/v1/blueprints`）→ 模板（`GET /api/blueprints`）

两边都是同一个函数（`blueprint_list`）的结果，字段不变：`id`、`title`、`description`、`roles`、`plugins`、`params`，以及发布者、版本等。

### 2.3 项目视图（`/open/v1/projects*` 的返回）→ 项目对象、项目详情

新接口里，`POST /api/projects`、`PATCH /api/projects/{id}`、`POST`/`DELETE …/members` 返回**项目对象**；
`GET /api/projects/{id}`、`PUT …/brief`、`PUT …/file-access`、`PUT …/skills`、邀请类接口返回**项目详情**（项目对象 + 下表“项目详情”一栏的字段）。

| 旧字段 | 类型 | 新字段 | 在哪 | 说明 |
|---|---|---|---|---|
| `id` | string | `id` | 对象 | |
| `name` | string | `name` | 对象 | |
| `description` | string | `description` | 对象 | 新的上限 500（旧 2000） |
| `brief` | string | `brief` | 对象 | 另有 `brief_updated_at` |
| `members` | `[{id, name}]` | `member_ids` | 对象 | 只有 id；名字从 `GET /api/network` 的 `agents` 查 |
| `participants` | string[]（邮箱，不含主持人） | `participants`（用户 id，不含主持人）；`participant_emails`（`{用户 id: 邮箱}`，含主持人） | 对象；详情 | 由邮箱换成 id |
| `roles` | `{key: {name, members}}` | `roles` | 对象 | 新的还带 `description` |
| `files` | string[]（路径） | `files`（`[{name, …}]`，带目录层级）、`folders` | 详情 | 取路径用 `files[].name` |
| `skills` | string[]（名字） | `skills`（`{名字: {description, …}}`）、`skill_list`（带说明的列表） | 对象；详情 | 名字取 `skills` 的键 |
| `plugins` | string[]（名字） | `plugins`（`{名字: {version, title, …}}`）、`plugin_list` | 对象；详情 | 名字取 `plugins` 的键 |
| `services` | 服务视图[] | 没有 | | 一个项目就是原来的一个服务（2.4） |
| `via_app` | string? | 没有 | | 不再记“经哪个应用建的” |
| `created_at` | number | `created_at` | 对象 | |
| — | | `owner_id`（主持人）、`host`（主持人邮箱）、`is_host` | 对象；详情；详情 | 新增 |
| — | | `default_agent_id` | 对象 | 新增：项目会话里没 @ 时回答的成员（原服务的 `entry`） |
| — | | `invited`、`invited_emails` | 对象；详情 | 新增，只有主持人拿得到 |
| — | | `shared` | 对象 | 新增：有没有别人 |
| — | | `file_access` | 对象 | 新增：资料的可见范围（旧的写得进、读不回） |

### 2.4 服务视图（`/open/v1/projects/{id}/services*`、`/api/projects/{id}/services*`、`/api/services` 的返回）→ 项目

| 旧字段 | 类型 | 新的去处 | 说明 |
|---|---|---|---|
| `id` | string | 项目 `id` | 业务系统里存一张“服务 id → 项目 id”的对照 |
| `name` | string | 没有 | 服务短名并进项目名 |
| `title` | string | 项目 `name` | |
| `description` | string | 项目 `description` | 上限 2000 → 500 |
| `version`、`published_at` | integer、number | 没有 | 没有版本：改了下一轮就生效 |
| `status` | `active` / `withdrawn` | 没有 | 撤回改成移出参与者或删项目（3.3） |
| `project_id`、`project_name` | string | 项目 `id`、`name` | |
| `entry` | `{id, name}` | 项目 `default_agent_id` | 每个会话还能单独指定（会话的 `agent_id`） |
| `paused` | boolean | 没有 | 原来入口不在项目里就暂停；现在默认 Agent 被移出时 `default_agent_id` 变 `null` |
| `passes` | `[{agent, owner}]` | 没有 | 原来提示“请求会经过谁的 Agent”；现在项目里的 Agent 都在 `member_ids`，所有者看 Agent 对象的 `owner_email` |
| `staff`、`staff_names` | string[] | 项目 `member_ids` | |
| `scope` | string[] | 项目资料 `files` + 可见范围 `file_access` | |
| `inbox` | string | 没有 | 第四节 |
| `authority` | string[] | 没有 | 用 Agent 自己的 `authority`，第四节 |
| `public` | boolean | 没有 | 第四节 |
| `plugins` | string[] | 项目 `plugins` | 装在项目上，项目里都能用 |
| `readers`、`who` | string[] | 项目 `participants`、`participant_emails` | 逐个邀请，接受了才算 |
| `sessions` | integer | 没有 | 每个人在 `GET /api/projects/{id}/sessions` 看自己的会话；没有全项目的会话数 |

### 2.5 服务用量（`…/services/{sid}/usage` 的返回）→ 没有

| 旧字段 | 新的去处 |
|---|---|
| `days`、`sessions`、`runs`、`failed`、`tokens {input, output, cached, total}` | 没有按项目的用量。管理员在管理后台按用户、按模型看 |
| `users [{user, runs, failed, tools, tokens, last_at}]` | 同上。公共 Agent 的维护人看 `GET /api/agents/{agent_id}/public/usage?days=` |

### 2.6 服务会话 → 项目会话对象

旧的服务会话（`kind: "service"`）就是一个对话，`/svc` 的 `session_id` 是它的 id。新的是项目会话（`kind: "session"`），字段见 [conversation-api.md](conversation-api.md) 2.1。

| 旧 | 新 | 说明 |
|---|---|---|
| `session_id` | 会话 `id`（`conv_id`） | 同一种 id |
| `kind: "service"` | `kind: "session"` | |
| `service_id` | `project_id` | |
| 入口 | `agent_id`（默认回答成员） | 可以换：`PATCH /api/sessions/{conv_id} {agent}` |
| 只有调用方看得到 | 只有会话主人看得到 | 同 |

## 三、接口对照

按原来外部应用的四层（查、组、发、调）和网页上的服务分组。每个接口给出旧的请求与响应、新的请求与响应、字段映射。

### 3.1 查

#### 3.1.1 `GET /open/v1/agents` → `GET /api/network`、`GET /api/public-agents`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `agents.read` | 任何用户 |
| 请求 | 无参数 | 无参数 |
| 响应 | Agent 名片[] | `GET /api/network` 的 `agents`（Agent 对象[]）；`GET /api/public-agents`（公共 Agent[]） |

旧响应：

```json
[{"id": "agent-b5b043fe", "name": "报销助手", "description": "按公司制度处理报销", "capabilities": ["报销"],
  "authority": ["delegate"], "kind": "public", "owner": "ops@corp.example", "connectors": ["expense"],
  "where": "cloud", "platform": null, "online": true}]
```

新响应（`GET /api/network` 的 `agents` 里一项）：

```json
{"id": "agent-b5b043fe", "name": "报销助手", "description": "按公司制度处理报销", "capabilities": ["报销"],
 "authority": ["delegate"], "effective_authority": ["delegate"], "chat_enabled": true, "model_preset": null,
 "device_runtime": null, "device_online": false, "harness": null, "remote": null, "timeout_s": null,
 "max_delegations": null, "owner_id": "user-1a2b", "owner_email": "ops@corp.example", "mine": false,
 "public": true, "status": "idle", "created_at": 1795600000.0}
```

新响应（`GET /api/public-agents` 里一项）：

```json
{"id": "agent-b5b043fe", "name": "报销助手", "description": "按公司制度处理报销", "capabilities": ["报销"],
 "note": "报销问题找我", "connectors": [{"id": "expense", "name": "报销系统", "ready": true}],
 "chat_enabled": true, "maintainers": ["ops@corp.example"], "mine": false}
```

字段映射见 2.1。

#### 3.1.2 `GET /open/v1/blueprints` → `GET /api/blueprints`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `agents.read` | 任何用户 |
| 请求 | 无参数 | 无参数 |
| 响应 | `[{id, title, description, roles, plugins, params, …}]` | 同 |

字段不变（2.2）。要看一个模板的完整内容：`GET /api/blueprints/{bid}`。

### 3.2 组：项目、成员、资料

#### 3.2.1 `GET /open/v1/projects`、`GET /open/v1/projects/{id}` → `GET /api/network`、`GET /api/projects/{project_id}`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `projects.write` 或 `services.publish` | 主持人或参与者 |
| 列表 | `GET /open/v1/projects`：应用能管的项目 | `GET /api/network` 的 `projects`：这个用户参与的全部项目（每项另有 `is_host`、`host_email`） |
| 详情 | `GET /open/v1/projects/{id}` | `GET /api/projects/{project_id}` |

旧响应：

```json
{"id": "prj-2ed74cc5", "name": "报销咨询", "description": "回答报销问题", "brief": "目标：……",
 "members": [{"id": "agent-b5b043fe", "name": "报销助手"}], "participants": ["li@corp.example"],
 "roles": {"review": {"name": "审核", "members": ["agent-25b39643"]}}, "files": ["制度/差旅.md"],
 "skills": ["报销流程"], "plugins": [], "services": [], "via_app": "app-7c1d", "created_at": 1795600000.0}
```

新响应（项目详情，节选）：

```json
{"id": "prj-2ed74cc5", "name": "报销咨询", "description": "回答报销问题", "brief": "目标：……",
 "member_ids": ["agent-b5b043fe", "agent-25b39643"], "default_agent_id": "agent-b5b043fe",
 "owner_id": "user-64f8ac13", "participants": ["user-05730ea0"], "shared": true,
 "roles": {"review": {"name": "审核", "description": "", "members": ["agent-25b39643"]}},
 "file_access": {}, "skills": {"报销流程": {"description": "怎么走报销"}}, "plugins": {},
 "files": [{"name": "制度/差旅.md", "size": 2048}], "folders": [], "is_host": true, "host": "wang@corp.example",
 "participant_emails": {"user-64f8ac13": "wang@corp.example", "user-05730ea0": "li@corp.example"},
 "invited_emails": {}, "created_at": 1795600000.0}
```

字段映射见 2.3。

#### 3.2.2 `POST /open/v1/projects`（不带模板）→ `POST /api/projects` + `PUT /api/projects/{project_id}/brief`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `projects.write`；主持人是系统账号或授权人 | 主持人 |
| 步骤 | 一步 | 两步：建项目，再写纲要 |

旧请求：

| 参数 | 位置 | 类型与限制 | 必填 | 含义 |
|---|---|---|---|---|
| `name` | 体 | string，1–80 | 是 | 项目名 |
| `description` | 体 | string，≤2000 | | 说明 |
| `brief` | 体 | string，≤4000 | | 纲要 |
| `members` | 体 | string[]，≤50 | | 成员 Agent id：公共的、授权人自己的、开放给这个应用的 |

```json
{"name": "报销咨询", "description": "回答报销问题", "brief": "目标：……", "members": ["agent-b5b043fe", "agent-25b39643"]}
```

旧响应：项目视图（3.2.1）。

新请求 1：`POST /api/projects`

| 参数 | 位置 | 类型与限制 | 必填 | 含义 |
|---|---|---|---|---|
| `name` | 体 | string，1–80 | 是 | 项目名 |
| `description` | 体 | string，≤500 | | 说明 |
| `member_ids` | 体 | string[] | | 成员 Agent id：只能是主持人自己的和公共的 |
| `default_agent` | 体 | string?，≤100；`member_ids` 里的一个（id 或名字） | | 项目会话里没 @ 时回答的成员 |

```json
{"name": "报销咨询", "description": "回答报销问题", "member_ids": ["agent-b5b043fe", "agent-25b39643"],
 "default_agent": "agent-b5b043fe"}
```

新响应 1：项目对象。

```json
{"id": "prj-2ed74cc5", "name": "报销咨询", "description": "回答报销问题",
 "member_ids": ["agent-b5b043fe", "agent-25b39643"], "default_agent_id": "agent-b5b043fe",
 "owner_id": "user-64f8ac13", "participants": [], "invited": [], "brief": "", "created_at": 1795600000.0}
```

新请求 2：`PUT /api/projects/{project_id}/brief`

| 参数 | 位置 | 类型与限制 | 必填 | 含义 |
|---|---|---|---|---|
| `project_id` | 路径 | | 是 | 上一步返回的 `id` |
| `text` | 体 | string，≤4000 | | 纲要全文（覆盖） |

```json
{"text": "目标：……"}
```

新响应 2：项目详情。

字段映射：

| 旧 | 新 | 转换 |
|---|---|---|
| `name` | `name` | 不变 |
| `description` | `description` | 上限 2000 → 500；超出的挪进纲要或项目资料 |
| `brief` | 第 2 步的 `text` | 建完项目再写 |
| `members` | `member_ids` | 改名。别人的个人 Agent 不能直接加：先邀请它的所有者，由他 `POST …/members` 加 |
| — | `default_agent` | 新增：原来服务的入口填这里 |
| 响应的 `id` | 响应的 `id` | 不变 |

#### 3.2.3 `POST /open/v1/projects`（带模板）→ `POST /api/blueprints/{bid}/projects`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `projects.write` | 主持人 |
| 确认 | 第一次 409 `{confirm, digest}`；带上 `digest` 再调一次执行 | 第一次 409 `{detail, confirm, digest}`；带上 `confirm: true`（和 `digest`）再调一次执行 |

旧请求：

| 参数 | 位置 | 类型与限制 | 必填 | 含义 |
|---|---|---|---|---|
| `name` | 体 | string，1–80 | 是 | 项目名 |
| `blueprint` | 体 | string，≤100 | 是 | 模板 id |
| `params` | 体 | object（任意值） | | 模板参数 |
| `roles` | 体 | `{角色: Agent id}` | 模板的每个角色都要给 | 每个角色由 `members` 里的哪个 Agent 担任（应用不能新建 Agent） |
| `digest` | 体 | string，≤200 | 确认时 | 第一次 409 给的指纹 |
| `description`、`brief`、`members` | 体 | 同 3.2.2 | | 一起写进项目 |

```json
{"name": "华东报销", "blueprint": "bp-expense", "params": {"region": "华东", "limit": 3},
 "roles": {"review": "agent-25b39643"}, "members": ["agent-25b39643"], "digest": "c41e…"}
```

旧响应：项目视图。

新请求：

| 参数 | 位置 | 类型与限制 | 必填 | 含义 |
|---|---|---|---|---|
| `bid` | 路径 | | 是 | 模板 id |
| `name` | 体 | string，≤60 | | 项目名；不给用模板标题 |
| `params` | 体 | `{参数名: string}` | 模板要求的 | 值只收字符串 |
| `roles` | 体 | `{角色: {"agent": Agent id}}` 或 `{角色: {"name": 新 Agent 名}}` | | 指已有 Agent（自己的或项目里的成员）；给 `name` 或不给这个角色 = 按模板新建一个 |
| `parts` | 体 | object | | 只装模板的一部分（不给 = 全装） |
| `project_id` | 体 | string | | 装进已有项目，不新建 |
| `confirm` | 体 | boolean | 确认时 | `true` = 我看过了，执行 |
| `digest` | 体 | string，≤64 | | 带回 409 给的指纹；期间模板变了会再要求确认 |

```json
{"name": "华东报销", "params": {"region": "华东", "limit": "3"},
 "roles": {"review": {"agent": "agent-25b39643"}}, "confirm": true, "digest": "c41e…"}
```

新响应：项目详情；要确认时 409：

```json
{"detail": "用模板「报销」建项目前请确认", "confirm": ["会新建 Agent「审核员」", "会装插件「报销看板」"], "digest": "c41e…"}
```

字段映射：

| 旧 | 新 | 转换 |
|---|---|---|
| `blueprint` | 路径 `bid` | 挪到路径 |
| `name` | `name` | 上限 80 → 60 |
| `params` | `params` | 值转成字符串：`3` → `"3"`，`true` → `"true"` |
| `roles: {"review": "agent-1"}` | `roles: {"review": {"agent": "agent-1"}}` | 包一层 `{"agent": …}`；也可以不给，让模板新建 |
| `digest`（再调即执行） | `confirm: true` + `digest` | 确认方式变了 |
| `description`、`brief`、`members` | 没有 | 建完再 `PATCH /api/projects/{id}`、`PUT …/brief`、`POST …/members` |

#### 3.2.4 `PATCH /open/v1/projects/{id}` → `PATCH /api/projects/{project_id}`、`PUT …/brief`、`PUT …/roles`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `projects.write` | 主持人 |
| 拆分 | 一个接口改说明、纲要、角色 | 三个接口，只调要改的那个 |

旧请求：

| 参数 | 位置 | 类型与限制 | 含义 |
|---|---|---|---|
| `description` | 体 | string，≤2000 | 说明 |
| `brief` | 体 | string，≤4000 | 纲要 |
| `roles` | 体 | `{key: {name, description, members}}` | 整体覆盖角色 |

```json
{"description": "回答报销问题", "brief": "目标：……", "roles": {"review": {"name": "审核", "description": "", "members": ["agent-25b39643"]}}}
```

旧响应：项目视图。

新请求：

| 新接口 | 参数（体） | 类型与限制 | 含义 | 响应 |
|---|---|---|---|---|
| `PATCH /api/projects/{project_id}` | `name` | string，1–80 | 改名（旧接口不能改名） | 项目对象 |
| | `description` | string，≤500 | 说明 | |
| | `member_ids` | string[] | 整体覆盖成员 | |
| | `default_agent` | string?，≤100；显式 `null` = 不设 | 默认回答成员 | |
| `PUT /api/projects/{project_id}/brief` | `text` | string，≤4000 | 纲要全文 | 项目详情 |
| `PUT /api/projects/{project_id}/roles` | `roles` | `{key: {name, description, members}}` | 整体覆盖角色 | 项目对象 |

```json
// PATCH /api/projects/prj-2ed74cc5
{"description": "回答报销问题"}
// PUT /api/projects/prj-2ed74cc5/brief
{"text": "目标：……"}
// PUT /api/projects/prj-2ed74cc5/roles
{"roles": {"review": {"name": "审核", "description": "", "members": ["agent-25b39643"]}}}
```

字段映射：

| 旧 | 新 | 转换 |
|---|---|---|
| `description` | `PATCH /api/projects/{id}` 的 `description` | 上限 2000 → 500 |
| `brief` | `PUT …/brief` 的 `text` | 改名 |
| `roles` | `PUT …/roles` 的 `roles` | 结构不变 |

#### 3.2.5 `DELETE /open/v1/projects/{id}` → `DELETE /api/projects/{project_id}`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `projects.write`；只能删经这个应用建的 | 主持人；能删他主持的任何项目 |
| 请求 | 无 | 无 |
| 响应 | `{"ok": true}` | `{"ok": true}` |
| 错误 | 409：授权人交给它管的项目只能管、不能删 | 409：有进行中的对话 |

#### 3.2.6 `PUT` / `DELETE /open/v1/projects/{id}/members/{agent}` → `POST /api/projects/{project_id}/members`、`DELETE …/members/{agent_id}`

| | 旧 | 新 |
|---|---|---|
| 加 | `PUT /open/v1/projects/{id}/members/{agent}`，无请求体 | `POST /api/projects/{project_id}/members`，体 `{"agent_id": "agent-…"}`（必填） |
| 移出 | `DELETE /open/v1/projects/{id}/members/{agent}` | `DELETE /api/projects/{project_id}/members/{agent_id}` |
| scope / 替谁调 | `projects.write` | 主持人，或那个 Agent 的所有者 |
| 能加谁 | 公共的、授权人自己的、开放给应用的（所有者自动成为参与者） | 主持人自己的、公共的；别人的 Agent 由它的所有者（先成为参与者）来加 |
| 响应 | 项目视图 | 项目对象 |

| 旧 | 新 | 转换 |
|---|---|---|
| 路径 `{agent}` | 体 `agent_id`（加）；路径 `{agent_id}`（移出） | 加成员从路径挪到请求体 |

#### 3.2.7 `PUT /open/v1/projects/{id}/files/{path}` → `POST /api/projects/{project_id}/files?name=`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `projects.write` | 主持人 |
| 资料路径 | 路径 `{path}` | 查询 `name`（可带目录，如 `制度/差旅.md`，≤300） |
| 内容 | 原始体 | 原始体；也可以 JSON 体 `{"name": "…", "content": "…"}` 传文本 |
| 太大 | 413 | 413 |
| 响应 | `{"name": "制度/差旅.md"}` | 项目详情（新文件在 `files` 里） |

```bash
# 旧
curl -X PUT "$MATRIX/open/v1/projects/prj-2ed74cc5/files/制度/差旅.md" $OLD --data-binary @差旅.md
# 新
curl -X POST "$MATRIX/api/projects/prj-2ed74cc5/files?name=%E5%88%B6%E5%BA%A6/%E5%B7%AE%E6%97%85.md" $AUTH --data-binary @差旅.md
```

#### 3.2.8 `PATCH /open/v1/projects/{id}/access` → `PUT /api/projects/{project_id}/file-access`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `projects.write` | 主持人 |
| 响应 | 项目视图 | 项目详情（`file_access` 里看得到） |

旧请求：

```json
{"path": "制度/内部.md", "rule": {"roles": ["review"], "agents": []}}
```

新请求：

```json
{"path": "制度/内部.md", "roles": ["review"], "agents": []}
```

| 旧 | 类型与限制 | 新 | 类型与限制 | 转换 |
|---|---|---|---|---|
| `path` | string，1–500 | `path` | string，1–300 | 上限变小 |
| `rule.roles` | string[] | `roles` | string[]，≤20 | 提到顶层 |
| `rule.agents` | string[] | `agents` | string[]，≤50 | 提到顶层 |
| `rule: null`（所有成员可见） | | `roles: []`、`agents: []` | | 两个都空 = 所有成员可见 |

#### 3.2.9 `POST /open/v1/projects/{id}/skills` → `PUT /api/projects/{project_id}/skills`

| | 旧 | 新 |
|---|---|---|
| 方法 | `POST` | `PUT`（同名覆盖） |
| scope / 替谁调 | `projects.write` | 主持人 |
| 响应 | 技能记录 | 项目详情（`skill_list` 里看得到） |

```json
{"name": "报销流程", "description": "怎么走报销", "body": "1. 先……"}
```

| 字段 | 旧限制 | 新限制 | 转换 |
|---|---|---|---|
| `name` | 1–64，必填 | 1–64，必填 | 不变 |
| `description` | 1–1000，必填 | 1–500，必填 | 超过 500 的挪进 `body` |
| `body` | 1–100000，必填 | ≤64000，可空 | 超过 64000 的拆成技能附带的文件（`POST …/skills/{name}/files`） |

#### 3.2.10 `POST /open/v1/projects/{id}/plugins` → `POST /api/projects/{project_id}/plugins`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `projects.write` | 主持人 |
| 确认 | 第一次 409 `{confirm, digest}`；带 `digest` 再调执行 | 第一次 409 `{detail, confirm, digest}`；带 `confirm: true` + `digest` 再调执行 |
| 响应 | 装好的插件 | 装好的插件（`{name, version, title, …}`） |

```json
// 旧（确认时）
{"name": "sales-pipeline", "digest": "9ab1…"}
// 新（确认时）
{"name": "sales-pipeline", "confirm": true, "digest": "9ab1…"}
```

| 字段 | 旧 | 新 | 转换 |
|---|---|---|---|
| `name` | 1–64，必填：部署方插件目录里的名字 | ≤64，必填，同义 | 不变 |
| `digest` | ≤200 | ≤64 | 带回 409 给的指纹 |
| `confirm` | — | boolean | 新增：确认时传 `true` |

### 3.3 发：项目服务

服务这一层没有了：原来发布服务要的东西，都改成把项目本身配好，再把读者邀请进来。

#### 3.3.1 `POST /open/v1/projects/{id}/services`、`POST /api/projects/{id}/services` → 多个接口

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `services.publish`（网页那个由项目负责人调） | 主持人（改权限的那一步是 Agent 的所有者，接受邀请是读者本人） |

旧请求：

| 参数 | 位置 | 类型与限制 | 必填 | 含义 |
|---|---|---|---|---|
| `name` | 体 | string，1–64 | 是 | 服务短名（不可改） |
| `title` | 体 | string，1–80 | 是 | 显示名 |
| `description` | 体 | string，≤2000 | | 说明 |
| `entry` | 体 | string，1–200 | 是 | 入口 Agent（id 或名字） |
| `staff` | 体 | string[]，≤50 | | 入口能委托的成员 |
| `scope` | 体 | string[]，≤50 | | 服务里能读的项目资料（路径） |
| `inbox` | 体 | string，≤500 | | 收件目录 |
| `authority` | 体 | string[]，≤20 | | 服务授予的权限，发布时冻结 |
| `plugins` | 体 | string[]，≤30 | | 服务里能用的项目插件 |
| `readers` | 体 | string[]，≤200 | | 能用的人（邮箱） |
| `public` | 体 | boolean | | 所有登录用户都能用 |

```json
{"name": "intake", "title": "报销咨询", "description": "回答报销问题", "entry": "agent-b5b043fe",
 "staff": ["agent-25b39643"], "scope": ["制度/"], "inbox": "收件/", "authority": ["delegate"],
 "plugins": [], "readers": ["li@corp.example"], "public": false}
```

旧响应：服务视图。

```json
{"id": "svc-4c2e", "name": "intake", "title": "报销咨询", "description": "回答报销问题", "version": 1,
 "status": "active", "project_id": "prj-2ed74cc5", "project_name": "报销咨询",
 "entry": {"id": "agent-b5b043fe", "name": "报销助手"}, "paused": false,
 "passes": [{"agent": "审核员", "owner": "wang@corp.example"}], "published_at": 1795600100.0}
```

新：按字段拆到下面这些请求，按顺序做：

```json
// 1. PATCH /api/projects/prj-2ed74cc5（主持人）
{"name": "报销咨询", "description": "回答报销问题",
 "member_ids": ["agent-b5b043fe", "agent-25b39643"], "default_agent": "agent-b5b043fe"}
// 2. PUT /api/projects/prj-2ed74cc5/file-access（主持人，每份要收窄的资料一次）
{"path": "制度/内部.md", "roles": [], "agents": ["agent-25b39643"]}
// 3. PATCH /api/agents/agent-b5b043fe（Agent 的所有者，要收窄权限时）
{"authority": ["delegate"]}
// 4. POST /api/projects/prj-2ed74cc5/invitations（主持人，每个读者一次）
{"email": "li@corp.example"}
// 5. POST /api/projects/prj-2ed74cc5/invitation（读者本人）
{"accept": true}
```

新响应：1 是项目对象，2、4、5 是项目详情，3 是 Agent 对象。

字段映射：

| 旧 | 新请求（替谁调） | 新字段 | 转换 |
|---|---|---|---|
| `name`、`title` | 1（主持人） | `name` | 两个合成一个，取 `title` |
| `description` | 1 | `description` | 上限 2000 → 500 |
| `entry` | 1 | `default_agent` | 同义；某个会话单独指定用开会话的 `agent` |
| `staff` | 1 | `member_ids`（包含 `entry`） | 入口要能委托它们，入口 Agent 自己要有 `delegate` 权限 |
| `scope` | `POST …/files?name=` + 2（主持人） | `name`；`path`、`roles`、`agents` | 资料默认所有成员可见，要收窄的逐条设 |
| `inbox` | 没有 | — | 第四节 |
| `authority` | 3（Agent 的所有者） | `authority` | 没有发布时冻结；要更窄就单独建一个 Agent 给这个项目用 |
| `plugins` | `POST /api/projects/{id}/plugins`（主持人） | `name`、`confirm`、`digest` | 装在项目上 |
| `readers` | 4（主持人）+ 5（读者本人） | `email`（3–200）；`accept` | 逐个邀请，接受了才算；被邀请的人要先有账号（替他调一次 `GET /api/me`） |
| `public` | 没有 | — | 第四节 |
| 响应 `id` | 项目 `id` | | 存“服务 id → 项目 id”对照 |

#### 3.3.2 `PATCH /open/v1/projects/{id}/services/{sid}`、`PATCH /api/projects/{id}/services/{sid}` → 3.3.1 的各个请求

旧请求：除 `name` 外与发布相同，全部可省（`title` 1–80、`description` ≤2000、`entry` 1–200、`staff` ≤50、`scope` ≤50、`inbox` ≤500、`authority` ≤20、`plugins` ≤30、`readers` ≤200、`public`）；改了切新版本，下一轮生效。响应是服务视图。

```json
{"entry": "agent-25b39643", "readers": ["li@corp.example", "zhao@corp.example"]}
```

新：按 3.3.1 的映射，只调要改的字段对应的那个请求；没有版本，下一轮就生效。

```json
// entry → PATCH /api/projects/prj-2ed74cc5
{"default_agent": "agent-25b39643"}
// readers 加人 → POST /api/projects/prj-2ed74cc5/invitations（再替对方 accept）
{"email": "zhao@corp.example"}
// readers 去人 → DELETE /api/projects/prj-2ed74cc5/participants/{user_id}（无请求体）
```

#### 3.3.3 `DELETE /open/v1/projects/{id}/services/{sid}`、`DELETE /api/projects/{id}/services/{sid}` → 按要的效果选

旧：无请求体，响应是服务视图（`status: "withdrawn"`）；已有服务会话变只读。

新（都替主持人调，无请求体）：

| 想要的效果 | 新接口 | 响应 |
|---|---|---|
| 某个人不能再用（他的会话变只读） | `DELETE /api/projects/{project_id}/participants/{user_id}` | 项目详情 |
| 会话里没 @ 时不再有人回答 | `PATCH /api/projects/{project_id}`，体 `{"default_agent": null}` | 项目对象 |
| 整个不要了 | `DELETE /api/projects/{project_id}` | `{"ok": true}` |

#### 3.3.4 `GET /open/v1/projects/{id}/services/{sid}/usage`、`GET /api/projects/{id}/services/{sid}/usage` → 没有

旧请求：查询 `days`（1–90，默认 30）。旧响应：

```json
{"days": 30, "sessions": 12, "runs": 48, "failed": 2,
 "tokens": {"input": 120000, "output": 30000, "cached": 50000, "total": 200000},
 "users": [{"user": "li@corp.example", "runs": 20, "failed": 1, "tools": 35, "tokens": 90000, "last_at": 1795677861.0}]}
```

新：没有按项目的用量接口（2.5）。

#### 3.3.5 `GET /api/projects/{id}/services` → `GET /api/projects/{project_id}`

旧：项目里的服务视图[]。新：一个项目就是一个服务，看项目详情。

### 3.4 调：服务会话与对话

#### 3.4.1 `GET /svc/agents/{service}` → `GET /api/projects/{project_id}`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `services.call` | 读者（项目的参与者） |
| 请求 | 路径 `service` | 路径 `project_id` |
| 响应 | `{"name": "报销咨询", "description": "回答报销问题"}` | 项目详情 |

| 旧字段 | 新字段 |
|---|---|
| `name`（服务 `title`） | `name` |
| `description` | `description` |
| — | `default_agent_id`、`member_ids`：谁回答、能 @ 谁 |

#### 3.4.2 `POST /svc/agents/{service}/chat` → 开会话 + 发消息 + 订阅事件

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `services.call` | 读者 |
| 形状 | 一个请求：发消息，同一个响应里 SSE 流式等到做完（最多 15 分钟） | 三个请求：开会话（第一次）、发消息（立刻返回）、订阅这个会话的事件（做完关流） |

旧请求：

| 参数 | 位置 | 类型与限制 | 必填 | 含义 |
|---|---|---|---|---|
| `service` | 路径 | | 是 | 服务 id |
| `message` | 体 | string，1–20000 | 是 | 这一轮的话 |
| `session_id` | 体 | string，≤100 | | 续接；不给 = 开新会话 |

```json
{"message": "出差的打车费怎么报？", "session_id": "conv-fdfe42ba"}
```

旧响应（SSE，节选）：

```
event: session
data: {"session_id": "conv-fdfe42ba"}

event: tool
data: {"name": "read_file", "input": {"brief": "project/制度/差旅.md"}}

event: delta
data: {"text": "打车费凭发票和行程单报销……"}

event: done
data: {"text": "打车费凭发票和行程单报销……"}
```

新请求 1（第一次，之后复用）：`POST /api/projects/{project_id}/sessions`

```json
{"title": "差旅报销"}
```

新响应 1：会话对象（`id` 就是之后的 `conv_id`）。

```json
{"id": "conv-fdfe42ba", "kind": "session", "project_id": "prj-2ed74cc5", "agent_id": "agent-b5b043fe",
 "title": "差旅报销", "owner_id": "user-05730ea0", "status": "idle", "archived": false}
```

新请求 2：`POST /api/conversations/{conv_id}/messages`

| 参数 | 位置 | 类型与限制 | 必填 | 含义 |
|---|---|---|---|---|
| `conv_id` | 路径 | | 是 | 会话 id |
| `text` | 体 | string，≤8000 | 和 `attachments` 至少一个 | 这一轮的话；正文里的 `@名字` 会识别 |
| `mentions` | 体 | string[]，≤20 | | 显式 @ 的成员 id |
| `attachments` | 体 | `[{sha, name, mime}]`，≤10 | | 先上传到这个会话拿到的附件 |

```json
{"text": "出差的打车费怎么报？"}
```

新响应 2：立刻返回这条消息。

```json
{"id": "msg-0b850190", "role": "user", "text": "出差的打车费怎么报？",
 "mentions": ["agent-b5b043fe"], "attachments": [], "ts": 1795677856.27, "answers": null, "seq": 1042}
```

新请求 3：`GET /api/events?conversation={conv_id}&since={seq}&until=idle`

新响应 3（SSE，节选）：

```
id: 1044
data: {"seq": 1044, "type": "run.progress", "data": {"context": "seat", "agent_id": "agent-b5b043fe", "conversation_id": "conv-fdfe42ba", "step": {"kind": "tool", "tool": "read_file", "brief": "project/制度/差旅.md", "status": "running"}}}

id: 1049
data: {"seq": 1049, "type": "message.added", "data": {"conversation_id": "conv-fdfe42ba", "message": {"id": "msg-4f84b8b6", "role": "agent", "text": "打车费凭发票和行程单报销……"}}}

id: 1050
data: {"seq": 1050, "type": "conversation.updated", "data": {"conversation": {"id": "conv-fdfe42ba", "status": "idle"}}}
```

字段映射：

| 旧 | 新 | 转换 |
|---|---|---|
| 路径 `service` | 请求 1 的路径 `project_id` | 查“服务 id → 项目 id”对照 |
| `session_id` 不给（开新会话） | 先调请求 1 | 按用户存下返回的 `id` |
| `session_id` 给了（续接） | 请求 2 的路径 `conv_id` | 同一个值 |
| `message` | `text` | 上限 20000 → 8000；更长的作为附件发 |
| — | `mentions`、`attachments` | 新增：能 @ 项目里的其他成员，能带文件 |
| 一个请求等到做完 | 请求 2 返回的 `seq` + 请求 3 的 `since`、`until=idle` | 流挪到单独一个请求；没有 15 分钟上限 |

SSE 事件对照：

| 旧事件 | 旧数据 | 新事件 | 新数据 / 怎么认 |
|---|---|---|---|
| `session`（第一条） | `{session_id}` | 没有 | 会话 id 来自请求 1；流的起点用请求 2 的 `seq` |
| `delta` | `{text}`：入口 Agent 逐段的话 | `message.delta` | `data.text` 是这一批新增的字，按 `stream_id` 拼，`data.reply_to` 是它在回答的问题；`seq` 为 `null`、不能补发。现在只有外部平台 Agent 有，其余 Agent 的回答在一轮结束时整条到 |
| `done` | `{text}`：完整回答 | `message.added` + `conversation.updated`（`idle`）+ 关流 | `message.role == "agent"` 且 `message.reply_to` 里有这条问题的 id 的那几条（委托时可能先有一条“已交给…”）；这条问题从 `conversation.updated` 的 `reply_to` 快照里出来才算做完（项目会话里通常同时回到 `idle`） |
| `tool` | `{name, input: {brief}}` | `run.progress`（`step.kind == "tool"`） | `step.tool`、`step.brief`；调用结束另有一条 `step.kind == "result"`，`step.call_id` 相同；`data.reply_to` 是这一轮在回答的问题。委托里执行方的工具也推给看得到这个会话的人 |
| `progress`（`kind: text`） | 执行方中途的话 | `run.progress`（`step.kind == "text"`） | 会话里 Agent 中途的话照推 |
| `progress`（`kind: task`） | 委托建了、换了状态 | `task.created` / `task.updated`（`task.delegator_name` / `delegatee_name`、`task.reply_to`）；`conversation.updated`（`waiting`）；回复 `steps` 里的 `delegate` 一步 | 委托详情：`GET /api/tasks/{task_id}`，看得到这个会话的人都能看 |
| `progress`（`kind: heartbeat`） | `{elapsed_s, working}` | 注释行 `: keepalive` | 每 15 秒；没有 `working` |
| `error` | `{message}` | `message.added`（`role == "system"`，失败说明） | 看得到会话的人都收得到；读者可以续接（`POST …/seats/{agent_id}/resume`） |
| 15 分钟超时的 `error` | | 没有 | 异步了，没有这个上限 |

#### 3.4.3 `POST /svc/sessions/{session_id}/interrupt` → `POST /api/conversations/{conv_id}/seats/{agent_id}/stop`

| | 旧 | 新 |
|---|---|---|
| scope / 替谁调 | `services.call`（调用方自己能停） | 那个 Agent 的所有者；公共 Agent 由这一轮的调用方停 |
| 路径 | `session_id` | `conv_id`（同一个值）+ `agent_id`（停哪个 Agent） |
| 请求体 | 无 | 无 |
| 响应 | `{"ok": true}` | `{"ok": true}` |
| 已经结束 | `{"ok": true}`（静默） | 409 `这一轮已经结束，没有在运行` |

| 旧 | 新 | 转换 |
|---|---|---|
| `session_id` | `conv_id` | 同一个值 |
| 停整个会话 | `agent_id` | 指明停哪个：会话详情的 `running` / `stoppable` |

谁能停：@ 它的人（这一轮在回答谁的消息）。项目会话里问的是读者，读者就能停，默认 Agent 是不是主持人的都一样；没有在回答任何人时（比如它自己定的目标）退回到 Agent 的所有者。

### 3.5 网页上的服务（Matrix 用户自己用）

| 旧接口 | 旧请求 | 旧响应 | 新接口 | 新请求 | 新响应 |
|---|---|---|---|---|---|
| `GET /api/services` | 无 | 服务视图[]（我能用的） | `GET /api/network` 的 `projects` | 无 | 项目对象[] |
| `POST /api/services/{service_id}/sessions` | `{"title": "…"}`（≤80） | 会话 | `POST /api/projects/{project_id}/sessions` | `{"title": "…", "agent": "…"}`（≤120、≤100） | 会话对象 |
| `GET /api/projects/{id}/services` | 无 | 服务视图[] | `GET /api/projects/{project_id}` | 无 | 项目详情 |
| 读、结束服务会话 | 普通会话接口 | | `GET /api/conversations/{conv_id}`、`PATCH /api/sessions/{conv_id}` | `{"archived": true}` | 会话详情；会话对象 |

## 四、已删除的能力

旧接口里有、新接口里没有的。左栏是原来的用途，右栏是现在的做法或替代。

| 能力 | 原来 | 现在 |
|---|---|---|
| 应用与应用令牌 | 管理员登记应用、签令牌、按 scope 授权、限定项目、撤销 | 没有。业务系统凭共享密钥（或用户凭据）替用户调；撤销 = 部署方换掉密钥 |
| 业务系统账号 | `<应用 id>@apps.matrix` 当主持人，真人负责人代管 | 没有。真实用户当主持人，升级时项目已转给原负责人 |
| 开放给应用的个人 Agent | 所有者把自己的 Agent 开放给某个应用，应用能直接拉进项目（所有者自动成为参与者） | 没有。先邀请那个 Agent 的所有者进项目，再由他把 Agent 加进来；或改用公共 Agent |
| 服务这一层 | 发布、版本、撤回、暂停 | 没有。项目本身就是服务：配好成员、默认 Agent、资料，再邀请读者 |
| 发布时冻结的权限 | 服务授予的权限（`authority`）只收窄、发布时冻结 | 没有。用 Agent 自己的权限；要更窄就单独建一个只给这个项目用的 Agent |
| 服务的资料范围 | `scope`：服务里只读圈定的那几份资料 | 部分替代：资料默认所有成员可见，用 `file-access` 按角色、成员收窄；读者本人能看到项目全部资料 |
| 收件目录 | `inbox`：服务里 `publish_file` 只能写进这里 | 没有。Agent 写的东西在它的工作目录里；给人用 `send_file`（附在回复上），进档案用档案工具 |
| 公开服务 | `public: true`：所有登录用户都能用 | 没有。业务系统在用户第一次进来时替他做一次邀请 + 接受 |
| 服务用量 | 按服务看会话数、轮数、失败、token、按调用方汇总 | 没有按项目的用量。管理员在管理后台按用户、按模型看；公共 Agent 的维护人看它的用量 |
| 逐字流式回答 | `/svc` 的 `delta` | 部分替代：会逐字输出的 Agent（现在是外部平台 Agent）在事件流里推 `message.delta`；其余的回答在一轮结束时整条到 |
| 心跳里的“谁还在做” | `heartbeat` 的 `working` | 没有。看会话详情的 `running`，或事件里的 `waiting` |
| 一个请求等到做完 | `/svc/…/chat` 同一个响应里等，最多 15 分钟 | 两步：发消息拿 `seq`，再 `GET /api/events?…&until=idle` |
| 接口级限频 | 每把令牌每分钟 600 次 | 没有。业务系统自己控制 |
| 档案日志记“经哪个应用” | `via_app` | 只记是哪个用户做的，不区分网页上做的与业务系统替他做的 |
| 删项目限经应用建的 | 应用只能删经它建的项目 | 主持人能删他主持的任何项目，业务系统自己约束 |

## 五、迁移校验清单

逐项做完、逐项验过再切流量。

### 5.1 准备

- [ ] 向部署方要到接入方式：共享密钥（`api_keys`，[login-driver-authoring.md](login-driver-authoring.md) 第九节）或用户凭据（`api_auth`，第八节）。
- [ ] 业务系统里删掉 `mat_` 令牌，不再调 `/open/v1/*`、`/svc/*`、`/api/services*`；反向代理去掉为它们做的放行，原样传 `Authorization`、`X-Matrix-*` 请求头。
- [ ] 确定每个项目的主持人（真实用户），确认升级后项目转到了谁名下：替他调 `GET /api/network`，`projects` 里 `is_host: true` 的那些。

### 5.2 数据对照

- [ ] 建好“服务 id → 项目 id”对照：原来每个服务改成一个项目（3.3.1）。
- [ ] 建好“用户 → `conv_id`”对照：每个用户在每个项目里续接的会话。
- [ ] 原来的读者（`readers`）逐个邀请进项目、替他们接受；`public: true` 的改成用户第一次进来时邀请 + 接受。

### 5.3 字段与调用

- [ ] `members` 全部改成 `member_ids`；`description` 超过 500 的截短或挪进纲要。
- [ ] 每个项目设了 `default_agent`（否则项目会话里没 @ 的消息没人接）。
- [ ] 模板的 `roles` 改成 `{角色: {"agent": id}}`，`params` 的值改成字符串。
- [ ] 模板、插件的确认改成第二次带 `confirm: true`。
- [ ] 可见范围的 `rule` 改成顶层 `roles`、`agents`；技能 `description` ≤500、`body` ≤64000。
- [ ] 调用路径改成：开会话（一次）→ 发消息（拿 `seq`）→ `GET /api/events?conversation=…&since=…&until=idle`。
- [ ] 消息超过 8000 字符的改成附件发。
- [ ] 错误处理：权限不够从 403 变成 409，按 `detail` 区分；没有 429 了。

### 5.4 验收（用一个测试用户走一遍）

- [ ] `GET /api/me` 返回这个测试用户，`email` 对。
- [ ] 替主持人 `GET /api/projects/{project_id}`：`member_ids`、`default_agent_id`、`brief`、`files`、`file_access` 与原来的服务一致。
- [ ] 邀请测试用户、替他接受后，项目详情的 `participants` 里有他。
- [ ] 替测试用户开会话，返回的 `agent_id` 是原来服务的入口。
- [ ] 发一条消息：返回的 `mentions` 不是 `[]`，有 `seq`。
- [ ] 用 `since=seq&until=idle` 订阅：收到 `role: agent` 的回答，最后一条是 `idle`，然后流关闭。
- [ ] 带附件问一次：上传拿到 `sha`，消息里带上，回答正常；Agent 发回的文件能下载。
- [ ] 让 Agent 反问一次：收到 `question.updated`，用 `POST /api/questions/{id}` 回答后它继续，流在 `idle` 关闭。
- [ ] 断开再连：带 `Last-Event-ID` 接着收，不漏事件。
- [ ] 换一个不在项目里的用户调 `GET /api/conversations/{conv_id}`：404。
- [ ] 原来依赖系统账号连接器的，改成每个用户授权自己的连接器，用测试用户验证能调通。
