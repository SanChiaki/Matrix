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
