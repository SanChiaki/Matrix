# 会话接口（`/api/*`）

给业务系统的后端开发者：围绕**项目会话**的全部接口，包括开会话、发消息、传文件、收回答、Agent 反问、打断与续接、归档。
其余接口（用户、Agent、项目、参与者、设备）见 [api-for-business-systems.md](api-for-business-systems.md)；
照步骤接入（建项目、定默认 Agent、邀请）见 [integration-project-sessions.md](integration-project-sessions.md)；
从旧接口搬过来的对照见 [integration-api-mapping.md](integration-api-mapping.md)；看板、用户任务与委托树见 [task-tracking-api.md](task-tracking-api.md)。

项目资料链接通过 `POST /api/projects/{project_id}/refs` 添加（`{name, location, note?}`，只返回新增引用 `{ref: {id, name, location, note, connector_id, tab}}`）。保留调用鉴权，不检查项目权限，项目外、邀请尚未接受或已退出的用户也能添加；项目不存在返回 404，未登录返回 401。完整字段与错误码见上述项目接口文档。

## 一、公共约定

### 1.1 鉴权：替谁调

业务系统的**后端**替某个用户调，每次请求都等同那个用户本人（不变量 13），通常按这个用户的权限执行；添加项目资料链接只要求调用鉴权通过，不检查项目权限。
没有应用令牌，也没有 scope。

| 请求头 | 必填 | 说明 |
|---|---|---|
| `X-Matrix-Key` | 是 | 部署方发给业务系统的共享密钥（只在后端用） |
| `X-Matrix-User` | 是 | 替谁调：这个人在公司里唯一、不会变的 user_id，最多 200 个字符 |
| `X-Matrix-User-Email` | 建议每次都带 | 他的邮箱；还没有 Matrix 账号时靠它建 |
| `Authorization: Bearer <用户凭据>` | 二选一 | 部署方接好登录驱动的 `verify` 后，可以带用户自己的登录凭据，代替上面三个 |
| `Content-Type: application/json` | 有 JSON 请求体时 | 上传附件例外：请求体就是文件内容 |

下文示例里的 `$AUTH` 指这三个请求头：

```bash
AUTH='-H X-Matrix-Key:'"$KEY"' -H X-Matrix-User:8f3a2c01 -H X-Matrix-User-Email:wang@corp.example'
```

### 1.2 谁能做什么

| 角色 | 是谁 | 在会话里能做的 |
|---|---|---|
| 会话主人 | 开会话的人 | 发消息、传 / 下载附件、看全部消息、过程、委托、工作目录、失败说明，回答交给他的提问、改名、归档、删除；终止、续接他问的那些轮（会话里交给 Agent 的都是他的消息，所以会话里的 Agent 他都能停、能续接） |
| Agent 的所有者 | 建这个 Agent 的人 | 批准它的外溢申请（端侧写工作目录以外）；他的 Agent 被 @ 进别人的会话时，只看得到经过它的那几轮。没有人 @ 它的轮次（定时等）由他终止、续接 |
| 主持人、别的参与者 | 项目里的其他人 | **看不到**别人的项目会话（接口返回 404） |

项目会话只属于开它的人（不变量 18）：主持人也看不到，别人拿着 `conv_id` 也是 404。

### 1.3 编号、时间、格式

- id 是带前缀的不透明字符串：`conv-…` 会话、`msg-…` 消息、`agent-…` Agent、`prj-…` 项目、`user-…` 用户、`task-…` 委托、`q-…` 提问。不要解析。
- 附件的 id 是它内容的 sha256（64 位十六进制）。
- 时间是 Unix 秒（浮点数）。
- 返回的对象只会**加**字段：按名字取需要的，忽略不认识的。
- 写操作没有幂等键：超时后重试前，先看会话里是不是已经有了。
- 列表一次返回全部，没有分页。

### 1.4 限制

| 项 | 上限 |
|---|---|
| 一条消息的正文 | 8000 字符 |
| 一条消息 @ 的成员 | 20 个 |
| 一条消息带的附件 | 10 个 |
| 单个附件 | 20 MB |
| 会话标题 | 120 字符 |
| 一次订阅的会话 | 20 个 |
| 提问等回答 | 60 分钟（过了作废） |

### 1.5 错误

出错时返回 `{"detail": "<给人看的中文说明>"}`；422 时 `detail` 是字段错误的数组；要确认的操作 409 时另带 `confirm`、`digest`（会话接口里没有）。

| 状态码 | 含义 | 怎么处理 |
|---|---|---|
| 401 | 没认出是谁：密钥不对、没带 `X-Matrix-User`、建不了账号等 | 查请求头 |
| 404 | 不存在，**或这个用户看不到**（不区分，不变量 13）。`detail` 以 `unknown ` 开头 | 查 id，查替的是不是对的人 |
| 409 | 现在做不了：权限不够、会话已归档、对话进行中、不是成员等 | `detail` 是原因，可以直接给用户看 |
| 413 | 附件超过 20 MB | |
| 422 | 请求字段不对：缺字段、超长、类型不对 | 改请求 |

## 二、对象字段

### 2.1 会话对象（摘要）

开会话、改会话、会话列表、事件 `conversation.updated` 里出现的形状。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 会话 id，下文的 `conv_id` |
| `kind` | string | `session` 项目会话 / `dm` 和一个 Agent 的私聊（见 5.13；另有 `project` 群聊，业务系统一般用不到） |
| `primary` | boolean | 私聊：是不是这个（用户, Agent）的主会话；项目会话总是 `false` |
| `project_id` | string? | 所在项目；私聊是 `null` |
| `agent_id` | string? | 这个会话的默认回答成员：没 @ 任何人的消息交给它；`null` = 没有 |
| `title` | string | 标题。新会话是 `"新会话"`，第一条消息后按内容自动起 |
| `owner_id` | string | 会话主人的用户 id |
| `status` | string | `idle` 空闲 / `thinking` 有 Agent 在跑这一轮 / `waiting` 没有 Agent 在跑，但还有没做完的工作：委托还在做、已交付还没被委托方验收、通知还在收件箱里等下一轮、插件正在决定交给谁、回复在等所有者确认、提议在等人审核。委托方停在失败上（`blocked`）时不算。`idle` 就是真做完了，之后不会再有这次的事件，除非有人再操作 |
| `archived` | boolean | 已归档（只读） |
| `blocked` | boolean | 有 Agent 上一轮失败了，还没续接（失败说明看得到对话的人都看得到） |
| `resumable` | string[] | 其中这个用户能续接的 Agent（@ 它的人），列表里也有 |
| `message_count` | integer | 这个用户看得到的消息数 |
| `last_message` | string | 最后一条消息的前 120 个字符 |
| `seats` | object | `{Agent id: 席位状态}`：只含这个用户能管的 Agent（自己的、这一轮他调用的公共 Agent） |
| `created_at` / `updated_at` | number | 创建、最近变动的时间 |

### 2.2 会话详情

`GET /api/conversations/{conv_id}` 返回会话对象的全部字段，另有：

| 字段 | 类型 | 说明 |
|---|---|---|
| `messages` | 消息对象[] | 这个用户看得到的全部消息，按时间先后 |
| `members` | string[] | 这个会话里能 @ 的 Agent id；默认回答成员排第一 |
| `running` | string[] | 这一刻正在跑的 Agent id |
| `live` | object | `{Agent id: 过程条目[]}`：正在跑的 Agent 这一轮到目前为止的过程；只含这个用户看得到过程的那些（见 2.5） |
| `stoppable` | string[] | `running` 里这个用户能终止的：只有 @ 它的人（这一轮在回答谁的消息；没有在回答任何人时是 Agent 的所有者） |
| `workdirs` | string[] | 这个用户看得到工作目录的 Agent（`GET …/seats/{agent_id}/files`）：看得到这个会话的人都看得到；这一轮读过这个人不该看的资料（回复要先给所有者确认，不变量 22）时只给所有者 |
| `typing` | object | `{Agent id: {stream_id, text}}`：正在逐字输出、还没说完的那一段；看得到 `live` 的人，这一轮读过这个人不该看的资料（回复要先给所有者确认，不变量 22）时只给所有者（`live` 里中途的话 `text` 一步也一样） |
| `working_on` | string[] | 这个会话此刻在处理的用户消息（同 `conversation.updated` 的 `working_on` 快照）：断线重连、刚打开会话时用它对上 |
| `questions` | 提问对象[] | 这个会话里等**这个用户**回答的提问；每项另有 `can_answer` |
| `tasks` | object[] | 这个会话里发起的委托（含往下再委托的）：看得到这个会话的人都看得到 |
| `senders` | object | `{用户 id: 邮箱}`：消息里出现过的发送人 |
| `seq` | integer | 这份快照对应的事件序号：拿它当事件流的 `since`，接着收不漏（最多重复一条，按 id 去重） |

