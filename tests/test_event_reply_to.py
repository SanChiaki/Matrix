"""和用户消息相关的事件都带 reply_to（这一轮 / 这个委托在回答哪些人的消息），客户端据此把过程、逐字输出、工具调用、
提问、审批、委托对到问题；看不到那个对话的人收到的事件不带它（不变量 18）。委托事件带两端 Agent 的名字。
删掉对话时一起删它在本机的目录。"""
from __future__ import annotations

import threading
from pathlib import Path

from matrix.engine import Network, seat_id
from matrix.models import Delegation, Task, TaskStatus
from matrix.runtime import ScriptCall, ScriptedRuntime
from tests.test_questions import answer_when_pending
from tests.test_users import joint, users

RUN = ("runtime.invoke", "tool.call", "run.progress")


def test_run_events_carry_reply_to(tmp_path: Path):
    """一轮里的运行事件（runtime.invoke、tool.call、run.progress、message.delta）都带这一轮的 reply_to。"""
    def handler(call: ScriptCall) -> str:
        call.say("先看一下")
        call.use("read_file", {"path": "notes.md"})
        call.stream("打车费", "凭发票")
        return "打车费凭发票"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    g, chat = joint(net, alice, "bob@x.io", bob, [a.id])
    seq, tseq = net.bus.last_seq, net.bus.last_tseq
    m = net.send_message(chat.id, "@A 打车费怎么报", background=False, actor=bob)
    evs = [e for e in net.bus.since(seq) if e.type in RUN]
    assert {e.type for e in evs} == set(RUN)
    assert all(e.data["reply_to"] == [m.id] for e in evs)
    deltas = [ev.data for t, ev in list(net.bus._transient) if t > tseq and ev.type == "message.delta"]
    assert deltas and all(d["reply_to"] == [m.id] for d in deltas)
    progress = next(e for e in evs if e.type == "run.progress")
    assert net.event_view("run.progress", progress.data, bob)["reply_to"] == [m.id]   # 看得到群聊的人：照样带


def test_question_carries_reply_to_and_pairs_with_tool_call(tmp_path: Path):
    """ask_user_question：tool.call（call_id）、run.progress 的 tool 一步（同一个 call_id）、question.updated 都带同一个 reply_to。"""
    def handler(call: ScriptCall) -> str:
        if call.turn == 1:
            call.ask({"id": "fmt", "question": "用什么格式？", "options": [{"label": "Markdown"}, {"label": "PDF"}]})
        return "好的"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    dm = net.direct_chat(a.id, actor=alice)
    seq = net.bus.last_seq
    th = answer_when_pending(net, alice, answers=[{"id": "fmt", "selected": ["PDF"]}])
    m = net.send_message(dm.id, "写个周报", background=False, actor=alice)
    th.join(5)
    evs = net.bus.since(seq)
    q = next(e.data["question"] for e in evs if e.type == "question.updated")
    assert q["reply_to"] == [m.id]
    step = next(e.data["step"] for e in evs if e.type == "run.progress" and e.data["step"].get("tool") == "ask_user_question")
    call = next(e.data for e in evs if e.type == "tool.call" and e.data["tool"] == "ask_user_question")
    assert call["reply_to"] == [m.id] and step["kind"] == "tool"
    assert call["call_id"] and call["call_id"] == step["call_id"]           # tool.call 与过程里的那一步按 call_id 对上
    done = next(e.data["step"] for e in evs if e.type == "run.progress" and e.data["step"]["kind"] == "result"
                and e.data["step"]["call_id"] == step["call_id"])
    assert done["status"] == "completed"


