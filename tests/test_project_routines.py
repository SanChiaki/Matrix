"""定时任务 R2（docs/scheduled-tasks.md）：项目定时——执行者（一个 Agent 或一个角色）、推送人、推送会话（定时会话）、
群聊里的定时消息、失效与修复、执行 Agent 所有者的暂停与拿掉；不变量 29。"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from matrix import auth
from matrix.engine import NOTHING_NEW, Network, NetworkError
from matrix.protocol import format_transcript
from matrix.runtime import ScriptCall, ScriptedRuntime
from matrix.server import create_app

MONDAY_9 = time.mktime((2026, 10, 26, 9, 0, 0, 0, 0, -1))  # 本地时间周一 9:00
DAY = 86400


class Bot:
    """到点的那一轮：试着登记用户任务（应被拒），按 replies 回复；其余轮次回“收到”。"""

    def __init__(self) -> None:
        self.calls: list[ScriptCall] = []
        self.results: list[str] = []
        self.replies: dict[str, str] = {}
        self.ask: dict[str, Any] = {}
        self.gate: dict[str, threading.Event] = {}

    def __call__(self, call: ScriptCall) -> str:
        self.calls.append(call)
        if "到点了" in call.prompt:
            if call.agent_id in self.gate:
                self.gate[call.agent_id].wait(10)
            if self.ask:
                self.results.append(str(call.ask(self.ask)))
            self.results.append(call.tool("open_request", title="周报", expected_outcome="周报"))
            return self.replies.get(call.agent_id, "周报写好了")
        return "收到"


def users(net: Network, *emails: str) -> list[str]:
    return [auth.register(net.store, e, "password-123")[0].id for e in emails]


def client(net: Network, email: str) -> TestClient:
    c = TestClient(create_app(net))
    assert c.post("/api/auth/login", json={"email": email, "password": "password-123"}).status_code == 200
    return c


def shared(tmp_path: Path, bot: Bot | None = None):
    """alice 主持的项目 P：alice 的 W、bob 的 B 是成员，carol 也是参与者；dave 不在项目里。角色 dev = W、B。"""
    bot = bot or Bot()
    net = Network(ScriptedRuntime(bot), tmp_path, seed=False)
    alice, bob, carol, dave = users(net, "alice@x.io", "bob@x.io", "carol@x.io", "dave@x.io")
    w = net.create_agent("W", "写周报", [], [], actor=alice)
    b = net.create_agent("B", "后端", [], [], actor=bob)
    g = net.create_project("P", "", [w.id], actor=alice)
    for who, email in ((bob, "bob@x.io"), (carol, "carol@x.io")):
        net.invite(g.id, email, actor=alice)
        net.respond_invitation(g.id, True, actor=who)
    net.add_member(g.id, b.id, actor=bob)
    net.set_project_roles(g.id, {"dev": {"name": "研发", "members": [w.id, b.id]}}, actor=alice)
    for s in list(net.store.schedules.values()):  # 注册时的早报不掺和
        s.enabled = False
    return net, bot, g, (alice, bob, carol, dave), (w, b)


def runs(net: Network, rid: str) -> list[dict[str, Any]]:
    return net.routine_runs(rid)


def when(cond, timeout: float = 5) -> Any:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if v := cond():
            return v
        time.sleep(0.02)
    raise AssertionError("条件没有满足")


# ================= 推送会话、群聊定时消息、身份 =================
def test_project_routine_runs_in_its_own_session_and_leaves_a_note_in_the_chat(tmp_path: Path):
    """不变量 29：bob 建一个叫 alice 的 W 的项目定时，只推给 bob：默认新开一个定时会话，只有 bob 看得到；
    到点群聊里留一条 role=routine 的消息（没有 user_id、不唤醒群聊席位），这一轮在定时会话里跑、以 W 的所有者运行、
    不能登记用户任务；推送人改成全体后 alice 也看得到。"""
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    v = net.create_routine(bob, "周报", "整理上周进展", project_id=g.id, cron="0 9 * * *", agent_id="W",
                           recipients=["bob@x.io"])
    assert v["scope"] == "project" and v["agent_id"] == w.id and v["recipients"] == [bob] and v["owner_id"] == bob
    conv = net.store.conversations[v["conversation_id"]]
    assert conv.kind == "routine" and conv.project_id == g.id and conv.routine_id == v["id"] and conv.agent_id == w.id
    assert net.can_see_conv(conv, bob) and not net.can_see_conv(conv, alice) and not net.can_see_conv(conv, carol)
    assert client(net, "alice@x.io").get(f"/api/conversations/{conv.id}").status_code == 404
    assert conv.id in [c["id"] for c in net.snapshot(bob)["conversations"]]
    assert conv.id not in [c["id"] for c in net.snapshot(alice)["conversations"]]
    assert conv.id in [c["id"] for c in net.sessions(g.id, actor=bob)]
    assert net.schedules(bob) == []  # 旧的个人定时接口只有个人定时
    chat = net._project_chat(g)
    seats_before = set(chat.seats)

    assert net.run_schedules(MONDAY_9) == 1
    net.wait_quiet()
    note = [m for m in chat.messages if m.role == "routine"]
    assert len(note) == 1 and note[0].user_id is None and note[0].mentions == [w.id]
    assert note[0].routine["title"] == "周报" and note[0].routine["conversation_id"] == conv.id
    assert note[0].routine["results"] == {w.id: "done"}
    assert set(chat.seats) == seats_before  # 推送会话不是群聊：群聊席位不因它醒
    assert [m.role for m in conv.messages] == ["routine", "agent"] and conv.messages[1].agent_id == w.id
    assert bot.calls[-1].agent_id == w.id and bot.calls[-1].context_id == f"{conv.id}/{w.id}"
    assert "## 定时「周报」到点了" in bot.calls[-1].prompt
    assert "定时会话「定时：周报」" in bot.calls[-1].prompt and "bob@x.io" in bot.calls[-1].prompt  # 开场说明：推送人看得到
    assert "私聊" not in bot.calls[-1].prompt.split("## 你的权限")[0]
    assert not net.store.requests and "只有人交代的事" in bot.results[-1]  # 定时轮次没有下发人（不变量 10）
    r, = runs(net, v["id"])
    assert r["status"] == "done" and r["targets"] == [{"agent_id": w.id, "status": "done", "reason": ""}]
    assert r["chat_message_id"] == note[0].id
    # 群聊里所有参与者都看得到这一条；读工具读得到，渲染成“定时任务”而不是谁说的
    assert net.can_see_message(note[0], carol)
    text = format_transcript([note[0]], b.id, net._name)
    assert "[定时任务「周报」@W] 整理上周进展" in text and "@ 你" not in text

    net.update_routine(v["id"], {"recipients": "all"}, actor=bob)
    assert net.can_see_conv(conv, alice) and net.can_see_conv(conv, carol)
    assert not net.can_see_conv(conv, dave)
    # 推送人能在定时会话里接着说：没 @ 时交给执行者；看不到的人发不了
    net.send_message(conv.id, "再补一句：按负责人分组", actor=carol, background=False)
    net.wait_quiet()
    assert conv.messages[-1].role == "agent" and conv.messages[-1].agent_id == w.id
    with pytest.raises(NetworkError, match="unknown"):
        net.send_message(conv.id, "我也来", actor=dave, background=False)


def test_push_to_the_group_chat_and_nothing_new(tmp_path: Path):
    """推送会话选群聊：这一轮就在群聊里跑，回复直接在群聊里；回复 NOTHING_NEW 时不发，群聊那一行标“没有新情况”。
    项目会话只有推送人正好是它的主人一个人时能选。"""
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    chat = net._project_chat(g)
    v = net.create_routine(alice, "站会", "说说今天做什么", project_id=g.id, cron="0 9 * * *", agent_id=w.id,
                           conversation="chat")
    assert v["conversation_id"] == chat.id
    net.run_schedules(MONDAY_9)
    net.wait_quiet()
    assert [m.role for m in chat.messages[-2:]] == ["routine", "agent"]
    bot.replies[w.id] = NOTHING_NEW
    net.run_schedules(MONDAY_9 + DAY)
    net.wait_quiet()
    last = chat.messages[-1]
    assert last.role == "routine" and last.routine["results"] == {w.id: "nothing_new"}
    assert runs(net, v["id"])[0]["status"] == "nothing_new"
    # 项目会话：只有推送人是它的主人一个人时能选
    sess = net.create_session(g.id, actor=bob)
    with pytest.raises(NetworkError, match="主人"):
        net.create_routine(bob, "x", "y", project_id=g.id, cron="0 9 * * *", agent_id=w.id, conversation=sess.id)
    ok = net.create_routine(bob, "x", "y", project_id=g.id, cron="0 9 * * *", agent_id=w.id, conversation=sess.id,
                            recipients=[bob])
    assert ok["conversation_id"] == sess.id
    with pytest.raises(NetworkError, match="项目会话"):
        net.update_routine(ok["id"], {"recipients": "all"}, actor=bob)


# ================= 角色 =================
def test_role_routine_calls_the_members_at_fire_time(tmp_path: Path):
    """角色：到点按角色当时的成员叫，各一个席位并行跑、各记各的；角色换人后下一次叫新的人；
    所有者把自己的 Agent 拿掉只影响它；角色空了 failed、连续 3 次暂停；角色删了 role_gone；个人定时不能选角色。"""
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    v = net.create_routine(carol, "周报", "各自汇报", project_id=g.id, cron="0 9 * * *", role="研发")
    assert v["role"] == "dev" and v["agent_id"] == "" and {x["id"] for x in v["executors"]} == {w.id, b.id}
    conv = net.store.conversations[v["conversation_id"]]
    assert conv.agent_id is None  # 角色没有默认回答的成员
    net.run_schedules(MONDAY_9)
    net.wait_quiet()
    r = runs(net, v["id"])[0]
    assert r["status"] == "done" and r["role"] == "dev"
    assert {t["agent_id"]: t["status"] for t in r["targets"]} == {w.id: "done", b.id: "done"}
    assert {m.agent_id for m in conv.messages if m.role == "agent"} == {w.id, b.id}
    # bob 把自己的 B 拿掉：只影响 B；alice 不能拿掉 bob 的 Agent
    with pytest.raises(NetworkError, match="所有者"):
        net.set_routine_agent(v["id"], b.id, False, actor=alice)
    net.set_routine_agent(v["id"], b.id, False, actor=bob)
    assert any("B 不再参加定时任务「周报」" in m.text for m in net._project_chat(g).messages)
    net.run_schedules(MONDAY_9 + DAY)
    net.wait_quiet()
    assert [t["agent_id"] for t in runs(net, v["id"])[0]["targets"]] == [w.id]
    net.set_routine_agent(v["id"], b.id, True, actor=bob)
    # 角色换人：只剩 B
    net.set_project_roles(g.id, {"dev": {"name": "研发", "members": [b.id]}}, actor=alice)
    net.run_schedules(MONDAY_9 + 2 * DAY)
    net.wait_quiet()
    assert [t["agent_id"] for t in runs(net, v["id"])[0]["targets"]] == [b.id]
    # 角色空了：failed，连续 3 次暂停
    net.set_project_roles(g.id, {"dev": {"name": "研发", "members": []}}, actor=alice)
    for i in range(3):
        net.run_schedules(MONDAY_9 + (3 + i) * DAY)
    s = net.store.schedules[v["id"]]
    assert runs(net, v["id"])[0]["status"] == "failed" and "没有成员" in runs(net, v["id"])[0]["reason"]
    assert not s.enabled and s.paused_reason == "failures"
    # 角色删了：role_gone；换成一个 Agent 就恢复
    net.set_project_roles(g.id, {}, actor=alice)
    s.enabled, s.paused_reason, s.failures = True, "", 0
    net.run_schedules(MONDAY_9 + 7 * DAY)
    assert not s.enabled and s.paused_reason == "role_gone"
    with pytest.raises(NetworkError, match="角色"):
        net.update_routine(s.id, {"enabled": True}, actor=carol)
    net.update_routine(s.id, {"agent_id": w.id}, actor=carol)
    assert s.enabled and s.agent_id == w.id and s.role == "" and conv.agent_id == w.id
    # 个人定时不能选角色；项目定时执行者二选一
    with pytest.raises(NetworkError, match="角色"):
        net.create_routine(alice, "x", "y", cron="0 9 * * *", role="dev")
    with pytest.raises(NetworkError, match="二选一"):
        net.create_routine(alice, "x", "y", project_id=g.id, cron="0 9 * * *")


def test_overlap_is_per_agent(tmp_path: Path):
    """重叠按（定时，Agent）算：上一次叫到的 W 还没跑完，只跳过 W，B 照常。"""
    bot = Bot()
    net, _, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path, bot)
    bot.gate[w.id] = threading.Event()
    v = net.create_routine(alice, "盯着", "看一眼 CI", project_id=g.id, cron="* * * * *", role="dev")
    net.run_schedules(MONDAY_9)
    first = lambda: {t["agent_id"]: t["status"] for t in runs(net, v["id"])[0]["targets"]}  # noqa: E731
    when(lambda: first()[b.id] == "done")  # B 跑完了，W 还卡着
    net.run_schedules(MONDAY_9 + 60)
    second = runs(net, v["id"])[0]
    assert {t["agent_id"]: t["status"] for t in second["targets"]}[w.id] == "skipped"
    assert {t["agent_id"]: t["status"] for t in second["targets"]}[b.id] in ("delivered", "done")
    bot.gate[w.id].set()
    net.wait_quiet()
    assert runs(net, v["id"])[1]["status"] == "done"


# ================= 失效与修复 =================
def test_breakage_pauses_and_repair_resumes(tmp_path: Path):
    """第 7 节：执行 Agent 被移出 → agent_gone，换了就恢复；推送人走光 → no_recipients；
    创建人离开不影响；推送会话被归档 → conversation_gone；删项目时定时一并删、定时会话归档留给删时的推送人。"""
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    v = net.create_routine(carol, "周报", "整理", project_id=g.id, cron="0 9 * * *", agent_id=b.id,
                           recipients=[alice, carol])
    s = net.store.schedules[v["id"]]
    net.remove_member(g.id, b.id, actor=bob)
    assert not s.enabled and s.paused_reason == "agent_gone"
    assert any("定时任务「周报」已暂停" in m.text for m in net._project_chat(g).messages)
    net.update_routine(s.id, {"agent_id": w.id}, actor=alice)
    assert s.enabled and s.paused_reason == ""
    net.leave_project(g.id, actor=carol)  # 创建人离开：从名单里去掉，定时照常
    assert s.enabled and s.recipients == [alice]
    p2 = net.create_routine(bob, "b 的", "整理", project_id=g.id, cron="0 9 * * *", agent_id=w.id, recipients=[bob])
    net.leave_project(g.id, actor=bob)
    s2 = net.store.schedules[p2["id"]]
    assert not s2.enabled and s2.paused_reason == "no_recipients"
    with pytest.raises(NetworkError, match="推送人"):
        net.update_routine(s2.id, {"enabled": True}, actor=alice)
    net.update_routine(s2.id, {"recipients": "all"}, actor=alice)  # 主持人选推送人：恢复
    assert s2.enabled
    # 推送会话被归档
    conv = net.store.conversations[s.conversation_id]
    conv.archived = True
    net.run_schedules(MONDAY_9)
    assert not s.enabled and s.paused_reason == "conversation_gone"
    net.update_routine(s.id, {"conversation": "new"}, actor=alice)
    assert s.enabled and s.conversation_id != conv.id
    # 删项目
    net.wait_quiet()
    rconv = net.store.conversations[s.conversation_id]
    net.delete_project(g.id, actor=alice)
    assert s.id not in net.store.schedules and not net.store.runs_of(s.id)
    assert rconv.archived and rconv.viewers == [alice] and net.can_see_conv(rconv, alice)
    assert not net.can_see_conv(rconv, bob)


def test_deleting_a_routine_archives_its_session(tmp_path: Path):
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    v = net.create_routine(bob, "周报", "整理", project_id=g.id, cron="0 9 * * *", agent_id=w.id, recipients=[bob])
    conv = net.store.conversations[v["conversation_id"]]
    with pytest.raises(NetworkError, match="不能删除"):
        net.delete_conversation(conv.id, actor=bob)
    net.delete_routine(v["id"], actor=bob)
    assert conv.archived and conv.viewers == [bob] and net.can_see_conv(conv, bob)
    assert not net.can_see_conv(conv, alice)
    net.delete_conversation(conv.id, actor=bob)


# ================= 权限 =================
def test_who_can_do_what(tmp_path: Path):
    """第 6 节：参与者都看得到项目定时，推送会话只有推送人打得开；改、停、删、现在跑一次是推送人与主持人；
    执行 Agent 的所有者能暂停（单个 Agent）；执行记录给推送人、主持人和执行 Agent 的所有者；项目外的人 404。"""
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    cb, cc, cd, ca = (client(net, e) for e in ("bob@x.io", "carol@x.io", "dave@x.io", "alice@x.io"))
    r = cb.post("/api/routines", json={"title": "周报", "instruction": "整理", "cron": "0 9 * * *",
                                       "project_id": g.id, "agent_id": w.id, "recipients": [bob]})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    conv_id = r.json()["conversation_id"]
    assert cc.get(f"/api/routines/{rid}").status_code == 200  # 参与者看得到定时
    assert cc.get(f"/api/routines/{rid}").json()["conversation"]["can_open"] is False
    assert cc.get(f"/api/conversations/{conv_id}").status_code == 404  # 推送会话只有推送人
    assert cd.get(f"/api/routines/{rid}").status_code == 404  # 项目外
    assert [x["id"] for x in cc.get(f"/api/routines?project_id={g.id}").json()] == [rid]
    assert cd.get("/api/routines").json() == []
    assert cc.patch(f"/api/routines/{rid}", json={"title": "改"}).status_code == 409  # 不是推送人
    assert cc.post(f"/api/routines/{rid}/run").status_code == 409
    assert cc.get(f"/api/routines/{rid}/runs").status_code == 409
    assert cc.delete(f"/api/routines/{rid}").status_code == 409
    assert ca.patch(f"/api/routines/{rid}", json={"title": "主持人改的"}).status_code == 200  # 主持人
    assert cb.patch(f"/api/routines/{rid}", json={"enabled": False}).json()["enabled"] is False  # 推送人
    assert cb.patch(f"/api/routines/{rid}", json={"enabled": True}).json()["enabled"] is True
    assert cb.patch(f"/api/routines/{rid}", json={"recipients": ["dave@x.io"]}).status_code == 409  # 不是参与者
    # 现在跑一次
    run = cb.post(f"/api/routines/{rid}/run").json()
    net.wait_quiet()
    assert run["routine_id"] == rid and cb.get(f"/api/routines/{rid}/runs").json()[0]["status"] == "done"
    # 执行 Agent（W）的所有者 alice：暂停；推送人恢复不了，所有者放回来才行
    assert [x["id"] for x in ca.get("/api/routines?filter=my_agents").json()] == [rid]
    assert [x["id"] for x in cb.get("/api/routines?filter=inbox").json()] == [rid]
    assert cb.put(f"/api/routines/{rid}/agents/{w.id}", json={"participate": False}).status_code == 409
    v = ca.put(f"/api/routines/{rid}/agents/{w.id}", json={"participate": False}).json()
    assert v["enabled"] is False and v["paused_reason"] == "agent_paused"
    assert cb.patch(f"/api/routines/{rid}", json={"enabled": True}).status_code == 409
    assert ca.put(f"/api/routines/{rid}/agents/{w.id}", json={"participate": True}).json()["enabled"] is True
    # 换执行者后从下一次起生效、旧记录不变
    old = cb.get(f"/api/routines/{rid}/runs").json()
    cb.patch(f"/api/routines/{rid}", json={"agent_id": b.id})
    assert cb.get(f"/api/routines/{rid}/runs").json() == old
    # 事件：只给看得到的人
    assert net.event_visible("routine.updated", {"routine_id": rid, "project_id": g.id}, carol)
    assert not net.event_visible("routine.updated", {"routine_id": rid, "project_id": g.id}, dave)
    assert cb.delete(f"/api/routines/{rid}").status_code == 200


def test_questions_go_to_the_recipients(tmp_path: Path):
    """运行中提问发给推送人，任一个推送人回答都算。"""
    bot = Bot()
    bot.ask = {"id": "fmt", "question": "按什么分组？", "header": "分组", "options": [{"label": "按人"}, {"label": "按任务"}]}
    net, _, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path, bot)
    v = net.create_routine(alice, "周报", "整理", project_id=g.id, cron="0 9 * * *", agent_id=w.id,
                           recipients=[bob, carol])
    net.run_schedules(MONDAY_9)
    deadline = time.time() + 5
    while time.time() < deadline and not net.pending_questions(carol):
        time.sleep(0.02)
    q, = net.pending_questions(carol)
    assert {q.target_user_id, *q.also_users} == {bob, carol}
    assert net.pending_questions(bob) and not net.pending_questions(alice)
    net.answer_question(q.id, [{"id": "fmt", "selected": ["按任务"]}], actor=carol)
    net.wait_quiet()
    assert "按任务" in bot.results[0] and runs(net, v["id"])[0]["status"] == "done"


# ================= 审查后补的 =================
def test_a_rejected_edit_touches_nothing_else(tmp_path: Path):
    """改动校验没过：定时一个字段都不改，旧的定时会话也不归档、默认回答的成员不换。"""
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    v = net.create_routine(bob, "周报", "整理", project_id=g.id, cron="0 9 * * *", agent_id=b.id, recipients=[bob])
    conv = net.store.conversations[v["conversation_id"]]
    s = net.store.schedules[v["id"]]
    net.set_routine_agent(s.id, b.id, False, actor=bob)  # 暂停（agent_paused）
    before = len(net.store.conversations)
    with pytest.raises(NetworkError, match="所有者暂停"):
        net.update_routine(s.id, {"conversation": "new", "enabled": True}, actor=bob)
    assert not conv.archived and s.conversation_id == conv.id and len(net.store.conversations) == before
    # 换推送会话成功时：旧的定时会话归档，留给换之前的推送人
    net.set_routine_agent(s.id, b.id, True, actor=bob)
    net.update_routine(s.id, {"conversation": "new", "recipients": "all"}, actor=bob)
    assert conv.archived and conv.viewers == [bob] and net.can_see_conv(conv, bob) and not net.can_see_conv(conv, carol)
    # 换执行者没过（推送人都走了还要打开）：新定时会话的默认回答成员不跟着换
    v2 = net.create_routine(carol, "日报", "整理", project_id=g.id, cron="0 9 * * *", agent_id=w.id, recipients=[carol])
    conv2 = net.store.conversations[v2["conversation_id"]]
    net.leave_project(g.id, actor=carol)
    with pytest.raises(NetworkError, match="推送人"):
        net.update_routine(v2["id"], {"role": "dev", "enabled": True}, actor=alice)
    assert conv2.agent_id == w.id and net.store.schedules[v2["id"]].agent_id == w.id


def test_putting_an_agent_back_while_something_else_is_broken(tmp_path: Path):
    """所有者放回自己的 Agent：放回照做；还有别的没修好时不报错，定时仍停着，原因换成真正挡着的那个。"""
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    v = net.create_routine(bob, "周报", "整理", project_id=g.id, cron="0 9 * * *", agent_id=w.id, recipients=[bob])
    s = net.store.schedules[v["id"]]
    net.set_routine_agent(s.id, w.id, False, actor=alice)
    net.store.conversations[s.conversation_id].archived = True
    view = net.set_routine_agent(s.id, w.id, True, actor=alice)
    assert w.id not in s.excluded_agents and not view["enabled"] and view["paused_reason"] == "conversation_gone"
    assert any("但定时仍暂停" in m.text for m in net._project_chat(g).messages)
    net.update_routine(s.id, {"conversation": "new"}, actor=bob)
    assert s.enabled


def test_agent_names_with_spaces_keep_the_instruction_whole(tmp_path: Path):
    """定时消息里的指令原文存在 routine.instruction：名字里有空格也不会被截错；旧数据按名字整段去掉开头的 @。"""
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    ps = net.create_agent("Product Strategy Agent", "产品", [], [], actor=alice)
    net.add_member(g.id, ps.id, actor=alice)
    v = net.create_routine(alice, "周报", "写 周报 给大家", project_id=g.id, cron="0 9 * * *", agent_id=ps.id,
                           conversation="chat")
    net.run_schedules(MONDAY_9)
    net.wait_quiet()
    m = next(x for x in net._project_chat(g).messages if x.role == "routine")
    assert m.routine["instruction"] == "写 周报 给大家"
    assert "[定时任务「周报」@Product Strategy Agent] 写 周报 给大家" in format_transcript([m], w.id, net._name)
    m.routine = {k: x for k, x in m.routine.items() if k != "instruction"}  # 旧数据
    assert "@Product Strategy Agent] 写 周报 给大家" in format_transcript([m], w.id, net._name)
    assert runs(net, v["id"])[0]["status"] == "done"


def test_questions_from_a_group_chat_round_go_to_the_recipients(tmp_path: Path):
    """推送会话是群聊时，定时轮次的提问也交给推送人，不交给最近 @ 过它的人。"""
    bot = Bot()
    bot.ask = {"id": "fmt", "question": "按什么分组？", "header": "分组", "options": [{"label": "按人"}, {"label": "按任务"}]}
    net, _, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path, bot)
    chat = net._project_chat(g)
    net.send_message(chat.id, "@W 你好", actor=carol, background=False)
    net.wait_quiet()
    net.create_routine(alice, "周报", "整理", project_id=g.id, cron="0 9 * * *", agent_id=w.id,
                       conversation="chat", recipients=[bob])
    net.run_schedules(MONDAY_9)
    q, = when(lambda: net.pending_questions(bob))
    assert q.target_user_id == bob and not net.pending_questions(carol)
    net.answer_question(q.id, [{"id": "fmt", "selected": ["按人"]}], actor=bob)
    net.wait_quiet()


def test_results_reach_the_recipients(tmp_path: Path):
    """有结果时提醒推送人（4.1）：推送会话标上 result_at（侧栏未读）；IM 推到推送人开了推送的绑定，别人不推；
    没有新情况不提醒。"""
    from matrix.im.bridge import ImBridge
    from matrix.im.fake import FakeDriver

    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    FakeDriver.instances.clear()
    br = ImBridge(net, {FakeDriver.kind: FakeDriver})
    br.start()
    try:
        drivers = {}
        for who, sender in ((bob, "u-bob"), (carol, "u-carol")):
            net.ensure_assistant(who)
            out = br.create_channel("fake", {"bot": who, "token": "tok"}, who)
            drivers[who] = FakeDriver.instances[-1]
            drivers[who].say(sender, out["code"])
            br.flush()
        for s in net.store.schedules.values():  # 有了助理就有默认早报：不掺和
            s.enabled = False
        v = net.create_routine(alice, "周报", "整理", project_id=g.id, cron="0 9 * * *", agent_id=w.id,
                               recipients=[bob])
        conv = net.store.conversations[v["conversation_id"]]
        net.run_schedules(MONDAY_9)
        net.wait_quiet()
        br.flush()
        assert conv.result_at == conv.messages[-1].ts and net.conversation_view(conv, bob)["result_at"]
        pushed = drivers[bob].texts("push")
        assert len(pushed) == 1 and "定时任务「周报」有结果" in pushed[0] and "周报写好了" in pushed[0]
        assert drivers[carol].texts("push") == []
        assert net.event_visible("routine.result", {"routine_id": v["id"], "conversation_id": conv.id,
                                                    "message_id": conv.messages[-1].id, "users": [bob]}, bob)
        assert not net.event_visible("routine.result", {"routine_id": v["id"], "conversation_id": conv.id,
                                                        "message_id": conv.messages[-1].id, "users": [bob]}, carol)
        bot.replies[w.id] = NOTHING_NEW
        at = conv.result_at
        net.run_schedules(MONDAY_9 + DAY)
        net.wait_quiet()
        br.flush()
        assert conv.result_at == at and len(drivers[bob].texts("push")) == 1
    finally:
        br.stop()


def test_a_stuck_member_counts_as_a_failure(tmp_path: Path):
    """角色定时里有成员的席位卡着（送不到）：别的成员做完了也算这一次失败，连续 3 次暂停，不会一直悄悄不跑。"""
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    v = net.create_routine(alice, "周报", "整理", project_id=g.id, cron="0 9 * * *", role="dev")
    conv = net.store.conversations[v["conversation_id"]]
    net._seat(conv, b.id).blocked = "上一轮出错"
    s = net.store.schedules[v["id"]]
    for i in range(3):
        net.run_schedules(MONDAY_9 + i * DAY)
        net.wait_quiet()
    r = runs(net, v["id"])[0]
    assert {t["agent_id"]: t["status"] for t in r["targets"]} == {w.id: "done", b.id: "failed"}
    assert not s.enabled and s.paused_reason == "failures"


def test_only_people_who_manage_the_routine_can_clear_its_session(tmp_path: Path):
    """清空定时会话：只给能管这个定时的人（推送人与主持人）；定时删了以后只读，谁也不能清空。"""
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    v = net.create_routine(carol, "周报", "整理", project_id=g.id, cron="0 9 * * *", agent_id=w.id,
                           recipients=[bob, carol])
    conv = net.store.conversations[v["conversation_id"]]
    net.run_schedules(MONDAY_9)
    net.wait_quiet()
    assert net.conversation_view(conv, bob)["can_clear"]
    net.update_routine(v["id"], {"recipients": [bob]}, actor=alice)
    assert net.conversation_view(conv, bob)["can_clear"]
    with pytest.raises(NetworkError, match="unknown"):  # carol 已不是推送人：看都看不到
        net.clear_conversation(conv.id, actor=carol)
    net.clear_conversation(conv.id, actor=bob)
    assert conv.messages == []
    net.delete_routine(v["id"], actor=alice)
    with pytest.raises(NetworkError, match="只读"):
        net.clear_conversation(conv.id, actor=bob)


def test_the_creator_is_only_a_record(tmp_path: Path):
    """定时会话的 owner_id 只是建定时的人：他不是推送人时，看不到会话、也看不到从会话发起的委托。"""
    net, bot, g, (alice, bob, carol, dave), (w, b) = shared(tmp_path)
    v = net.create_routine(carol, "周报", "整理", project_id=g.id, cron="0 9 * * *", agent_id=w.id, recipients=[bob])
    conv = net.store.conversations[v["conversation_id"]]
    assert conv.owner_id == carol and not net.can_see_conv(conv, carol)
    from types import SimpleNamespace
    t = SimpleNamespace(id="task-x", conversation_id=conv.id, owners=[])  # 没记两端所有者的旧委托
    assert not net.can_see_task(t, carol) and net.can_see_task(t, bob)
