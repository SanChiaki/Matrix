# 业务系统可用的接口（`/api/*`）

给要把 Matrix 接进自己系统的后端开发者：怎么鉴权、哪些接口可以放心用、返回什么、出错怎么认。
想直接照着接“建项目 + 项目会话”，看 [integration-project-sessions.md](integration-project-sessions.md)，那里是按步骤写的。
会话相关接口的完整说明（场景时序图、每个接口的权限、请求与响应示例、错误码）在 [conversation-api.md](conversation-api.md)。
看板、用户任务与委托（任务全览：人交给 Agent 的任务、委托树、各 Agent 的进展与工具调用）在 [task-tracking-api.md](task-tracking-api.md)。

Matrix 没有单独的“开放接口”：业务系统调的就是网页自己用的 `/api/*`，**每次请求等同某个用户本人**，
通常按这个用户的权限执行（不变量 13）；添加项目资料链接是例外：只要求调用鉴权通过，不检查项目权限，见第四节“项目”的 `POST /api/projects/{project_id}/refs`。没有应用、令牌、系统账号这些概念。

**本文结构**：一、鉴权 → 二、通用约定（每次请求要带的请求头、出错） → 三、对象（用户、Agent、设备、项目、会话、消息、附件、提问、委托摘要）
→ 四、接口（用户、Agent、设备、项目、参与者、项目会话与私聊、消息与附件、事件流与事件参考） → 五、要知道的限制。

## 一、鉴权

业务系统的**后端**调 Matrix（不要从浏览器直接调）。两种方式，按部署方在 `login.json` 里开了哪种来：

| 方式 | 请求头 | 什么时候用 |
|---|---|---|
| 共享密钥（临时方案） | `X-Matrix-Key`、`X-Matrix-User`、`X-Matrix-User-Email` | 现在。配置与风险见 [login-driver-authoring.md](login-driver-authoring.md) 第九节 |
| 用户凭据 | `Authorization: Bearer <用户的登录凭据>` | 登录驱动的 `verify` 接好以后，同上第八节 |

两种方式下接口、返回完全一样，以后从密钥换成用户凭据，只换请求头。下面都用共享密钥举例。

### 共享密钥的三个请求头

| 请求头 | 写什么 |
|---|---|
| `X-Matrix-Key` | 部署方发给这个业务系统的密钥（至少 32 个字符）。只放在后端，不进浏览器、前端代码、日志 |
| `X-Matrix-User` | 这次替谁调：这个人在公司里**唯一、不会变**的 user_id（最多 200 个字符）。不要用工号、邮箱这类会换的 |
| `X-Matrix-User-Email` | 这个人的邮箱。**每次都带**即可：还没有 Matrix 账号的人靠它建账号，已有账号的人不看它 |

```bash
curl https://matrix.corp.example/api/me \
  -H "X-Matrix-Key: $EXPENSE_MATRIX_KEY" \
  -H "X-Matrix-User: 8f3a2c01" \
  -H "X-Matrix-User-Email: wang@corp.example"
```

```json
{"id": "user-64f8ac13", "email": "wang@corp.example", "assistant_id": "agent-e4b6ad73",
 "agent_count": 1, "home_id": "conv-f4f7b721", "admin": false}
```

- 第一次替某个人调用时，Matrix 给他建账号和一个助理（一个云侧 Agent）。**邀请别人进项目按邮箱找人，
  被邀请的人要先有账号**：业务系统替他调过任意一次接口（比如 `GET /api/me`）就有了。
- 之后只认 `X-Matrix-User`：邮箱换了不影响，也不会改 Matrix 里记的邮箱。
- 这个邮箱在 Matrix 里已经有账号（比如他以前用邮箱密码注册过）而没有绑定时，默认拒绝（401），由部署方决定是否打开 `link_by_email`。
- `/api/admin/*` 不认这两种方式（403）。
- 反向代理要把这些请求头原样传给 Matrix（[reverse-proxy.md](reverse-proxy.md)）。

### 鉴权出错

| 状态码 | 情况 |
|---|---|
| 401 | 密钥不对、这里没配 `api_keys`、没带 `X-Matrix-User`、标识太长、认不出这个人（没给邮箱建不了账号、邮箱已有账号没绑定、域名不在 `allow_domains`） |
| 403 | 调了 `/api/admin/*` |

## 二、通用约定

- 请求体与返回都是 JSON（`Content-Type: application/json`），UTF-8。上传附件例外：请求体就是文件内容。
- id 是带前缀的字符串：`user-…`、`agent-…`、`prj-…`、`conv-…`、`msg-…`、`req-…`、`task-…`、`dev-…`。当不透明字符串存，不要解析。
- 时间是 Unix 秒（浮点数）。
- 返回的对象字段会**增加**，不会无故减少或改含义：按名字取要用的字段，忽略不认识的。
- 写操作不是幂等的（没有幂等键）：超时后重试前先查一下（比如发消息前看对话里是不是已经有了）。
- 没有分页：列表一次返回全部。

### 每次请求

**每个接口都要带的请求头**（下面各节不再重复）：

| 请求头 | 必填 | 说明 |
|---|---|---|
| `X-Matrix-Key` | 是 | 业务系统的密钥 |
| `X-Matrix-User` | 是 | 替谁调：他在公司里唯一、不会变的 user_id |
| `X-Matrix-User-Email` | 建议每次都带 | 他的邮箱；没账号时靠它建 |
| `Content-Type: application/json` | 有请求体时 | 上传附件例外，见那一节 |

表里的“必填”一栏：**是** = 必须给；**否** = 可以不给，括号里是不给时的取值。类型后面的 `?` 表示可以是 `null`。

### 出错

出错时返回 `{"detail": "<给人看的中文说明>"}`（422 时 `detail` 是字段错误的数组）。

| 状态码 | 含义 | 怎么处理 |
|---|---|---|
| 401 | 没认出是谁 | 见上 |
| 404 | 不存在，**或这个用户看不到**（两者不区分，不变量 13） | 检查 id、检查替的是不是对的人 |
| 409 | 这个操作现在做不了（名字重复、不是成员、不是主持人能做的事的另一些情况、对话进行中等） | `detail` 说明原因，可以直接给用户看 |
| 413 | 附件太大（单个 20 MB） | |
| 429 | 设备配对相关的数量限制（没用过的配对令牌太多、配对码输错太多） | 稍后再试 |
| 422 | 请求体字段不对（缺字段、超长） | 改请求 |

**每个接口都可能返回的错误**（下面各节只列它自己特有的）：401（没认出是谁，见第一节）、404（路径里的 id 不存在或这个用户看不到）、
422（请求体字段不对）。

## 三、对象

几个对象在很多接口里出现，先集中写。只列业务系统用得到的字段；返回里还有别的字段（给 Matrix 网页用的），忽略即可。
会话详情（`GET /api/conversations/{conv_id}` 在会话对象之外多出来的字段）写在第四节“消息与附件”那个接口里；
配对时的 Agent 规格写在第四节“设备”里；事件里嵌的审批、确认卡、提议、草稿等对象写在“事件参考”里。

### 用户对象

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 用户 id（`user-…`） |
| `email` | string | Matrix 里记的邮箱（小写） |
| `assistant_id` | string? | 他的助理（一个 Agent）的 id |

