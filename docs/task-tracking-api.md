# 任务全览接口：人交给 Agent 的任务、Agent 之间的委托与各自的进展

给想在自己系统里做“任务全览”的后端开发者：一个人交给 Agent 的任务现在怎样了，
Agent 又把哪些子任务委托给了谁，每个 Agent 说了什么、调了哪些工具、做到哪一步。
本文按追踪顺序写：从看板找到任务，到任务详情、对话、委托树、每个委托的详情与产物，再到实时更新和操作。

鉴权、通用约定（id、时间、错误格式）同 [conversation-api.md](conversation-api.md) 第一节：业务系统的后端替某个用户调，
请求头 `X-Matrix-Key` + `X-Matrix-User` + `X-Matrix-User-Email`（下文示例里的 `$AUTH`）。

## 一、概念与关系

| 概念 | id | 是什么 |
|---|---|---|
| 用户任务（request） | `req-…` | 人交代给 Agent、有交付目标的事。Agent 判断一条消息是任务时登记，看板上一张卡就是一个 |
| 对话 | `conv-…` | 任务在哪里下发：项目群聊、项目会话、私聊 |
| 席位 | `<conv_id>/<agent_id>` | 一个 Agent 在一个对话里的执行上下文：接任务的 Agent 在这里想、调工具、回答 |
| 委托（task） | `task-…` | Agent 交给另一个 Agent 的子任务；可以再往下委托，形成一棵树 |

```mermaid
flowchart TD
    U[人发的消息 msg-…] -->|Agent 判断是任务，登记| R[用户任务 req-…]
    U -->|交给| S[接任务的 Agent 的席位<br/>回答 · 过程 steps]
    S -->|回答消息 reply_to 指回这条消息| U
    R -->|task_ids| T1
    S -->|delegate| T1[委托 task-A<br/>parent_task_id = null]
    S -->|delegate| T2[委托 task-B]
    T1 -->|再委托| T3[委托 task-C<br/>parent_task_id = task-A]
    T1 -.交付 result / 工具记录 evidence.-> S
    T3 -.交付.-> T1
```

- 用户任务记着下发它的消息（`message_id`）和挂的委托（`task_ids`）。
- 接任务的 Agent 在对话里的回答，`reply_to` 指回那条消息，`task_ids` 是它这一轮直接发起的委托（树根）。
- 每个委托记着上一级（`parent_task_id`）、委托方与执行方（`delegator_id` / `delegatee_id`）。

### 谁看得到什么

| 内容 | 谁看得到 |
|---|---|
| 用户任务（看板卡片、详情） | 下发的人，以及接任务的 Agent 的所有者（同时还要看得到那个对话） |
| 对话里的消息与回答 | 看得到这个对话的人：群聊是项目的全部参与者，项目会话只有开会话的人 |
| 席位里 Agent 的过程（`steps`、实时过程、逐字输出） | 看得到这个对话的人 |
| 委托（摘要、详情、交付、工具记录、产物、实时过程） | 跟着委托所在的对话（委托链起点的对话）走：看得到这个对话的人都看得到；此外委托两端 Agent 的所有者 |
| 工作目录、失败说明 | 看得到这个对话的人 |
| 终止、续接 | 只有 @ 它的人：这一轮（或这个委托）在回答谁的消息就是谁；没有在回答任何人时退回到所有者 |
| 外溢申请（端侧写工作目录以外） | 只有 Agent 的所有者 |
| 带原始工具参数等运行细节（`tool.call`、`runtime.invoke` 等事件） | 跟着对话（委托）走：看得到的人都收得到；执行方读过某人不该看的资料时，那个人收不到（不变量 22） |

所以在群聊、项目会话里，看得到对话的人拿到的是整棵委托树。

## 二、追踪顺序

```mermaid
sequenceDiagram
    autonumber
    participant B as 业务系统
    participant M as Matrix
    B->>M: GET /api/board
    M-->>B: 用户任务卡片（id、status、task_ids、conversation_id、message_id）
    B->>M: GET /api/requests/{request_id}
    M-->>B: 任务详情：下发的原话 + 挂的委托摘要
    B->>M: GET /api/conversations/{conv_id}
    M-->>B: 对话：消息（回答、reply_to、task_ids、steps）+ 全部委托摘要 + 正在跑的过程 + seq
    Note over B: 按 parent_task_id 把委托拼成树
    loop 每个委托
        B->>M: GET /api/tasks/{task_id}
        M-->>B: 委托详情：交代了什么、交付全文、工具记录 evidence、实时过程 live
        B->>M: GET /api/tasks/{task_id}/files（要看产物时）
        M-->>B: 工作目录里的产物清单
    end
    B->>M: GET /api/events?conversation={conversation_id}&since={seq}
    M-->>B: request.updated / task.created / task.updated / message.added / run.progress …
    Note over B: 按事件更新全览；需要时验收、退回、取消、终止、续接
```

