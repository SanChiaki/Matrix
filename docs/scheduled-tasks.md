# 定时任务（设计）

> 状态：设计稿，未实现。现有的个人定时见 [reference/assistant.md](reference/assistant.md)「定时」，插件的定时触发见
> [plugin-authoring.md](plugin-authoring.md)「`schedule`：定时」，不变量见 [reference/invariants.md](reference/invariants.md) 第 10、20、21 条。
> 多实例下“只触发一次”见 [control-plane.md](control-plane.md)。

参照：显式、可见、可撤，连上不等于监视，停止和取消分开，频率是成本，定时轮次没有下发人
（research: always-on-personal-agents#matrix-takeaways、research: openai-dots#responsibilities、research: claude-duet#proactivity）；
连续 3 次失败暂停、运行中又到点就跳过、人建的保留人的委托身份、“聊天里答应的不算定时”（research: kylon#automations-followups）；
职责默认只读、写出去只走预先声明的出口（research: project-publishing#continuous-ai）。

## 1. 要解决什么

现在有两种定时，各管一段，规则写了两遍：

| | 个人定时 `Schedule` | 插件的 `schedule` 触发 |
| --- | --- | --- |
| 属于 | 一个人 | 一个项目里装的插件 |
| 唤醒 | 自己 Agent 的私聊主会话 | 在项目群聊里以启用人的名义 @ 一个成员 |
| 谁建 | 主人，或助理按主人的话建 | 插件清单写死，主持人启用 |
| 时间 | 五段 cron（服务器本地时间）或一次性 `at` | 五段 cron（服务器本地时间） |
| 记录 | 只有 `last_fired`、`failures`、`error` | `triggers.{key}.last_run`、`failures` |

缺的：

1. **项目里没有人能直接建的定时**：想让“周报助理每周一 9 点整理上周进展发到群聊”，只能写一个插件。
2. **没有时区**：cron 按服务器时间，跨时区的团队、部署在 UTC 的服务器都会错。
3. **没有执行记录**：看不到“上次什么时候跑的、跑成什么样、为什么没跑”。
4. **错过的定时**：停机期间到点的直接丢；多实例时会各触发一次（control-plane.md 第 1 节）。
5. **重叠**：上一轮还没跑完又到点，现在会在收件箱里排上，频率高时越积越多。
6. **Agent 自己约下次**（“两小时后我再看一下 CI”）没有工具，只能在聊天里答应，到点没人叫它。

## 2. 目标与不做的

目标：

- 一个模型 `Routine`（定时任务）、一个调度器，覆盖个人定时、项目定时、插件定时触发、Agent 的一次性回访。
- 项目成员能在项目里建定时任务，到点 @ 一个成员；行为和人在群聊里 @ 它一样，权限、身份由网络认定。
- 每次到点都有一条执行记录，在一处看得到、停得了、删得掉。
- 时区、结束日期、错过补跑、重叠跳过、只触发一次，规则只写一遍。

不做的：

- **不做流程编排**：定时任务只“到点交给一个成员一句话”，不串步骤、不派委托、不带条件分支（纲领：不构建固定流程编排器）。
  要多步的，写进技能，由被唤醒的 Agent 自己判断。
- 不做秒级、分钟级的高频轮询：最小间隔 10 分钟。要实时，用插件的 `webhook` / `record` 触发。
- 不做“事件触发的定时”（某连接器有新邮件就醒）：事件走插件触发，这里只管时间。

## 3. 模型

### 3.1 `Routine`