def test_reply_to_hidden_from_those_who_cannot_see_the_conversation(tmp_path: Path):
    """不变量 18：项目会话里 @ 了别人的 Agent：它的所有者看不到会话，会话里的运行事件不推给他；开会话的人收到的带 reply_to。
    委托事件、委托详情：执行方的所有者看得到委托、看不到会话，不带 reply_to（会话里的消息 id）；开会话的人带。"""
    def handler(call: ScriptCall) -> str:
        call.use("read_file", {"path": "x.md"})
        return "好"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    b = net.create_agent("B", "b", [], [], actor=bob)
    g, chat = joint(net, alice, "bob@x.io", bob)
    sess = net.create_session(g.id, actor=alice)
    seq = net.bus.last_seq
    m = net.send_message(sess.id, "@B 看一下", background=False, actor=alice)
    call = next(e for e in net.bus.since(seq) if e.type == "tool.call")
    progress = next(e for e in net.bus.since(seq) if e.type == "run.progress")
    assert call.data["reply_to"] == [m.id]
    assert net.event_view("tool.call", call.data, bob) is None                # 看不到会话：会话里的运行事件都不推
    assert net.event_view("run.progress", progress.data, alice)["reply_to"] == [m.id]
    t = Task(id="task-rt01", conversation_id=sess.id, project_id=g.id, delegator_id=b.id, delegatee_id=b.id,
             parent_task_id=None, depth=1, status=TaskStatus.RUNNING, owners=[bob], reply_to=[m.id],
             delegation=Delegation(mission="m", authority=[], constraints=[], expected_outcome="o"))
    with net._lock:
        net.store.tasks[t.id] = t
        data = {"task": net._task_dict(t, reply=True)}
    assert data["task"]["reply_to"] == [m.id]
    assert "reply_to" not in net.event_view("task.updated", data, bob)["task"]
    assert net.event_view("task.updated", data, alice)["task"]["reply_to"] == [m.id]
    assert "reply_to" not in net.task_detail(t.id, bob)
    assert net.task_detail(t.id, alice)["reply_to"] == [m.id]
    assert data["task"]["reply_to"] == [m.id]                                 # 不改原对象


def test_task_events_carry_agent_names_and_reply_to(tmp_path: Path):
    """task.created / task.updated 带委托方、执行方的名字（delegator_name / delegatee_name）和委托链起点的 reply_to。"""
    ids: dict[str, str] = {}

    def handler(call: ScriptCall) -> str:
        if call.agent_id == ids.get("a") and call.context_id.endswith(ids["a"]) and call.turn == 1:
            call.tool("delegate", agent="B", mission="查资料", expected_outcome="一页结论")
        return "好"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], ["delegate"], actor=alice)
    b = net.create_agent("B", "b", [], [], actor=alice)
    ids["a"] = a.id
    g = net.create_project("P", "", [a.id, b.id], actor=alice)
    chat = net.project_chat(g.id, actor=alice)
    seq = net.bus.last_seq
    m = net.send_message(chat.id, "@A 研究一下", background=False, actor=alice)
    net.wait_quiet(10)
    created = [e.data["task"] for e in net.bus.since(seq) if e.type == "task.created"]
    assert created, "没有委托"
    t = created[0]
    assert t["delegator_name"] == "A" and t["delegatee_name"] == "B" and t["reply_to"] == [m.id]
    updated = [e.data["task"] for e in net.bus.since(seq) if e.type == "task.updated"]
    assert updated and all(u["delegatee_name"] == "B" for u in updated)
    assert net.task_detail(t["id"], alice)["delegatee_name"] == "B"