### 2.3 消息对象

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 消息 id |
| `role` | string | `user` 人发的；`agent` Agent 的回答；`system` 某个 Agent 这一轮的通知（失败、被终止、等审批、排队、出网预算等；看得到会话的人都看得到，等审批的只给决定人）；`event` 事件（成员变动、委托与用户任务的记录、提问与回答、等所有者确认等）。出自某一轮的也带 `reply_to`（2.3） |
| `text` | string | 正文（Markdown） |
| `user_id` | string? | `user`：谁发的 |
| `agent_id` | string? | `agent` / `system`：哪个 Agent |
| `mentions` | string[] | `user`：这条消息实际交给了哪些 Agent；`[]` 而且 `answers` 是 `null` = 没人接 |
| `attachments` | 附件说明[] | 带的文件：人传的，或 Agent 用 `send_file` 发回来的 |
| `steps` | 过程条目[] | `agent`：这一轮的过程（见 2.5）；看不到过程时是 `[]` |
| `wake` | string[] | `agent`：唤醒这一轮的原因，如 `合同审核 交付了 task-…`；看不到过程时是 `[]` |
| `task_ids` | string[] | `agent`：这一轮发起的委托；只含这个用户看得到的 |
| `answers` | string? | `user`：这条消息回答了哪个提问 |
| `stream_id` | string? | `agent`：这条回复逐字输出时的 id（`message.delta` 的 `stream_id`）；没有逐字输出时为 `null` |
| `reply_to` | string[] | `agent` / `system`：这一轮在回答哪些人的消息（用户消息的 id），见下 |
| `ts` | number | 时间 |

`reply_to` 怎么填：
- 这一轮交给这个 Agent 的用户消息（@ 它的、或没 @ 时交给默认成员的）。几条排着一起答时都列上。
- 委托出去、交回后汇总的那一轮，沿用发起委托那一轮的：“已交给…”和最终汇总的两条回答 `reply_to` 相同。
- 失败后续接、重写、长期目标续跑的那一轮没有新消息，沿用上一轮的。
- `role: system` 的通知也带：失败说明、网络内部错误、等审批的说明（“想用你的…，等你同意”）、提醒去授权连接器、出网预算用完；
  排队说明（端侧不在线、云侧满了）是排着等它回答的那些消息。
- `role: event` 也带：“回复要先给所有者确认”、“有问题要问…”“问：… · 回答：…”、长期目标续到上限、助理起草了消息；
  用户任务的状态记录（接下、交付、验收……）同那张卡的 `request.reply_to`：交代它的那条，加上之后动过它的那几轮在回答的消息。所有者确认后发出的回答同样带。
- 用户自己的消息、成员与参与者变动是 `[]`。插件的接力说明（“插件「…」请 B 看一下”）带被转的那条消息有关的用户消息：
  人发的是它自己，Agent 的回答是它在回答的。定时唤醒的那一轮和它的产物（回答、过程、委托、提问）也是 `[]`。
- 判断一个问题做完了：`conversation.updated` 的 `working_on` 是“此刻在处理哪些用户消息”的快照，集合一变就推；
  `finished` 里出现它，就是它做完了（同一会话里别的问题还在跑也一样）。这条事件的 `reply_to`（`working_on` + `finished`）也带着它，
  只取 `reply_to` 里有自己这条消息的事件不会漏掉它。这时 `conversation.blocked` 为真、
  会话里有一条 `reply_to` 相同的 `role: system` 失败说明，是停在了失败上（可以续接）；否则是答完了，回答看 `role == "agent"` 且 `reply_to` 有它的那几条。
  会话详情的 `working_on` 是同一份快照：断线重连、刚打开会话时用它对上。

按问题取回答：`role == "agent"` 且 `reply_to` 里有那条用户消息的 id。
过程也一样：`run.progress`、`message.delta`、`task.*`（`task.reply_to`）、`question.updated`（`question.reply_to`）这些出自某一轮、某个委托的事件都带同样的 `reply_to`（2.7），
按它把过程、逐字输出、提问、委托挂到对应的问题下面。

### 2.4 附件说明

| 字段 | 类型 | 说明 |
|---|---|---|
| `sha` | string | 内容的 sha256，也是下载用的 id |
| `name` | string | 文件名 |
| `size` | integer | 字节数 |
| `mime` | string | 类型 |

### 2.5 过程条目

Agent 这一轮做了什么。只有**工具名与一行输入摘要、中途说的话**，没有工具输出，也没有模型的思考。

| `kind` | 其余字段 | 说明 |
|---|---|---|
| `text` | `text`、`ts` | 中途说的话（最多 2000 字符） |
| `tool` | `call_id`、`tool`、`brief`、`status`、`ts` | 调了哪个工具。`brief` 是一行输入摘要（路径、命令、查询、委托给谁等，最多 120 字符）；`status` 是 `running` / `completed` / `failed` |

谁看得到（不变量 13）：看得到这个会话的人，没有例外。项目会话里就是会话主人，他看得到会话里每个 Agent 的过程（端侧 Agent、外部平台 Agent 也一样）。

委托出去以后，执行方的过程、交付、工具记录同样跟着这个会话走：会话主人都看得到（`GET /api/tasks/{task_id}`、`run.progress` 的 `context: task`）。

### 2.6 提问对象

Agent 运行中停下来问人（`ask_user_question`），它一直等到有回答。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 提问 id |
| `agent_id` / `agent_name` | string | 谁问的 |
| `conversation_id` | string | 卡片出现在哪个会话 |
| `context_kind` / `context_id` | string | 哪一次执行问的（同 `run.progress` 的 `context` / `context_id`）：和过程里那次 `ask_user_question` 对上靠它，见 4.4 |
| `reply_to` | string[] | 提问的那一轮在回答哪些用户消息：卡片挂在哪个问题下面 |
| `target_user_id` | string? | 等谁回答 |
| `items` | object[] | 一批问题，见下 |
| `status` | string | `pending` 等回答 / `answered` 已回答 / `cancelled` 作废（不回答、超时、那一轮结束） |
| `answers` | object[] | 已有的回答：`{id, selected: [选项 label], custom?}` |
| `can_answer` | boolean | 只在会话详情里：这个用户能不能答 |
| `created_at` | number | 提问时间 |

`items` 的每一项：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 问题 id（回答时用） |
| `question` | string | 问题 |
| `header` | string? | 短标题 |
| `detail` | string? | 补充说明 |
| `options` | object[] | 选项：`{label, description?}`；可能为空（只能自己写） |
| `multi_select` | boolean | 能不能多选 |

### 2.7 事件

`GET /api/events` 每条事件。正式事件带 `id:` 行；逐字输出 `message.delta` 是临时事件，没有 `id:` 行、`seq` 为 `null`：