```python
@dataclass
class Routine:
    id: str                               # rt-xxxxxxxx；从 Schedule 迁来的保留原 id（sch-…）
    scope: str                            # personal（唤醒自己 Agent 的私聊）| project（在项目里 @ 一个成员）
    owner_id: str                         # 代表谁：到点以谁的名义说这句话；也是能停、能删的人之一
    agent_id: str                         # 唤醒哪个 Agent
    project_id: str = ""                  # scope=project 时必填
    conversation_id: str = ""             # 落点：personal 是主会话；project 是群聊或某个项目会话
    title: str = ""
    instruction: str = ""                 # 到点交给 Agent 的话，≤2000 字
    # 时间：三选一
    cron: str = ""                        # 五段，按 tz
    at: float | None = None               # 一次性
    tz: str = ""                          # IANA 时区，如 Asia/Shanghai；空 = 创建者的时区，再空 = 部署默认
    end_at: float | None = None           # 可选结束时间，过了自动停用
    # 状态
    enabled: bool = True
    paused_reason: str = ""               # 空 | user | failures | owner_left | agent_removed | ended
    next_run_at: float | None = None      # 预先算好的下次到点（调度器只看这个）
    failures: int = 0                     # 连续失败次数，3 次暂停
    # 来源
    created_by: str = "user"              # user | signup | agent:<agent_id> | plugin:<plugin>/<trigger_key>
    confirmed: bool = True                # Agent 建的项目定时要人确认才生效（4.3）
    revision: int = 1                     # 改指令、时间、落点都 +1；执行记录记 revision
    created_at: float = field(default_factory=time.time)
```

- 个人定时就是 `scope=personal`；现有 `Schedule` 一对一迁过来（第 9 节）。
- 插件的 `schedule` 触发**不改清单格式**：装插件时网络按清单生成 `created_by=plugin:…` 的 `Routine`，
  启用 / 停用仍在「插件」页，删插件时一并删除。这样调度、记录、暂停只有一套。
- Agent 的一次性回访（5.2）是 `scope` 与它所在对话一致、`at` 有值、`created_by=agent:…` 的 `Routine`。

### 3.2 `RoutineRun`：每次到点一条记录

```python
@dataclass
class RoutineRun:
    id: str
    routine_id: str
    revision: int
    scheduled_for: float                  # 本该到点的时间（唯一键：routine_id + scheduled_for）
    fired_at: float | None = None
    status: str = "pending"               # pending | delivered | skipped | missed | failed | done | nothing_new | error
    reason: str = ""                      # skipped / missed / failed 的原因，给人看
    message_id: str = ""                  # project：发进群聊的那条 @ 消息
    round_id: str = ""                    # 被唤醒的那一轮，结束后回填 done / nothing_new / error
    usage: dict = field(default_factory=dict)  # 这一轮的用量（复用 usage.py 的台账）
```

- 每个 `Routine` 保留最近 100 条，旧的按时间裁掉（进 `log.jsonl` 的不裁）。
- `status` 的意思：

| status | 意思 |
| --- | --- |
| `delivered` | 已投进收件箱 / 已发出 @ 消息，等那一轮 |
| `done` / `nothing_new` / `error` | 那一轮结束：有产出 / 回复是 `NOTHING_NEW` / 出错 |
| `skipped` | 到点时同一席位上一次唤醒的那一轮还没结束，这次不投（第 6 节） |
| `missed` | 停机期间到点、超过补跑宽限（第 6 节） |
| `failed` | 没能送达：Agent 不在、席位停着、代表的人已离开项目…… |

## 4. 身份与权限

### 4.1 个人定时（照现有不变量 21，不变）

- 只属于主人，只唤醒主人自己的 Agent，落在和它的私聊主会话。
- 这一轮**没有下发人**，不能登记用户任务；`NOTHING_NEW` 不发。

### 4.2 项目定时：以创建者的名义说一句话

到点时网络在落点对话里发一条消息：`@<Agent> <instruction>`，**发送人是 `owner_id`**，带 `via="定时「<title>」"`。
之后一切照人发的消息走：

- 被 @ 的成员照常接，`open_request` 的下发人就是 `owner_id`（不变量 10 不用改：这一轮送达的 @ 它的消息就是这条）。
- 只能 @ `owner_id` 现在有权 @ 的成员；可见性、外溢审批、连接器授权都按 `owner_id`，和他手动发一样，不多给。
- 落点是项目会话时，只有会话主人能建（会话只属于开它的人）。

谁能建、改、删：

| 操作 | 内部项目 | 共享项目 |
| --- | --- | --- |
| 建 | 项目成员（人），且有权 @ 这个 Agent | 只能唤醒**自己的** Agent（Agent 所有者 = `owner_id`）；别人想让你的 Agent 定时跑，@ 它请求，由所有者确认（4.3） |
| 停 / 恢复 | `owner_id`、主持人 | `owner_id`、Agent 所有者 |
| 改 / 删 | `owner_id`、主持人（删） | `owner_id`、Agent 所有者（删） |