| 步骤 | 接口 | 拿到什么 |
|---|---|---|
| 1. 找到任务 | `GET /api/board` | 这个用户看得到的全部用户任务，和“待我处理” |
| 2. 任务详情 | `GET /api/requests/{request_id}` | 下发的原话、挂的委托摘要 |
| 3. 对话 | `GET /api/conversations/{conv_id}` | 接任务的 Agent 的回答与过程、对话里全部委托、正在跑的过程 |
| 4. 委托详情 | `GET /api/tasks/{task_id}` | 委托交代了什么、交付全文、执行方的工具记录、正在跑的过程 |
| 5. 产物 | `GET /api/tasks/{task_id}/files`、`…/files/{path}` | 执行方工作目录里的文件 |
| 6. 实时 | `GET /api/events` | 状态、回答、过程的变化 |
| 7. 操作 | `POST …/review`、`…/cancel`、`PUT …/project`、`POST /api/tasks/{id}/stop`、`…/retry` | 验收、退回、取消、归项目、终止、续接 |

## 三、对象字段

### 3.1 用户任务卡片

看板、任务详情、`request.updated` 事件里都是这个形状。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 用户任务 id（`req-…`） |
| `title` | string | 任务标题（Agent 登记时起的） |
| `expected_outcome` | string | 交付目标 |
| `status` | string | `in_progress` 进行中 / `in_review` 已交付、等下发的人验收 / `completed` 已验收 / `cancelled` 已取消 |
| `summary` | string | 交付时 Agent 写的摘要；没交付是 `""` |
| `agent_id` / `agent_name` | string | 接任务的 Agent |
| `requester_id` / `requester` | string | 下发的人（id / 邮箱） |
| `conversation_id` | string | 在哪个对话下发的 |
| `conversation_title` / `conversation_kind` | string | 对话标题、类型（`project` 群聊 / `session` 项目会话 / `dm` 私聊） |
| `message_id` | string | 下发它的那条消息 |
| `reply_to` | string[] | 和这张卡有关的用户消息：`message_id`，加上之后动过它的那几轮（交付、在对话里代验收 / 代退回）在回答的消息，按先后、只增不减；看板上的操作不加。和事件、消息的 `reply_to` 同一个口径，只盯某一条用户消息的 `reply_to` 也收得到这张卡的变化。看不到所在对话的人拿到的卡片没有这个字段 |
| `project_id` / `project_name` | string? | 所在项目；私聊里的任务可以没有 |
| `task_ids` | string[] | 这个任务下挂的委托：**只含这个用户看得到的**（委托所在对话里的人、委托两端的所有者） |
| `delegations` | integer | `task_ids` 的个数 |
| `revisions` | integer | 被退回修改的次数 |
| `feedback` | string | 最近一次退回时写的修改意见 |
| `reviewed_by` | string? | 验收人的用户 id（下发的人）；在对话里明确验收、由 Agent 代办时另记 `accepted_by_message_id` |
| `accepted_by_message_id` / `reopened_by_message_id` | string? | 在对话里验收 / 退回时依据的那条消息 |
| `created_at` / `delivered_at` / `finished_at` | number? | 登记、交付、结束的时间 |

### 3.2 委托摘要

对话详情的 `tasks`、任务详情的 `tasks`、事件 `task.created` / `task.updated` 里是这个形状。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 委托 id（`task-…`） |
| `conversation_id` | string | 委托链起点的对话 |
| `project_id` | string | 所在项目 |
| `delegator_id` / `delegatee_id` | string | 委托方 / 执行方 Agent |
| `delegator_name` / `delegatee_name` | string? | 委托方 / 执行方 Agent 的名字（Agent 已删除时是 id） |
| `reply_to` | string[] | 只在 `task.*` 事件和委托详情里：委托链起点上那一轮在回答哪些用户消息（同回答的 `reply_to`）；看不到那个对话的人（如执行方的所有者看不到发起它的项目会话）没有这个字段 |
| `parent_task_id` | string? | 上一级委托；`null` = 直接从对话里发起 |
| `depth` | integer | 第几层（从对话直接发起的是 1） |
| `delegation` | object | 交代了什么：`{mission, expected_outcome, authority, constraints, share}` |
| `status` | string | `running` 在做（或在等它自己再委托的） / `waiting` 等端侧上线 / `in_review` 已交付、等委托方验收 / `completed` 已接受 / `failed` 失败（可续接） / `rejected` 授权阶段就被拒（不在项目、成环、太深等） |
| `summary` | string? | 交付的第一行（≤200） |
| `error` | string? | 失败原因 |
| `granted_authority` / `denied_authority` | string[] | 实际给了 / 没给的权限 |
| `narrowed` | object | 被收窄的权限与原因 |
| `effective_constraints` | string[] | 沿委托链累加下来的约束 |
| `violations` | string[] | 越权调用的记录 |
| `notes` | string[] | 执行方等它自己的子委托时说的中间话（不算交付） |
| `revisions` | integer | 被委托方退回修改的次数 |
| `retries` | integer | 失败后被续接的次数 |
| `auto_accepted` | boolean | 委托方没有明确验收、送达那一轮结束后自动接受 |
| `owners` | string[] | 委托两端 Agent 的所有者（看得到委托的还有所在对话里的人） |
| `attachments` | 附件说明[] | 委托方转交给执行方的对话附件 |
| `created_at` / `delivered_at` / `finished_at` | number? | 时间 |