```
id: 1043
data: {"seq": 1043, "type": "message.added", "ts": 1795677861.02, "data": {...}}

data: {"seq": null, "type": "message.delta", "ts": 1795677858.40, "data": {...}}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `seq` | integer? | 正式事件的序号，全站递增，也是 SSE 的 `id:` 行；`message.delta` 是 `null`（不能补发，不要拿它当续接点） |
| `type` | string | 事件类型 |
| `ts` | number | 事件发生的时间 |
| `data` | object | 随类型而定，已按这个用户过滤、裁剪 |

会话相关的事件（全部事件的完整结构、谁收得到，见 [api-for-business-systems.md](api-for-business-systems.md) 的“事件参考”）：

| `type` | `data` 字段 | 什么时候 | 谁收得到 |
|---|---|---|---|
| `message.added` | `conversation_id`、`message`（消息对象，已裁剪） | 会话里多了一条消息；`message.role == "agent"` 是回答 | 看得到这个会话、也看得到这条消息的人 |
| `conversation.updated` | `conversation`（会话对象，**推送那一刻**的样子）、`working_on`（快照：此刻在处理的用户消息，空闲时 `[]`）、`finished`（这次从快照里出来的：做完了）、`reply_to`（两者合起来） | 状态、标题、默认成员、归档变了；在处理的消息集合变了（状态没变也推） | 看得到这个会话的人 |
| `conversation.deleted` | `conversation_id`、`reply_to`（`[]`） | 会话被删了 | 所有用户（只带 id） |
| `run.progress` | `context`（`seat` / `task`）、`context_id`、`agent_id`、`conversation_id`、`reply_to`、`step` | Agent 跑了一步；`context: seat` 时 `context_id` 是 `<conv_id>/<agent_id>` | 看得到过程的人（2.5） |
| `question.updated` | `question`（提问对象，带 `reply_to`） | 有问题等这个人回答，或问题已回答、作废 | 问题交给的人、提问 Agent 的所有者 |
| `task.created` / `task.updated` | `task`（委托摘要：带 `delegator_name` / `delegatee_name`、`reply_to`） | 会话里发起的委托建了（`created`）、之后每次变化（`updated`：状态、交付、验收、退回、失败、续接、端侧上线后接着跑） | 看得到这个会话的人 |
| `message.delta` | `context`、`context_id`、`agent_id`、`conversation_id`、`reply_to`、`stream_id`、`offset`、`text`、`done`、`discarded` | Agent 逐字输出（**临时事件**：`seq` 为 `null`、没有 `id:` 行、不能补发） | 同 `run.progress` |

`run.progress` 的 `step` 比消息里的过程条目多一种：

| `step.kind` | 字段 | 说明 |
|---|---|---|
| `text` | `text`、`ts` | 中途说的话 |
| `tool` | `call_id`、`tool`、`brief`、`status: "running"`、`ts` | 开始调一个工具 |
| `result` | `call_id`、`status`（`completed` / `failed`） | 那次调用结束：按 `call_id` 更新上一条 `tool` 的状态，没有工具输出。消息里的 `steps` 已经合并好，不会出现这一种 |

## 三、会话配置

会话本身能配的只有三项：标题、默认回答成员、归档。一个会话里 Agent 怎么回答，还取决于项目、Agent、用户自己的授权和部署方的设置。
下表按“谁配、在哪配、什么时候生效”列出，都是对**这个会话**有影响的。

### 3.1 会话本身

| 配置 | 字段 | 怎么设（替谁调） | 什么时候生效 |
|---|---|---|---|
| 标题 | `title`，≤120 | 开会话时给；之后 `PATCH /api/sessions/{conv_id} {title}`（会话主人）。不给时是 `"新会话"`，第一条消息后按内容自动起 | 立刻 |
| 默认回答成员 | `agent_id` | 开会话时 `agent`；之后 `PATCH /api/sessions/{conv_id} {agent}`，`null` = 不要（会话主人） | 下一条没 @ 的消息起 |
| 归档 | `archived` | `PATCH /api/sessions/{conv_id} {archived: true / false}`（会话主人） | 立刻：归档后发消息、传附件返回 409 |

**默认回答成员怎么定**（开会话时按顺序取第一个有的）：

1. 请求里的 `agent`（项目里的一个 Agent，id 或名字）；
2. 请求里的 `join`：先把自己的助理带进项目，它当默认成员；
3. 项目的 `default_agent_id`（主持人在项目上设的）；
4. 这个用户的助理，前提是它已经在项目里；
5. 都没有：`agent_id` 为 `null`，没 @ 的消息只留在会话里，没人回答。

要知道的：
- 每个会话**各自记着**自己的默认成员。主持人改项目的 `default_agent` 只影响之后新开的会话，已开的会话要逐个 `PATCH`。
- 会话记着的默认成员离开项目后，没 @ 的消息就没人接（发消息返回的 `mentions` 是 `[]`）；会话里的 `agent_id` 不会自动换人。
- 默认成员只管“没 @ 时交给谁”。@ 了谁就是谁接，项目里的任何 Agent 都能 @（会话详情的 `members`）。

### 3.2 项目（主持人配，对项目里所有会话生效）

| 配置 | 对会话的影响 | 怎么设 | 什么时候生效 |
|---|---|---|---|
| 成员 `member_ids` | 会话里能 @ 谁、Agent 能委托谁 | `POST /api/projects`、`PATCH /api/projects/{id} {member_ids}`、`POST`/`DELETE …/members` | 立刻 |
| 默认回答成员 `default_agent_id` | 之后新开的会话的默认成员 | `PATCH /api/projects/{id} {default_agent}` | 新开的会话 |
| 纲要 `brief` | 每一轮推给 Agent 的项目目标、范围 | `PUT /api/projects/{id}/brief {text}` | Agent 的下一轮 |
| 资料 `files` | Agent 能读的项目文件（工作目录 `project/`） | `POST /api/projects/{id}/files?name=` | Agent 的下一轮 |
| 资料可见范围 `file_access` | 哪些成员读得到哪份资料（默认都读得到） | `PUT /api/projects/{id}/file-access {path, roles, agents}` | Agent 的下一轮 |
| 项目技能 `skills` | Agent 在这个项目里多出的做法 | `PUT /api/projects/{id}/skills` | Agent 的下一轮 |
| 插件 `plugins` | 多出的工具、只读资料、提示词片段 | `POST /api/projects/{id}/plugins` | Agent 的下一轮 |
| 角色 `roles` | 资料可见范围、插件设置按角色引用 | `PUT /api/projects/{id}/roles` | 立刻 |
| 参与者 | 谁能在这个项目里开会话 | 邀请 + 接受；`DELETE …/participants/{user_id}` | 立刻：被移出的人的会话变只读 |

### 3.3 Agent（Agent 的所有者配，对它参与的每个会话生效）

所有者可从[文件视图](reference/domain.md#查看-agent-文件)查阅可见的对话产物和已保存规则，编辑云端私有目录中的文本。已有云端 Agent 也可由所有者[从文件包合并工作规则和资料](reference/domain.md#从文件创建-agent)。导入保留会话历史，未选中的私有文件和配置保持原样。

| 配置 | 对会话的影响 | 怎么设 | 什么时候生效 |
|---|---|---|---|
| 工作规则 `profile` | 角色原则、关注、行动与汇报，供模型参考 | `PATCH /api/agents/{agent_id}` | 它的下一轮 |
| 设定 `description`、能力 `capabilities` | 它怎么说话、擅长什么（写进每一轮的提示词） | `PATCH /api/agents/{agent_id}` | 它的下一轮 |
| 权限 `authority` | 它能做什么：委托、联网、执行命令、用连接器等 | 同上 | 它的下一轮 |
| 模型 `model_preset` | 用哪个预置模型（`null` = 默认） | 同上；可选项见 `GET /api/models` | 它的下一轮 |
| 每轮超时 `timeout_s` | 一轮最多跑多久，超了这一轮失败（会话 `blocked`） | 同上 | 它的下一轮 |
| 委托上限 `max_delegations` | 每次被 @ 最多委托几次 | 同上 | 它的下一轮 |
| 运行位置 `device_runtime`、`harness` | 在云侧还是用户电脑上跑；端侧设备不在线时它这一轮跑不了 | 同上 | 它的下一轮 |

别人的 Agent 只有它的所有者能改。终端用户要不同的行为，换一个默认成员，或让主持人放一个合适的 Agent 进项目。

### 3.4 用户自己（会话主人配）

| 配置 | 对会话的影响 | 在哪配 |
|---|---|---|
| 自己授权的连接器 | 公共 Agent 在服务面只用**调用方自己**授权过的连接器 | Matrix 网页的“连接器”页 |
| 连接器在共享项目里的授权 | 自己的 Agent 在有别人的项目里用到自己的连接器时：用到时问（默认）/ 这个项目里都可以 / 不行 | 项目页的连接器面板 |
| 提问 | Agent 反问时交给谁：项目会话里就是会话主人 | 不用配 |

### 3.5 部署方（Matrix 的部署方配，业务系统改不了）

| 配置 | 影响 |
|---|---|
| 附件上限（单个 20 MB）、存储配额 | 超了上传返回 413 / 409 |
| 提问等回答的时长（默认 60 分钟） | 超时问题作废，Agent 拿到“没有得到回答” |
| 预置模型目录（`models.json`） | Agent 能选哪些模型 |
| 云端连接器目录、外部文件来源、外部平台目录 | Agent 能接哪些外部服务、取哪些外部文件、哪些平台的 Agent 能进项目 |
| 共享密钥 / 登录驱动（`login.json`） | 业务系统怎么替用户调 |

## 四、场景时序

图里的“业务系统”是替用户调接口的后端；“Matrix”是 Matrix 服务；“Agent”是在 Matrix 里运行的 Agent。所有请求都带第一节的请求头。

### 4.1 建会话

前提：主持人建好项目、设好默认 Agent（[integration-project-sessions.md](integration-project-sessions.md) 场景一）。
每个终端用户第一次用时，要先成为项目的参与者，再开自己的会话。

```mermaid
sequenceDiagram
    autonumber
    participant B as 业务系统
    participant M as Matrix
    B->>M: GET /api/me（替用户：确保他有账号）
    M-->>B: 200 用户对象
    B->>M: POST /api/projects/{project_id}/invitations {email}（替主持人）
    M-->>B: 200 项目详情
    B->>M: POST /api/projects/{project_id}/invitation {accept: true}（替用户）
    M-->>B: 200 项目详情
    B->>M: POST /api/projects/{project_id}/sessions {title}（替用户）
    M-->>B: 200 会话对象（id = conv_id，agent_id = 默认回答成员）
    Note over B: 按用户保存 conv_id，以后续接同一个会话