### Agent 对象

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | Agent id（`agent-…`） |
| `name` | string | 名字，全站唯一；会话里 `@名字` 就是它 |
| `description` | string | 设定：写进它每一轮的提示词 |
| `capabilities` | string[] | 擅长什么（短语，存成小写） |
| `authority` | string[] | 权限上限，取值见 `POST /api/agents` |
| `effective_authority` | string[] | 实际生效的权限（它运行的地方做不到的会被去掉） |
| `chat_enabled` | boolean | 能不能和它私聊 |
| `model_preset` | string? | 选的预置模型 id；`null` = 默认模型 |
| `device_runtime` | string? | 绑定的设备 id（`dev-…`，见第四节的[设备](#3-设备端侧连接器)）；`null` = 在平台云侧运行 |
| `harness` | string? | 在设备上用哪个 harness（驱动）；`null` = 设备的默认，云侧的 Agent 总是 `null` |
| `workspace` | string? | 关联的 dsh 工作区 id（设备对象的 `workspaces.dsh` 里的）；`null` = 不关联，每个对话一个 Matrix 的工作目录 |
| `timeout_s` | integer? | 每轮运行超时（秒）；`null` = 不限制 |
| `max_delegations` | integer? | 每次被 @ 最多委托几次；`null` = 不限制 |
| `owner_id` | string | 所有者的用户 id |
| `owner_email` | string | 所有者的邮箱 |
| `mine` | boolean | 这次请求替的这个用户能不能改它 |
| `public` | boolean | 是不是公共 Agent |
| `status` | string | `idle` 空闲 / `busy` 正在运行 |
| `created_at` | number | 创建时间 |

### 设备对象

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 设备 id（`dev-…`），绑 Agent 时填进 `device_runtime` |
| `name` | string | 设备名 |
| `hostname` | string | 连接器报告的主机名，只用于展示 |
| `harnesses` | string[] | 最近一次报告的 harness，第一个是默认；设备离线时仍按它选 |
| `workspaces` | object | 最近一次报告的 dsh 工作区：`{"dsh": [{id, title, path, default}]}`，顺序同 dsh 侧栏；没有 dsh、旧连接器为 `{}` |
| `online` | boolean | 现在连着没有 |
| `revoked` | boolean | 吊销了没有 |
| `last_seen_at` | number? | 最近一次连上的时间；没连过为 `null` |
| `created_at` | number | 创建时间 |

### 项目对象

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 项目 id（`prj-…`） |
| `name` | string | 名字 |
| `description` | string | 描述 |
| `member_ids` | string[] | 项目里的 Agent id |
| `default_agent_id` | string? | 项目会话的默认回答成员；`null` = 没设 |
| `owner_id` | string | 主持人的用户 id |
| `participants` | string[] | 别的参与者的用户 id（不含主持人） |
| `invited` | string[] | 已邀请、还没接受的用户 id（**只有主持人拿得到**） |
| `shared` | boolean | 有没有别人（有参与者或待接受的邀请） |
| `created_at` | number | 创建时间 |

**项目详情**（`GET /api/projects/{project_id}`、邀请与移出参与者的返回）在项目对象之上多这些：

| 字段 | 类型 | 说明 |
|---|---|---|
| `is_host` | boolean | 这个用户是不是主持人 |
| `host` | string | 主持人的邮箱 |
| `participant_emails` | object | `{用户 id: 邮箱}`，主持人和所有参与者 |
| `invited_emails` | object | `{用户 id: 邮箱}`，还没接受的；不是主持人时为 `{}` |

### 会话对象（摘要）

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 会话 id（`conv-…`） |
| `kind` | string | `session` 项目会话 / `dm` 和一个 Agent 的私聊（另有 `project` 群聊，本文不涉及） |
| `primary` | boolean | 私聊：是不是这个（用户, Agent）的主会话（见 `POST /api/conversations`）；项目会话总是 `false` |
| `project_id` | string? | 所在项目；私聊是 `null` |
| `agent_id` | string? | 这个会话的默认回答成员（私聊是对方 Agent）；`null` = 没有 |
| `title` | string | 标题 |
| `owner_id` | string | 开会话的用户 id |
| `status` | string | `idle` 空闲 / `thinking` 有 Agent 在回答 / `waiting` 没有 Agent 在跑，但还有没做完的工作：委托还在做、已交付还没被委托方验收、通知还在收件箱里等下一轮、插件正在决定交给谁、回复在等所有者确认、提议在等人审核。`idle` 就是真做完了：之后不会再有这次的事件，除非有人再操作（续接、重写、再发消息）；`blocked` 为真的 `idle` 是停在了失败上 |
| `archived` | boolean | 已归档（只读） |
| `blocked` | boolean | 有 Agent 上一轮失败了、还没接着做（看得到会话的人都看得到） |
| `resumable` | string[] | 其中这个用户能续接的 Agent（@ 它的人） |
| `message_count` | integer | 这个用户看得到的消息数 |
| `last_message` | string | 最后一条消息的前 120 个字符 |
| `created_at` / `updated_at` | number | 创建、最近变动的时间 |

### 消息对象

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 消息 id（`msg-…`） |
| `role` | string | `user` 人发的；`agent` Agent 的回答；`system` 某个 Agent 这一轮的通知（失败、被打断、等审批、排队、出网预算等）；`event` 事件（成员变动、委托与用户任务的记录、提问与回答、等所有者确认等）。出自某一轮的 `system` / `event` 也带 `reply_to` |
| `text` | string | 正文（Markdown） |
| `agent_id` | string? | `agent` / `system`：哪个 Agent |
| `user_id` | string? | `user`：哪个用户发的 |
| `mentions` | string[] | `user`：这条消息实际交给了哪些 Agent |
| `attachments` | 附件说明[] | 带的文件（人传的、Agent 发的） |
| `steps` | object[] | `agent`：这一轮的过程：`{kind: text, text}`（中途的话）、`{kind: tool, tool, brief, status}`（工具名与一行输入摘要，没有工具输出）。看得到这个会话的人都拿得到（群聊是项目的全部参与者，项目会话是开会话的人），没有例外 |
| `task_ids` | string[] | `agent`：这一轮里它发起的委托 |
| `answers` | string? | `user`：这条消息回答了哪个提问（提问 id） |
| `stream_id` | string? | `agent`：这条回复逐字输出时的 id（同 `message.delta` 的 `stream_id`）；没有逐字输出时为 `null` |
| `reply_to` | string[] | `agent` / `system`：这一轮在回答哪些人的消息（用户消息 id）。委托交回后汇总的那条、续接的那一轮沿用原来的；按问题取回答就找 `reply_to` 里有那条消息 id 的 `role: agent` 消息 |
| `ts` | number | 时间 |

### 附件说明

| 字段 | 类型 | 说明 |
|---|---|---|
| `sha` | string | 内容的 sha256（64 位十六进制），也是下载时用的 id |
| `name` | string | 文件名 |
| `size` | integer | 字节数 |
| `mime` | string | 类型 |

### 提问对象

Agent 运行中向人提的一批问题（它停下来等回答）。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 提问 id |
| `agent_id` / `agent_name` | string | 谁问的 |
| `conversation_id` | string | 在哪个对话里（委托里是委托链起点的对话） |
| `context_kind` / `context_id` | string | 哪一次执行问的：`seat` + `<conv_id>/<agent_id>`，或 `task` + 委托 id；同 `run.progress` 的 `context` / `context_id` |
| `reply_to` | string[] | 提问的那一轮在回答哪些用户消息（同回答的 `reply_to`）；看不到那个对话的人没有这个字段 |
| `target_user_id` | string? | 等谁回答 |
| `target_agent_id` / `target_agent_name` | string? | 委托里先问委托方 Agent 时是它；转给人以后为 `null`、`target_user_id` 有值 |
| `items` | object[] | 一批问题：`{id, question, header?, detail?, options: [{label, description?}], multi_select}` |
| `status` | string | `pending` 等回答 / `answered` / `cancelled` |
| `answers` | object[] | 已有的回答：`{id, selected: [选项的 label], custom?}` |
| `created_at` | number | 提问时间 |

### 委托摘要

`task.created` / `task.updated` 事件里的 `task`，以及看板、用户任务卡片里列出的委托。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 委托 id（`task-…`） |
| `conversation_id` | string | 委托链起点的对话 |
| `project_id` | string | 所在项目 |
| `delegator_id` / `delegatee_id` | string | 委托方 / 执行方 Agent |
| `delegator_name` / `delegatee_name` | string? | 委托方 / 执行方 Agent 的名字（Agent 已删除时是 id） |
| `reply_to` | string[] | 只在 `task.*` 事件和委托详情里：委托链起点上那一轮在回答哪些用户消息；看不到那个对话的人没有这个字段 |
| `parent_task_id` | string? | 上一级委托；`null` = 直接从对话里发起 |
| `depth` | integer | 第几层委托 |
| `delegation` | object | `{mission, expected_outcome, authority, constraints, share}`：交代了什么 |
| `status` | string | `running` 进行中 / `waiting` 等端侧上线 / `in_review` 已交付待验收 / `completed` 已接受 / `failed` 失败 |
| `summary` | string? | 交付的摘要 |
| `error` | string? | 失败原因 |
| `granted_authority` / `denied_authority` | string[] | 实际给了 / 没给的权限 |
| `revisions` | integer | 被退回修改的次数 |
| `retries` | integer | 失败后被续接的次数 |
| `owners` | string[] | 委托两端 Agent 的所有者（看得到委托的还有所在对话里的人） |
| `created_at` / `delivered_at` / `finished_at` | number? | 时间 |

摘要里还有一些给网页用的字段（会话 id、推送指纹等），忽略即可。交付全文、证据看 `GET /api/tasks/{task_id}`（同样跟着委托所在的对话走）。

## 四、接口（稳定子集）

下面这些是业务系统接入时用得到、我们会尽量保持不变的接口。**不在这里的 `/api/*`（插件、模板、发布、连接器、IM、管理后台等）是给
Matrix 自己的网页用的，会随版本变，不建议依赖**；确实要用时先和 Matrix 的维护者确认。

| 分组 | 接口 |
|---|---|
| [用户](#1-用户) | `GET /api/me`、`GET /api/network` |
| [Agent](#2-agent) | `POST /api/agents`、`PATCH /api/agents/{agent_id}`、`DELETE /api/agents/{agent_id}`、`GET /api/models`、`GET /api/public-agents` |
| [设备](#3-设备端侧连接器) | `GET /api/devices`、`POST /api/devices/enroll`、`DELETE /api/devices/{device_id}`、`GET /api/devices/pair/{code}`、`POST /api/devices/pair/{code}/approve`、`POST /api/devices/pair/{code}/deny` |
| [项目](#4-项目) | `POST /api/projects`、`GET /api/projects/{project_id}`、`PATCH /api/projects/{project_id}`、`DELETE /api/projects/{project_id}`、`POST /api/projects/{project_id}/members`、`DELETE /api/projects/{project_id}/members/{agent_id}`、`POST /api/projects/{project_id}/refs` |
| [参与者](#5-参与者邀请与接受) | `POST /api/projects/{project_id}/invitations`、`POST /api/projects/{project_id}/invitation`、`POST /api/projects/{project_id}/leave`、`DELETE /api/projects/{project_id}/participants/{user_id}` |
| [项目会话与私聊](#6-项目会话与私聊) | `POST /api/projects/{project_id}/sessions`、`GET /api/projects/{project_id}/sessions`、`PATCH /api/sessions/{conv_id}`、`DELETE /api/conversations/{conv_id}`、`POST /api/conversations` |
| [消息](#7-消息与附件) | `POST /api/conversations/{conv_id}/messages`、`GET /api/conversations/{conv_id}`、`POST /api/conversations/{conv_id}/attachments`、`GET /api/conversations/{conv_id}/attachments/{sha}`、`POST /api/conversations/{conv_id}/seats/{agent_id}/stop`、`POST /api/questions/{question_id}` |
| [事件流](#8-事件流sse) | `GET /api/events` |

### 1. 用户

#### `GET /api/me`：这次请求替的是谁

没有参数。第一次替某个人调用任何接口时 Matrix 会给他建账号；常用这个接口来“确保这个人有账号”。

**返回** 200：用户对象，另有

| 字段 | 类型 | 说明 |
|---|---|---|
| `agent_count` | integer | 他有几个 Agent |
| `home_id` | string? | 他和助理的私聊的会话 id |
| `admin` | boolean | 是不是 Matrix 管理员 |

```bash
curl $MATRIX/api/me -H "X-Matrix-Key: $KEY" -H "X-Matrix-User: 8f3a2c01" -H "X-Matrix-User-Email: wang@corp.example"
```

```json
{"id": "user-64f8ac13", "email": "wang@corp.example", "assistant_id": "agent-e4b6ad73",
 "agent_count": 1, "home_id": "conv-f4f7b721", "admin": false}
```

#### `GET /api/network`：这个用户看得到的全部

没有参数。数据多时返回较大，**不要轮询它**，用事件流。

**返回** 200：

| 字段 | 类型 | 说明 |
|---|---|---|
| `agents` | Agent 对象[] | 他能用的 Agent（自己的、公共的）和他所在项目里的 Agent |
| `projects` | 项目对象[] | 他所在的项目（主持的、参与的）；每项另有 `is_host`、`host_email` |
| `conversations` | 会话对象[] | 他看得到的对话（摘要，不含消息），最近的在前 |
| `invitations` | object[] | 等他接受的邀请：`{project_id, name, description, host}`（`host` 是主持人的邮箱） |
| `questions` | 提问对象[] | 等他回答的提问 |
| `seq` | integer | 事件流当前的序号（可以当 `GET /api/events?since=` 的起点） |

### 2. Agent

Agent 属于创建它的用户（所有者），只有所有者能改、能删；别人的 Agent 按不存在处理（404）。

导入云端 Agent 时，先向 `POST /api/agents/upload` 提交 ZIP、JSON `{"zip":"Base64"}` 或 `{"files":[{"path":"demo/说明.txt","data":"Base64"}]}`，返回草稿和 `manifest`（root、files、recognized、excluded）。确认后向 `POST /api/agents/import` 提交相同 JSON 包，另加 `agent` 字段（下述创建参数），返回创建后的 Agent。预览不持久化。浏览器目录上传在预览和保存时都传 `folderRoot`（所选目录名，所有文件路径都须以此目录开头）。ZIP 和文件夹自动识别多层公共包装下唯一的定义目录。相互独立的多个定义根返回 400。未指定 folderRoot 的旧版 files 请求仍支持单层公共目录。预览响应中的 `memory` 为初始记忆文本，创建时可传同名字段替换，空字符串移除，也可只传 `agent` 和非空 `memory` 创建。新建时可传 `selected` 附件路径数组（可为空），只复制选中的附件，定义取自 `agent`，初始记忆取自 `memory`，两者对应的顶层文件不列入数组。省略数组沿用原来的整包导入。所有者可用 `GET /api/agents/{agent_id}/export` 下载 ZIP（已保存定义与导入路径的最新资料，含这些文件的运行写回）。格式错误返回 400，创建参数错误返回 422。详见[文件约定](reference/domain.md#从文件创建-agent)。

已有云端 Agent 的所有者可向 `POST /api/agents/{agent_id}/upload` 提交同格式的包，核对 `manifest.conflicts`（与私有目录同名的附件）。再向 `POST /api/agents/{agent_id}/import` 提交包及所选变更，例如 `{"zip":"Base64","selected":["docs/a.txt"],"overwrite":[],"patch":{"profile":{"instructions":"复核来源"}}}`。只有 `selected` 中的附件会合并，覆盖同名文件还须列入 `overwrite`。定义只取 `patch` 里的 name、description、capabilities 和 profile 子字段，不改变运行设置。返回同一 ID 的 Agent。

#### `POST /api/agents`：新建 Agent

可选对象 `profile` 定义工作规则，`soul` 和 `instructions` 各最长 16000 字符，`watches`、`does`、`reports` 各最长 2000 字符。可编辑者的 Agent 视图包含该对象。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `name` | string，2–80 个字符 | 是 | 名字，**全站唯一** |
| `description` | string，2–2000 个字符 | 是 | 设定：它是谁、负责什么、怎么做 |
| `capabilities` | string[]，最多 10 个 | 否（`[]`） | 擅长什么 |
| `authority` | string[] | 否（`[]`：只能对话） | 权限上限，取值：`web.research` 查公开信息；`file.write` 在工作目录里写文件；`shell.exec` 执行命令；`delegate` 委托项目里别的成员；`connector.use` 用所有者授权的连接器 |
| `chat_enabled` | boolean | 否（`true`） | 能不能和它私聊 |
| `model_preset` | string? | 否（`null`：默认模型） | 预置模型的 id，取自 `GET /api/models`；只用于平台云侧的 Agent |
| `device_runtime` | string? | 否（`null`：平台云侧） | 让它在用户自己的某台设备上运行：设备 id，取自 `GET /api/devices`，必须是这个用户的 |
| `harness` | string?，≤40 | 否（`null`：设备的默认） | 设备上的哪个 harness，必须在设备的 `harnesses` 里；不给 `device_runtime` 时不能给 |
| `workspace` | string?，≤128 | 否（`null`：不关联） | 关联设备上 dsh 的一个工作区（id，取自设备对象的 `workspaces.dsh`）：dsh 就在那个工作区的目录里跑。只能给跑 dsh 的设备 Agent |
| `timeout_s` | integer?，≥1 | 否（`null`：不限制） | 每轮运行超时（秒） |
| `max_delegations` | integer?，≥1 | 否（`null`：不限制） | 每次被 @ 最多委托几次 |

**返回** 200：Agent 对象。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `Agent 名称已存在：…` | 重名 |
| 409 | `未知权限：…` | `authority` 里有不认识的值 |
| 409 | `没有配置预置模型` 等 | `model_preset` 不可用（设备上的 Agent 不能用预置模型） |
| 409 | `设备 … 不存在或属于别人` | `device_runtime` 不是这个用户的设备 |
| 409 | `设备 … 上没有 …` / `未知的 harness：…` / `平台云侧运行内置 dsh，不能选 harness…` | `harness` 不对 |
| 409 | `只有 dsh 有工作区…` / `设备 … 的 dsh 里没有这个工作区…` / `只有跑在设备上的 dsh 才能关联…` | `workspace` 不对 |
| 422 | | 缺 `name` / `description`、长度不对 |

```bash
curl -X POST $MATRIX/api/agents $AUTH -H "Content-Type: application/json" -d '{
  "name": "报销助手", "description": "你负责回答公司报销制度的问题。", "authority": ["web.research"]}'
```

```json
{"id": "agent-b5b043fe", "name": "报销助手", "description": "你负责回答公司报销制度的问题。",
 "capabilities": [], "authority": ["web.research"], "effective_authority": ["web.research"],
 "chat_enabled": true, "model_preset": null, "timeout_s": null, "max_delegations": null,
 "owner_id": "user-64f8ac13", "owner_email": "wang@corp.example", "mine": true, "public": false,
 "status": "idle", "created_at": 1795677856.23}
```

（示例里的 `$AUTH` 是上面那三个鉴权请求头，下同。返回只摘了本文列出的字段。）

#### `GET /api/agents/{agent_id}/files` 查看 Agent 文件

仅所有者可访问。省略查询参数返回 `sources`（来源标识到名称的映射）和 `notice`。指定 `source` 返回 `entries`（相对路径 `path`，目录有 `directory: true`，文件有字节数 `size`），可选 `truncated` 和 `checkpoint` 分别表示截断和上次运行的检查点。再传 `path` 返回 `text`，不能预览时返回 `reason`（`binary`、`large`、`unavailable`）。越权、路径非法、文件不存在返回 404。来源及限制见[查看 Agent 文件](reference/domain.md#查看-agent-文件)。

#### `PUT /api/agents/{agent_id}/files` 保存私有文件

仅云端 Agent 所有者可用。提交 `path`（已有的私有目录相对路径）、`original`（读取的原文）、`text`（新文本）。只接受不超过 256 KiB 的 UTF-8 文本，规则最多 16000 字。原文已变更时拒绝保存，成功返回更新后的 Agent。

#### `PATCH /api/agents/{agent_id}`：修改 Agent

`profile` 默认整体替换，省略保留，传 `{}` 清空。字段同创建。可选 `profile_base` 传入编辑前的规则字段及原值，提供时先比较这些字段，再按字段合并 profile。

只有所有者（或它的维护人）能改。改了以后它在所有项目和私聊里都跟着变，下一轮回答生效。

**路径参数**：`agent_id` Agent id。

**请求体**：只给要改的字段，没给的不动。

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | string，2–80 | 新名字（全站唯一） |
| `description` | string，2–2000 | 新设定 |
| `capabilities` | string[] | 整份替换 |
| `authority` | string[] | 整份替换 |
| `chat_enabled` | boolean | |
| `model_preset` | string? | 换预置模型；`null` = 改回默认模型 |
| `device_runtime` | string? | 换到某台设备上运行；`null` = 改回平台云侧（`harness` 一并清掉）。公共 Agent、外部平台的 Agent 不能换到设备上 |
| `harness` | string? | 换设备上的 harness；只给它时沿用原来的设备 |
| `workspace` | string? | 换关联的 dsh 工作区；`null` = 不再关联。换设备或 harness 而没给它时，原来的关联清掉 |
| `timeout_s` | integer? | `null` = 改回不限制 |
| `max_delegations` | integer? | `null` = 改回不限制 |

**返回** 200：改完的 Agent 对象。

**错误**：404（不是你的 Agent）；409（重名、未知权限、预置模型不可用、设备或 harness 不对，同 `POST /api/agents`）。

```bash
curl -X PATCH $MATRIX/api/agents/agent-b5b043fe $AUTH -H "Content-Type: application/json" \
  -d '{"description": "你负责回答公司报销制度的问题。2026 年起差旅标准按新制度执行。"}'
```

#### `DELETE /api/agents/{agent_id}`：删除 Agent

只有所有者能删。它会从所在的所有项目里移出。

**返回** 200：`{"ok": true}`。

**错误**：404（不是你的）；409 `Agent 正在运行，不能删除`。

#### `GET /api/models`：可选的预置模型

**返回** 200：

| 字段 | 类型 | 说明 |
|---|---|---|
| `active` | boolean | 部署方有没有启用模型目录；`false` 时不用传 `model_preset` |
| `default` | string? | 默认的预置模型 id |
| `models` | object[] | 每个预置模型：`{id, label, description, …}`；`id` 就是 `model_preset` 要填的 |

#### `GET /api/public-agents`：公共 Agent 目录

管理员批准过、所有人都能用的 Agent，可以拉进任何项目。

**返回** 200：数组，每项

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | Agent id |
| `name` / `description` | string | 名字、负责什么 |
| `capabilities` | string[] | |
| `chat_enabled` | boolean | |
| `maintainers` | string[] | 维护人的邮箱 |
| `connectors` | object[] | 它要用的连接器：`{id, name, ready}`（`ready` = 这个用户连上了没有） |

### 3. 设备（端侧连接器）

设备是用户自己电脑上装的连接器 `matrix-connect`，Agent 绑到设备上以后就在那台电脑上、用那里的 harness 运行。
设备属于签发或批准它的那个用户，别人的设备按不存在处理（404）。整体设计见 [device-runtimes.md](device-runtimes.md) 第 2 节，
业务系统想让用户“点一下就连上、建好 Agent”时按 [device-driver-authoring.md](device-driver-authoring.md) 接。

接入设备有两条路，都是让**这个用户**成为设备的所有者：

| 方式 | 流程 | 什么时候用 |
|---|---|---|
| 一次性配对令牌（推荐） | 业务系统后端 `POST /api/devices/enroll` 签一条令牌 → 交给用户的电脑 → 电脑上运行 `matrix-connect setup <服务器> --code <code>` | 业务系统能把令牌安全地送到那台电脑上（比如它自己的桌面端） |
| 设备码配对 | 电脑上运行 `matrix-connect setup <服务器>`，显示配对码 → 用户在 Matrix 网页（或业务系统自己的批准页，调下面的 `pair/{code}` 接口）核对后批准 | 送不了令牌，或者要用户当面确认 |

两种方式都可以顺带一份 Agent 规格（`agent`），配对成功时建好这个 Agent、绑到这台设备上。

**不要**让业务系统后端调 `POST /api/devices` 拿长期设备令牌再转交：那条路能跑通，但长期凭据会经过业务后端和中间通道。
一次性令牌只能兑换一次、10 分钟就过期。

#### 配对时的 Agent 规格

`POST /api/devices/enroll` 和配对申请里的 `agent` 字段，配对成功时按它建 Agent，所有者是这个用户。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `name` | string，2–80 | 是 | 名字。已被占用时自动加所有者邮箱的前缀，再重名加序号；实际的名字看兑换结果里的 `agent_name` |
| `description` | string，2–2000 | 是 | 设定 |
| `capabilities` | string[]，最多 10 个 | 否（`[]`） | 同 `POST /api/agents` |
| `authority` | string[] | 否（`[]`） | 同 `POST /api/agents` |
| `chat_enabled` | boolean | 否（`true`） | |
| `harness` | string?，≤40 | 否（`null`：设备的默认） | 设备上的哪个 harness，必须是服务器认得的 |
| `workspace` | string?，≤128 | 否（`null`） | 关联的 dsh 工作区 id；`matrix-connect setup --agent-workspace` 在本机按标题或目录查好再填 |
| `timeout_s` | integer?，≥1 | 否（`null`） | |
| `max_delegations` | integer?，≥1 | 否（`null`） | |

#### `GET /api/devices`：这个用户的设备

**返回** 200：设备对象的数组（含已吊销的，看 `revoked`）。

```bash
curl $MATRIX/api/devices $AUTH
```

```json
[{"id": "dev-3c1a9e20", "name": "王工的电脑", "hostname": "wang-mbp", "harnesses": ["biz-agent", "claude"],
  "online": true, "revoked": false, "last_seen_at": 1795677900.12, "created_at": 1795677850.01}]
```

#### `POST /api/devices/enroll`：签一次性配对令牌

签令牌的这个用户就是将来设备和 Agent 的所有者。令牌 10 分钟内有效、只能兑换一次，每人同时最多 16 条没用过的；
只存在服务器内存里，服务重启后没用过的作废，重新签一条即可。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `name` | string，≤80 | 否（`""`：用连接器报告的） | 设备名 |
| `agent` | object? | 否（`null`：只配对，不建 Agent） | Agent 规格，见上 |

**返回** 200：`{"code": "<令牌>", "expires_in": 600}`。`code` 只在这里出现一次，不要写进日志、不要长期存。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 400 | `未知的 harness：…` | `agent.harness` 服务器不认得 |
| 429 | `没用过的配对令牌太多，请稍后再试` | 这个用户同时有 16 条没用过的 |

```bash
curl -X POST $MATRIX/api/devices/enroll $AUTH -H "Content-Type: application/json" -d '{
  "name": "王工的电脑",
  "agent": {"name": "报销助手", "description": "在这台电脑上处理报销单据", "harness": "biz-agent"}}'
```

```json
{"code": "…43 个字符…", "expires_in": 600}
```

之后把 `code` 和 Matrix 的地址交给那台电脑，由它运行 `matrix-connect setup https://matrix.corp.example --code <code>`。
兑换成功后，设备会出现在 `GET /api/devices` 里；建了 Agent 的话，还会收到 `agent.updated` 事件，设备连上时收到 `device.connected`。

#### `DELETE /api/devices/{device_id}`：吊销设备

令牌立即失效，在线的连接随之断开。绑在它上面的 Agent 不会被删，只是没有地方运行，可以用 `PATCH /api/agents/{agent_id}` 改回平台云侧或换一台设备。

**返回** 200：`{"ok": true}`。

**错误**：400 `设备不存在`（不存在或不是这个用户的）。

#### `GET /api/devices/pair/{code}`：查看设备码配对申请

业务系统想用自己的页面替用户批准时用。`code` 是电脑上显示的 8 位配对码（`ABCD-EFGH`，大小写、连字符都可以不管）。

**返回** 200：

| 字段 | 类型 | 说明 |
|---|---|---|
| `user_code` | string | 配对码（`ABCD-EFGH`） |
| `name` | string | 连接器报告的设备名 |
| `hostname` | string | 主机名 |
| `harnesses` | string[] | 这台电脑上检测到的 harness |
| `agent` | object? | 申请里附带的 Agent 规格（只有 `name`、`description`、`harness`、`authority`）；没有为 `null` |
| `created_at`、`expires_at` | number | 申请时间、过期时间（申请 10 分钟有效） |

**错误**：404 `配对码不存在或已过期`；429 `输错次数太多，请稍后再试`（每个用户 10 分钟内最多输错 10 次，之后正确的码也不受理）。

#### `POST /api/devices/pair/{code}/approve`：批准

批准的这个用户就是设备的所有者。申请里附带了 Agent 规格的话，同时建好这个 Agent、绑到这台设备上；建不成时设备不会建、申请留在等待中。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `name` | string，≤80 | 否（`""`：用连接器报告的） | 设备名 |

**返回** 200：设备对象（`online` 为 `false`，连接器拿到令牌后才会连上），另加 `agent_id`、`agent_name`（建了 Agent 时，否则为 `null`）。

**错误**：同 `GET /api/devices/pair/{code}`；409（建 Agent 失败，`detail` 说明原因）。

#### `POST /api/devices/pair/{code}/deny`：拒绝

**返回** 200：`{"ok": true}`。连接器下一次轮询时得到 `denied`，什么都不建。

**错误**：同 `GET /api/devices/pair/{code}`。

#### 连接器自己调的接口（业务系统一般用不到）

这些接口不需要登录（电脑上还没有任何凭据），由 `matrix-connect` 调用，列在这里方便排查问题。
如果业务系统自己的桌面端程序不想经过命令行，可以直接调 `POST /api/devices/enroll/redeem`，再按 `matrix/connector/config.py` 的格式写配置、拉起 `matrix-connect run`，一般没必要。

| 接口 | 作用 |
|---|---|
| `POST /api/devices/enroll/redeem` | 用一次性令牌换设备令牌。请求 `{"code", "name", "hostname", "harnesses", "agent"?}`（签令牌时指定了 Agent 的话以签的为准），返回 `{"status": "approved", "token", "device_id", "device_name", "email", "agent_id", "agent_name"}`。令牌不对、用过或过期时返回 404；指定的 harness 这台电脑上没有时返回 400，令牌不作废，装好后可以再兑换 |
| `POST /api/devices/pair` | 发起设备码配对。请求 `{"name", "hostname", "harnesses", "agent"?}`，返回 `{"device_code", "user_code", "expires_in": 600, "interval": 2, "verify_path": "/#pair=<user_code>"}`。等待中的申请全站最多 64 条，超过返回 429 |
| `POST /api/devices/pair/poll` | 拿 `device_code` 轮询，返回 `status`：`pending` / `denied` / `expired` / `approved`。`approved` 时带上 `token`、`device_id`、`device_name`、`email`、`agent_id`、`agent_name`，令牌只交付一次 |
| `WebSocket /api/devices/connect?token=<设备令牌>` | 连接器从设备往外连到服务器的长连接，令牌不对时以 1008 关闭 |
| `GET /connect/install.sh`、`GET /connect/install.ps1`、`GET /connect/dist/{asset}` | 连接器的安装脚本与安装包 |

`POST /api/devices` 也能签设备令牌（返回设备对象加 `token`），但它签的是长期凭据，业务系统不要用，原因见本节开头。

### 4. 项目

建项目的人是**主持人**。项目成员是 Agent；每个人只能把**自己的** Agent（或公共 Agent）加进项目。

#### `POST /api/projects`：建项目

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `name` | string，1–80 | 是 | 项目名 |
| `description` | string，≤500 | 否（`""`） | 描述 |
| `member_ids` | string[] | 否（`[]`） | 项目里的 Agent：只能是这个用户自己的，或公共 Agent |
| `default_agent` | string? | 否（`null`：不设） | 项目会话的默认回答成员：`member_ids` 里的一个，给 id 或名字 |

**返回** 200：项目对象（`default_agent_id` 是认定后的 Agent id）。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 404 | `unknown agent …` | `member_ids` 里有不存在的、或不是这个用户能用的 Agent |
| 409 | `… 不是项目「…」的成员` | `default_agent` 不在 `member_ids` 里 |

```bash
curl -X POST $MATRIX/api/projects $AUTH -H "Content-Type: application/json" -d '{
  "name": "报销咨询", "member_ids": ["agent-b5b043fe", "agent-25b39643"], "default_agent": "agent-b5b043fe"}'
```

```json
{"id": "prj-2ed74cc5", "name": "报销咨询", "description": "",
 "member_ids": ["agent-b5b043fe", "agent-25b39643"], "default_agent_id": "agent-b5b043fe",
 "owner_id": "user-64f8ac13", "participants": [], "invited": [], "shared": false, "created_at": 1795677856.24}
```

#### `GET /api/projects/{project_id}`：项目详情

项目里的人（主持人、参与者）能看。

**返回** 200：项目详情（见“返回里的对象”）。

#### `PATCH /api/projects/{project_id}`：改项目、换默认回答成员

**请求体**：只给要改的字段。

| 字段 | 类型 | 谁能改 | 说明 |
|---|---|---|---|
| `name` | string，1–80 | 主持人 | 改名 |
| `description` | string，≤500 | 主持人 | 改描述 |
| `default_agent` | string? | 主持人 | 换默认回答成员（项目里的 Agent，id 或名字）；`null` = 不设。**只影响之后新开的会话** |
| `member_ids` | string[] | 见说明 | 成员列表**整份替换**：新加的要是这个用户自己的或公共 Agent；去掉的要是这个用户的 Agent，或这个用户是主持人。一般用下面两个成员接口更省事 |

`member_ids` 和 `default_agent` 一起给时，先改成员再认默认回答成员。默认回答成员被移出项目时自动清空（变 `null`），不会悄悄换成别人。

**返回** 200：改完的项目对象。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `只有主持人能这样做` | 参与者改 `name` / `description` / `default_agent` |
| 409 | `… 不是项目「…」的成员` | `default_agent` 不是项目成员 |
| 409 | `… 不是你的 Agent，只有它的所有者或主持人能把它移出` | `member_ids` 里去掉了别人的 Agent |

```bash
curl -X PATCH $MATRIX/api/projects/prj-2ed74cc5 $AUTH -H "Content-Type: application/json" \
  -d '{"default_agent": "agent-25b39643"}'
# → {..., "default_agent_id": "agent-25b39643"}
```

#### `DELETE /api/projects/{project_id}`：删除项目

只有主持人能删。

**返回** 200：`{"ok": true}`。

**错误**：409 `项目内有进行中的对话，不能删除`；409 `只有主持人能这样做`。

#### `POST /api/projects/{project_id}/members`：加成员

项目里的人把自己的 Agent 或公共 Agent 加进来。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agent_id` | string | 是 | 要加的 Agent |

**返回** 200：项目对象。

**错误**：404 `unknown agent …`（不存在或不是这个用户能用的）；409 `… 已经在项目里`。

#### `DELETE /api/projects/{project_id}/members/{agent_id}`：移出成员

主持人能移出任何成员；参与者只能移出自己的 Agent。移出的是默认回答成员时，项目的 `default_agent_id` 变 `null`。

**返回** 200：项目对象。

**错误**：409 `… 不在项目里`；409 `… 不是你的 Agent，只有它的所有者或主持人能把它移出`。

#### `POST /api/projects/{project_id}/refs`：添加资料链接

调用鉴权保持不变，但不做项目权限校验：任何已登录用户知道项目 id 即可调用，不要求主持、加入项目或有自己的 Agent，邀请尚未接受、已退出也不影响添加。只保存引用，位置可以是 URL 或路径，不抓取内容、不授予外部访问权限。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `name` | string，1–120 | 是 | 资源名称，去掉两端空白后不能为空 |
| `location` | string，1–500 | 是 | 链接或路径，去掉两端空白后不能为空 |
| `note` | string，≤500 | 否（`""`） | 说明 |

**返回** 200：`{"ref": {"id": "ref-…", "name": "…", "location": "…", "note": "…", "connector_id": "", "tab": false}}`。只返回这次新增的引用，不返回项目详情或原有链接。每次调用新增一条引用；档案日志与群聊事件记录实际添加者。

**错误**：401（未登录或鉴权失败）；404（项目不存在）；409（名称或位置全为空白）；422（缺字段或超长）。

删除链接、指定连接器与设为标签仍只允许主持人；读取项目的权限保持原样。网页上的添加入口仍只给主持人显示，其余用户通过此接口添加。

### 5. 参与者：邀请与接受

别的用户要用这个项目，由**主持人逐个邀请**，对方接受后成为参与者（没有“自行加入”、没有批量邀请）。

#### `POST /api/projects/{project_id}/invitations`：邀请（主持人）

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `email` | string，3–200 | 是 | 被邀请的人在 Matrix 里的邮箱。**他要已经有账号**（替他调过一次任意接口就有） |

**返回** 200：项目详情（`invited` 里多了他）。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `只有主持人能这样做` | 调用的人是参与者，不是主持人（不在项目里的人是 404） |
| 409 | `没有用户 …` | 这个邮箱还没有 Matrix 账号 |
| 409 | `已经邀请过 …` | 已邀请、对方还没接受：可以当成功处理 |
| 409 | `… 已经是参与者` | 可以当成功处理 |

#### `POST /api/projects/{project_id}/invitation`：接受或拒绝（被邀请的人）

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `accept` | boolean | 是 | `true` 接受，`false` 拒绝 |

**返回** 200：接受时是项目详情；拒绝时是 `{"ok": true}`。

**错误**：404 `unknown invitation …`（没有等这个人接受的邀请：没邀请过、已经处理过、被撤回了）。

等某个人接受的邀请在他的 `GET /api/network` 的 `invitations` 里，或订阅事件 `project.invited`。

#### `POST /api/projects/{project_id}/leave`：退出（参与者）

没有请求体。他的 Agent 一并移出项目，他在这个项目里的会话变成只读。

**返回** 200：`{"ok": true}`。

**错误**：409 `主持人不能退出；不再需要这个项目可以删除它`。

#### `DELETE /api/projects/{project_id}/participants/{user_id}`：移出参与者、撤回邀请（主持人）

**路径参数**：`user_id` 要移出的参与者，或还没接受邀请的那个人的用户 id。

**返回** 200：项目详情。

**错误**：409 `只有主持人能这样做`；409 `不是这个项目的参与者`（那个人不是参与者、也没有被邀请）。

### 6. 项目会话与私聊

项目会话是**一个人**在项目里的私下对话：只有开它的人看得到，带项目上下文，能 @ 项目里的任何 Agent。一个人在一个项目里可以开很多个。
私聊是一个人和一个 Agent 的对话（不在任何项目里）：同样只有这个人看得到；和同一个 Agent 可以开多个私聊会话，其中一个是**主会话**（见 `POST /api/conversations`）。
项目会话、私聊会话的工作目录都按会话隔离；Agent 的长期记忆在它的私有目录里，所有对话共用。

#### `POST /api/projects/{project_id}/sessions`：开会话

项目里的人（主持人、参与者）都能开。

**请求体**（可以是 `{}`）

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `title` | string，≤120 | 否（`"新会话"`，发第一条消息后按内容自动起） | 标题 |
| `agent` | string? | 否 | 这个会话的默认回答成员：项目里的一个 Agent，给 id 或名字。不给时依次取：项目的 `default_agent_id` → 这个用户已在项目里的助理 → 没有（`null`） |

注意：这个用户在项目里已经有一个**还没发过消息**、默认成员相同、没归档的会话时，返回的是那一个，不新建。

**返回** 200：会话对象（`agent_id` 是认定后的默认回答成员）。

**错误**：409 `… 不是项目「…」的成员`（`agent` 不在项目里）。

```bash
curl -X POST $MATRIX/api/projects/prj-2ed74cc5/sessions $AUTH -H "Content-Type: application/json" -d '{"title": "差旅报销"}'
```

```json
{"id": "conv-fdfe42ba", "kind": "session", "project_id": "prj-2ed74cc5", "agent_id": "agent-b5b043fe",
 "title": "差旅报销", "owner_id": "user-05730ea0", "status": "idle", "archived": false, "blocked": false, "resumable": [],
 "message_count": 0, "last_message": "", "created_at": 1795677856.26, "updated_at": 1795677856.26}
```

#### `GET /api/projects/{project_id}/sessions`：我在这个项目里的会话

**返回** 200：会话对象数组（含已归档的），最近变动的在前。只有这个用户自己的。

#### `PATCH /api/sessions/{conv_id}`：改名、归档、换默认回答成员

只有会话的主人能调。项目会话和另开的私聊会话都用它；私聊会话只能改名、归档、恢复（不能换对象），私聊主会话不能改。

**请求体**：只给要改的字段。

| 字段 | 类型 | 说明 |
|---|---|---|
| `title` | string，≤120 | 改名 |
| `archived` | boolean | `true` 归档（变只读）；`false` 恢复 |
| `agent` | string? | 换这个会话的默认回答成员（项目里的 Agent，id 或名字）；`null` = 不要默认成员。只管之后没 @ 的消息交给谁 |

**返回** 200：改完的会话对象。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `… 不是项目「…」的成员` | `agent` 不在项目里 |
| 409 | `会话进行中或还有进行中的委托，不能归档` | |
| 409 | `你已不在这个项目里，会话只读` | 已退出 / 被移出项目的人恢复会话、换默认成员 |
| 409 | `只有项目会话和另开的私聊会话能改名、归档（私聊主会话随 Agent 存在）` | `conv_id` 是群聊或私聊主会话 |
| 409 | `私聊会话的对象不能换：要和别的 Agent 聊，开一个和它的私聊` | 私聊会话带了 `agent` |
| 409 | `这个 Agent 已不能私聊，会话只读` | 恢复私聊会话时，Agent 已删除、不再对他开放或关了私聊 |

```bash
curl -X PATCH $MATRIX/api/sessions/conv-fdfe42ba $AUTH -H "Content-Type: application/json" -d '{"agent": "审核员"}'
# → {..., "agent_id": "agent-25b39643"}
```

#### `DELETE /api/conversations/{conv_id}`：删除会话

会话主人可直接删除空闲的项目会话和另开的私聊会话。私聊主会话即使已归档也不能删除。
删掉时，会话的附件、它在服务器上的工作目录、各席位的 dsh 状态目录一起删（会话里发起的委托有自己的目录与记录，不删；
端侧 Agent 的目录在用户电脑上，不删；沙箱方式下执行面的目录在保留期后销毁）。

**返回** 200：`{"ok": true}`。

**错误**：404（不存在或不可见），409（类型不允许或未空闲）。

#### `POST /api/conversations`：打开私聊、另开私聊会话、取群聊

一个接口三种用法，按请求体区分：

| 请求体 | 返回 |
|---|---|
| `{"agent_id": …}` | 这个用户和这个 Agent 的私聊**主会话**：没有就建，重复调返回同一个 |
| `{"agent_id": …, "new": true}` | 另开一个私聊会话（还没有主会话时先建好主会话，再另开）。已经有一个还没发过消息、没归档的另开会话时返回那一个，不新建 |
| `{"project_id": …}` | 这个项目的群聊（每个项目一个，重复调返回同一个） |

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agent_id` | string | 和 `project_id` 二选一 | 和哪个 Agent 私聊：这个用户自己维护的（所有者或维护人），或公共 Agent |
| `new` | boolean | 否（`false`） | 只对 `agent_id` 有效：`true` 另开一个私聊会话 |
| `title` | string，≤120 | 否 | 只对另开的私聊会话有效：标题（返回已有的空会话时也改成它）；不给时先是 `"新会话"`，发第一条消息后按内容自动起。主会话的标题是 Agent 的名字 |
| `project_id` | string | 和 `agent_id` 二选一 | 取这个项目的群聊（项目里的人才能取） |

**主会话与另开的会话**

| | 主会话（`primary: true`） | 另开的会话（`primary: false`） |
|---|---|---|
| 有几个 | 每个（用户, Agent）一个 | 任意多个 |
| 聊天记录、模型会话、工作目录 | 各自独立 | 各自独立 |
| Agent 的长期记忆（私有目录） | 共用 | 共用 |
| 和助理的：`GET /api/me` 的 `home_id`、定时、早报、IM 里的单聊 | 落在这里 | 不落在这里（照样是助理对话：看得到各项目的进展、能起草；回复、起草不推到 IM） |
| 改名、归档、删除 | 不能（可以清空聊天记录） | 能：`PATCH /api/sessions/{conv_id}`、空闲时 `DELETE /api/conversations/{conv_id}` |

**返回** 200：会话对象（`kind: "dm"`，`project_id: null`；群聊是 `kind: "project"`）。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 404 | `unknown agent …` | 看不到这个 Agent，或它是别人的个人 Agent（只能在共享项目里协作，不能私聊） |
| 409 | `… 未开放私聊` | Agent 关了私聊（`chat_enabled: false`）：还没有主会话时建不了，`new: true` 开不了新会话；已有的主会话照样返回（能看记录，发消息时报 `… 未开放直接对话`） |
| 409 | `群聊需要 project_id，私聊需要 agent_id` | 两个都没给 |

```bash
curl -X POST $MATRIX/api/conversations $AUTH -H "Content-Type: application/json" -d '{"agent_id": "agent-b5b043fe", "new": true}'
```

```json
{"id": "conv-7a10c2d4", "kind": "dm", "project_id": null, "agent_id": "agent-b5b043fe", "primary": false,
 "title": "新会话", "owner_id": "user-05730ea0", "status": "idle", "archived": false, "blocked": false, "resumable": [],
 "message_count": 0, "last_message": "", "created_at": 1795680012.4, "updated_at": 1795680012.4}
```

列出已有的私聊会话：`GET /api/network` 的 `conversations` 里筛 `kind == "dm"`，按 `agent_id` 分组，`primary` 区分主会话。

### 7. 消息与附件

#### `POST /api/conversations/{conv_id}/messages`：发消息

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `text` | string，≤8000 | 有附件时可以是 `""` | 正文。里面的 `@名字` 会被认成 @ 那个成员 |
| `mentions` | string[]，最多 20 | 否（`[]`） | 明确交给哪些成员（Agent id）；和正文里的 `@名字` 取并集 |
| `attachments` | object[]，最多 10 | 否（`[]`） | 先上传得到的附件：`{sha, name, mime?}`（把上传接口的返回原样放进来即可） |

交给谁：正文里 @ 到的 + `mentions` 里的；都没有时交给会话的默认回答成员（`agent_id`）；没有默认成员时消息只留在会话里，没人回答。

**返回** 200：**立刻返回**这条消息，Agent 的回答是异步的。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 消息 id |
| `role` | string | `user` |
| `text` | string | 正文 |
| `mentions` | string[] | 实际交给了哪些 Agent。`[]` 而且 `answers` 是 `null` = 没人接；`answers` 不为 `null` 时这条是在回答提问，提问的 Agent 会接着做完再回答（群聊里不 @ 地回答提问时 `mentions` 也是 `[]`） |
| `attachments` | 附件说明[] | |
| `ts` | number | 时间 |
| `answers` | string? | 这条消息是在回答哪个提问；`null` = 普通消息 |
| `seq` | integer | 发这条消息之前的事件序号：拿它当 `GET /api/events?since=` 的起点，这条消息引起的事件一条不漏 |

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `… 不是项目「…」的成员` | `mentions` 里有不是项目成员的 id |
| 409 | `这个对话已归档…，只读` | 会话已归档 |
| 409 | `你已不在这个项目里，会话只读` | |
| 409 | `附件 … 不存在：先上传到这个对话` | `attachments` 里的 `sha` 没在这个对话上传过 |
| 409 | `消息不能为空` | `text` 是空白且没有附件 |

```bash
curl -X POST $MATRIX/api/conversations/conv-fdfe42ba/messages $AUTH -H "Content-Type: application/json" \
  -d '{"text": "出差的打车费怎么报？"}'
```

```json
{"id": "msg-0b850190", "role": "user", "text": "出差的打车费怎么报？",
 "mentions": ["agent-b5b043fe"], "attachments": [], "ts": 1795677856.27, "answers": null, "seq": 1042}
```

收回答：用返回的 `seq` 订阅这个会话的事件，做完自动关流（见下面的[事件流](#8-事件流sse)）：

```bash
curl -N "$MATRIX/api/events?conversation=conv-fdfe42ba&since=1042&until=idle" $AUTH
```

`mentions` 是 `[]` **而且** `answers` 是 `null` 时没人接，不会有回答，也就等不到 `idle`，不要去等。`answers` 不为 `null` 时是在回答提问，回答照常会来。
同一个 Agent 还在回答上一条时再发，新消息排在后面接着答，不会丢。

#### `GET /api/conversations/{conv_id}`：会话详情（含全部消息）

**返回** 200：会话对象的全部字段，另有

| 字段 | 类型 | 说明 |
|---|---|---|
| `messages` | 消息对象[] | 这个用户看得到的全部消息，按时间先后 |
| `members` | string[] | 这个会话里能 @ 的 Agent id（默认回答成员排第一） |
| `running` | string[] | 这一刻正在回答的 Agent id |
| `live` | object | `{Agent id: 过程条目[]}`：正在回答的 Agent 这一轮到目前为止的过程（同消息的 `steps`）；只含这个用户看得到过程的那些 |
| `stoppable` | string[] | 这个用户能终止的正在回答的 Agent（`POST …/seats/{agent_id}/stop`）：只有 @ 它的人（这一轮在回答谁的消息；没有在回答任何人时是 Agent 的所有者） |
| `workdirs` | string[] | 这个用户看得到工作目录的 Agent：看得到这个会话的人都看得到；这一轮读过这个人不该看的资料（回复要先给所有者确认，不变量 22）时只给所有者 |
| `typing` | object | `{Agent id: {stream_id, text}}`：正在逐字输出、还没说完的那一段（看得到 `live` 的人；这一轮读过这个人不该看的资料（回复要先给所有者确认，不变量 22）时只给所有者，`live` 里中途的话 `text` 一步也一样）。中途连上时先显示它，再接 `message.delta` |
| `working_on` | string[] | 这个会话此刻在处理的用户消息（同 `conversation.updated` 的 `working_on` 快照）：断线重连、刚打开会话时用它对上 |
| `questions` | 提问对象[] | 这个会话里等这个用户回答的提问；每项另有 `can_answer` |
| `senders` | object | `{用户 id: 邮箱}`：消息里出现过的发送人 |
| `seq` | integer | 这份详情对应的事件序号：用 `GET /api/events?conversation=<id>&since=<seq>` 接着收，不漏（最多重复一条，按 `id` 去重） |

```json
{"id": "conv-fdfe42ba", "kind": "session", "project_id": "prj-2ed74cc5", "agent_id": "agent-b5b043fe",
 "title": "出差的打车费怎么报？", "status": "idle", "archived": false,
 "members": ["agent-b5b043fe", "agent-25b39643"], "running": [], "working_on": [], "questions": [],
 "messages": [
   {"id": "msg-0b850190", "role": "user", "text": "出差的打车费怎么报？", "user_id": "user-05730ea0",
    "agent_id": null, "mentions": ["agent-b5b043fe"], "attachments": [], "steps": [], "ts": 1795677856.27},
   {"id": "msg-4f84b8b6", "role": "agent", "text": "打车费凭发票和行程单报销……", "user_id": null,
    "agent_id": "agent-b5b043fe", "mentions": [], "attachments": [], "steps": [], "ts": 1795677861.02}
 ]}
```

#### `POST /api/conversations/{conv_id}/attachments`：上传附件

先上传，再把返回放进消息的 `attachments`。

**查询参数**

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `name` | string，1–200 | 是 | 文件名（要 URL 编码） |

**请求头**：`Content-Type` 写文件的类型（如 `application/pdf`），会记成附件的 `mime`。

**请求体**：文件内容本身（不是 JSON、不是 multipart）。单个最多 20 MB。

**返回** 200：附件说明 `{sha, name, size, mime}`。

**错误**：413 `附件超过上限 20 MB`；409（会话已归档、超出存储配额）。

```bash
curl -X POST "$MATRIX/api/conversations/conv-fdfe42ba/attachments?name=invoice.pdf" $AUTH \
  -H "Content-Type: application/pdf" --data-binary @invoice.pdf
```

```json
{"sha": "fc022288f3e49d09353987de1c32fc1427bd2a8b3657a340e86efb8e34efe003",
 "name": "invoice.pdf", "size": 48213, "mime": "application/pdf"}
```

#### `GET /api/conversations/{conv_id}/attachments/{sha}`：下载附件

人传的、Agent 发回来的文件都从这里取（`sha` 来自消息的 `attachments`）。

**返回** 200：文件内容；`Content-Type` 是附件的 `mime`，`Content-Disposition: attachment; filename="…"`。

**错误**：404（这个对话里没有这个附件，或看不到这个对话）。

#### `POST /api/conversations/{conv_id}/seats/{agent_id}/stop`：打断 Agent 正在跑的一轮

只有 @ 它的人能调：这一轮在回答谁的消息就是谁（委托交回后的汇总轮、续接的那一轮沿用原来的；没有在回答任何人、或问的人已经离开项目时是 Agent 的所有者）。没有请求体。

**返回** 200：`{"ok": true}`；会话里会多一条 `role=system` 的消息说明这一轮被终止（看得到会话的人都看得到）。

**错误**：409 `只有 @ 它的人能终止这一轮`；409 `这一轮已经结束，没有在运行`。

#### `POST /api/questions/{question_id}`：回答 Agent 的提问

Agent 运行中向人提了问题（提问对象，`status=pending`）时，它停下来等。**最简单的回答方式是直接在会话里发一条消息**
（不 @ 任何人，或只 @ 它）：那条消息就算回答。要按选项回答时用这个接口。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `answers` | object[]，最多 20 | 否（`[]`） | 每个问题一项，见下 |
| `decline` | boolean | 否（`false`） | `true` = 不回答：Agent 拿到“没有得到回答”，自己决定怎么继续 |
| `note` | string，≤500 | 否 | 不回答时的说明 |

`answers` 的每一项：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string | 是 | 问题的 id（提问对象 `items[].id`） |
| `selected` | string[] | 否 | 选中的选项（`items[].options[].label`） |
| `custom` | string，≤4000 | 否 | 自己写的回答 |

**返回** 200：提问对象（`status` 变成 `answered` 或 `cancelled`）。

**错误**：404（不是交给这个人的提问）；409 `这个问题已经回答过了` / `…作废了`。

### 8. 事件流（SSE）

#### `GET /api/events`：订阅这个用户看得到的事件

一条长连接（SSE，`text/event-stream`）：这个用户看得到的事件一发生就推过来。会话相关的用法与时序图见 [conversation-api.md](conversation-api.md)。

**查询参数**

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `since` | integer | 否（`0`：从服务还留着的最早一条补起） | 从这个序号之后开始推。只想要新的，取 `GET /api/network`、`GET /api/conversations/{conv_id}` 或发消息返回的 `seq`；断线重连时填最后收到的那条**正式事件**的 `seq`。负数按 `0`；比服务端当前的最大序号还大时也按 `0`（见“续接”） |
| `conversation` | string，可以给多个，最多 20 | 否（不给 = 这个用户的全部事件） | 只推属于这些会话的事件（哪些算“属于”见“过滤”），都只推这个用户本来就看得到的。有一个看不到就 404 |
| `until` | `idle` | 否 | 只能和**一个** `conversation` 一起用：这个会话做完（回到 `idle`）或被删时，服务端推完那条就关流 |

**请求头**：认标准的 `Last-Event-ID`（断线重连时浏览器自动带上），有它时优先于 `since`；只认纯数字，别的写法（空、负数、带字母）忽略，退回 `since`。

**返回** 200，`Content-Type: text/event-stream`，另带 `Cache-Control: no-cache`、`X-Accel-Buffering: no`（让 nginx 之类的反向代理不缓冲）。
流的第一行是 `retry: 2000`（断线后 2 秒重连），之后事件一条一条到。事件分两种：

| | 正式事件 | 临时事件 |
|---|---|---|
| 是哪些 | 除 `message.delta` 外的全部 | `message.delta`（逐字输出） |
| `seq` | 整数，全站递增 | `null` |
| SSE 的 `id:` 行 | 有，等于 `seq` | 没有 |
| 断线重连能不能补 | 能：`since` / `Last-Event-ID` 之后的都补 | 不能：只推连上之后的，断线期间的丢了就丢了 |
| 落库 | 接了数据库存储时落库 | 不落库 |

```
retry: 2000

id: 1061
data: {"seq": 1061, "type": "conversation.updated", "ts": 1795678002.2, "data": {"reply_to": ["msg-0b850190"], "working_on": ["msg-0b850190"], "finished": [], "conversation": {"id": "conv-fdfe42ba", "status": "thinking", ...}}}

data: {"seq": null, "type": "message.delta", "ts": 1795678004.1, "data": {"conversation_id": "conv-fdfe42ba", "stream_id": "st-7c1a90e2", "offset": 0, "text": "打车费凭", ...}}

data: {"seq": null, "type": "message.delta", "ts": 1795678004.2, "data": {"conversation_id": "conv-fdfe42ba", "stream_id": "st-7c1a90e2", "offset": 4, "text": "发票和行程单报销", ...}}

id: 1068
data: {"seq": 1068, "type": "message.added", "ts": 1795678011.3, "data": {"conversation_id": "conv-fdfe42ba", "message": {"role": "agent", "stream_id": "st-7c1a90e2", ...}}}

: keepalive
```

每条事件的外层：

| 字段 | 类型 | 说明 |
|---|---|---|
| `seq` | integer? | 正式事件的序号；临时事件是 `null` |
| `type` | string | 事件类型，见“事件参考” |
| `ts` | number | 事件发生的时间 |
| `data` | object | 随类型而定，已按这个用户能看的过滤、裁剪 |

**续接**

- 续接点只记**正式事件**的 `seq`：遇到 `seq` 为 `null` 的事件跳过，不要把它记成最后收到的序号（否则下次重连会带上空的 `since`）。浏览器的 `EventSource` 自己处理：临时事件没有 `id:` 行，`Last-Event-ID` 保持上一条正式事件的。
- 为什么临时事件没有序号：逐字输出一秒十几条，进了序列会挤掉内存缓冲里要补的正式事件、写满事件表；它也不需要补，一段说完的完整内容在过程（`run.progress`）和回复（`message.added`）里，中途连上的用会话详情的 `typing` 补上。
- 不带 `since` 时从头补发（按会话过滤也一样，补的是这个会话的历史）：只想要新的就带上 `seq`。
- 能补多远：内存里只留最近 5000 条正式事件。用数据库存储（`MATRIX_STORE`，见 [storage.md](reference/storage.md)）时事件都落库，更早的从库里补，
  断多久都补得上；用 `state.json` 时更早的已经丢了，从内存里最早的那条补起（不报错，中间缺的以对应的 `GET` 接口对一次）。
- 服务重启：用数据库存储时序号接着库里的往下数，照常续接；用 `state.json` 时序号从头计，手里的序号比服务端当前的还大时会从头补发，
  以 `GET /api/conversations/{conv_id}` 对一次，用它的 `seq` 接着收。

**过滤**

- 请求头里替谁调，收到的就是谁看得到的事件；每个用户一条连接。谁收得到哪种事件见“事件参考”。
- 带 `conversation` 时，先按事件属于哪个会话筛，再按人过滤。事件按下面的顺序归到会话，第一个对上的算：
  1. `data.conversation_id`：消息、`run.progress`、`message.delta`、`conversation.deleted`、`request.updated` 等；
  2. `data.conversation.id`：`conversation.updated`；
  3. 嵌着的对象里的 `conversation_id`：`task`（委托链起点的会话）、`question`、`approval`、`request`、`proposal`、`held`、`message`；
  4. 助理草稿 `draft.home_id`：起草它的那个助理对话；
  5. `context_id`：`<conv_id>/<agent_id>` 归到那个会话（运行细节、`knowledge.shared`、`remote.upload_failed` / `remote.files_fallback`、`home.conflict`、`gateway.budget`）；
     `task-…` 和 `task_id` 归到那个委托所在的会话（委托里的运行细节、随委托共享的知识、委托里的 `authority.violation`）。
- 都对不上的不属于任何会话，按会话过滤时不推：项目、Agent、设备、插件、对外页面、设置类与全站事件，以及 `remote.delete_failed`、`remote.refused`。要这些就另开一条不带 `conversation` 的连接。

**`until=idle`**

- 以 `since` 那一刻的状态为准：那时会话在忙（上一条还在答），下一个 `idle` 就关流；那时空闲，要先见到它忙（`thinking` / `waiting`）再回到 `idle` 才关。
  连上之前已经做完的，补推完就关。
- `waiting` 也算忙：委托还在做、已交付还没被委托方验收、通知还在收件箱里等下一轮、插件正在决定交给谁、回复在等所有者确认、提议在等人审核时，都不会关流。
  所以等所有者确认的回复、等审核的提议没有结果时，流会一直开着；`blocked` 为真的 `idle`（停在了失败上）照常关流。
- 发消息返回的 `mentions` 是 `[]` **而且** `answers` 是 `null` 时没人接，等不到 `idle`，不要等。
- 浏览器的 `EventSource` 在服务端关流后会自己重连：收到 `idle` 那条就调 `close()`。后端调用不受影响。

**其他**

- 这条连接 15 秒没推东西时发一行注释 `: keepalive` 保活；反向代理不要缓冲这条路径（[reverse-proxy.md](reverse-proxy.md)）。
- 服务停止时所有连接立即结束（浏览器会按 `retry` 重连）。
- 回答在一轮结束时整条到（`message.added`）。委托出去时 Agent 可能先回一条（“已交给…”），委托回来再回一条：按 `reply_to` 对到问题。
- `conversation.updated` 的 `status` 是推送那一刻重算的：`working_on` 不空时一定不是 `idle`（有人在跑是 `thinking`，
  还有排着的、没做完的委托是 `waiting`）。项目会话、另开的私聊会话发第一条消息时起的标题，和 `thinking` 同一条推过来。
- **一个问题什么时候做完**：`conversation.updated` 的 `finished` 里出现它，就是它做完了（`blocked` 为真时是停在了失败上）。
  `working_on` 是“此刻在处理哪些用户消息”的快照，集合一变就推，`finished` 是这一次从快照里出来的。
  群聊里别人的问题还在跑时会话不会回到 `idle`，所以只关心自己这个问题时看 `finished`，比等 `idle` 准。
- 会逐字输出的 Agent（现在是外部平台 Agent）另外推 `message.delta`：按 `stream_id` + `offset` 拼起来显示，回复到了用它换掉（结构见事件参考）。
- `conversation.updated` 里的会话对象是**推送那一刻**的样子（补发的旧事件也是），不是事件发生时的；整个会话做完用 `until=idle` 关流，某个问题做完看 `finished`。

**哪些事件带 `reply_to`**

`reply_to` 是消息 id 数组：**这个事件和哪几条用户消息有关**（细节见“事件参考”的通用规则）。业务系统只关心自己发的某一条时，
取 `reply_to` 里有它的事件就够了，不会漏：后来的消息又动了早先的对象（交付一个早先交代的任务、续接一个委托、回答一个问题），
那条消息会加进对象的 `reply_to`；一个问题做完的那条 `conversation.updated` 也带着它。唯一的例外是你自己发的那条 `message.added`（`[]`，你已经有它）。
看得到事件、看不到它所在会话的人（比如执行方 Agent 的所有者看不到发起委托的项目会话）收到的事件里**没有**这个字段（不变量 18）。

| 事件 | 带不带 | 在哪里 | 取值 |
|---|---|---|---|
| `message.added` | 带 | `data.message.reply_to` | Agent 的回答、系统的失败说明、出自某一轮的事件消息（草稿、确认卡提示等）：那一轮在回答的消息；用户任务的进展消息：同那张卡的 `request.reply_to`；人发的消息、成员变动等：`[]` |
| `conversation.updated` | 带 | `data.reply_to` | `working_on` + `finished`：此刻在处理的（正在跑的那一轮、收件箱里排着的、没做完的委托），加上这一次刚做完的。另有 `data.working_on`（快照，空闲时 `[]`，集合一变就推一条，状态没变也推）、`data.finished`（和上一条比，这次从快照里出来的） |
| `conversation.deleted` | 带 | `data.reply_to` | 总是 `[]`（只有空闲的会话能删） |
| `message.delta`（临时事件） | 带 | `data.reply_to` | 正在输出的这一轮在回答的消息 |
| `run.progress`、`run.stopping` | 带 | `data.reply_to` | 这一轮在回答的消息；委托里是委托链起点那一轮的 |
| 运行细节：`runtime.invoke`、`tool.call`、`run.retry`、`skills.shadowed`、`connector.suggested`、`authority.violation`、`approval.refused`、`home.conflict`、`file.fetched`、`remote.file`、`gateway.budget`、`remote.upload_failed`、`remote.files_fallback` | 带 | `data.reply_to` | 同 `run.progress` |
| `task.created` / `task.updated` | 带 | `data.task.reply_to` | 委托链起点那一轮在回答的消息，加上之后委托方验收、退回、续接它的那几轮在回答的消息（只增不减；执行方返工、续接那一轮的过程也带上） |
| `knowledge.shared` | 带 | `data.reply_to` | 随委托共享：那个委托的；在对话里直接共享：这一轮的 |
| `question.updated` | 带 | `data.question.reply_to` | 提问的那一轮在回答的消息；人在对话里直接回复回答了它时加上那条回复，委托方 Agent 回答时加上它那一轮在回答的消息 |
| `approval.updated` | 带 | `data.approval.reply_to` | 申请审批的那一轮在回答的消息 |
| `held.updated` | 带 | `data.held.reply_to` | 被拦下等确认的那条回复或交付对应的消息 |
| `proposal.updated` | 带 | `data.proposal.reply_to` | 提议的那一轮在回答的消息 |
| `draft.updated` | 带 | `data.draft.reply_to` | 助理对话里起草的那一轮在回答的消息 |
| `request.updated` | 带 | `data.request.reply_to` | 和这张卡有关的用户消息：交代它的那条（`message_id`），加上之后动过它的那几轮（交付、在对话里验收或退回）在回答的消息，只增不减。比如 msg-A 交代、回答 msg-B 的那一轮交付，就是 `[msg-A, msg-B]`，盯哪一条都收得到；在看板上操作不加新 id。看板、任务详情返回的卡片也带；任务进展的事件消息（“完成了…”）的 `message.reply_to` 同它 |
| `project.updated`、`project.invited`、`project.left`、`project.deleted` | 不带 | — | 项目与参与者的变化，和哪条消息都无关 |
| `agent.updated`、`agent.deleted`、`public.updated`、`device.connected`、`device.disconnected` | 不带 | — | Agent 与设备 |
| `plugin.records`、`plugin.violation`、`plugin.catalog`、`plugin.submission`、`release.updated` | 不带 | — | 插件与对外页面 |
| `remote.delete_failed`、`remote.refused` | 不带 | — | 不属于哪一轮的外部平台事件：删对话时删平台副本失败；不是 Matrix 发起的会话的回调 |
| `schedule.updated`、`skills.updated`、`connection.updated`、`im.updated` | 不带 | — | 只给本人的设置类 |
| `models.updated`、`blueprint.updated` | 不带 | — | 全站的 |

几种取值的情况：

- **`[]`**：只有和哪条用户消息都无关的时候——
  定时唤醒的那一轮（和它发起的委托、提问、审批……）；插件转来的消息本身没在回答谁（比如它转的是定时那一轮的回答）；
  用户自己发的消息、成员与参与者变动的事件消息（`message.added`）；会话空闲、也没有刚做完的时候的 `conversation.updated`；`conversation.deleted`。
  其余的唤醒都对得到用户消息：@ 它的、插件转来的（人发的是它自己，Agent 的回答是它在回答的）、委托交回或失败、长期目标续跑、
  替执行方回答问题、提议有了结果、看板上退回任务卡、重写被拦下的回复、续接，各自沿用那件事记着的消息。
- **多个 id**：一轮把收件箱里排着的几条一起答了；委托交回后汇总的那一轮、续接的那一轮沿用原来的；
  对象被后来的消息动过（任务卡、委托、问题）；`conversation.updated` 同时在处理几条。
- **判断一个问题做完**：`conversation.updated` 的 `finished` 里有那条消息的 id，就是做完了；会话对象 `blocked` 为真、
  有一条 `reply_to` 相同的 `role: system` 失败说明时，是停在了失败上，否则是答完了。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 404 | `unknown conversation …` | `conversation` 里有看不到的会话 |
| 422 | `until=idle 要和一个 conversation 一起用` | 带了 `until`，却没带或带了几个 `conversation` |
| 422 | | `until` 不是 `idle`；`conversation` 超过 20 个 |

**用法**

发一条、等它做完：

```bash
SEQ=$(curl -s -X POST $MATRIX/api/conversations/conv-fdfe42ba/messages $AUTH -H "Content-Type: application/json" \
  -d '{"text": "出差的打车费怎么报？"}' | jq .seq)
curl -N "$MATRIX/api/events?conversation=conv-fdfe42ba&since=$SEQ&until=idle" $AUTH
```

订阅这个用户的全部事件（断线后从最后一条正式事件接着收）：

```bash
curl -N "$MATRIX/api/events?since=131" $AUTH
```

业务系统通常只需要这几种（标“稳定”），别的类型忽略即可：`message.added`、`conversation.updated`、`run.progress`、`question.updated`，
做打字机效果再加 `message.delta`；管项目、设备时再加 `project.*`、`agent.*`、`device.*`、`task.*`。每种的完整结构见下面的“事件参考”。

#### 事件参考

每条事件的外层（封包）都一样，`data` 随 `type` 而定。下面先给封包与通用规则，再按类别用表格列出每种事件的含义、谁收得到、`data` 结构和示例，最后是几个复杂字段的详解。

**封包**

| 字段 | 类型 | 说明 |
|---|---|---|
| `seq` | integer? | 正式事件的序号，全站递增（不是每个用户各自计），也是 SSE 的 `id:` 行，断线重连时带它；临时事件 `message.delta` 是 `null`、没有 `id:` 行 |
| `type` | string | 事件类型 |
| `ts` | number | 事件发生的时间（Unix 秒） |
| `data` | object | 随类型而定；已经按“这个用户能看什么”过滤、裁剪过 |

```json
{"seq": 1068, "type": "message.added", "ts": 1795678011.3, "data": {"conversation_id": "conv-fdfe42ba", "message": {...}}}
```

**通用规则**

- **对象是推送那一刻的样子**：`data` 里嵌的会话、项目、Agent 对象，是 Matrix 推给这个用户时现取的视图，不是事件发生那一刻的快照（补发的旧事件也是）。要看某个时刻的状态，以对应的 `GET` 接口为准。
- **只加不改**：新版本可能加新的事件类型、给 `data` 加字段。不认识的类型、字段忽略即可。
- **稳定程度**：标“稳定”的是业务系统可以依赖的；标“网页用”的是给 Matrix 自己的网页、审计用的，字段可能随版本变，不建议依赖。
- 下面表格里的“示例”只写 `data` 部分，省略的字段写作 `…`。
- **`reply_to`：这个事件对应哪条（哪几条）用户消息**。凡是出自某一轮、某个委托的事件都带它（消息 id 数组，同消息的 `reply_to`）；
  每种事件带不带、在哪个字段里，见事件流一节的“哪些事件带 `reply_to`”表。
  对象（任务卡、委托、问题）被后来的消息动过时，那条消息也加进对象的 `reply_to`（只增不减）。
  会话事件也带：`conversation.updated` 的 `working_on` 是这个会话**此刻**在处理哪些用户消息的**快照**（空闲时 `[]`），
  这个集合一变就推一条（状态没变也推）；`finished` 是这次从快照里出来的，**一个问题出现在 `finished` 里，就是它做完了**，
  不用等同一会话里别的问题；`reply_to` 是两者合起来。
  做完的原因看会话对象：`blocked` 为真、有一条 `reply_to` 相同的 `role: system` 失败说明，是停在了失败上；否则是答完了。
  会话详情的 `working_on` 是同一份快照（断线重连时用它对上）。`conversation.deleted` 是 `[]`（只有空闲的会话能删）。
  这一轮和哪条用户消息都无关（定时）时是 `[]`（全部情况见事件流一节表下的说明）；
  委托交回后汇总的那一轮、续接的那一轮沿用原来的；委托里是委托链起点上那一轮的。
  看得到事件、看不到它所在对话的人（比如执行方 Agent 的所有者看不到发起委托的项目会话）收到的事件里**没有** `reply_to`（不变量 18）。
  不带 `reply_to` 的（项目、Agent、设备、插件、设置类、全站事件）也列在那张表里。

##### 会话与消息

| 事件 | 稳定程度 | 含义 | 谁收得到 | `data` 结构 | 示例（`data`） |
|---|---|---|---|---|---|
| `message.added` | 稳定 | 对话里多了一条消息（人发的、Agent 的回答、系统说明、成员变动等事件） | 看得到这个对话、也看得到这条消息的人（消息带 `audience` 的只给那几个人，如审批说明只给决定人、“有问题要问…”只给问题交给的人） | `conversation_id`：string，哪个对话<br>`message`：消息对象，已按这个用户裁剪（见下方“消息的裁剪”） | `{"conversation_id": "conv-fdfe42ba", "message": {"id": "msg-91f0", "role": "agent", "text": "打车费凭发票和行程单报销……", "agent_id": "agent-b5b043fe", "user_id": null, "mentions": [], "attachments": [], "steps": [], "wake": [], "task_ids": [], "answers": null, "reply_to": ["msg-0b850190"], "stream_id": "st-7c1a90e2", "ts": 1795678011.3}}` |
| `conversation.updated` | 稳定 | 对话的状态（`idle` / `thinking` / `waiting`）、标题、默认成员、归档、中断变了 | 看得到这个对话的人 | `conversation`：会话对象（摘要），`seats` 只含这个用户能管的 Agent，`resumable` 是他能续接的<br>`working_on`：string[]，快照：这个会话此刻在处理的用户消息（正在跑的那一轮、收件箱里排着的、没做完的委托），空闲时 `[]`。集合变了就推一条（状态没变也推）<br>`finished`：string[]，和上一条比、这次从快照里出来的：一个问题在这里出现就是做完了（`blocked` 时是停在失败上）<br>`reply_to`：string[]，`working_on` + `finished` | `{"reply_to": ["msg-0b850190"], "working_on": [], "finished": ["msg-0b850190"], "conversation": {"id": "conv-fdfe42ba", "kind": "session", "project_id": "prj-2ed74cc5", "agent_id": "agent-b5b043fe", "title": "出差的打车费怎么报", "owner_id": "user-05730ea0", "status": "idle", "archived": false, "blocked": false, "resumable": [], "message_count": 4, "last_message": "打车费凭发票……", "seats": {}, "created_at": 1795677856.26, "updated_at": 1795678011.3}}` |
| `message.delta` | 稳定 | **临时事件**：Agent 正在逐字输出的一段又多了几个字，做打字机效果用 | 同 `run.progress`；这一轮读过这个人不该看的资料（回复要先给所有者确认，不变量 22）时只给所有者 | `context` / `context_id`、`agent_id`、`conversation_id`、`reply_to`、`stream_id`、`offset`、`text`、`done`、`discarded`（见下方“逐字输出”） | `{"context": "seat", "context_id": "conv-fdfe42ba/agent-b5b043fe", "agent_id": "agent-b5b043fe", "conversation_id": "conv-fdfe42ba", "stream_id": "st-7c1a90e2", "offset": 6, "text": "和行程单报销，", "done": false, "discarded": false}` |
| `conversation.deleted` | 稳定 | 对话被删了 | 所有用户（对话已经不在，只带 id，不泄露内容） | `conversation_id`：string<br>`reply_to`：`[]`（只有空闲的会话能删，没有在处理的消息） | `{"conversation_id": "conv-fdfe42ba", "reply_to": []}` |

##### 运行过程

运行事件的 `context` / `context_id` 说明是哪一次执行：`seat` + `<conv_id>/<agent_id>` 是 Agent 在一个对话里的一轮；`task` + `task-…` 是 Agent 执行一个委托。
下面每个运行事件的 `data` 都另有 `reply_to`（见“通用规则”），表里不再逐个写。

| 事件 | 稳定程度 | 含义 | 谁收得到 | `data` 结构 | 示例（`data`） |
|---|---|---|---|---|---|
| `run.progress` | 稳定 | Agent 跑了一步：说了一段话、开始调一个工具、一次调用结束 | 看得到这个对话的人（群聊是项目的全部参与者，项目会话是开会话的人）；委托里执行方的过程也一样，跟着委托所在的对话走。中途的话（`text` 一步）同 `message.delta` 的限制 | `context`、`context_id`、`agent_id`、`conversation_id`（委托是委托链起点的对话）、`reply_to`<br>`step`：这一步（见下方“过程的一步”） | `{"context": "seat", "context_id": "conv-fdfe42ba/agent-25b39643", "agent_id": "agent-25b39643", "conversation_id": "conv-fdfe42ba", "reply_to": ["msg-0b850190"], "step": {"kind": "tool", "call_id": "call-1", "tool": "read_file", "brief": "attachments/invoice.pdf", "status": "running", "ts": 1795678004.9}}` |
| `run.stopping` | 网页用 | 有人终止了这一轮，正在停 | 同 `run.progress` | `context`、`context_id`、`agent_id` | `{"context": "seat", "context_id": "conv-fdfe42ba/agent-b5b043fe", "agent_id": "agent-b5b043fe"}` |
| `runtime.invoke` | 网页用 | 一轮开始调运行时 | 同 `run.progress`：看得到这个对话（委托）的人；这一轮读过某人不该看的资料时那个人收不到（不变量 22），下同 | `context`、`context_id`、`agent_id`、`resumed`（是否续接已有会话）、`authority`（这一轮的有效权限）、`network_tools`（有没有网络工具）、`model` | `{"context": "seat", "context_id": "conv-fdfe42ba/agent-b5b043fe", "agent_id": "agent-b5b043fe", "resumed": true, "authority": ["files.read"], "network_tools": true, "model": "deepseek-chat"}` |
| `tool.call` | 网页用 | 调了一个工具（带原始参数；`run.progress` 里是同一次调用的一行摘要） | 同上 | `context`、`context_id`、`agent_id`、`call_id`（同 `run.progress` 里那一步的 `call_id`）、`tool`、`input`（原始参数的前 160 字符） | `{"context": "seat", "context_id": "conv-fdfe42ba/agent-b5b043fe", "agent_id": "agent-b5b043fe", "call_id": "call-1", "tool": "read_file", "input": "{\"path\": \"attachments/invoice.pdf\"}"}` |
| `run.retry` | 网页用 | 这一轮出错，网络自动重试一次 | 同上 | `context`、`context_id`、`agent_id`、`error_class`、`error`（≤300） | `{"context": "task", "context_id": "task-5f2a", "agent_id": "agent-25b39643", "error_class": "timeout", "error": "模型响应超时"}` |
| `skills.shadowed` | 网页用 | 同名技能被更高一层的盖住了 | 同上 | `context`、`context_id`、`agent_id`、`skills: [{name, from, by}]` | `{"context": "seat", "context_id": "…", "agent_id": "agent-b5b043fe", "skills": [{"name": "报销流程", "from": "我的", "by": "项目"}]}` |
| `connector.suggested` | 网页用 | Agent 提醒所有者去授权一个连接器 | 同上 | `context`、`context_id`、`agent_id`、`connector` | `{"context": "seat", "context_id": "…", "agent_id": "agent-b5b043fe", "connector": "finance"}` |
| `authority.violation` | 网页用 | 越权调用被拦下并留痕 | 同上 | `agent_id`、`detail`，加 `context` + `context_id` 或 `task_id` | `{"task_id": "task-5f2a", "agent_id": "agent-25b39643", "detail": "调用了没有授予的 web_search"}` |
| `approval.refused` | 网页用 | 公共 Agent 申请工作区外溢，直接拒绝 | 同上 | `context`、`context_id`、`agent_id`、`reason` | `{"context": "seat", "context_id": "…", "agent_id": "agent-pub01", "reason": "公共 Agent 不外溢"}` |
| `home.conflict` | 网页用 | 私有目录写回时冲突，另存了副本 | 同上 | `agent_id`、`context_id`、`files` | `{"agent_id": "agent-b5b043fe", "context_id": "…", "files": ["notes/客户A.md"]}` |
| `file.fetched` | 网页用 | Agent 用 `fetch_file` 取了一个外部文件 | 同上 | `context`、`context_id`、`agent_id`、`source`、`name`、`size`、`cached`、`service`、`credential`（来源的凭证方式，不需要凭证时 `null`） | `{"context": "seat", "context_id": "…", "agent_id": "agent-b5b043fe", "source": "corp-drive", "name": "合同.pdf", "size": 182044, "cached": false, "service": null, "credential": "secret"}` |
| `remote.file` | 网页用 | 外部平台报的文件处理结果 | 同上 | `context`、`context_id`、`agent_id`、`outcome`、`via`、`service`、`note`（≤200） | `{"context": "seat", "context_id": "…", "agent_id": "agent-rmt01", "outcome": "skipped", "via": "scan", "note": "文件太大"}` |
| `gateway.budget` | 网页用 | 出口网关的出网预算用完 | 同上 | `agent_id`、`context_id` | `{"agent_id": "agent-b5b043fe", "context_id": "conv-fdfe42ba/agent-b5b043fe"}` |

##### 委托与知识

| 事件 | 稳定程度 | 含义 | 谁收得到 | `data` 结构 | 示例（`data`） |
|---|---|---|---|---|---|
| `task.created` / `task.updated` | 稳定 | 委托建了、换了状态（交付、验收、退回、失败、续接） | 看得到委托所在对话（委托链起点的对话）的人，此外委托两端 Agent 的所有者 | `task`：委托摘要（见第三节“委托摘要”），含两端 Agent 的名字 `delegator_name` / `delegatee_name` 与 `reply_to` | `{"task": {"id": "task-5f2a", "conversation_id": "conv-fdfe42ba", "project_id": "prj-2ed74cc5", "delegator_id": "agent-b5b043fe", "delegator_name": "报销助手", "delegatee_id": "agent-25b39643", "delegatee_name": "审核员", "reply_to": ["msg-0b850190"], "parent_task_id": null, "depth": 1, "delegation": {"mission": "核对这张发票", "expected_outcome": "能不能报", …}, "status": "in_review", "summary": "发票有效，可以报", "error": null, "owners": ["user-64f8ac13"], "created_at": 1795678003.1, "delivered_at": 1795678009.8, …}}` |
| `knowledge.shared` | 网页用 | 一个 Agent 把知识共享给另一个 | 随委托共享时，看得到那个委托的人；在对话里直接共享时同 `run.progress` | `task_id`（`null` = 在对话里直接共享）、`context_id`（对话里共享时：哪个席位）、`reply_to`、`from_agent` / `to_agent`、`keys`、`denied`（没共享成的） | `{"task_id": "task-5f2a", "from_agent": "agent-b5b043fe", "to_agent": "agent-25b39643", "keys": ["差旅标准"], "denied": []}` |

##### 提问、审批与确认

| 事件 | 稳定程度 | 含义 | 谁收得到 | `data` 结构 | 示例（`data`） |
|---|---|---|---|---|---|
| `question.updated` | 稳定 | Agent 提了问题，或问题已回答、作废、转给了别人 | 问题交给的那个人，和提问 Agent 的所有者 | `question`：提问对象（见“提问对象”），另有 `target_agent_name`（委托里先问委托方 Agent 时是它的名字）、`reply_to`（提问的那一轮在回答哪些消息） | `{"question": {"id": "q-3a91", "agent_id": "agent-b5b043fe", "agent_name": "报销助手", "owner_id": "user-64f8ac13", "conversation_id": "conv-fdfe42ba", "project_id": "prj-2ed74cc5", "target_user_id": "user-05730ea0", "target_agent_id": null, "target_agent_name": null, "status": "pending", "items": [{"id": "trip", "question": "报哪一次出差？", "options": [{"label": "北京"}, {"label": "上海"}], "multi_select": false}], "answers": [], "created_at": 1795678100.5, "answered_at": null}}` |
| `approval.updated` | 网页用 | 端侧 Agent 申请工作区外溢、连接器写操作要确认等，审批建了或有了结果 | 审批的决定人（Agent 的所有者，或连接器的授权人） | `approval`：`{id, kind, agent_id, owner_id, conversation_id, context_id, reply_to, tool, reason, args, status, note, created_at, decided_at, …}`；`status` 是 `pending` / `approved` / `rejected` | `{"approval": {"id": "appr-77c0", "kind": "connector", "agent_id": "agent-b5b043fe", "owner_id": "user-64f8ac13", "conversation_id": "conv-fdfe42ba", "tool": "create_invoice", "reason": "…让 报销助手 用你的「财务」（create_invoice）", "status": "pending", "created_at": 1795678120.0, "decided_at": null, …}}` |
| `held.updated` | 网页用 | 一条回复或交付用到了别处的资料，等所有者确认；或已经确认 / 重写 | 只有那个所有者（会话里的其他人看到的是一条 `role: event`、带 `held_id` 的 `message.added`） | `user_id`：所有者<br>`held`：`{id, kind: reply / delivery, agent_id, agent_name, project_id, project_name, conversation_id, reply_to, text, sources, source_names, audience, audience_emails, status, created_at, decided_at}` | `{"user_id": "user-64f8ac13", "held": {"id": "held-1b2c", "kind": "reply", "agent_id": "agent-b5b043fe", "text": "底线是 50 万", "source_names": ["「Q」"], "audience_emails": ["bob@x.io"], "status": "pending", …}}` |
| `proposal.updated` | 网页用 | Agent 提议新建成员、改纲要、加技能或插件，提议建了或有了结果 | 审核提议的人 | `proposal`：`{id, kind, proposer_id, conversation_id, project_id, name, description, reason, status, note, reply_to, created_at, decided_at, …}` | `{"proposal": {"id": "prop-9e01", "kind": "member", "proposer_id": "agent-b5b043fe", "project_id": "prj-2ed74cc5", "name": "税务顾问", "reason": "需要查进项税", "status": "pending", …}}` |
| `request.updated` | 网页用 | 看板上的用户任务（人交代的有交付目标的事）建了、交付了、验收了 | 下发的人和接任务的 Agent 的所有者 | `conversation_id`：在哪个对话里下发的<br>`request`：用户任务卡片 `{id, title, expected_outcome, status, summary, agent_id, requester_id, message_id, reply_to, task_ids, delegations, project_id, revisions, feedback, created_at, delivered_at, finished_at, …}`；`reply_to` 是和这张卡有关的用户消息（见“哪些事件带 `reply_to`”）；`task_ids` 只含这个用户看得到的委托。完整字段见 [task-tracking-api.md](task-tracking-api.md) 3.1 | `{"conversation_id": "conv-fdfe42ba", "request": {"id": "req-4d10", "title": "整理 11 月差旅报销", "status": "delivered", "agent_id": "agent-b5b043fe", "requester_id": "user-05730ea0", "task_ids": ["task-5f2a"], …}}` |

##### 项目与参与者

| 事件 | 稳定程度 | 含义 | 谁收得到 | `data` 结构 | 示例（`data`） |
|---|---|---|---|---|---|
| `project.updated` | 稳定 | 项目的名字、成员、默认回答成员、参与者、档案变了 | 项目的主持人和参与者 | `project`：推送那一刻的项目对象；另有 `is_host`、`host_email`；`invited` 只有主持人拿得到 | `{"project": {"id": "prj-2ed74cc5", "name": "差旅报销", "members": ["agent-b5b043fe"], "default_agent": "agent-b5b043fe", "participants": ["user-05730ea0"], "is_host": false, "host_email": "alice@x.io", …}}` |
| `project.invited` | 稳定 | 这个人被邀请进一个项目 | 被邀请的那个人 | `project_id`、`user_id`（被邀请的人）、`invitation: {project_id, name, description, host}`（`host` 是主持人邮箱；接受之前不给群聊和档案） | `{"project_id": "prj-2ed74cc5", "user_id": "user-05730ea0", "invitation": {"project_id": "prj-2ed74cc5", "name": "差旅报销", "description": "", "host": "alice@x.io"}}` |
| `project.left` | 稳定 | 有人退出或被移出项目 | 离开的那个人，和项目里还在的人 | `project_id`、`user_id`（离开的人；是这个用户自己时，把这个项目从界面上去掉） | `{"project_id": "prj-2ed74cc5", "user_id": "user-05730ea0"}` |
| `project.deleted` | 稳定 | 项目被删了 | 所有用户（只带 id） | `project_id` | `{"project_id": "prj-2ed74cc5"}` |
| `plugin.records` | 网页用 | 项目插件的记录变了 | 项目里的人 | `project_id`、`plugin`、`table`（哪张表；`null` = 不止一张） | `{"project_id": "prj-2ed74cc5", "plugin": "sales-pipeline", "table": "deals"}` |
| `plugin.violation` | 网页用 | 插件页面越权操作被拦下 | 触发它的那个人 | `project_id`、`plugin`、`op`、`user_id` | `{"project_id": "prj-2ed74cc5", "plugin": "sales-pipeline", "op": "context", "user_id": "user-05730ea0"}` |
| `release.updated` | 网页用 | 对外页面（发布物）有新版本、读者变了、撤回 | 看得到这个发布物的人 | `release_id`（只给 id，看得到的人自己去取） | `{"release_id": "rel-0c3d"}` |

##### Agent 与设备

| 事件 | 稳定程度 | 含义 | 谁收得到 | `data` 结构 | 示例（`data`） |
|---|---|---|---|---|---|
| `agent.updated` | 稳定 | Agent 的资料、权限、状态（`idle` / `busy`）变了 | 能用它的人（所有者、维护人；公共 Agent 是所有人），和与它同在一个项目里的人（只给名片） | `agent`：推送那一刻的 Agent 对象 | `{"agent": {"id": "agent-b5b043fe", "name": "报销助手", "status": "busy", "owner_id": "user-64f8ac13", …}}` |
| `agent.deleted` | 稳定 | Agent 被删了 | 所有用户（Agent 已经不在，只带 id） | `agent_id` | `{"agent_id": "agent-b5b043fe"}` |
| `public.updated` | 网页用 | 公共 Agent 的申请、批准、撤回有变化 | 它的所有者和维护人 | `agent_id` | `{"agent_id": "agent-pub01"}` |
| `device.connected` | 稳定 | 这个用户的一台设备连上了 | 设备的所有者 | `device_id`、`runtime`（设备上连接器报告的运行时名字） | `{"device_id": "dev-3f9a", "runtime": "matrix-connect"}` |
| `device.disconnected` | 稳定 | 这个用户的一台设备断开了 | 设备的所有者 | `device_id` | `{"device_id": "dev-3f9a"}` |
| `remote.upload_failed` | 网页用 | 外部平台 Agent 往平台传文件失败 | 看得到这个对话的人（这一轮读过某人不该看的资料时那个人收不到），另加这个 Agent 的所有者和维护人：看不到这个对话的维护人只拿到 `agent_id`、`platform`、`error` / `mode`（没有 `context_id`、`reply_to`） | `agent_id`、`platform`、`error`（错误类型名，不带原文）、`context_id`、`reply_to` | `{"agent_id": "agent-rmt01", "platform": "corp", "error": "TimeoutError", "context_id": "conv-1/agent-rmt01", "reply_to": ["msg-0b850190"]}` |
| `remote.delete_failed` | 网页用 | 删平台上的文件副本失败 | 这个 Agent 的所有者和维护人 | `agent_id`、`platform`、`error` | `{"agent_id": "agent-rmt01", "platform": "corp", "error": "HTTPError"}` |
| `remote.files_fallback` | 网页用 | 驱动不支持平台配的传文件方式（`mode`：`upload` / `url`），改让平台自己来取 | 同 `remote.upload_failed` | `agent_id`、`platform`、`mode`、`context_id`、`reply_to` | `{"agent_id": "agent-rmt01", "platform": "corp", "mode": "upload", "context_id": "conv-1/agent-rmt01", "reply_to": ["msg-0b850190"]}` |
| `remote.refused` | 网页用 | 平台用陌生会话（不是 Matrix 发起的，或那一轮已经结束）回调，被拒 | 同上 | `agent_id`、`reason` | `{"agent_id": "agent-rmt01", "reason": "unknown_session"}` |

##### 只给本人的

带 `user_id`，只推给那个用户本人，都是**网页用**。

| 事件 | 含义 | `data` 结构 | 示例（`data`） |
|---|---|---|---|
| `draft.updated` | 助理起草了一条要发进项目的消息，或已发出 / 丢弃 | `user_id`、`draft: {id, agent_id, project_id, project_name, text, status, message_id, reply_to, …}`（`reply_to`：起草的那一轮在回答助理对话里的哪些消息） | `{"user_id": "user-05730ea0", "draft": {"id": "draft-2a", "project_name": "差旅报销", "text": "@报销助手 帮我报 11 月的打车费", "status": "pending", …}}` |
| `schedule.updated` | 他的定时建了、改了、删了 | `user_id`、`schedule: {id, title, instruction, cron, at, enabled, agent_name, when, …}`（删掉时是 `{id, deleted: true}`） | `{"user_id": "user-05730ea0", "schedule": {"id": "sch-01", "title": "早报", "cron": "0 9 * * 1-5", "enabled": true, …}}` |
| `routine.updated` | 项目定时建了、改了、暂停了、删了（发给项目参与者） | `routine_id`、`project_id`、`routine`（按看的人算的视图：`{id, title, scope, project_id, agent_id, role, recipients, enabled, paused_reason, when, executors, conversation, can_manage, …}`）；删掉时是 `{routine_id, project_id, deleted: true, users}`；建、删时多一个 `count_changed: true`（项目里的定时个数变了） | `{"routine_id": "sched-01", "project_id": "prj-01", "routine": {"id": "sched-01", "title": "周报", "role": "dev", "enabled": true, …}}` |
| `routine.result` | 项目定时那一轮有了结果（发了回复，不含“没有新情况”），提醒推送人 | `routine_id`、`run_id`、`title`、`conversation_id`、`message_id`、`users`（只发给其中看得到那条回复的人） | `{"routine_id": "sched-01", "run_id": "run-01", "title": "周报", "conversation_id": "conv-01", "message_id": "msg-01", "users": ["user-05730ea0"]}` |
| `skills.updated` | 他的个人技能变了 | `user_id` | `{"user_id": "user-05730ea0"}` |
| `connection.updated` | 他的连接器授权变了 | `user_id`、`connection_id` | `{"user_id": "user-05730ea0", "connection_id": "conn-7d"}` |
| `im.updated` | 他的 IM 机器人或绑定变了 | `user_id`、`channel_id` | `{"user_id": "user-05730ea0", "channel_id": "ch-wecom"}` |
| `plugin.submission` | 他的插件上架申请有变化 | `user_id`、`submission_id` | `{"user_id": "user-05730ea0", "submission_id": "sub-11"}` |

##### 全站的

不带范围，推给所有用户，都是**网页用**。

| 事件 | 含义 | `data` 结构 | 示例（`data`） |
|---|---|---|---|
| `models.updated` | 管理员改了预置模型目录 | 无 | `{}` |
| `plugin.catalog` | 部署方插件目录变了 | 无 | `{}` |
| `blueprint.updated` | 模板发布、更新、撤回 | `blueprint_id` | `{"blueprint_id": "bp-expense"}` |

##### 字段详解

**消息的裁剪**（`message.added` 的 `message`）：消息对象的字段见“消息对象”。推给每个用户之前已经裁剪：看不到过程时 `steps`、`wake` 是 `[]`；`task_ids` 只留他看得到的委托；`audience`、`private_to` 不推。

**逐字输出**（`message.delta` 的 `data`）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `context` / `context_id` | string | 同运行事件：`seat` + `<conv_id>/<agent_id>`，或 `task` + 委托 id |
| `agent_id` | string | 哪个 Agent |
| `conversation_id` | string | 所在对话 |
| `stream_id` | string | 这一段输出的 id（`st-…`）。这一轮的回复（`message.added`）带着最后一段的 `stream_id`，客户端据此用正式消息换掉打字中的那段 |
| `offset` | integer | 这一批之前已经推了多少字：等于客户端手里这段的长度才接上；对不上（错过了几批）就重新 `GET` 会话详情 |
| `text` | string | 这一批新增的字（攒了约 80 毫秒，不是一个字一条） |
| `done` | boolean | 这一段说完了：之后这段内容在过程或回复里，客户端把打字中的那段去掉 |
| `discarded` | boolean | 这一轮失败了：打字中的那段不会成为回复，去掉 |
| `reply_to` | string[] | 这一轮在回答哪些用户消息（同回复的 `reply_to`）：打字中的那段就是它们的回答 |

`message.delta` 不进事件序列（`seq` 是 `null`，SSE 里没有 `id:` 行，不影响 `Last-Event-ID` 续接）、不落库、不能补发。断线期间的就丢了，重连后以会话详情的 `typing` 补上；一段说完以后，内容照常出现在过程（`run.progress` 的 `text` 一步）和回复（`message.added`）里，**以它们为准**。
哪些 Agent 有逐字输出：外部平台 Agent（平台推 `delta` 的）。云侧与端侧 dsh、端侧 Claude Code、Codex 驱动现在只报整段，没有 `message.delta`，回复照常整条到。

**过程的一步**（`run.progress` 的 `step`）：

| `step.kind` | 其余字段 | 说明 | 示例 |
|---|---|---|---|
| `text` | `text`（≤2000）、`ts` | 中途说的话 | `{"kind": "text", "text": "先看一下发票抬头", "ts": 1795678004.1}` |
| `tool` | `call_id`、`tool`、`brief`（≤120）、`status: "running"`、`ts` | 开始调一个工具；`brief` 是一行输入摘要 | `{"kind": "tool", "call_id": "call-1", "tool": "read_file", "brief": "attachments/invoice.pdf", "status": "running", "ts": 1795678004.9}` |
| `result` | `call_id`、`status`（`completed` / `failed`） | 那次调用结束：按 `call_id` 更新上一条 `tool` 的状态；**没有工具输出** | `{"kind": "result", "call_id": "call-1", "status": "completed"}` |

**一次工具调用对应哪些事件**：同一个 `call_id` 把它们串起来。

| 顺序 | 事件 | 谁收得到 | 说明 |
|---|---|---|---|
| 1 | `tool.call`（`call_id`、`tool`、`input` 原始参数） | 看得到对话的人（这一轮读过某人不该看的资料时那个人收不到） | 调用开始 |
| 2 | `run.progress`，`step.kind == "tool"`（`call_id`、`tool`、`brief`、`status: running`） | 看得到对话的人 | 同一次调用，只有一行摘要；业务系统、网页都用它 |
| 3 | `question.updated` / `approval.updated`（只在 `ask_user_question`、要审批的调用时） | 问题交给的人 / 审批的决定人 | 这次调用停下来等人；对象里没有 `call_id`，用 `context_id` 对上（同一个执行上下文同时最多一个在等） |
| 4 | `run.progress`，`step.kind == "result"`（`call_id`、`status`） | 看得到对话的人 | 调用结束：按 `call_id` 把第 2 步的状态改成 `completed` / `failed` |

`ask_user_question` 的完整时序见 [conversation-api.md](conversation-api.md) 4.4。

**委托摘要**（`task.created` / `task.updated` 的 `task`）：字段见第三节“委托摘要”。

**`task.created` 和 `task.updated`**：两者推的都是委托**推送那一刻的完整摘要**，所以内容几乎一样，区别只在什么时候推。

| | `task.created` | `task.updated` |
|---|---|---|
| 推几次 | 每个委托一次 | 之后每次变化一次 |
| 什么时候 | 委托刚建出来：一般 `status: running`、`summary: null`；一建就被拒（超深度、成环等）时是 `rejected` | 追加了进展（还在等子委托，`notes` 多了一条）、端侧不在线（`waiting`）、交付（`in_review`，带 `summary`、`delivered_at`）、验收（`completed`）、退回（又是 `running`，`revisions` +1）、失败（`failed`，带 `error`）、续接（`retries` +1） |
| 比较什么 | | `status`、`summary`、`notes`、`delivered_at` / `finished_at`、`revisions`、`retries` |

客户端两种都按 `task.id` 覆盖写入（没有就新建）即可；`created` 只用来知道这是个新节点：`parent_task_id` 为 `null` 的直接挂在对话里
（按 `task.reply_to` 挂到问题下，回答消息的 `task_ids` 也指向它），否则挂在上一级委托下面。

##### 用事件渲染：提问、审批与确认、委托与知识

套路都一样：**打开会话或看板时先 `GET` 拿全量，之后用事件增量更新；卡片显示什么、有没有按钮看 `status`**。事件里的对象是推送那一刻的样子，
断线重连或对不上时以 `GET /api/conversations/{conv_id}`（`tasks`、`questions`、`approvals`、`held`、`proposals`）和 `GET /api/tasks/{task_id}` 为准。

| 事件 | 卡片给谁、放在哪 | 卡片上显示 | 操作 | 什么时候收起 |
|---|---|---|---|---|
| `question.updated` | `target_user_id` 是自己：会话里（会话详情的 `questions`，`can_answer`），按 `reply_to` 挂到问题下；看板的“待我处理” | `items` 的问题、选项、能不能多选；`agent_name` 谁问的 | `POST /api/questions/{question_id}` `{answers: [{id, selected}]}` 或 `{decline: true}`；也可以直接在会话里回复 | `status` 变成 `answered` / `cancelled` |
| `approval.updated` | `owner_id` 是自己（Agent 的所有者，或连接器的授权人）：会话详情的 `approvals`（`can_decide`）、看板；会话里还有一条只给他的 `role: system` 消息“…等你同意”（带 `reply_to`） | `kind`（`sandbox` 工作区外溢 / `connector` 第一次用别人的连接器 / `connector_write` 写操作）、`tool`、`reason`、`args`（写操作实际要发出的参数，照原样显示） | `POST /api/approvals/{approval_id}` `{allow, note?, scope: once / project}`（网页用） | `allowed` / `rejected` / `cancelled` |
| `held.updated` | 只推给所有者：会话详情的 `held`、看板。别人在会话里看到的是一条 `role: event`、带 `held_id` 的消息“X 的回复要先给它的所有者确认” | `text` 回复正文、`source_names` 用到了哪里的资料、`audience_emails` 会被谁看到 | `POST /api/held/{held_id}` `{action: send / grant / rewrite}`（网页用） | 发出后会话里来一条正式回复（`message.added`，`reply_to` 不变） |
| `proposal.updated` | 审核的人：会话详情的 `proposals` | 提议什么（`kind`：新建成员、装插件……）、`name`、`reason` | `POST /api/proposals/{proposal_id}/approve`（插件是 `/install`）、`/reject`（网页用） | 有结果后 |
| `task.created` / `task.updated` | 看得到委托所在对话的人：委托树（回答消息的 `task_ids` 是树根，下面按 `parent_task_id` 挂） | “`delegator_name` → `delegatee_name`：`delegation.mission`”、`status`、交付后 `summary`；执行方正在做什么看 `context: task`、`context_id` 是这个委托的 `run.progress`，打开详情时先用 `GET /api/tasks/{task_id}` 的 `live` 补上已有的 | 委托详情的 `stoppable` / `retryable` 为真时：终止 `POST /api/tasks/{task_id}/stop`、续接 `POST /api/tasks/{task_id}/retry`（见 [task-tracking-api.md](task-tracking-api.md)） | 一直留着，状态变成 `completed` / `failed` / `rejected` |
| `knowledge.shared` | 网页用：在委托节点或会话里标一行小字 | `from_agent` → `to_agent`、`keys`；没共享成的在 `denied` | 无 | 无 |

## 五、要知道的限制

- `/api/*` 原本只给 Matrix 自己的网页用。上面的稳定子集改动时会在这份文档和合并说明里写明；别的接口不承诺。
- 没有接口版本号、没有幂等键、没有分页、没有限速（请自行控制并发）。
- 没有回调（webhook）：要实时就订阅事件流。
- 共享密钥方式下 Matrix 不核实后端说的是谁（[login-driver-authoring.md](login-driver-authoring.md) 第九节“要接受的”）。