摘要里还有几个给网页、网络自己用的字段（会话 id、推送指纹、`goal` 等），忽略即可。

### 3.3 委托详情

`GET /api/tasks/{task_id}` 在委托摘要之上多这些：

| 字段 | 类型 | 说明 |
|---|---|---|
| `result` | object? | 交付：`{summary, report, knowledge_key, sent_files?, files, files_dir, files_note?}`。`report` 是交付全文；`files` 是拷给委托方的产物（`[{path, size, updated_at}]`） |
| `evidence` | object[] | **执行方的工具调用记录**：`{tool, input（前 300 字符）, status}`，每轮累加，做完也留着 |
| `prompt` | string | 网络交给执行方的那段委托提示词 |
| `inbox` | object[] | 还没送到执行方的通知（委托方的修改意见等） |
| `live` | 过程条目[] | 正在跑时这一轮到目前为止的过程（同消息的 `steps`）；不在跑时为 `[]` |
| `stoppable` | boolean | 这个用户现在能不能终止它：它正在跑，且他是 @ 它的人（委托链起点上问的人） |
| `retryable` | boolean | 这个用户能不能续接它：它失败了，且他是 @ 它的人 |

### 3.4 过程条目

回答消息的 `steps`、委托详情的 `live`、事件 `run.progress` 的 `step`：

| `kind` | 字段 | 说明 |
|---|---|---|
| `text` | `text`（≤2000）、`ts` | 中途说的话 |
| `tool` | `call_id`、`tool`、`brief`（≤120）、`status`、`ts` | 调了哪个工具，`brief` 是一行输入摘要；`status` 是 `running` / `completed` / `failed` |
| `result` | `call_id`、`status` | 只出现在 `run.progress` 里：那次调用结束，按 `call_id` 更新上一条的状态 |

过程里没有工具的输出、没有模型的思考。工具名带前缀时去掉前缀看：`mcp__matrix_net__delegate` 就是委托。

## 四、接口详述

每个接口都可能返回 401（没认出是谁）、404（id 不存在或这个用户看不到，`detail` 以 `unknown ` 开头）、422（字段不对），下面只列各自特有的。

### 4.1 `GET /api/board`：看板

**权限**：任何用户；只返回他看得到的。

**入参**：无。

**出参** 200：

| 字段 | 类型 | 说明 |
|---|---|---|
| `requests` | 用户任务卡片[] | 他看得到的全部用户任务，新的在前 |
| `ledger` | object | `{Agent id: [正在做的事]}`：他的每个 Agent 这一刻在哪些对话、委托里跑。每项 `{context_id, kind: seat / task, conversation_id, project_id, user, since, what, for_agent?}` |
| `questions` | 提问对象[] | 等他回答的 Agent 提问 |
| `approvals` | object[] | 等他决定的审批（端侧外溢、连接器写操作） |
| `proposals` | object[] | 等他审核的提议 |
| `held` | object[] | 等他确认的回复 / 交付（用到了别处的资料） |
| `invitations` | object[] | 等他接受的项目邀请 |
| `drafts` | object[] | 他的助理起草、等他发出的消息 |
| `suggestions` | object[] | 别人对他主持的项目纲要提的建议 |

```bash
curl $MATRIX/api/board $AUTH
```

```json
{"requests": [
   {"id": "req-81c2", "title": "核对报销合同", "expected_outcome": "合同里付款与违约条款是否合规的结论",
    "status": "in_progress", "summary": "", "agent_id": "agent-b5b043fe", "agent_name": "报销助手",
    "requester_id": "user-05730ea0", "requester": "li@corp.example",
    "conversation_id": "conv-fdfe42ba", "conversation_title": "合同审核", "conversation_kind": "session",
    "message_id": "msg-0b850190", "reply_to": ["msg-0b850190"], "project_id": "prj-2ed74cc5", "project_name": "报销咨询",
    "task_ids": ["task-5e21", "task-6f02"], "delegations": 2, "revisions": 0, "feedback": "",
    "reviewed_by": null, "accepted_by_message_id": null, "reopened_by_message_id": null,
    "created_at": 1795678000.1, "delivered_at": null, "finished_at": null}],
 "ledger": {"agent-b5b043fe": [
   {"context_id": "conv-fdfe42ba/agent-b5b043fe", "kind": "seat", "conversation_id": "conv-fdfe42ba",
    "project_id": "prj-2ed74cc5", "user": "li@corp.example", "since": 1795678040.2, "what": "项目会话「合同审核」"}]},
 "questions": [], "approvals": [], "proposals": [], "held": [], "invitations": [], "drafts": [], "suggestions": []}
```