```

- 第 1–6 步每个用户只做一次；已经是参与者的跳过（邀请已在项目里的人返回 409）。
- 同一个用户在项目里已有一个**还没发过消息**、默认成员相同、没归档的会话时，第 7 步返回那一个，不新建。

### 4.2 提问并等回答

```mermaid
sequenceDiagram
    autonumber
    participant B as 业务系统
    participant M as Matrix
    participant A as Agent
    B->>M: POST /api/conversations/{conv_id}/messages {text}
    M-->>B: 200 消息（mentions = [默认 Agent]，seq = 1042）
    M->>A: 唤醒，送这条消息
    B->>M: GET /api/events?conversation={conv_id}&since=1042&until=idle
    M-->>B: conversation.updated（status = thinking，working_on = [这条消息]，标题已按内容起好）
    A->>M: 调工具、中途说话
    M-->>B: run.progress（每一步）
    A->>M: 最终回答
    M-->>B: message.added（role = agent）
    M-->>B: conversation.updated（status = idle，reply_to = []）
    Note over M,B: until=idle：推完这条服务端关流
```

- 只关心这一个问题时（群聊里别人的问题可能还在跑，会话一直不回到 `idle`），看 `conversation.updated` 的 `finished`：这条消息出现在里面就是做完了；
  `blocked` 为真时是停在了失败上。刚连上、断线重连时，会话详情的 `working_on` 是同一份快照。

- 返回的 `mentions` 是 `[]` **而且** `answers` 是 `null` 时没人接（没 @ 且会话没有默认回答成员），不会有回答，不要等。`answers` 不为 `null` 时这条是在回答 Agent 的提问，它会接着做完再回答。
- 哪些回答是对这条消息的：`role == "agent"` 且 `reply_to` 里有发消息返回的 `id`。一个会话里同时有几个问题在等时也对得上。
- Agent 还在答上一条时再发，新消息排在后面，这一轮做完接着答，不会丢。
- 不想维持长连接：每隔一两秒 `GET /api/conversations/{conv_id}`，直到 `status` 回到 `idle`。

### 4.3 带文件提问，Agent 回文件

```mermaid
sequenceDiagram
    autonumber
    participant B as 业务系统
    participant M as Matrix
    participant A as Agent
    B->>M: POST /api/conversations/{conv_id}/attachments?name=invoice.pdf（请求体是文件）
    M-->>B: 200 附件说明 {sha, name, size, mime}
    B->>M: POST /api/conversations/{conv_id}/messages {text, attachments: [{sha, name, mime}]}
    M-->>B: 200 消息（seq）
    M->>A: 唤醒；附件放进这一轮的工作目录 attachments/
    B->>M: GET /api/events?conversation={conv_id}&since={seq}&until=idle
    A->>M: send_file(报销单.xlsx)
    A->>M: 最终回答
    M-->>B: message.added（role = agent，attachments = [{sha, name: 报销单.xlsx, ...}]）
    M-->>B: conversation.updated（status = idle），关流
    B->>M: GET /api/conversations/{conv_id}/attachments/{sha}
    M-->>B: 200 文件内容
```

- 一个附件可以在同一个会话的多条消息里引用，不用重传。
- 只认这个会话上传过的 `sha`：别的会话的附件要重新上传到这个会话。
- Agent 发回来的文件附在它那条回答上，下载接口和人传的一样。

### 4.4 Agent 反问

Agent 拿不准时停下来问（`ask_user_question`），这一轮一直占着，等到有回答才继续。

```mermaid
sequenceDiagram
    autonumber
    participant B as 业务系统
    participant M as Matrix
    participant A as Agent
    B->>M: POST /api/conversations/{conv_id}/messages {text: "帮我报上周的差旅"}
    M-->>B: 200 消息（seq）
    B->>M: GET /api/events?conversation={conv_id}&since={seq}&until=idle
    A->>M: ask_user_question（哪一次出差？选项：北京 / 上海）
    M-->>B: run.progress（step: kind = tool，tool = ask_user_question，call_id = c1，status = running）
    M-->>B: question.updated（status = pending，target_user_id = 会话主人，context_id 同上，reply_to = [这条消息]）
    Note over B: 给用户看问题与选项
    alt 按选项回答
        B->>M: POST /api/questions/{question_id} {answers: [{id, selected: ["上海"]}]}
        M-->>B: 200 提问对象（status = answered）
    else 直接回复一条消息
        B->>M: POST /api/conversations/{conv_id}/messages {text: "上海那次"}
        M-->>B: 200 消息（answers = question_id）
    end
    M->>A: 那次工具调用拿到回答，继续这一轮
    M-->>B: question.updated（status = answered）
    M-->>B: run.progress（step: kind = result，call_id = c1，status = completed）
    A->>M: 最终回答
    M-->>B: message.added（role = agent）
    M-->>B: conversation.updated（status = idle），关流