def test_delete_removes_the_conversation_directories(tmp_path: Path):
    """删掉（已归档的）会话时，席位工作目录与云侧 dsh 状态目录一起删；委托的目录不动。"""
    net = Network(ScriptedRuntime(lambda call: "好"), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    net.direct_chat(a.id, actor=alice)
    s = net.direct_chat(a.id, actor=alice, new=True)
    net.send_message(s.id, "你好", background=False, actor=alice)
    with net._lock:
        work = net.store.root / s.seats[a.id].workdir
        state = net.store.unit_state_dir("seat", seat_id(s.id, a.id))
    (work / "notes.md").write_text("x", encoding="utf-8")
    state.mkdir(parents=True, exist_ok=True)
    (state / "session.json").write_text("{}", encoding="utf-8")
    task_dir = net.store.task_dir("task-keep") if hasattr(net.store, "task_dir") else tmp_path / "tasks" / "task-keep"
    task_dir.mkdir(parents=True, exist_ok=True)
    net.update_session(s.id, archived=True, actor=alice)
    net.delete_conversation(s.id, actor=alice)
    assert not work.exists() and not state.exists() and task_dir.exists()
    assert (net.store.root / "conversations").exists()                         # 别的对话的目录还在


def test_conversation_events_say_what_they_are_working_on(tmp_path: Path):
    """conversation.updated 的 working_on 是快照：这个会话此刻在处理哪些用户消息，空闲时是 []；集合一变就推（状态没变也推）。
    一个问题从里面出来就是做完了：先答完的不用等后面的，那一条的 finished 里有它；reply_to = working_on + finished，
    只盯某一条消息的人也收得到“它做完了”。会话详情的 working_on 是同一份快照。
    conversation.deleted 带 []（空的不会被去掉）。"""
    gate, entered = threading.Event(), threading.Event()

    def handler(call: ScriptCall) -> str:
        if "第一个问题" in call.prompt and "第二个问题" not in call.prompt:
            entered.set()
            assert gate.wait(10)
        return "好"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    net.direct_chat(a.id, actor=alice)
    s = net.direct_chat(a.id, actor=alice, new=True)
    seq = net.bus.last_seq
    q1 = net.send_message(s.id, "第一个问题", actor=alice)
    assert entered.wait(10)                                                   # Q1 这一轮已经在跑
    q2 = net.send_message(s.id, "第二个问题", actor=alice)                     # Q1 在跑时进来，排到下一轮
    assert net.conversation_detail(s.id, alice)["working_on"] == [q1.id, q2.id]
    gate.set()
    net.wait_quiet()
    ups = [e.data for e in net.bus.since(seq) if e.type == "conversation.updated"]
    snaps = [d["working_on"] for d in ups]
    assert all(d["reply_to"] == d["working_on"] + d["finished"] for d in ups)
    done1 = next(d for d in ups if q1.id in d["finished"])                     # Q1 做完的那一条：盯 Q1 的也收得到
    assert done1["working_on"] == [q2.id] and q1.id in done1["reply_to"]
    assert ups[-1]["finished"] == [q2.id] and ups[-1]["reply_to"] == [q2.id]
    assert [q1.id] in snaps and [q1.id, q2.id] in snaps                       # Q2 进来：状态没变也推了一次
    assert [q2.id] in snaps                                                   # Q1 答完、Q2 还在：Q1 先出来
    assert snaps[-1] == [] and net.conversation_detail(s.id, alice)["working_on"] == []
    assert snaps.index([q2.id]) > snaps.index([q1.id, q2.id])
    seq = net.bus.last_seq
    net.update_session(s.id, title="打车费", actor=alice)                        # 空闲时改名：[]
    assert next(e.data for e in net.bus.since(seq) if e.type == "conversation.updated")["reply_to"] == []
    net.update_session(s.id, archived=True, actor=alice)
    seq = net.bus.last_seq
    net.delete_conversation(s.id, actor=alice)
    gone = next(e.data for e in net.bus.since(seq) if e.type == "conversation.deleted")
    assert net.event_view("conversation.deleted", gone, alice)["reply_to"] == []


def test_a_failed_round_leaves_the_snapshot_and_shows_as_blocked(tmp_path: Path):
    """一轮失败：那个问题从快照里出来（不再处理），会话 blocked，失败说明的 reply_to 就是它——客户端据此和“答完了”区分。"""
    def handler(call: ScriptCall) -> str:
        call.fail("RUNTIME_ERROR: boom")

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    dm = net.direct_chat(a.id, actor=alice)
    seq = net.bus.last_seq
    q = net.send_message(dm.id, "看看", background=False, actor=alice)
    last = [e.data for e in net.bus.since(seq) if e.type == "conversation.updated"][-1]
    assert last["working_on"] == [] and last["finished"] == [q.id] and last["reply_to"] == [q.id]
    assert last["conversation"]["blocked"]
    fail = next(m for m in reversed(dm.messages) if m.role == "system")
    assert fail.reply_to == [q.id]


def test_tasks_by_conversation_index_stays_in_step(tmp_path: Path):
    """按对话找委托的索引：新委托（经 _save_task 或直接放进来的）都找得到，结果和全量扫描一样。"""
    from matrix.models import Delegation, Task, TaskStatus
    net = Network(ScriptedRuntime(lambda call: "好"), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    dm = net.direct_chat(a.id, actor=alice)
    mk = lambda i, conv: Task(id=f"task-ix{i}", conversation_id=conv, project_id="p", delegator_id=a.id,  # noqa: E731
                              delegatee_id=a.id, parent_task_id=None, depth=1, status=TaskStatus.RUNNING, owners=[alice],
                              delegation=Delegation(mission="m", authority=[], constraints=[], expected_outcome="o"))
    with net._lock:
        assert net._tasks_in(dm.id) == []
    net._save_task(mk(1, dm.id), created=True)
    net.store.tasks["task-ix2"] = mk(2, dm.id)                                # 绕过 _save_task 放进来的
    net._save_task(mk(3, "conv-other"), created=True)
    with net._lock:
        assert {t.id for t in net._tasks_in(dm.id)} == {"task-ix1", "task-ix2"}
        assert {t.id for t in net._tasks_in(dm.id)} == {t.id for t in net.store.tasks.values() if t.conversation_id == dm.id}

def test_held_proposal_and_draft_carry_reply_to(tmp_path: Path):
    """出自某一轮的确认卡（held.updated）、提议（proposal.updated）、助理草稿（draft.updated 与那条事件消息）都带这一轮的 reply_to。"""
    from tests.test_flow import leaky, setup
    net, alice, bob, a, q, g, chat = setup(tmp_path, leaky)
    seq = net.bus.last_seq
    asked = net.send_message(chat.id, "@A 能便宜吗", actor=bob, background=False)
    held = [e.data["held"] for e in net.bus.since(seq) if e.type == "held.updated"]
    assert held and held[-1]["reply_to"] == [asked.id]
    assert net.event_view("held.updated", {"user_id": alice, "held": held[-1]}, alice)["held"]["reply_to"] == [asked.id]

    def proposing(call: ScriptCall) -> str:
        if "propose_agent" in " ".join(call.tool_names) and call.turn == 1:
            call.tool("propose_agent", name="税务顾问", description="查进项税", reason="需要查税")
        return "好"
    net2 = Network(ScriptedRuntime(proposing), tmp_path / "n2", seed=False)
    maya, = users(net2, "maya@x.io")
    b = net2.create_agent("B", "b", [], ["delegate"], actor=maya)
    g2 = net2.create_project("P", "", [b.id], actor=maya)
    chat2 = net2.project_chat(g2.id, actor=maya)
    seq = net2.bus.last_seq
    m2 = net2.send_message(chat2.id, "@B 报销要交税吗", actor=maya, background=False)
    props = [e.data["proposal"] for e in net2.bus.since(seq) if e.type == "proposal.updated"]
    assert props and props[0]["reply_to"] == [m2.id]

    def drafting(call: ScriptCall) -> str:
        if "draft_message" in " ".join(call.tool_names) and call.turn == 1:
            call.tool("draft_message", project="P3", text="大家看看报销规则")
        return "好"
    net3 = Network(ScriptedRuntime(drafting), tmp_path / "n3", seed=False)
    zoe, = users(net3, "zoe@x.io")
    net3.ensure_assistant(zoe)
    net3.create_project("P3", "", [], actor=zoe)
    home = net3.home_of(zoe)
    seq = net3.bus.last_seq
    m3 = net3.send_message(home.id, "帮我在 P3 里问一下报销规则", actor=zoe, background=False)
    drafts = [e.data["draft"] for e in net3.bus.since(seq) if e.type == "draft.updated"]
    assert drafts and drafts[0]["reply_to"] == [m3.id]
    ev = next(x for x in home.messages if x.role == "event" and x.draft_id)
    assert ev.reply_to == [m3.id]
    # 按会话过滤的事件流（/api/events?conversation=）：草稿归到起草它的助理对话
    assert net3.event_conversation({"user_id": zoe, "draft": drafts[0]}) == home.id


def test_run_details_follow_the_conversation_except_unconfirmed_reads(tmp_path: Path):
    """运行细节（tool.call 等）跟着对话走：群里的人都收得到；这一轮读过某人不该看的资料时，那个人收不到（不变量 22）。
    委托里也一样：执行方会话读过某人不该看的资料时，运行细节只给执行方的所有者。"""
    from matrix import flow
    from matrix.models import Delegation, Task, TaskStatus
    net = Network(ScriptedRuntime(lambda call: "好"), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    g, chat = joint(net, alice, "bob@x.io", bob, [a.id])
    ev = {"context": "seat", "context_id": f"{chat.id}/{a.id}", "agent_id": a.id, "conversation_id": chat.id,
          "tool": "read_file", "input": "{\"path\": \"x\"}", "reply_to": []}
    with net._lock:
        net._seat(chat, a.id)
    assert net.event_view("tool.call", ev, bob) is not None
    chat.seats[a.id].session_sources = [flow.ME]                              # 读过 alice 私下的资料
    assert net.event_view("tool.call", ev, bob) is None and net.event_view("tool.call", ev, alice) is not None
    chat.seats[a.id].session_sources = []
    t = Task(id="task-raw1", conversation_id=chat.id, project_id=g.id, delegator_id=a.id, delegatee_id=a.id,
             parent_task_id=None, depth=1, status=TaskStatus.RUNNING, owners=[alice],
             delegation=Delegation(mission="m", authority=[], constraints=[], expected_outcome="o"))
    net.store.tasks[t.id] = t
    tev = {"context": "task", "context_id": t.id, "agent_id": a.id, "tool": "read_file", "input": "x", "reply_to": []}
    assert net.event_view("tool.call", tev, bob) is not None
    t.session_sources = [flow.ME]
    assert net.event_view("tool.call", tev, bob) is None and net.event_view("tool.call", tev, alice) is not None
    assert net.event_view("run.progress", {**tev, "step": {"kind": "text", "text": "x"}}, bob) is None


def test_snapshot_counts_only_user_messages_routed_by_plugins(tmp_path: Path):
    """插件 route 也会把一个 Agent 的话转给别的成员：快照里只有用户消息——人发的算它自己，Agent 的回答算它在回答的那些，
    没在回答谁的不算。排队说明（_seat_waiting）同一个口径。"""
    from matrix.models import Message
    net = Network(ScriptedRuntime(lambda call: "好"), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    b = net.create_agent("B", "b", [], [], actor=alice)
    g = net.create_project("P", "", [a.id, b.id], actor=alice)
    chat = net.project_chat(g.id, actor=alice)
    human = Message(id="msg-human", role="user", text="大家看看", user_id=alice)
    robot = Message(id="msg-robot", role="agent", text="我的看法", agent_id=a.id)
    reply = Message(id="msg-reply", role="agent", text="答复", agent_id=a.id, reply_to=["msg-earlier"])
    chat.messages = [*chat.messages, human, robot, reply]
    with net._lock:
        seat = net._seat(chat, b.id)
        seat.inbox = [{"kind": "route", "message_id": "msg-robot", "from_user": False},
                      {"kind": "route", "message_id": "msg-robot"},                    # 旧条目：没有 from_user
                      {"kind": "route", "message_id": "msg-human", "from_user": True}]
        assert net._working_on(chat) == ["msg-human"]
        seat.inbox = [*seat.inbox, {"kind": "route", "message_id": "msg-reply", "from_user": False}]
        assert net._working_on(chat) == ["msg-human", "msg-earlier"]
        assert net._seat_waiting(chat, b.id) == ["msg-human", "msg-earlier"]


def test_maintainers_outside_the_conversation_get_a_trimmed_event(tmp_path: Path):
    """外部平台传文件的问题给不在这个对话里的维护人：只有 Agent 与平台那几项（没有 context_id、reply_to）；
    这一轮读过他不该看的资料时不给。看得到对话的人照常拿到完整的。"""
    from matrix import flow
    net = Network(ScriptedRuntime(lambda call: "好"), tmp_path, seed=False)
    alice, mallory = users(net, "alice@x.io", "mallory@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    a.maintainers = [mallory]
    g = net.create_project("P", "", [a.id], actor=alice)
    chat = net.project_chat(g.id, actor=alice)
    with net._lock:
        net._seat(chat, a.id)
    ev = {"agent_id": a.id, "platform": "corp", "error": "TimeoutError", "context_id": f"{chat.id}/{a.id}",
          "reply_to": ["msg-x"]}
    assert net.event_view("remote.upload_failed", ev, mallory) == {"agent_id": a.id, "platform": "corp", "error": "TimeoutError"}
    assert net.event_view("remote.upload_failed", ev, alice)["context_id"] == f"{chat.id}/{a.id}"
    chat.seats[a.id].session_sources = [flow.ME]
    assert net.event_view("remote.upload_failed", ev, mallory) is None


def test_no_identical_conversation_updates_in_a_row(tmp_path: Path):
    """同样的快照不连推两条：相邻两条 conversation.updated 的关键字段与 reply_to 总有不同。"""
    net = Network(ScriptedRuntime(lambda call: "好"), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    dm = net.direct_chat(a.id, actor=alice)
    seq = net.bus.last_seq
    for text in ("第一问", "第二问"):
        net.send_message(dm.id, text, background=False, actor=alice)
    ups = [e.data for e in net.bus.since(seq) if e.type == "conversation.updated"]
    key = lambda d: (d["working_on"], d["conversation"]["status"], d["conversation"]["title"])  # noqa: E731
    assert ups and all(key(x) != key(y) for x, y in zip(ups, ups[1:]))


def test_new_delegations_update_the_index_without_a_rebuild(tmp_path: Path):
    """经 _save_task 新建的委托直接加进按对话的索引，不整个重建。"""
    from matrix.models import Delegation, Task, TaskStatus
    net = Network(ScriptedRuntime(lambda call: "好"), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    dm = net.direct_chat(a.id, actor=alice)
    with net._lock:
        net._tasks_in(dm.id)                                                  # 建好索引
    built = net._conv_tasks
    net._save_task(Task(id="task-inc1", conversation_id=dm.id, project_id="p", delegator_id=a.id, delegatee_id=a.id,
                        parent_task_id=None, depth=1, status=TaskStatus.RUNNING, owners=[alice],
                        delegation=Delegation(mission="m", authority=[], constraints=[], expected_outcome="o")), created=True)
    assert net._conv_tasks is built and net._conv_tasks_n == len(net.store.tasks)   # 同一个索引对象：没有重建
    with net._lock:
        assert [t.id for t in net._tasks_in(dm.id)] == ["task-inc1"]


def test_request_card_carries_reply_to(tmp_path: Path):
    """用户任务卡片（request.updated、看板）带 reply_to = [交代它的那条用户消息]；看不到所在对话的人不带（不变量 18）：
    项目会话里接任务 Agent 的所有者本来就收不到这张卡，卡片自己也按看的人去掉 reply_to。"""
    def handler(call: ScriptCall) -> str:
        if "open_request" in " ".join(call.tool_names) and call.turn == 1:
            call.tool("open_request", title="整理报销", expected_outcome="一份清单")
        return "好"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    b = net.create_agent("B", "b", [], [], actor=bob)
    g, chat = joint(net, alice, "bob@x.io", bob)
    sess = net.create_session(g.id, actor=alice)
    seq = net.bus.last_seq
    m = net.send_message(sess.id, "@B 整理一下报销", background=False, actor=alice)
    ev = next(e for e in net.bus.since(seq) if e.type == "request.updated")
    assert net.event_view("request.updated", ev.data, alice)["request"]["reply_to"] == [m.id]
    assert net.event_view("request.updated", ev.data, bob) is None
    with net._lock:
        r = net.store.requests[ev.data["request"]["id"]]
        assert net.request_card(r, alice)["reply_to"] == [m.id]
        assert "reply_to" not in net.request_card(r, bob)


def test_request_reply_to_grows_with_the_rounds_that_touch_it(tmp_path: Path):
    """msg-A 交代的任务在回答 msg-B 的那一轮交付：交付的 request.updated 与进展消息带 msg-A 和 msg-B，
    只盯 msg-B 的业务系统也收得到；之后在看板上验收不加新 id，盯 msg-A 的照样收得到。"""
    def handler(call: ScriptCall) -> str:
        if call.turn == 1:
            call.tool("open_request", title="整理报销", expected_outcome="一份清单")
        elif call.turn == 2:                                                  # 同一个会话的第二轮：回答“继续”
            rid = next(iter(net.store.requests))
            call.tool("deliver_request", request_id=rid, summary="清单在 out.md")
        return "好"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    dm = net.direct_chat(a.id, actor=alice)
    ma = net.send_message(dm.id, "整理一下报销", background=False, actor=alice)
    seq = net.bus.last_seq
    mb = net.send_message(dm.id, "继续", background=False, actor=alice)
    ev = next(e for e in net.bus.since(seq) if e.type == "request.updated")
    card = net.event_view("request.updated", ev.data, alice)["request"]
    assert card["status"] == "in_review" and card["reply_to"] == [ma.id, mb.id]
    note = next(m for m in reversed(dm.messages) if m.role == "event" and "完成了" in m.text)
    assert mb.id in note.reply_to
    seq = net.bus.last_seq
    net.review_request(card["id"], True, actor=alice)                          # 看板上验收：没有这一轮
    ev = next(e for e in net.bus.since(seq) if e.type == "request.updated")
    assert net.event_view("request.updated", ev.data, alice)["request"]["reply_to"] == [ma.id, mb.id]


def test_later_messages_join_the_objects_they_act_on(tmp_path: Path):
    """reply_to 是“和哪些用户消息有关”：后来的消息让委托方续接一个失败的委托（这一轮在回答它），task.reply_to 加上它，
    执行方续接那一轮的过程也带上；
    人在对话里直接回复回答了问题，question.reply_to 加上那条回复。只盯后来那条消息的人也收得到这些变化。"""
    from tests.test_network import is_task, pair, tid
    from tests.test_questions import asking, when

    def handler(call: ScriptCall) -> str:
        if is_task(call):
            if not call.resumed:
                call.fail("RUNTIME_ERROR: boom")
            return "结论"
        if "续接吧" in call.prompt:
            call.tool("retry_task", task_id=next(iter(net.store.tasks)))
            return "续接了"
        if call.turn == 1:
            call.tool("delegate", agent="B", mission="查一下", expected_outcome="结论")
            return "等"
        return "失败了，要续接吗"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    a, b, g = pair(net)
    chat = net.project_chat(g.id)
    ma = net.send_message(chat.id, "@A 查一下", background=False)
    t = next(iter(net.store.tasks.values()))
    assert t.status == TaskStatus.FAILED and t.reply_to == [ma.id]
    seq = net.bus.last_seq
    mb = net.send_message(chat.id, "@A 续接吧", background=False)
    net.wait_quiet()
    assert t.reply_to == [ma.id, mb.id]
    evs = net.bus.since(seq)
    assert any(mb.id in e.data["task"]["reply_to"] for e in evs if e.type == "task.updated")
    assert any(mb.id in e.data["reply_to"] for e in evs if e.type == "runtime.invoke" and e.data.get("context_id") == t.id)

    out: dict = {}
    net2 = Network(ScriptedRuntime(asking(out)), tmp_path / "n2", seed=False)
    alice, = users(net2, "alice@x.io")
    x = net2.create_agent("X", "x", [], [], actor=alice)
    dm = net2.direct_chat(x.id, actor=alice)
    m1 = net2.send_message(dm.id, "写个报告", actor=alice)
    q = when(lambda: net2.pending_questions(alice))[0]
    seq = net2.bus.last_seq
    m2 = net2.send_message(dm.id, "pdf", actor=alice)
    net2.wait_quiet()
    ev = next(e.data["question"] for e in net2.bus.since(seq) if e.type == "question.updated")
    assert ev["status"] == "answered" and ev["reply_to"] == [m1.id, m2.id]


def test_every_wakeup_kind_names_the_messages_it_continues(tmp_path: Path):
    """一轮在回答哪些消息（_reply_target）：除了定时，每一种唤醒都能对到它接着做的那件事有关的用户消息——
    替执行方回答问题、提议有了结果、看板上退回任务卡、重写被拦下的回复、插件转来一条 Agent 的回答。"""
    from types import SimpleNamespace as NS

    from matrix.models import Message
    net = Network(ScriptedRuntime(lambda call: "好"), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    dm = net.direct_chat(a.id, actor=alice)
    with net._lock:
        seat = net._seat(dm, a.id)
        ans = Message(id="msg-ans", role="agent", agent_id=a.id, text="答", reply_to=["msg-u1"])
        dm.messages.append(ans)
        net.store.questions["q-1"] = NS(reply_to=["msg-q"])
        net.store.proposals["p-1"] = NS(reply_to=["msg-p"])
        net.store.requests["r-1"] = NS(message_id="msg-r", reply_to=["msg-r", "msg-r2"])

    def target(*items: dict) -> list[str]:
        ctx = NS(addressed=[], id=seat_id(dm.id, a.id), reply_to=[])
        net._reply_target(ctx, seat, list(items), dm)
        return ctx.reply_to

    assert target({"kind": "question", "question_id": "q-1"}) == ["msg-q"]
    assert target({"kind": "proposal", "proposal_id": "p-1"}) == ["msg-p"]
    assert target({"kind": "request_changes", "request_id": "r-1"}) == ["msg-r", "msg-r2"]
    assert target({"kind": "rewrite", "sources": [], "reply_to": ["msg-h"]}) == ["msg-h"]
    assert target({"kind": "route", "message_id": "msg-ans"}) == ["msg-u1"]   # 转来的是 Agent 的回答
    assert target({"kind": "schedule", "schedule_id": "s-1"}) == []           # 定时：和哪条用户消息都无关
    with net._lock:
        for d, k in ((net.store.questions, "q-1"), (net.store.proposals, "p-1"), (net.store.requests, "r-1")):
            d.pop(k)


def test_no_stale_idle_while_a_message_is_being_worked_on(tmp_path: Path):
    """另开的会话发第一条消息会起标题：起标题那条 conversation.updated 不能先于唤醒推成 idle（看上去像已经做完，
    之后却又来了同一条消息的 runtime.invoke）。任何一条 conversation.updated：working_on 不空就不是 idle。"""
    from tests.test_network import is_task, pair

    net = Network(ScriptedRuntime(lambda call: "好"), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    net.direct_chat(a.id, actor=alice)
    s = net.direct_chat(a.id, actor=alice, new=True)
    seq = net.bus.last_seq
    m = net.send_message(s.id, "帮我整理差旅规则", actor=alice)
    net.wait_quiet()
    evs = net.bus.since(seq)
    invoke = next(e.seq for e in evs if e.type == "runtime.invoke")
    before = [e.data for e in evs if e.type == "conversation.updated" and e.seq < invoke]
    assert before and all(d["conversation"]["status"] != "idle" for d in before)
    assert before[0]["conversation"]["title"] != "新会话" and before[0]["working_on"] == [m.id]
    last = [e.data for e in evs if e.type == "conversation.updated"][-1]
    assert last["conversation"]["status"] == "idle" and last["finished"] == [m.id]

    def h(call: ScriptCall) -> str:
        if is_task(call):
            return "结论"
        if call.turn == 1:
            call.tool("delegate", agent="B", mission="查", expected_outcome="结论")
            return "等"
        return "汇总"
    net2 = Network(ScriptedRuntime(h), tmp_path / "n2", seed=False)
    a2, b2, g2 = pair(net2)
    chat = net2.project_chat(g2.id)
    seq = net2.bus.last_seq
    net2.send_message(chat.id, "@A 查一下")
    net2.wait_quiet()
    for net_ in (net, net2):
        ups = [e.data for e in net_.bus.since(0) if e.type == "conversation.updated"]
        assert all(d["conversation"]["status"] != "idle" for d in ups if d["working_on"])


def test_waiting_on_a_person_or_a_plugin_is_not_idle(tmp_path: Path):
    """等所有者确认的回复、等人审核的席位提议、正在问插件 route 的消息：之后还会接着做（发出回复、唤醒提议的 Agent、
    交给某个成员），所以会话是 waiting、working_on 里有它们有关的消息，不推一条假的 idle；有了结果才回到 idle。"""
    from tests.test_flow import leaky, setup
    net, alice, bob, a, q, g, chat = setup(tmp_path, leaky)
    asked = net.send_message(chat.id, "@A 能便宜吗", actor=bob, background=False)
    held = next(h for h in net.store.held.values() if h.status == "pending")
    assert chat.status == "waiting" and asked.id in net.conversation_detail(chat.id, bob)["working_on"]
    seq = net.bus.last_seq
    net.decide_held(held.id, "send", actor=alice)
    last = [e.data for e in net.bus.since(seq) if e.type == "conversation.updated"][-1]
    assert last["conversation"]["status"] == "idle" and asked.id in last["finished"]

    def proposing(call: ScriptCall) -> str:
        if "propose_agent" in " ".join(call.tool_names) and call.turn == 1:
            call.tool("propose_agent", name="税务顾问", description="查进项税", reason="需要查税")
        return "好"
    net2 = Network(ScriptedRuntime(proposing), tmp_path / "n2", seed=False)
    maya, = users(net2, "maya@x.io")
    b = net2.create_agent("B", "b", [], ["delegate"], actor=maya)
    g2 = net2.create_project("P", "", [b.id], actor=maya)
    chat2 = net2.project_chat(g2.id, actor=maya)
    m2 = net2.send_message(chat2.id, "@B 报销要交税吗", actor=maya, background=False)
    p = next(iter(net2.store.proposals.values()))
    assert p.status == "pending" and chat2.status == "waiting"
    assert m2.id in net2.conversation_detail(chat2.id, maya)["working_on"]

    with net2._lock:                                                            # 问 route 期间
        net2._routing["route:msg-x"] = (chat2.id, ["msg-x"])
        assert net2._conv_status(chat2) == "waiting" and "msg-x" in net2._working_on(chat2)
        net2._routing.clear()