**错误**：只有通用错误。

### 4.2 `GET /api/requests/{request_id}`：任务详情

**权限**：下发的人，或接任务的 Agent 的所有者。

**入参**

| 参数 | 位置 | 类型 | 必填 | 说明 |
|---|---|---|---|---|
| `request_id` | 路径 | string | 是 | 用户任务 id |

**出参** 200：用户任务卡片（3.1），另有：

| 字段 | 类型 | 说明 |
|---|---|---|
| `message` | string | 下发它的那条消息的原文 |
| `tasks` | 委托摘要[] | `task_ids` 对应的委托（只含这个用户看得到的） |

```bash
curl $MATRIX/api/requests/req-81c2 $AUTH
```

```json
{"id": "req-81c2", "title": "核对报销合同", "status": "in_progress", "agent_id": "agent-b5b043fe",
 "conversation_id": "conv-fdfe42ba", "message_id": "msg-0b850190", "reply_to": ["msg-0b850190"], "task_ids": ["task-5e21", "task-6f02"],
 "delegations": 2, "message": "帮我核对一下这份报销合同，重点看付款和违约条款",
 "tasks": [
   {"id": "task-5e21", "parent_task_id": null, "depth": 1, "delegator_id": "agent-b5b043fe",
    "delegatee_id": "agent-25b39643", "status": "in_review", "summary": "付款条款没有问题，违约金偏高",
    "delegation": {"mission": "核对合同付款与违约条款", "expected_outcome": "逐条结论",
                   "authority": [], "constraints": [], "share": []},
    "conversation_id": "conv-fdfe42ba", "project_id": "prj-2ed74cc5", "revisions": 0, "retries": 0,
    "created_at": 1795678010.0, "delivered_at": 1795678090.4, "finished_at": null},
   {"id": "task-6f02", "parent_task_id": null, "depth": 1, "delegator_id": "agent-b5b043fe",
    "delegatee_id": "agent-7a10c3d2", "status": "running", "summary": null,
    "delegation": {"mission": "查这张发票的入账状态", "expected_outcome": "入账与否与时间",
                   "authority": [], "constraints": [], "share": []},
    "conversation_id": "conv-fdfe42ba", "project_id": "prj-2ed74cc5", "created_at": 1795678012.3}]}
```

**错误**：只有通用错误。

### 4.3 `GET /api/conversations/{conv_id}`：对话（回答、过程、全部委托）

任务卡片的 `conversation_id`。这里拿接任务的 Agent 的回答与过程，以及**整个对话里的全部委托**（含往下再委托的）。

**权限**：看得到这个对话的人。

**入参**

| 参数 | 位置 | 类型 | 必填 | 说明 |
|---|---|---|---|---|
| `conv_id` | 路径 | string | 是 | 对话 id：任务卡片的 `conversation_id` |

**出参** 200：会话详情（完整字段见 [conversation-api.md](conversation-api.md) 2.2），任务全览用得到的是：

| 字段 | 类型 | 说明 |
|---|---|---|
| `messages` | 消息对象[] | `role: user` 是人的话；`role: agent` 是回答，看 `reply_to`（回答的是哪条消息）、`task_ids`（这一轮直接发起的委托）、`steps`（这一轮的过程：说了什么、调了哪些工具）、`wake`（为什么醒的，如“合同审核 交付了 task-5e21”）；`role: event` 是任务接下、完成、验收、退回、取消的记录（如“报销助手 接下了「核对报销合同」”） |
| `tasks` | 委托摘要[] | 这个对话里的全部委托（这个用户看得到的），按创建时间排；按 `parent_task_id` 拼树 |
| `requests` | 用户任务卡片[] | 这个对话里登记的用户任务 |
| `running` | string[] | 这一刻在跑的 Agent |
| `live` | object | `{Agent id: 过程条目[]}`：在跑的 Agent 这一轮到目前为止的过程 |
| `status` | string | `thinking` / `waiting`（还有委托没回来）/ `idle` |
| `seq` | integer | 这份快照对应的事件序号：订阅事件时当 `since` |

```bash
curl $MATRIX/api/conversations/conv-fdfe42ba $AUTH
```