共享项目的限制是因为每次唤醒用的是 Agent 所有者的额度和授权：合作方不能让你的 Agent 无限期为他跑。

### 4.3 Agent 建的定时

- 个人范围：照现有做法，助理按主人的话直接建（主人在“助理与定时”里看得到、能删）。
- 项目范围：Agent 只能**提议**（`confirmed=false`），在群聊里出一张确认卡（时间、指令、会唤醒谁、以谁的名义），
  被代表的人点确认后才生效，`owner_id` 就是确认的人。没确认前不触发，7 天不确认作废。
  这样“以某人的名义定期发话”始终是这个人自己决定的（参照 Kylon：Agent 建的不带人的委托身份）。
- 一次性回访（5.2）不需要确认：它只唤醒 Agent 自己、在它当前所在的对话里，没有下发人。

### 4.4 失效

- `owner_id` 离开项目、被移出 → 这个项目里他的定时全部暂停（`owner_left`），在群聊记一条事件。
- Agent 被移出项目、被删 → 唤醒它的定时暂停（`agent_removed`）；Agent 被删时一并删除。
- 项目归档 → 全部暂停；恢复项目不自动恢复，要人逐个开。
- **停止和取消分开**：终止正在跑的一轮、清空对话、继续，都不动定时；停、删定时也不打断正在跑的那一轮。

## 5. 工具（给 Agent）

### 5.1 定时

现有的 `schedule` / `list_schedules` / `cancel_schedule` 保留名字，扩展参数：

```
schedule(title, instruction, cron? | at? | after_minutes?, tz?, end_at?, project?, agent?, conversation?)
  -> 返回 routine id 与“下次到点”的时间（必须返回 id：没返回 id 就是没建成）
list_schedules(project?)       -> 我能看到的定时（个人的 + 指定项目里的）
cancel_schedule(schedule_id)   -> 只能取消自己建的、或代表的人是当前下发人的
```

- 不带 `project`：个人定时，只在助理对话里可用（现状）。
- 带 `project`：在项目里提议一个定时（4.3），返回“等 <人> 确认”。
- 工具说明里要求 Agent 建之前**复述一遍**：查什么、什么时间（时区）、什么情况下说话、结果发到哪。

### 5.2 一次性回访 `wake_me`

```
wake_me(after_minutes | at, note) -> 返回 routine id
```

- 到点往**当前席位**的收件箱投 `{"kind": "routine", "routine_id": …}`，提示词带上 `note`。
- 这一轮没有下发人；同一席位最多 3 个没到点的回访；计入每天唤醒次数上限（第 7 节）。
- 不跨对话：在项目群聊里约的，到点还在这个群聊醒。

## 6. 调度

### 6.1 下次到点

- 建、改、恢复、触发后，按 `cron` + `tz` 算出 `next_run_at` 存起来；调度器每 30 秒查 `enabled and confirmed and next_run_at <= now`。
  不再每分钟把每个 cron 都匹配一遍（`cron_due` 留给 `plugin_check` 与测试）。
- `tz` 用 `zoneinfo`；夏令时跳过的那一分钟不触发，重复的那一小时只触发第一次。
- `end_at` 过了：停用，`paused_reason=ended`。一次性的触发后停用。

### 6.2 只触发一次

一次到点在一个事务里完成：

```sql
UPDATE routines SET next_run_at = :next, ...
 WHERE id = :id AND next_run_at = :due AND enabled;      -- 改到 1 行才算抢到
INSERT INTO routine_runs (routine_id, scheduled_for, ...) -- (routine_id, scheduled_for) 唯一
```

单实例时等同现在的“同一分钟不重复”；control-plane C3 有备机后，只有主跑调度器，接管后的新主看到 `next_run_at` 已经前移就不再触发。

### 6.3 错过补跑

- 停机期间到点的：每个定时**只补最近一次**，而且只在宽限内补：`min(周期的一半, 2 小时)`，一次性的宽限 2 小时。
- 超过宽限的记一条 `missed`，不补。不把积压的全部补上（和 control-plane.md 已定的一致）。