```

- 等回答期间会话状态一直是 `thinking`，`until=idle` 不会关流。
- 怎么把问题卡片和过程里的那一步对上：过程里 `ask_user_question` 那一步（`step.kind == "tool"`）和它结束时的 `result` 一步 `call_id` 相同；
  提问对象没有 `call_id`（问题是提问插件直接交给网络的，拿不到调用 id），用 `context_id` 对：工具在等回答时那一轮停着，
  同一个 `context_id` 同时最多只有一个 `pending` 的提问。`reply_to` 告诉你它是哪个问题引出的。
- 另有 `tool.call`（`tool: "ask_user_question"`、同一个 `call_id`、`input` 里是原始的问题），同样推给看得到会话的人；业务系统用 `run.progress` 就够了。
- 项目会话里，会话主人的下一条消息就算回答，不再为它另排一轮。
- 不想回答：`POST /api/questions/{question_id} {decline: true}`，Agent 拿到“没有得到回答”，自己决定怎么继续。60 分钟没人答也作废。
- 委托里的执行方提问，先问委托方 Agent，委托方决定不了才转给人，转过来的提问同样出现在这个会话里。

### 4.5 Agent 委托给项目里的别的成员

```mermaid
sequenceDiagram
    autonumber
    participant B as 业务系统
    participant M as Matrix
    participant A as 默认 Agent
    participant C as 被委托的 Agent
    B->>M: POST /api/conversations/{conv_id}/messages {text}
    M-->>B: 200 消息（seq）
    B->>M: GET /api/events?conversation={conv_id}&since={seq}&until=idle
    A->>M: delegate(合同审核, ...)
    M-->>B: run.progress（step: delegate，brief = 合同审核）
    A->>M: 这一轮结束：“已交给合同审核，等结果”
    M-->>B: message.added（role = agent，第 1 条）
    M-->>B: conversation.updated（status = waiting）
    M->>C: 执行委托
    C->>M: 交付
    M->>A: 收件箱唤醒，验收
    M-->>B: conversation.updated（status = thinking）
    A->>M: 汇总回答
    M-->>B: message.added（role = agent，第 2 条）
    M-->>B: conversation.updated（status = idle），关流
```

- 一个问题可能收到几条回答：以 `idle` 为准，不要收到第一条 `message.added` 就当做完。
- 委托跟着会话走：会话主人看得到委托交代了什么、状态、执行方的交付全文、工具记录和实时过程。

### 4.6 打断与续接

```mermaid
sequenceDiagram
    autonumber
    participant O as 业务系统（替 @ 它的人）
    participant M as Matrix
    participant A as Agent
    Note over M,A: Agent 正在跑（running 里有它）
    O->>M: POST /api/conversations/{conv_id}/seats/{agent_id}/stop
    M-->>O: 200 {ok: true}
    M->>A: 终止这一轮
    M-->>O: message.added（role = system，“这一轮被终止”）
    M-->>O: conversation.updated（status = idle）
    O->>M: POST /api/conversations/{conv_id}/resume {agent_id, note}
    M-->>O: 200 {resumed: [agent_id]}
    M->>A: 同一个会话接着做（已完成的委托与知识都在）
```

- 终止、续接只有 @ 它的人能做：这一轮在回答谁的消息就是谁（委托交回后的汇总轮、续接的那一轮沿用原来的）。项目会话里交给 Agent 的都是会话主人的消息，所以他都能停、能续接；Agent 的所有者没 @ 它就不能。这一轮没有在回答任何人（定时等）时由所有者做。
- 一轮失败（出错、超时）后也停在那里（会话对象 `blocked: true`），用 `resume` 续接。

### 4.7 断线重连与对齐

```mermaid
sequenceDiagram
    autonumber
    participant B as 业务系统
    participant M as Matrix
    B->>M: GET /api/events?conversation={conv_id}&since=1042
    M-->>B: id: 1043 … id: 1050
    Note over B,M: 连接断了，手里最后一条是 1050
    B->>M: GET /api/events?conversation={conv_id}（请求头 Last-Event-ID: 1050）
    M-->>B: id: 1051 起补发
    Note over B,M: 服务重启过：序号从头计
    B->>M: GET /api/conversations/{conv_id}
    M-->>B: 200 会话详情（seq = 12）
    B->>M: GET /api/events?conversation={conv_id}&since=12
```

- 手里的序号比服务端当前的还大（服务重启过），服务端会从头补发；以会话详情对一次，用它的 `seq` 接着收。
- 浏览器的 `EventSource` 在服务端关流后会自动重连：用 `until=idle` 时，收到 `idle` 就调 `close()`。

### 4.8 归档与删除

```mermaid
sequenceDiagram
    autonumber
    participant B as 业务系统
    participant M as Matrix
    B->>M: PATCH /api/sessions/{conv_id} {archived: true}
    M-->>B: 200 会话对象（archived = true）
    Note over B: 归档后只读：发消息、传附件返回 409
    B->>M: DELETE /api/conversations/{conv_id}
    M-->>B: 200 {ok: true}
    M-->>B: 事件 conversation.deleted
```

- 有 Agent 在跑或还有进行中的委托时不能归档（409）。
- 空闲的项目会话和另开的私聊可直接删除，归档可选；恢复用 `PATCH {archived: false}`。
- 另开的私聊会话（5.13）也这样归档、删除；私聊主会话和群聊不能归档、删除，只能清空聊天记录。

### 4.10 和 Agent 私聊，另开会话

```mermaid
sequenceDiagram
    autonumber
    participant B as 业务系统
    participant M as Matrix
    B->>M: POST /api/conversations {agent_id}
    M-->>B: 200 主会话（primary = true；第一次调用时建）
    B->>M: POST /api/conversations {agent_id, new: true}
    M-->>B: 200 另开的会话（primary = false，title = "新会话"）
    B->>M: POST /api/conversations/{conv_id}/messages {text: "帮我看这份合同"}
    M-->>B: 200 消息（seq）
    Note over M: 标题按第一条消息自动起；记录、模型会话、工作目录与主会话分开
    M-->>B: 事件 conversation.updated（title = "帮我看这份合同"）
    B->>M: PATCH /api/sessions/{conv_id} {archived: true}
    B->>M: DELETE /api/conversations/{conv_id}
```

- 每个会话的聊天记录、模型上下文、工作目录都隔离；Agent 的长期记忆在它的私有目录里，所有会话共用：主会话里让它记下的，另开的会话里它读得到。
- 和助理的主会话就是 `GET /api/me` 的 `home_id`：定时、早报、IM 里的单聊都落在它上面，另开的会话不影响。

### 4.9 打字机效果（逐字输出）

```mermaid
sequenceDiagram
    autonumber
    participant B as 业务系统
    participant M as Matrix
    participant A as Agent
    B->>M: POST /api/conversations/{conv_id}/messages {text}
    M-->>B: 200 消息（seq）
    B->>M: GET /api/events?conversation={conv_id}&since={seq}&until=idle
    A->>M: 逐字输出
    M-->>B: message.delta（stream_id = st-1，offset = 0，text = "打车费"）
    M-->>B: message.delta（stream_id = st-1，offset = 3，text = "凭发票和"）
    Note over B: 按 stream_id 拼起来显示，offset 对不上就重取会话详情的 typing
    A->>M: 这一段说完
    M-->>B: message.delta（done = true）
    M-->>B: run.progress（step.kind = text：整段）
    M-->>B: message.added（role = agent，stream_id = st-1）
    Note over B: 用正式消息换掉打字中的那段
    M-->>B: conversation.updated（status = idle），关流