```json
{"id": "conv-fdfe42ba", "kind": "session", "status": "waiting", "running": [], "live": {}, "seq": 2210,
 "messages": [
   {"id": "msg-0b850190", "role": "user", "text": "帮我核对一下这份报销合同，重点看付款和违约条款",
    "user_id": "user-05730ea0", "mentions": ["agent-b5b043fe"], "reply_to": [], "task_ids": [], "steps": []},
   {"id": "msg-2c4a", "role": "event", "agent_id": "agent-b5b043fe", "text": "报销助手 接下了「核对报销合同」"},
   {"id": "msg-3d91", "role": "agent", "agent_id": "agent-b5b043fe", "text": "已交给合同审核和财务系统，等结果",
    "reply_to": ["msg-0b850190"], "task_ids": ["task-5e21", "task-6f02"], "wake": [],
    "steps": [{"kind": "tool", "call_id": "call-1", "tool": "read_file", "brief": "attachments/合同.pdf", "status": "completed"},
              {"kind": "tool", "call_id": "call-2", "tool": "mcp__matrix_net__delegate", "brief": "合同审核", "status": "completed"},
              {"kind": "tool", "call_id": "call-3", "tool": "mcp__matrix_net__delegate", "brief": "财务系统", "status": "completed"}]}],
 "tasks": [
   {"id": "task-5e21", "parent_task_id": null, "delegator_id": "agent-b5b043fe", "delegatee_id": "agent-25b39643", "status": "in_review"},
   {"id": "task-6f02", "parent_task_id": null, "delegator_id": "agent-b5b043fe", "delegatee_id": "agent-7a10c3d2", "status": "running"},
   {"id": "task-8b33", "parent_task_id": "task-5e21", "delegator_id": "agent-25b39643", "delegatee_id": "agent-9e41f0aa", "status": "completed"}],
 "requests": [{"id": "req-81c2", "status": "in_progress", "task_ids": ["task-5e21", "task-6f02"]}]}
```

**错误**：只有通用错误。

### 4.4 `GET /api/tasks/{task_id}`：委托详情

每个委托做了什么：交代、交付全文、执行方调了哪些工具、正在做到哪。

**权限**：看得到委托所在对话的人，以及委托两端 Agent 的所有者。

**入参**

| 参数 | 位置 | 类型 | 必填 | 说明 |
|---|---|---|---|---|
| `task_id` | 路径 | string | 是 | 委托 id |

**出参** 200：委托详情（3.2 + 3.3）。

```bash
curl $MATRIX/api/tasks/task-5e21 $AUTH
```

```json
{"id": "task-5e21", "conversation_id": "conv-fdfe42ba", "project_id": "prj-2ed74cc5",
 "delegator_id": "agent-b5b043fe", "delegator_name": "报销助手", "delegatee_id": "agent-25b39643", "delegatee_name": "合同审核",
 "reply_to": ["msg-0b850190"], "parent_task_id": null, "depth": 1,
 "delegation": {"mission": "核对合同付款与违约条款", "expected_outcome": "逐条结论",
                "authority": [], "constraints": ["不要联系对方公司"], "share": []},
 "status": "in_review", "summary": "付款条款没有问题，违约金偏高", "error": null,
 "granted_authority": ["delegate"], "denied_authority": [], "narrowed": {}, "effective_constraints": ["不要联系对方公司"],
 "violations": [], "notes": ["已请法务顾问确认违约金条款，等结果"], "revisions": 0, "retries": 0, "auto_accepted": false,
 "owners": ["user-64f8ac13"], "attachments": [{"sha": "fc02…e003", "name": "合同.pdf", "size": 48213, "mime": "application/pdf"}],
 "result": {"summary": "付款条款没有问题，违约金偏高",
            "report": "付款条款没有问题，违约金偏高\n\n1. 付款：……\n2. 违约金：按日千分之五，高于行业惯例……",
            "knowledge_key": "task-5e21:result", "files": [{"path": "核对结论.md", "size": 1820, "updated_at": 1795678089.9}],
            "files_dir": "deliveries/task-5e21"},
 "evidence": [{"tool": "read_file", "input": "{\"path\": \"attachments/合同.pdf\"}", "status": "completed"},
              {"tool": "mcp__matrix_net__delegate", "input": "{\"agent\": \"法务顾问\", \"mission\": \"确认违约金条款…\"}", "status": "completed"},
              {"tool": "write_file", "input": "{\"path\": \"核对结论.md\"}", "status": "completed"}],
 "prompt": "## 委托\n核对合同付款与违约条款……", "inbox": [],
 "created_at": 1795678010.0, "delivered_at": 1795678090.4, "finished_at": null,
 "live": [], "stoppable": false, "retryable": false}
```

**错误**：只有通用错误（看不到委托所在的对话、又不是两端所有者时 404）。

### 4.5 `GET /api/tasks/{task_id}/files`、`GET /api/tasks/{task_id}/files/{path}`：委托的产物

**权限**：同委托详情。

**入参**

