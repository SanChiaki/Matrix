"""事件流按会话过滤：GET /api/events?conversation=…&until=idle&since=…；会话与发消息的返回带 seq。"""
from __future__ import annotations

import json
from pathlib import Path

from matrix.engine import Network
from matrix.runtime import ScriptCall, ScriptedRuntime
from tests.test_joint import _cross_handler
from tests.test_users import client, joint, users


def _events(c, **params) -> list[dict]:
    """读 SSE 直到服务端关流（until=idle）。"""
    out = []
    with c.stream("GET", "/api/events", params=params, timeout=30) as r:
        assert r.status_code == 200, r.read()
        for line in r.iter_lines():
            if line.startswith("data: "):
                out.append(json.loads(line[6:]))
    return out


def _net(tmp_path: Path):
    net = Network(ScriptedRuntime(_cross_handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    a = net.create_agent("A", "a", [], ["delegate", "web.research"], actor=alice)
    b = net.create_agent("B", "b", [], ["web.research"], actor=bob)
    g, chat = joint(net, alice, "bob@x.io", bob, [a.id])
    return net, alice, bob, a, b, g, chat


def test_filter_by_conversation_until_idle(tmp_path: Path):
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    dm = net.direct_chat(b.id, actor=bob)
    net.send_message(dm.id, "随便聊聊", background=False, actor=bob)  # 别的对话的事件：按会话过滤时不推
    c = client(net, "bob@x.io")

    snap = c.get(f"/api/conversations/{chat.id}").json()
    assert snap["seq"] == net.bus.last_seq
    sent = c.post(f"/api/conversations/{chat.id}/messages", json={"text": "@A 研究一下"}).json()
    assert isinstance(sent["seq"], int) and sent["seq"] >= snap["seq"]

    evs = _events(c, conversation=chat.id, since=sent["seq"], until="idle")
    assert evs and all(net.event_conversation(e["data"]) == chat.id for e in evs)
    assert [e["seq"] for e in evs] == sorted(e["seq"] for e in evs) and evs[0]["seq"] > sent["seq"]
    kinds = {e["type"] for e in evs}
    assert {"message.added", "conversation.updated", "run.progress"} <= kinds
    # 委托里执行方 B 是 bob 的：委托事件与 B 的过程他收得到，归在发起委托的群聊下
    assert any(e["type"] == "task.created" for e in evs)
    assert any(e["type"] == "run.progress" and e["data"]["context"] == "task" for e in evs)
    replies = [e["data"]["message"]["text"] for e in evs if e["type"] == "message.added"
               and e["data"]["message"]["role"] == "agent"]
    assert replies == ["已委托 B", "A 汇总完成"]  # 委托出去的那条和最终的那条都在，idle 之后才关流
    assert evs[-1]["type"] == "conversation.updated" and evs[-1]["data"]["conversation"]["status"] == "idle"
    assert sent["id"] in {e["data"]["message"]["id"] for e in evs if e["type"] == "message.added"}  # 从发之前接上

    # 不带 conversation：照旧是这个用户的全部（dm 的事件也在）
    every = [e for e in net.bus.since(0) if net.event_visible(e.type, e.data, bob)]
    assert any(net.event_conversation(e.data) == dm.id for e in every)


def test_filter_rejects_invisible_and_bad_until(tmp_path: Path):
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    private = net.direct_chat(a.id, actor=alice)  # alice 和自己 Agent 的私聊：bob 看不到
    c = client(net, "bob@x.io")
    r = c.get("/api/events", params={"conversation": private.id})
    assert r.status_code == 404
    assert c.get("/api/events", params={"until": "idle"}).status_code == 422
    assert c.get("/api/events", params={"conversation": [chat.id, chat.id + "x"], "until": "idle"}).status_code in (404, 422)
    assert c.get("/api/events", params={"conversation": chat.id, "until": "done"}).status_code == 422


def test_event_conversation_mapping(tmp_path: Path):
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    net.send_message(chat.id, "@A 研究一下", background=False, actor=alice)
    t = next(iter(net.store.tasks.values()))
    ec = net.event_conversation
    assert ec({"conversation_id": "c1"}) == "c1"
    assert ec({"conversation": {"id": "c2"}}) == "c2"
    assert ec({"task": {"id": t.id, "conversation_id": chat.id}}) == chat.id
    assert ec({"context_id": f"{chat.id}/{a.id}"}) == chat.id
    assert ec({"context_id": t.id}) == chat.id
    assert ec({"project": {"id": g.id}}) is None


def test_until_idle_waits_through_session_title_update(tmp_path: Path):
    """项目会话第一条消息会自动起标题：标题和 thinking 同一条推过来，不会先推一条过时的 idle（像是已经做完）；
    要等这一轮做完才关流，idle 只有最后那一条。"""
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    c = client(net, "bob@x.io")
    conv = c.post(f"/api/projects/{g.id}/sessions", json={"agent": a.id}).json()
    sent = c.post(f"/api/conversations/{conv['id']}/messages", json={"text": "@A 研究一下"}).json()
    evs = _events(c, conversation=conv["id"], since=sent["seq"], until="idle")
    raw = [e.data for e in net.bus.since(sent["seq"]) if e.type == "conversation.updated"
           and e.data["conversation"]["id"] == conv["id"]]
    assert raw[0]["conversation"]["title"] != "新会话" and raw[0]["conversation"]["status"] != "idle"
    assert [d["conversation"]["status"] for d in raw].count("idle") == 1 and raw[-1]["conversation"]["status"] == "idle"
    ups = [e["data"]["conversation"] for e in evs if e["type"] == "conversation.updated"]
    replies = [e["data"]["message"]["text"] for e in evs if e["type"] == "message.added"
               and e["data"]["message"]["role"] == "agent"]
    assert replies == ["已委托 B", "A 汇总完成"] and ups[-1]["status"] == "idle"


def test_until_idle_when_already_busy_at_connect(tmp_path: Path):
    """连上时这个会话已经在忙（上一条还在答）：流里可能没有新的 thinking，下一个 idle 就是做完。"""
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    c = client(net, "bob@x.io")
    chat.status = "thinking"
    ev = net.bus.emit("conversation.updated", conversation=chat.to_dict(full=False))  # since 之前就在忙
    net._status_log[chat.id] = [(ev.seq, "thinking")]
    seq = net.bus.last_seq
    chat.status = "idle"
    ev = net.bus.emit("conversation.updated", conversation=chat.to_dict(full=False))  # 连上之前就做完了：补推这条就关流
    net._status_log[chat.id].append((ev.seq, "idle"))
    evs = _events(c, conversation=chat.id, since=seq, until="idle")
    assert len(evs) == 1 and evs[0]["type"] == "conversation.updated"  # 推完这一条就关流


def test_conversation_filter_limit(tmp_path: Path):
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    c = client(net, "bob@x.io")
    assert c.get("/api/events", params={"conversation": [chat.id] * 21}).status_code == 422


def test_status_at(tmp_path: Path):
    """since 那一刻的状态：之前最后一次变化；记下的都在之后时按第一次变化反推；没变过就是现在的。"""
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    assert net.status_at(chat.id, 5, "thinking") == "thinking"          # 一次也没变过
    net._status_log[chat.id] = [(10, "thinking"), (20, "waiting"), (30, "idle")]
    assert net.status_at(chat.id, 15, "idle") == "thinking"
    assert net.status_at(chat.id, 30, "idle") == "idle"
    assert net.status_at(chat.id, 5, "idle") == "idle"                 # 第一次变成 thinking：之前空闲
    net._status_log[chat.id] = [(40, "idle")]
    assert net.status_at(chat.id, 35, "idle") == "thinking"            # 第一次变成 idle：之前在忙（更早的已不在记录里）


def test_reply_to_links_answers_to_the_question(tmp_path: Path):
    """回答消息的 reply_to：这一轮 @ 它的消息；委托交回后汇总的那一轮沿用发起委托那一轮的；
    两个问题排队时各自对得上；发消息的返回带 answers。"""
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    c = client(net, "bob@x.io")
    conv = c.post(f"/api/projects/{g.id}/sessions", json={"agent": a.id}).json()
    sent = c.post(f"/api/conversations/{conv['id']}/messages", json={"text": "研究一下"}).json()
    assert sent["answers"] is None and sent["mentions"] == [a.id]
    evs = _events(c, conversation=conv["id"], since=sent["seq"], until="idle")
    replies = [e["data"]["message"] for e in evs if e["type"] == "message.added" and e["data"]["message"]["role"] == "agent"]
    assert [m["text"] for m in replies] == ["已委托 B", "A 汇总完成"]
    assert all(m["reply_to"] == [sent["id"]] for m in replies)          # 委托回来的那条也对得上
    t = next(x for x in net.store.tasks.values() if x.conversation_id == conv["id"])
    assert t.reply_to == [sent["id"]]

    second = c.post(f"/api/conversations/{conv['id']}/messages", json={"text": "再研究一下"}).json()
    evs = _events(c, conversation=conv["id"], since=second["seq"], until="idle")
    replies = [e["data"]["message"] for e in evs if e["type"] == "message.added" and e["data"]["message"]["role"] == "agent"]
    assert replies and all(m["reply_to"] == [second["id"]] for m in replies)
    user_msgs = [e for e in evs if e["type"] == "message.added" and e["data"]["message"]["role"] == "user"]
    assert all(e["data"]["message"]["reply_to"] == [] for e in user_msgs)


def test_reply_to_for_queued_messages_and_resume(tmp_path: Path):
    """上一条还在答时又发了两条：走真实的发消息，排着的两条在下一轮里一起答，reply_to 两条都列；
    失败通知带 reply_to；续接的那一轮沿用上一轮的。"""
    import threading
    calls = {"n": 0}
    gate, started = threading.Event(), threading.Event()

    def handler(call: ScriptCall) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            call.fail("RUNTIME_ERROR: boom")
        if calls["n"] == 3:  # 第二个问题这一轮：卡住，等后两条排进来
            started.set()
            assert gate.wait(10)
        return f"答好了 {calls['n']}"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    g = net.create_project("P", "", [a.id], actor=alice)
    conv = net.create_session(g.id, actor=alice, agent=a.id)
    m1 = net.send_message(conv.id, "第一个问题", background=False, actor=alice)  # 这一轮失败
    fail = next(m for m in conv.messages if m.role == "system")
    assert fail.reply_to == [m1.id]
    net.resume_conversation(conv.id, a.id, actor=alice)
    net.wait_idle(conv.id)
    reply = next(m for m in reversed(conv.messages) if m.role == "agent")
    assert reply.text == "答好了 2" and reply.reply_to == [m1.id]       # 续接那一轮没有新的 @，沿用

    m2 = net.send_message(conv.id, "问题二", actor=alice)               # 后台跑，卡在 handler 里
    assert started.wait(10)
    m3 = net.send_message(conv.id, "问题三", actor=alice)
    m4 = net.send_message(conv.id, "问题四", actor=alice)
    gate.set()
    net.wait_idle(conv.id)
    replies = {m.text: m.reply_to for m in conv.messages if m.role == "agent"}
    assert replies["答好了 3"] == [m2.id]
    assert replies["答好了 4"] == [m3.id, m4.id]                         # 排着的两条一起答


def test_reply_target_rules(tmp_path: Path):
    """长期目标续跑用建目标那一轮的；定时的轮次把上一轮的回答对象清掉，之后的续接不沿用更早的问题；
    插件 route 叫来看的人的消息算回答对象，Agent 的消息不算；委托对外的视图里没有 reply_to（不变量 18）。"""
    from matrix.engine import ExecContext, new_id
    from matrix.models import Message
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    seat = net._seat(chat, a.id)
    ctx = lambda: ExecContext(kind="seat", id=f"{chat.id}/{a.id}", agent_id=a.id, conversation_id=chat.id,  # noqa: E731
                              project_id=g.id, authority=[], constraints=[], depth=0, chain=[a.id])

    net._goal_track(seat, [{"tool": "create_goal", "status": "completed",
                            "result": {"goal": {"id": "goal-1", "objective": "x", "phase": "active"}}}], ["msg-q1"])
    assert seat.goal["reply_to"] == ["msg-q1"]                          # 续跑用建目标那一轮的
    net._goal_track(seat, [{"tool": "update_goal", "status": "completed",
                            "result": {"goal": {"id": "goal-1", "objective": "x", "phase": "active"}}}], ["msg-q9"])
    assert seat.goal["reply_to"] == ["msg-q1"]                          # 同一个目标更新时不换
    seat.reply_to = ["msg-old"]
    c = ctx()
    net._reply_target(c, seat, [{"kind": "goal", "goal_id": "goal-1", "round": 1}], chat)
    assert c.reply_to == ["msg-q1"]

    seat.reply_to = ["msg-old"]
    c = ctx()
    net._reply_target(c, seat, [{"kind": "schedule", "schedule_id": "s1"}], chat)
    assert c.reply_to == [] and seat.reply_to == []                    # 定时清掉
    c = ctx()
    net._reply_target(c, seat, [{"kind": "retry"}], chat)
    assert c.reply_to == []                                            # 之后的续接不沿用更早的问题

    human = Message(id=new_id("msg"), role="user", text="大家看看", user_id=bob)
    robot = Message(id=new_id("msg"), role="agent", text="我的看法", agent_id=b.id)
    chat.messages = [*chat.messages, human, robot]
    c = ctx()
    net._reply_target(c, seat, [{"kind": "route", "message_id": human.id}, {"kind": "route", "message_id": robot.id}], chat)
    assert c.reply_to == [human.id]

    net.send_message(chat.id, "@A 研究一下", background=False, actor=alice)
    t = next(iter(net.store.tasks.values()))
    assert t.reply_to and "reply_to" not in t.to_dict()
    assert net.task_detail(t.id, bob)["reply_to"] == t.reply_to         # 看得到群聊的人：带回答对象
    assert t.to_dict(full=True)["reply_to"] == t.reply_to               # 保存的照样有


def _spy_delegator_wake(net, chat, a):
    """在“委托状态变了、委托方还没被唤醒”的空档里（委托方这一轮已经结束）刷一次状态，记下当时的会话状态。"""
    seen: list[tuple[str, str]] = []
    original = net._kick

    def kick(kind, cid):
        if kind == "seat" and cid == f"{chat.id}/{a.id}" and any(t.status.value in ("in_review", "failed")
                                                                   for t in net.store.tasks.values()):
            with net._lock:
                net._running.discard(cid)
            net._refresh_conv(chat.id)
            seen.append((next(iter(net.store.tasks.values())).status.value, chat.status))
        return original(kind, cid)

    net._kick = kick
    return seen


def test_status_not_idle_between_delivery_and_delegator_wake(tmp_path: Path):
    """交付、失败都先改委托状态、后唤醒委托方。委托方这一轮恰好在这中间结束时，会话不能算成 idle（回报和状态
    在同一把锁里进了收件箱），否则 until=idle 会在汇总回答之前关流，业务系统也会以为已经做完。"""
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    seen = _spy_delegator_wake(net, chat, a)
    seq1 = net.bus.last_seq
    net.send_message(chat.id, "@A 研究一下", background=False, actor=alice)
    assert ("in_review", "waiting") in seen and all(st != "idle" for _, st in seen)
    assert [m.text for m in chat.messages if m.role == "agent"][-2:] == ["已委托 B", "A 汇总完成"]
    assert chat.status == "idle"

    def failing(call):
        if call.context_id.startswith("task-"):
            call.fail("RUNTIME_ERROR: boom")
        return _cross_handler(call)
    net2 = Network(ScriptedRuntime(failing), tmp_path / "n2", seed=False)
    alice2, bob2 = users(net2, "alice@x.io", "bob@x.io")
    a2 = net2.create_agent("A", "a", [], ["delegate", "web.research"], actor=alice2)
    b2 = net2.create_agent("B", "b", [], ["web.research"], actor=bob2)
    g2, chat2 = joint(net2, alice2, "bob@x.io", bob2, [a2.id])
    seen2 = _spy_delegator_wake(net2, chat2, a2)
    seq2 = net2.bus.last_seq
    net2.send_message(chat2.id, "@A 研究一下", background=False, actor=alice2)
    assert ("failed", "waiting") in seen2 and all(st != "idle" for _, st in seen2)
    for net_, chat_, seq in ((net, chat, seq1), (net2, chat2, seq2)):  # 从发消息到做完只推一条 idle：最后那条
        sts = [e.data["conversation"]["status"] for e in net_.bus.since(seq)
               if e.type == "conversation.updated" and e.data["conversation"]["id"] == chat_.id]
        assert sts.count("idle") == 1 and sts[-1] == "idle", sts


def test_pending_inbox_counts_as_waiting(tmp_path: Path):
    """收件箱里还有没处理的事、已交付还没验收的委托（且委托方没卡在失败上）就是 waiting；失败停着的不算。"""
    from matrix.models import Delegation, Task, TaskStatus
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    seat = net._seat(chat, a.id)
    t = Task(id="task-review01", conversation_id=chat.id, project_id=g.id, delegator_id=a.id, delegatee_id=b.id,
             parent_task_id=None, depth=1, status=TaskStatus.IN_REVIEW,
             delegation=Delegation(mission="m", authority=[], constraints=[], expected_outcome="e"))
    with net._lock:
        net.store.tasks[t.id] = t
    net._refresh_conv(chat.id)
    assert chat.status == "waiting"                                     # 已交付、还没验收
    with net._lock:
        seat.blocked = "运行失败"
    net._refresh_conv(chat.id)
    assert chat.status == "idle"                                        # 委托方停在失败上：等人
    with net._lock:
        seat.blocked = None
        t.status = TaskStatus.COMPLETED
    net._refresh_conv(chat.id)
    assert chat.status == "idle"
    with net._lock:
        seat.inbox.append({"kind": "delivered", "task_id": "task-x"})
    net._refresh_conv(chat.id)
    assert chat.status == "waiting"
    with net._lock:
        seat.blocked = "运行失败"
    net._refresh_conv(chat.id)
    assert chat.status == "idle"