```

- `message.delta` 是**临时事件**：没有 `id:` 行、`seq` 是 `null`，不能补发；断线期间的丢了就丢了，以会话详情的 `typing`、之后的过程与回复为准。
- 一轮里 Agent 可能说好几段（中途的话、调工具、最后的回答），每段一个 `stream_id`。只有最后一段会成为回复，回复的 `stream_id` 指向它；前面几段说完后出现在过程里。
- 这一轮失败时，最后一条 `message.delta` 的 `discarded` 是 `true`：把打字中的那段去掉。
- 现在只有外部平台 Agent（平台推 `delta` 的）有逐字输出；dsh、Claude Code、Codex 只报整段，没有 `message.delta`，回复照常整条到。

## 五、接口详述

| 接口 | 用途 |
|---|---|
| [`POST /api/projects/{project_id}/sessions`](#51-post-apiprojectsproject_idsessions开会话) | 开会话 |
| [`GET /api/projects/{project_id}/sessions`](#52-get-apiprojectsproject_idsessions我在这个项目里的会话) | 我在这个项目里的会话 |
| [`PATCH /api/sessions/{conv_id}`](#53-patch-apisessionsconv_id改名归档换默认回答成员) | 改名、归档、换默认回答成员 |
| [`GET /api/conversations/{conv_id}`](#54-get-apiconversationsconv_id会话详情) | 会话详情 |
| [`DELETE /api/conversations/{conv_id}`](#55-delete-apiconversationsconv_id删除会话) | 删除会话 |
| [`POST /api/conversations/{conv_id}/messages`](#56-post-apiconversationsconv_idmessages发消息) | 发消息 |
| [`POST /api/conversations/{conv_id}/attachments`](#57-post-apiconversationsconv_idattachments上传附件) | 上传附件 |
| [`GET /api/conversations/{conv_id}/attachments/{sha}`](#58-get-apiconversationsconv_idattachmentssha下载附件) | 下载附件 |
| [`POST /api/questions/{question_id}`](#59-post-apiquestionsquestion_id回答-agent-的提问) | 回答 Agent 的提问 |
| [`POST /api/conversations/{conv_id}/seats/{agent_id}/stop`](#510-post-apiconversationsconv_idseatsagent_idstop终止这一轮) | 终止这一轮 |
| [`POST /api/conversations/{conv_id}/resume`](#511-post-apiconversationsconv_idresume续接) | 续接 |
| [`GET /api/events`](#512-get-apievents订阅事件) | 订阅事件 |
| [`POST /api/conversations`](#513-post-apiconversations打开私聊另开私聊会话取群聊) | 打开私聊、另开私聊会话、取群聊 |

每个接口都可能返回 401（没认出是谁）、404（路径里的 id 不存在或这个用户看不到）、422（字段不对），下面只列各自特有的错误。

### 5.1 `POST /api/projects/{project_id}/sessions`：开会话

**权限**：项目的主持人或参与者。

**请求体**（可以是 `{}`）

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `title` | string，≤120 | 否（`"新会话"`，第一条消息后自动起） | 标题 |
| `agent` | string，≤100 | 否 | 默认回答成员：项目里的一个 Agent，id 或名字。不给时依次取项目的 `default_agent_id` → 这个用户已在项目里的助理 → 没有 |
| `join` | string，≤100 | 否 | 先把自己的助理（给它的 id）带进项目，再让它当默认回答成员 |

**响应** 200：会话对象（2.1）。

```bash
curl -X POST $MATRIX/api/projects/prj-2ed74cc5/sessions $AUTH -H "Content-Type: application/json" \
  -d '{"title": "差旅报销"}'
```

```json
{"id": "conv-fdfe42ba", "kind": "session", "project_id": "prj-2ed74cc5", "agent_id": "agent-b5b043fe",
 "title": "差旅报销", "owner_id": "user-05730ea0", "status": "idle", "archived": false, "blocked": false, "resumable": [],
 "message_count": 0, "last_message": "", "seats": {}, "created_at": 1795677856.26, "updated_at": 1795677856.26}
```

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `… 不是项目「…」的成员` | `agent` 不在项目里 |
| 409 | `只能把你现在的助理带进项目` | `join` 给的不是这个用户的助理 |

### 5.2 `GET /api/projects/{project_id}/sessions`：我在这个项目里的会话

**权限**：项目的主持人或参与者；只返回**这个用户自己的**会话。

**请求体**：无。

**响应** 200：会话对象[]，含已归档的，最近变动的在前。

```bash
curl $MATRIX/api/projects/prj-2ed74cc5/sessions $AUTH
```

```json
[{"id": "conv-fdfe42ba", "kind": "session", "project_id": "prj-2ed74cc5", "agent_id": "agent-b5b043fe",
  "title": "出差的打车费怎么报", "status": "idle", "archived": false, "message_count": 2,
  "last_message": "打车费凭发票和行程单报销……", "updated_at": 1795677861.02}]
```

**错误**：只有通用错误。

### 5.3 `PATCH /api/sessions/{conv_id}`：改名、归档、换默认回答成员

**权限**：会话主人。另开的私聊会话（5.13）也用它，但只能改名、归档、恢复（`agent` 不能给）；私聊主会话、群聊不能改。

**请求体**：只给要改的字段。

| 字段 | 类型 | 说明 |
|---|---|---|
| `title` | string，≤120 | 改名 |
| `archived` | boolean | `true` 归档（只读）；`false` 恢复 |
| `agent` | string?，≤100 | 换默认回答成员（项目里的 Agent，id 或名字）；显式传 `null` = 不要默认成员。只影响之后没 @ 的消息 |

**响应** 200：改完的会话对象。

```bash
curl -X PATCH $MATRIX/api/sessions/conv-fdfe42ba $AUTH -H "Content-Type: application/json" \
  -d '{"agent": "审核员", "title": "打车费"}'
```

```json
{"id": "conv-fdfe42ba", "kind": "session", "agent_id": "agent-25b39643", "title": "打车费", "status": "idle", "archived": false}
```

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `只有项目会话和另开的私聊会话能改名、归档（私聊主会话随 Agent 存在）` | `conv_id` 是群聊或私聊主会话 |
| 409 | `私聊会话的对象不能换：要和别的 Agent 聊，开一个和它的私聊` | 另开的私聊会话带了 `agent` |
| 409 | `这个 Agent 已不能私聊，会话只读` | 恢复私聊会话时，Agent 已删除、不再对他开放或关了私聊 |
| 409 | `… 不是项目「…」的成员` | `agent` 不在项目里 |
| 409 | `会话进行中或还有进行中的委托，不能归档` | 有 Agent 在跑，或委托没回来 |
| 409 | `你已不在这个项目里，会话只读` | 已退出 / 被移出项目的人恢复会话、换默认成员 |

### 5.4 `GET /api/conversations/{conv_id}`：会话详情

**权限**：会话主人（被 @ 进来的别人的 Agent 的所有者看不到整个会话）。

**请求体**：无。

**响应** 200：会话详情（2.2）。

```bash
curl $MATRIX/api/conversations/conv-fdfe42ba $AUTH
```

```json
{"id": "conv-fdfe42ba", "kind": "session", "project_id": "prj-2ed74cc5", "agent_id": "agent-b5b043fe",
 "title": "出差的打车费怎么报", "status": "idle", "archived": false, "blocked": false, "resumable": [],
 "members": ["agent-b5b043fe", "agent-25b39643"], "running": [], "live": {}, "stoppable": [], "working_on": [],
 "questions": [], "tasks": [], "senders": {"user-05730ea0": "wang@corp.example"}, "seq": 1051,
 "messages": [
   {"id": "msg-0b850190", "role": "user", "text": "出差的打车费怎么报？", "user_id": "user-05730ea0",
    "agent_id": null, "mentions": ["agent-b5b043fe"], "attachments": [], "steps": [], "wake": [],
    "task_ids": [], "answers": null, "ts": 1795677856.27},
   {"id": "msg-4f84b8b6", "role": "agent", "text": "打车费凭发票和行程单报销……", "user_id": null,
    "agent_id": "agent-b5b043fe", "mentions": [], "attachments": [],
    "steps": [{"kind": "tool", "call_id": "call-1", "tool": "read_file", "brief": "project/制度/差旅.md",
               "status": "completed", "ts": 1795677858.4}],
    "wake": [], "task_ids": [], "answers": null, "ts": 1795677861.02}
 ]}