| 参数 | 位置 | 类型 | 必填 | 说明 |
|---|---|---|---|---|
| `task_id` | 路径 | string | 是 | 委托 id |
| `path` | 路径 | string | 下载时 | 清单里的 `path` |

**出参**：清单 200：

| 字段 | 类型 | 说明 |
|---|---|---|
| `files` | object[] | `[{path, size, updated_at}]`：执行方工作目录里的产物 |
| `note` | string? | 说明，如“在端侧运行：工作目录在所有者的电脑上”（这时 `files` 为空） |

下载 200：文件内容，`Content-Disposition: attachment`。

```bash
curl $MATRIX/api/tasks/task-5e21/files $AUTH
curl -o 核对结论.md "$MATRIX/api/tasks/task-5e21/files/%E6%A0%B8%E5%AF%B9%E7%BB%93%E8%AE%BA.md" $AUTH
```

```json
{"files": [{"path": "核对结论.md", "size": 1820, "updated_at": 1795678089.9}]}
```

**错误**：404（没有这个文件）。

### 4.6 `GET /api/events`：实时更新

**权限**：任何用户；每条事件按这个用户能看的过滤（谁收得到见下表）。

**入参**

| 参数 | 位置 | 类型 | 必填 | 说明 |
|---|---|---|---|---|
| `conversation` | 查询 | string，可以给多个，≤20 | 否 | 只推这些对话的事件（含这些对话发起的整棵委托树）；看全部用户任务时不给 |
| `since` | 查询 | integer | 否 | 从这个序号之后推：填对话详情或 `GET /api/network` 的 `seq` |
| `Last-Event-ID` | 请求头 | | 否 | 断线重连 |

**出参**：`text/event-stream`，每条 `{seq, type, ts, data}`。正式事件带 `id:` 行、`seq` 是整数；逐字输出 `message.delta` 是临时事件，
没有 `id:` 行、`seq` 为 `null`、不能补发，续接点只记正式事件的 `seq`（完整说明见 [api-for-business-systems.md](api-for-business-systems.md) 的 `GET /api/events`）。
任务全览用得到的事件：

| `type` | `data` | 用来更新什么 | 谁收得到 |
|---|---|---|---|
| `request.updated` | `conversation_id`、`request`（用户任务卡片） | 用户任务的状态、摘要、挂的委托 | 下发的人、接任务的 Agent 的所有者 |
| `task.created` / `task.updated` | `task`（委托摘要，带 `delegator_name` / `delegatee_name`、`reply_to`） | 委托树：`created` 是新节点（只推一次），`updated` 是之后的每次变化：状态、摘要、交付、验收、退回、失败、续接、端侧上线后接着跑 | 看得到委托所在对话的人、委托两端的所有者 |
| `message.added` | `conversation_id`、`message` | 接任务的 Agent 的回答（`reply_to`、`task_ids`、`steps`）、任务登记 / 交付 / 验收记录 | 看得到对话的人 |
| `run.progress` | `context`、`context_id`、`agent_id`、`conversation_id`、`reply_to`、`step` | `context: seat`：接任务的 Agent 正在做什么；`context: task`：某个委托的执行方正在做什么（`context_id` 是委托 id） | 看得到对话的人（委托里的跟着委托所在的对话走） |
| `message.delta` | `context`、`context_id`、`agent_id`、`conversation_id`、`reply_to`、`stream_id`、`offset`、`text`、`done`、`discarded` | 某个 Agent 正在逐字说的话（`context: task` 时是委托的执行方）；说完后整段出现在 `run.progress` 和回复里 | 同 `run.progress` |
| `conversation.updated` | `conversation`、`working_on`（快照：此刻在处理的用户消息，集合变了就推）、`finished`（这次从快照里出来的：一个问题在这里出现就是做完了）、`reply_to`（两者合起来） | 对话状态：`waiting` 表示还有没做完的工作（委托还在做、已交付待委托方验收、通知还在收件箱里、插件正在决定交给谁、回复在等所有者确认、提议在等人审核） | 看得到对话的人 |
| `question.updated` | `question`（带 `reply_to`） | Agent（含委托里的执行方）停下来问人 | 问题交给的人、提问 Agent 的所有者 |

```bash
curl -N "$MATRIX/api/events?conversation=conv-fdfe42ba&since=2210" $AUTH
```