### 6.4 重叠

- 到点时，**同一个定时**上一次唤醒的那一轮还没结束（`delivered` 且 `round_id` 未落定）→ 记 `skipped`，不投。
- 席位正在跑别的（有人刚 @ 它）→ 照常投；收件箱规则不变（同一上下文同时只跑一轮，运行中到达的等这一轮结束）。
- 席位停着（上一轮出错）→ `failed`，原因写明“等你在对话里让它继续”。

### 6.5 失败与暂停

- `failed` 与那一轮 `error` 都计入 `failures`，成功一次清零；连续 3 次暂停（`paused_reason=failures`），
  在落点对话记一条事件、发 `routine.updated`、推到开了推送的 IM 绑定。
- 人手动恢复后 `failures` 清零。

## 7. 成本与少打扰

- 每次唤醒是一轮完整运行，**频率上限由人设，不由模型定**：Agent 设置里加两项（与 `timeout_s`、`max_delegations` 同类）：
  - `min_routine_interval_min`：唤醒它的定时最小间隔，默认 60，不低于部署下限 10；
  - `daily_wakeups`：所有定时加起来每天最多唤醒它几次，默认 24（取代现在每个定时各自的 `schedule_daily`）。
  建、改时超了直接拒绝并说明；到点时当天超了记 `skipped`（原因“今天的唤醒次数用完了”）。
- 个数上限：每人 `max_schedules`（20，含个人与项目）；每个项目 `max_project_routines`（30）。
- 用量记到 `RoutineRun.usage`，管理后台的用量台账加“来源：定时”一列。
- 少打扰：回复是 `NOTHING_NEW` 时——
  - 个人定时：不发（现状）；
  - 项目定时：不发回复，触发的那条 @ 消息在群聊里折叠成一行“定时「…」：没有新情况”。

## 8. 接口与界面

### 8.1 HTTP

```
GET    /api/routines?scope=&project_id=        我能看的：我代表的 + 我的 Agent 被唤醒的 + 我主持的项目里的
POST   /api/routines                           建（body 同 Routine 的可写字段）；返回含 next_run_at
GET    /api/routines/{id}
PATCH  /api/routines/{id}                      改字段、enabled；改指令/时间/落点 revision+1
DELETE /api/routines/{id}
POST   /api/routines/{id}/confirm              确认 Agent 提议的项目定时（只有被代表的人）
POST   /api/routines/{id}/run                  现在跑一次（不改 next_run_at，记一条 scheduled_for=now 的执行记录）
GET    /api/routines/{id}/runs?limit=          执行记录
GET    /api/projects/{id}/routines             项目页用
```

- 错误码：没权限 404（看不到就当不存在）、上限 409（带原因）、cron / 时区不对 400。
- 现有 `/api/schedules` 保留为 `scope=personal` 的别名，返回结构不变；一个版本后标为废弃。

### 8.2 事件

- `routine.updated`：`{routine: {...}}` 或 `{id, deleted: true}`，发给能看到它的人。
- `routine.run`：`{routine_id, run: {...}}`，状态每变一次发一次。
- 现有 `schedule.updated` 对 `scope=personal` 照发，保持兼容。

### 8.3 界面

- 项目页加一个「定时」标签：列表（名字、下次到点（按看的人的时区显示）、唤醒谁、以谁的名义、状态），
  每行展开看最近执行记录；新建表单用“每天 / 每周几 / 每月几号 / 自定义 cron”选择，显示“下 3 次到点”预览。
- 插件生成的定时也列在这里，标“来自插件「…」”，启停跳到「插件」页。
- “助理与定时”继续是**我的全部定时**的总览：个人的、我代表的项目定时、唤醒我的 Agent 的定时。
- 群聊里定时发出的消息带“定时”标记，点开看是哪个定时、谁建的。

## 9. 迁移

- `Schedule` → `Routine(scope=personal)`：`id` 保留；`tz` 留空（= 创建者时区，没设就是部署默认，和现在的服务器本地时间一致）；
  按当前时间算 `next_run_at`；`last_fired` 转成一条 `done` 的执行记录。