```

**错误**：只有通用错误。

### 5.5 `DELETE /api/conversations/{conv_id}`：删除会话

**权限**：会话主人；可直接删除空闲的项目会话、另开的私聊会话。

**请求体**：无。

**响应** 200：`{"ok": true}`；随后推 `conversation.deleted`。会话里的附件，以及它在服务器上的工作目录、各席位的 dsh 状态目录一并删掉
（会话里发起的委托有自己的目录与记录，不删；端侧 Agent 的目录在用户电脑上，不删；沙箱方式下执行面的目录在保留期后销毁）。

```bash
curl -X DELETE $MATRIX/api/conversations/conv-fdfe42ba $AUTH
```

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `主会话、在用的群聊和定时会话不能删除` | 对话类型不允许删除 |
| 409 | `会话进行中或还有进行中的委托，不能删除` | 等待空闲后再试 |

### 5.6 `POST /api/conversations/{conv_id}/messages`：发消息

**权限**：会话主人；会话没归档，他还在项目里。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `text` | string，≤8000 | 有附件时可以是 `""` | 正文；里面的 `@名字` 会被认成 @ 那个成员 |
| `mentions` | string[]，≤20 | 否（`[]`） | 明确交给哪些成员（Agent id），和正文里的 `@名字` 取并集 |
| `attachments` | object[]，≤10 | 否（`[]`） | 先上传得到的附件：`{sha, name, mime?}`，把上传接口的返回原样放进来即可 |

交给谁：正文里 @ 到的 + `mentions` 里的；都没有时交给会话的默认回答成员；也没有时消息只留在会话里，没人回答。
有提问在等这个用户回答时，这条消息就是回答（返回的 `answers` 是那个提问的 id），不再另排一轮。

**响应** 200：**立刻返回**这条消息，Agent 的回答是异步的。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 消息 id |
| `role` | string | `user` |
| `text` | string | 正文 |
| `mentions` | string[] | 实际交给了哪些 Agent；`[]` 而且 `answers` 是 `null` = 没人接（群聊里不 @ 地回答提问时 `mentions` 也是 `[]`，但回答照常会来） |
| `attachments` | 附件说明[] | |
| `ts` | number | 时间 |
| `answers` | string? | 这条消息是在回答哪个提问（有提问在等这个用户时）；`null` = 普通消息 |
| `seq` | integer | 发这条消息**之前**的事件序号：拿它当事件流的 `since`，这条消息引起的事件一条不漏 |

```bash
curl -X POST $MATRIX/api/conversations/conv-fdfe42ba/messages $AUTH -H "Content-Type: application/json" \
  -d '{"text": "@审核员 帮我看看这张发票", "attachments": [{"sha": "fc022288…e003", "name": "invoice.pdf", "mime": "application/pdf"}]}'
```

```json
{"id": "msg-7d1c3a90", "role": "user", "text": "@审核员 帮我看看这张发票", "mentions": ["agent-25b39643"],
 "attachments": [{"sha": "fc022288…e003", "name": "invoice.pdf", "size": 48213, "mime": "application/pdf"}],
 "ts": 1795678002.11, "answers": null, "seq": 1060}
```

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `消息不能为空` | `text` 是空白，也没有附件 |
| 409 | `… 不是项目「…」的成员` | `mentions` 里有不是项目成员的 id |
| 409 | `这个对话已归档（…），只读` | 会话已归档 |
| 409 | `你已不在这个项目里，会话只读` | 用户已退出或被移出项目 |
| 409 | `附件 … 不存在：先上传到这个对话` | `attachments` 里的 `sha` 没在这个会话上传过 |
| 422 | | `text` 超过 8000、`mentions` 超过 20、`attachments` 超过 10 |

### 5.7 `POST /api/conversations/{conv_id}/attachments`：上传附件

**权限**：会话主人；会话没归档。

**查询参数**

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `name` | string，1–200 | 是 | 文件名（URL 编码） |

**请求头**：`Content-Type` 写文件类型（如 `application/pdf`），记成附件的 `mime`。

**请求体**：文件内容本身（不是 JSON，也不是 multipart），≤20 MB。

**响应** 200：附件说明（2.4）。同样的内容再传一次得到同一个 `sha`。

```bash
curl -X POST "$MATRIX/api/conversations/conv-fdfe42ba/attachments?name=invoice.pdf" $AUTH \
  -H "Content-Type: application/pdf" --data-binary @invoice.pdf
```

```json
{"sha": "fc022288f3e49d09353987de1c32fc1427bd2a8b3657a340e86efb8e34efe003",
 "name": "invoice.pdf", "size": 48213, "mime": "application/pdf"}
```

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 413 | `附件超过上限 20 MB` | |
| 409 | `这个对话已归档，只读` | |
| 409 | `全站存储已满（…）：请管理员清理或调高上限`，或用户自己的配额满了 | 超出存储配额 |

### 5.8 `GET /api/conversations/{conv_id}/attachments/{sha}`：下载附件

**权限**：会话主人。人传的、Agent 发回来的都从这里取（`sha` 来自消息的 `attachments`）。

**请求体**：无。

**响应** 200：文件内容；`Content-Type` 是附件的 `mime`，`Content-Disposition: attachment; filename="…"`。

```bash
curl -o 报销单.xlsx $MATRIX/api/conversations/conv-fdfe42ba/attachments/9b1e…77aa $AUTH
```

**错误**：404（这个会话里没有这个附件）。

### 5.9 `POST /api/questions/{question_id}`：回答 Agent 的提问

**权限**：提问交给的那个人（提问对象的 `target_user_id`）；别人是 404。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `answers` | object[]，≤20 | 否（`[]`） | 每个问题一项，见下 |
| `decline` | boolean | 否（`false`） | `true` = 不回答：Agent 拿到“没有得到回答”，自己决定怎么继续 |
| `note` | string，≤500 | 否 | 不回答时的说明 |

`answers` 的每一项：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string，≤64 | 是 | 问题 id（`items[].id`） |
| `selected` | string[]，≤20 | 否 | 选中的选项（`items[].options[].label`） |
| `custom` | string，≤4000 | 否 | 自己写的回答 |

**响应** 200：提问对象（2.6），`status` 变成 `answered` 或 `cancelled`。

```bash
curl -X POST $MATRIX/api/questions/q-3a91 $AUTH -H "Content-Type: application/json" \
  -d '{"answers": [{"id": "trip", "selected": ["上海"]}]}'
```

```json
{"id": "q-3a91", "agent_id": "agent-b5b043fe", "agent_name": "报销助手", "conversation_id": "conv-fdfe42ba",
 "target_user_id": "user-05730ea0", "status": "answered",
 "items": [{"id": "trip", "question": "报哪一次出差？", "options": [{"label": "北京"}, {"label": "上海"}], "multi_select": false}],
 "answers": [{"id": "trip", "selected": ["上海"]}], "created_at": 1795678100.5}
```

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `这个问题已经回答过了` | |
| 409 | `这个问题已经作废了` | 超时、那一轮已结束、已选不回答 |

### 5.10 `POST /api/conversations/{conv_id}/seats/{agent_id}/stop`：终止这一轮

**权限**：@ 它的人，也就是这一轮在回答谁的消息（没有在回答任何人时是 Agent 的所有者）。详情的 `stoppable` 列出这个用户能停的。

**请求体**：无。

**响应** 200：`{"ok": true}`。这一轮尽快结束；会话里多一条 `role: system` 消息（看得到会话的人都看得到）；会话保留，之后可以续接。

```bash
curl -X POST $MATRIX/api/conversations/conv-fdfe42ba/seats/agent-b5b043fe/stop $AUTH
```

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `只有 @ 它的人能终止这一轮` | 这个用户没有 @ 它（问的人已经离开项目时退回到 Agent 的所有者） |
| 409 | `这一轮已经结束，没有在运行` | 它这时没在跑 |

### 5.11 `POST /api/conversations/{conv_id}/resume`：续接

一轮失败或被终止后，同一个会话接着做；已完成的委托与知识都还在。

**权限**：@ 它的人（同终止）。详情的 `resumable` 列出这个用户能续接的。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agent_id` | string? | 否（`null`：这个会话里这个用户能续接的全部） | 只续接这个 Agent |
| `note` | string，≤2000 | 否 | 给 Agent 的补充说明，随续接送给它 |

**响应** 200：`{"resumed": [Agent id]}`：续接了哪些。

```bash
curl -X POST $MATRIX/api/conversations/conv-fdfe42ba/resume $AUTH -H "Content-Type: application/json" \
  -d '{"agent_id": "agent-b5b043fe", "note": "发票在附件里，重新看一下"}'
```

```json
{"resumed": ["agent-b5b043fe"]}
```

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `对话没有中断，不需要继续` | 没有失败的 Agent，或失败的不是这个用户能续接的 |