```
id: 2211
data: {"seq": 2211, "type": "run.progress", "ts": 1795678120.1, "data": {"context": "task", "context_id": "task-6f02", "agent_id": "agent-7a10c3d2", "conversation_id": "conv-fdfe42ba", "step": {"kind": "tool", "call_id": "call-4", "tool": "invoice_status", "brief": "INV-2026-0318", "status": "running", "ts": 1795678120.1}}}

id: 2214
data: {"seq": 2214, "type": "task.updated", "ts": 1795678131.7, "data": {"task": {"id": "task-6f02", "status": "in_review", "summary": "已于 11-20 入账", ...}}}

id: 2219
data: {"seq": 2219, "type": "message.added", "ts": 1795678150.2, "data": {"conversation_id": "conv-fdfe42ba", "message": {"id": "msg-5e70", "role": "agent", "agent_id": "agent-b5b043fe", "text": "核对完了：付款条款没问题，违约金偏高……", "reply_to": ["msg-0b850190"], "wake": ["合同审核 交付了 task-5e21", "财务系统 交付了 task-6f02"], ...}}}

id: 2221
data: {"seq": 2221, "type": "request.updated", "ts": 1795678151.0, "data": {"conversation_id": "conv-fdfe42ba", "request": {"id": "req-81c2", "status": "in_review", "summary": "付款没问题，违约金偏高，建议协商", "task_ids": ["task-5e21", "task-6f02"], ...}}}
```

先取一次全量（4.3 拿 `seq`），再用 `since=seq` 接增量：`task.created` 加节点，`task.updated` 按 `task.id` 整个替换，`request.updated` 按 `request.id` 替换。

**错误**：404（`conversation` 里有看不到的对话）。

### 4.7 操作

#### `POST /api/requests/{request_id}/review`：验收或退回

**权限**：下发的人；任务要在 `in_review`。

**入参**

| 参数 | 位置 | 类型 | 必填 | 说明 |
|---|---|---|---|---|
| `request_id` | 路径 | string | 是 | 用户任务 id |
| `accept` | 体 | boolean | 是 | `true` 验收；`false` 退回修改 |
| `feedback` | 体 | string，≤2000 | 退回时必填 | 要改什么 |

```bash
curl -X POST $MATRIX/api/requests/req-81c2/review $AUTH -H "Content-Type: application/json" \
  -d '{"accept": false, "feedback": "违约金那条请给出行业对比数据"}'
```

**出参** 200：任务详情（4.2）。验收后 `status: completed`；退回后 `status: in_progress`、`revisions` +1、`feedback` 是这次的意见，接任务的 Agent 会被唤醒接着改。

```json
{"id": "req-81c2", "status": "in_progress", "revisions": 1, "feedback": "违约金那条请给出行业对比数据", ...}
```

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `只有下发这个任务的人能验收` | |
| 409 | `只有已交付（待验收）的任务可以验收` | 不在 `in_review` |
| 409 | `退回时写明要改什么` | `accept: false` 却没写 `feedback` |

#### `POST /api/requests/{request_id}/cancel`：取消

**权限**：下发的人；任务还没结束。

**入参**：路径 `request_id`；无请求体。

**出参** 200：任务详情（`status: cancelled`）。

```bash
curl -X POST $MATRIX/api/requests/req-81c2/cancel $AUTH
```

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `只有下发这个任务的人能取消` | |
| 409 | `任务已经结束` | 已验收或已取消 |

#### `PUT /api/requests/{request_id}/project`：私聊里的任务归到项目

**权限**：能看到这个任务的人；只能归到自己主持的项目，只对私聊里登记的任务。

**入参**

| 参数 | 位置 | 类型 | 必填 | 说明 |
|---|---|---|---|---|
| `request_id` | 路径 | string | 是 | 用户任务 id |
| `project_id` | 体 | string? | 否 | 归到哪个项目；`null` = 移出项目 |

```bash
curl -X PUT $MATRIX/api/requests/req-81c2/project $AUTH -H "Content-Type: application/json" -d '{"project_id": "prj-2ed74cc5"}'
```

**出参** 200：任务详情。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `项目里的任务已经属于这个项目` | 不是私聊里的任务 |
| 409 | `接任务的 Agent 和项目不是同一个所有者` | |
| 404 | `unknown project …` | 不是这个用户主持的项目 |

#### `POST /api/tasks/{task_id}/stop`：终止委托正在跑的这一轮

**权限**：@ 它的人：委托链起点上问的那个人（没有时退回到委托两端的所有者）。委托详情的 `stoppable` 为 `true` 时能调。

**入参**：路径 `task_id`；无请求体。

**出参** 200：`{"ok": true}`。这一轮按失败处理，委托方之后可以续接。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `只有 @ 它的人能终止这一轮` | |
| 409 | `这一轮已经结束，没有在运行` | |

#### `POST /api/tasks/{task_id}/retry`：续接失败的委托

**权限**：@ 它的人（同终止）；委托要在 `failed`。委托详情的 `retryable` 为 `true` 时能调。

**入参**

| 参数 | 位置 | 类型 | 必填 | 说明 |
|---|---|---|---|---|
| `task_id` | 路径 | string | 是 | 委托 id |
| `note` | 体 | string | 否 | 给执行方的补充说明 |