- 插件触发：启动时对每个已装插件的 `schedule` 触发生成 `Routine`，`enabled` 取 `triggers.{key}.enabled`，
  `owner_id` 取 `by_user`，`failures` 照搬；之后 `triggers.{key}` 只留 `hook_hash` 等 webhook 用的字段。
- `User` 加 `tz` 字段（个人设置里改，默认取浏览器上报的时区）。
- 回退：`matrix migrate --rollback` 把 `scope=personal` 的写回 `Schedule`；项目定时丢弃并在日志里列出。

## 10. 不变量（新增第 29 条，修订第 21 条）

29. **定时任务以一个人的名义、在一处可见可撤**：每个定时任务代表一个人（`owner_id`），到点只做一件事——
    个人的往他自己 Agent 的私聊投一条、项目的以他的名义在项目里发一条 @ 消息；权限、可见性、下发人都按这个人，不多给。
    Agent 建的项目定时要被代表的人确认才生效；共享项目里只能定时唤醒自己的 Agent。同一次到点只触发一次，上一次还没跑完就跳过；
    频率与每天次数的上限在 Agent 设置里，由人定。停止一轮和取消定时互不影响。代表的人离开、Agent 被移出就暂停。

21 条里“定时只属于主人”改为“**个人**定时只属于主人”，其余不变。

## 11. 测试

`tests/test_routines.py`：

- 时间：cron + 时区算下次到点；夏令时跳过 / 重复；`end_at`；一次性触发后停用；最小间隔与每天上限的拒绝。
- 只触发一次：同一到点调用两次调度器只有一条执行记录；两个 `Network` 实例共用一个库（`MATRIX_TEST_PG`）只触发一次。
- 补跑：停机跨过一次到点在宽限内补一次；跨过多次只补最近一次；超宽限记 `missed`。
- 重叠：上一次的那一轮没结束记 `skipped`；有人 @ 它时照常排队。
- 身份：项目定时的 @ 消息发送人是 `owner_id`；据此登记的用户任务下发人是 `owner_id`；个人定时、`wake_me` 不能 `open_request`。
- 权限：非成员建 404；共享项目里定时唤醒别人的 Agent 被拒；Agent 提议的不确认不触发、7 天作废；只有被代表的人能确认。
- 失效：代表的人离开项目、Agent 被移出、项目归档 → 暂停并记事件；终止一轮不动定时，删定时不打断这一轮。
- 失败：席位停着记 `failed`；连续 3 次暂停；恢复后清零。
- 少打扰：`NOTHING_NEW` 时个人定时不发、项目定时折叠。
- 迁移：旧 `state.json` 里的 `schedules` 与插件触发迁过来，行为与迁移前一致；回退。
- 兼容：`/api/schedules` 与 `schedule.updated` 的返回结构不变。

## 12. 分期

| 期 | 内容 | 验收 |
| --- | --- | --- |
| R1 | `Routine` / `RoutineRun` 模型、调度器（`next_run_at`、时区、补跑、重叠、执行记录）；个人定时与插件触发迁过来 | 现有 `test_assistant.py`、`test_plugins.py` 全过；新增时间、补跑、重叠、迁移测试 |
| R2 | 项目定时：HTTP、项目页「定时」标签、以创建者名义发 @、失效规则、不变量 29 | 身份、权限、失效测试；手动在演示项目里建一个周报定时跑通 |
| R3 | Agent 工具：`schedule` 带 `project` 的提议与确认卡、`wake_me`；Agent 设置里的频率上限；用量台账 | 工具与确认测试；上限测试 |
| R4 | 多实例只触发一次（随 control-plane C3） | 两个实例共库只触发一次；杀主后新主不重发、补最近一次 |

## 13. 待定

- 项目定时的触发消息要不要每次都出现在群聊里：现在定为“发、但折叠”，好处是可审计、和插件触发一致；
  如果团队觉得吵，可改成只在执行记录里留痕、群聊只显示回复。
- `owner_id` 离开项目时，是暂停还是允许主持人“接过来”（改成以主持人的名义）。现在定为暂停，接过来要主持人自己重建。
- 是否允许定时落到**新建**的项目会话（每次一个新会话，适合“每天一份独立报告”）：现在不做，结果都在固定落点。