### 5.12 `GET /api/events`：订阅事件

**权限**：任何已认出的用户；只推这个用户看得到的事件。

**查询参数**

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `since` | integer | 否（`0`：从服务还留着的最早一条补起） | 从这个序号之后推。取发消息、会话详情、`GET /api/network` 返回的 `seq`；断线重连时填最后收到的那条**正式事件**的 `seq` |
| `conversation` | string，可以给多个，≤20 | 否（不给 = 这个用户的全部事件） | 只推这些会话的事件：消息、状态、会话里 Agent 的过程与逐字输出、这些会话发出的委托与提问 |
| `until` | `idle` | 否 | 只能和**一个** `conversation` 一起用：这个会话做完（回到 `idle`）或被删时，推完那条就关流 |

**请求头**：标准的 `Last-Event-ID`（断线重连时带最后收到的 `id`），有它时优先于 `since`。

**响应** 200：`text/event-stream`，第一行 `retry: 2000`，之后一条一条推（格式见 2.7）；这条连接 15 秒没推东西时发一行 `: keepalive`。事件分两种：

| | 正式事件 | 临时事件（`message.delta`） |
|---|---|---|
| `seq` | 整数，全站递增 | `null` |
| SSE 的 `id:` 行 | 有 | 没有 |
| 断线重连能不能补 | 能 | 不能：只推连上之后的 |

续接点只记正式事件的 `seq`，遇到 `seq` 为 `null` 的跳过。

`until=idle` 怎么判断做完：以 `since` 那一刻的状态为准。那时会话在忙，下一个 `idle` 就关；那时空闲，要先见到它忙（`thinking` / `waiting`）再回到 `idle` 才关。
连上之前已经做完的，补推完就关。`status` 是推送那一刻重算的，`working_on` 不空时一定不是 `idle`。

```bash
curl -N "$MATRIX/api/events?conversation=conv-fdfe42ba&since=1060&until=idle" $AUTH
```

```
retry: 2000

id: 1061
data: {"seq": 1061, "type": "conversation.updated", "ts": 1795678002.2, "data": {"conversation": {"id": "conv-fdfe42ba", "status": "thinking", ...}}}

id: 1063
data: {"seq": 1063, "type": "run.progress", "ts": 1795678004.9, "data": {"context": "seat", "context_id": "conv-fdfe42ba/agent-25b39643", "agent_id": "agent-25b39643", "conversation_id": "conv-fdfe42ba", "step": {"kind": "tool", "call_id": "call-1", "tool": "read_file", "brief": "attachments/invoice.pdf", "status": "running", "ts": 1795678004.9}}}

data: {"seq": null, "type": "message.delta", "ts": 1795678010.8, "data": {"context": "seat", "context_id": "conv-fdfe42ba/agent-25b39643", "agent_id": "agent-25b39643", "conversation_id": "conv-fdfe42ba", "stream_id": "st-7c1a90e2", "offset": 0, "text": "发票抬头", "done": false, "discarded": false}}

data: {"seq": null, "type": "message.delta", "ts": 1795678011.2, "data": {"context": "seat", "context_id": "conv-fdfe42ba/agent-25b39643", "agent_id": "agent-25b39643", "conversation_id": "conv-fdfe42ba", "stream_id": "st-7c1a90e2", "offset": 4, "text": "不对……", "done": true, "discarded": false}}

id: 1068
data: {"seq": 1068, "type": "message.added", "ts": 1795678011.3, "data": {"conversation_id": "conv-fdfe42ba", "message": {"id": "msg-91f0", "role": "agent", "text": "发票抬头不对……", "stream_id": "st-7c1a90e2", ...}}}

id: 1069
data: {"seq": 1069, "type": "conversation.updated", "ts": 1795678011.3, "data": {"conversation": {"id": "conv-fdfe42ba", "status": "idle", ...}}}
```

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 404 | `unknown conversation …` | `conversation` 里有看不到的会话 |
| 422 | `until=idle 要和一个 conversation 一起用` | 带了 `until` 却没带或带了几个 `conversation` |
| 422 | | `until` 不是 `idle`；`conversation` 超过 20 个 |

注意：
- 不带 `since` 会从头补发（按会话过滤也一样，补的是这个会话的历史）。
- `conversation.updated` 里的会话对象是推送那一刻的样子（补发的旧事件也是）；整个会话做完靠 `until=idle` 关流，某个问题做完看 `finished`。
- 发消息返回的 `mentions` 是 `[]` **而且** `answers` 是 `null` 时没人接，等不到 `idle`。
- 服务重启后序号从头计：手里的比服务端当前的还大时会从头补发，以会话详情的 `seq` 对齐。
- `message.delta` 只有逐字输出的 Agent（现在是外部平台 Agent）才有；没有的照常只收到整条回答。打字机的用法见 4.9。
- 浏览器的 `EventSource` 在服务端关流后会自己重连：收到 `idle` 那条就调 `close()`。

### 5.13 `POST /api/conversations`：打开私聊、另开私聊会话、取群聊

**权限**：
- 私聊：这个用户能私聊的 Agent，即他自己维护的（所有者或维护人）和公共 Agent。别人的个人 Agent 不能私聊，只能在共享项目里协作。
- 群聊：项目里的人。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agent_id` | string | 和 `project_id` 二选一 | 和哪个 Agent 私聊 |
| `new` | boolean | 否（`false`） | 只对 `agent_id` 有效。`false`：返回这个（用户, Agent）的**主会话**，没有就建，重复调返回同一个；`true`：另开一个私聊会话（还没有主会话时先建好主会话，再另开）；已经有一个还没发过消息、没归档的另开会话时返回那一个，不新建 |
| `title` | string，≤120 | 否 | 只对另开的私聊会话有效：标题（返回已有的空会话时也改成它）；不给时先是 `"新会话"`，发第一条消息后按内容自动起。主会话的标题是 Agent 的名字 |
| `project_id` | string | 和 `agent_id` 二选一 | 返回这个项目的群聊（每个项目一个） |

**主会话与另开的会话**

| | 主会话（`primary: true`） | 另开的会话（`primary: false`） |
|---|---|---|
| 有几个 | 每个（用户, Agent）一个 | 任意多个 |
| 聊天记录、模型会话、工作目录 | 各自独立 | 各自独立 |
| Agent 的长期记忆（私有目录） | 共用 | 共用 |
| 和助理的：`GET /api/me` 的 `home_id`、定时、早报、IM 里的单聊 | 落在这里 | 不落在这里（照样是助理对话：看得到各项目的进展、能起草；回复、起草不推到 IM） |
| 改名、归档、删除 | 不能（可以清空聊天记录） | 能（5.3、5.5） |

**响应** 200：会话对象（2.1）：私聊是 `kind: "dm"`、`project_id: null`、`agent_id` 是对方；群聊是 `kind: "project"`。

```bash
curl -X POST $MATRIX/api/conversations $AUTH -H "Content-Type: application/json" \
  -d '{"agent_id": "agent-b5b043fe", "new": true}'
```

```json
{"id": "conv-7a10c2d4", "kind": "dm", "project_id": null, "agent_id": "agent-b5b043fe", "primary": false,
 "title": "新会话", "owner_id": "user-05730ea0", "status": "idle", "archived": false, "blocked": false, "resumable": [],
 "message_count": 0, "last_message": "", "seats": {}, "created_at": 1795680012.4, "updated_at": 1795680012.4}
```

列出已有的私聊会话：`GET /api/network` 的 `conversations` 里筛 `kind == "dm"`，按 `agent_id` 分组，`primary` 区分主会话。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 404 | `unknown agent …` | 看不到这个 Agent，或它是别人的个人 Agent |
| 409 | `… 未开放私聊` | Agent 关了私聊（`chat_enabled: false`）：还没有主会话时建不了，`new: true` 开不了新会话；已有的主会话照样返回（能看记录，发消息时报 `… 未开放直接对话`） |
| 409 | `群聊需要 project_id，私聊需要 agent_id` | 两个都没给 |