```bash
curl -X POST $MATRIX/api/tasks/task-6f02/retry $AUTH -H "Content-Type: application/json" -d '{"note": "财务系统已恢复，重试一次"}'
```

**出参** 200：委托摘要（`status: running`，`retries` +1）。执行方在原来的会话里接着做。

**错误**

| 状态码 | `detail` | 情况 |
|---|---|---|
| 409 | `只有 @ 它的人能续接这个委托` | |
| 409 | `任务 … 当前是 …，只有 failed 的任务可以续接` | |

## 五、组装全览图

把上面几个接口拼成一张“任务 → 回答 → 委托树 → 每个 Agent 的进展与工具调用”的全览：

```python
def overview(request_id):
    req = get(f"/api/requests/{request_id}")
    conv = get(f"/api/conversations/{req['conversation_id']}")
    names = {a["id"]: a["name"] for a in get("/api/network")["agents"]}
    children = {}
    for t in conv["tasks"]:
        children.setdefault(t["parent_task_id"], []).append(t)

    print(f"任务「{req['title']}」 [{req['status']}] 交给 {req['agent_name']}，下发：{req['message']}")
    answers = [m for m in conv["messages"] if m["role"] == "agent" and req["message_id"] in m["reply_to"]]
    for m in answers:                                   # 接任务的 Agent 的每一次回答
        tools = [s["brief"] and f"{s['tool']}({s['brief']})" or s["tool"] for s in m["steps"] if s["kind"] == "tool"]
        print(f"  {names.get(m['agent_id'])} 回答：{m['text'][:60]}")
        print(f"    工具：{'、'.join(tools) or '无'}  唤醒：{'、'.join(m['wake']) or '—'}")
        for root in (t for t in conv["tasks"] if t["id"] in m["task_ids"]):
            walk(root, children, names, level=2)
    for aid, steps in conv["live"].items():             # 还在跑的
        print(f"  {names.get(aid)} 正在做：{steps[-1] if steps else '…'}")

def walk(t, children, names, level):
    pad = "  " * level
    d = get(f"/api/tasks/{t['id']}")                    # 交付全文、工具记录、实时过程
    print(f"{pad}{names.get(d['delegator_id'])} → {names.get(d['delegatee_id'])} [{d['status']}] {d['delegation']['mission']}")
    if d.get("result"):
        print(f"{pad}  交付：{d['result']['summary']}")
    print(f"{pad}  工具：{'、'.join(e['tool'] for e in d['evidence']) or '无'}")
    for n in d["notes"]:
        print(f"{pad}  中途：{n}")
    if d["live"]:
        print(f"{pad}  正在做：{d['live'][-1]}")
    for c in children.get(t["id"], []):
        walk(c, children, names, level + 1)
```

输出形如：

```
任务「核对报销合同」 [in_review] 交给 报销助手，下发：帮我核对一下这份报销合同，重点看付款和违约条款
  报销助手 回答：已交给合同审核和财务系统，等结果
    工具：read_file(attachments/合同.pdf)、mcp__matrix_net__delegate(合同审核)、mcp__matrix_net__delegate(财务系统)  唤醒：—
    报销助手 → 合同审核 [completed] 核对合同付款与违约条款
      交付：付款条款没有问题，违约金偏高
      工具：read_file、mcp__matrix_net__delegate、write_file
      中途：已请法务顾问确认违约金条款，等结果
      合同审核 → 法务顾问 [completed] 确认违约金条款是否合规
        交付：按日千分之五高于惯例，建议改为千分之三
        工具：read_file、web_search
    报销助手 → 财务系统 [completed] 查这张发票的入账状态
      交付：已于 11-20 入账
      工具：invoice_status
  报销助手 回答：核对完了：付款条款没问题，违约金偏高……
    工具：无  唤醒：合同审核 交付了 task-5e21、财务系统 交付了 task-6f02
```

之后订阅 `GET /api/events?conversation=<conversation_id>&since=<conv.seq>`，按 4.6 的表更新对应的节点。

## 六、要注意的

- **整棵树**：委托跟着它所在的对话走，看得到对话的人拿到的是整棵委托树。按 `parent_task_id` 万一找不到父节点（比如父节点所在的对话已删），当成单独的一棵树显示，不要报错。
- **工具调用记录在两个地方**：接任务的 Agent 在对话里的，在回答消息的 `steps`（只有工具名与一行摘要）；委托里执行方的，在委托详情的 `evidence`（工具名、前 300 字符的输入、状态，做完也留着）。都没有工具的输出。
- **任务的“交付”和委托的“交付”是两回事**：用户任务由下发的人验收（4.7）；委托由委托方 Agent 自己验收，人不直接验收委托。
- **一个用户任务的回答可能有好几条**：委托出去时先回一条，委托回来再回一条。按 `reply_to` 里有任务的 `message_id` 去取。
- **看板没有分页**：`requests` 一次返回全部，新的在前。
