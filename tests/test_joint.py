"""联合项目（不变量 13、16）与项目档案（不变量 17）。"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from matrix import auth
from matrix.engine import Network, NetworkError
from matrix.models import TaskStatus
from matrix.runtime import ScriptCall, ScriptedRuntime
from tests.test_users import client, joint, users


def is_task(call: ScriptCall) -> bool:
    return call.context_id.startswith("task-")


# ================= 联合项目：参与者 =================
def test_invite_accept_leave(tmp_path: Path):
    net = Network(ScriptedRuntime(lambda call: "ok"), tmp_path, seed=False)
    alice, bob, carol = users(net, "alice@x.io", "bob@x.io", "carol@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    b = net.create_agent("B", "b", [], [], actor=bob)
    g = net.create_project("J", "跨团队", [a.id], actor=alice)
    net.invite(g.id, "bob@x.io", actor=alice)
    # 接受之前：bob 只看得到邀请（名称、主持人），看不到项目与群聊
    assert net.invitations(bob) == [{"project_id": g.id, "name": "J", "description": "跨团队", "host": "alice@x.io"}]
    assert net.snapshot(bob)["projects"] == []
    with pytest.raises(NetworkError, match="unknown project"):
        net.project_chat(g.id, actor=bob)
    with pytest.raises(NetworkError, match="unknown invitation"):
        net.respond_invitation(g.id, True, actor=carol)
    with pytest.raises(NetworkError, match="unknown project"):
        net.invite(g.id, "carol@x.io", actor=bob)  # 还没接受：项目对他不存在
    net.respond_invitation(g.id, True, actor=bob)
    with pytest.raises(NetworkError, match="主持人"):
        net.invite(g.id, "carol@x.io", actor=bob)
    assert [x["id"] for x in net.snapshot(bob)["projects"]] == [g.id]
    assert "invited" not in net.snapshot(bob)["projects"][0]  # 邀请名单只给主持人
    assert b.id not in g.member_ids  # 助理不会自己进项目（不变量 18）：要用就自己加
    net.add_member(g.id, b.id, actor=bob)
    # bob 能看到 alice 的 Agent 的名片，但不能私聊、不能改、不能拉进自己的群
    seen = {x["name"]: x for x in net.snapshot(bob)["agents"]}
    assert seen["A"]["mine"] is False and seen["A"]["owner_email"] == "alice@x.io" and "model" not in seen["A"]
    with pytest.raises(NetworkError, match="unknown agent"):
        net.direct_chat(a.id, actor=bob)
    with pytest.raises(NetworkError, match="unknown agent"):
        net.create_project("Mine", "", [a.id], actor=bob)
    # 参与者只能移出自己的 Agent；不能改名、删群
    a2 = net.create_agent("A2", "a2", [], [], actor=alice)
    net.add_member(g.id, a2.id, actor=alice)
    with pytest.raises(NetworkError, match="不是你的 Agent"):
        net.remove_member(g.id, a2.id, actor=bob)
    with pytest.raises(NetworkError, match="不是你的 Agent"):  # 别人的助理也一样：参与者移不了
        net.remove_member(g.id, a.id, actor=bob)
    net.remove_member(g.id, a2.id, actor=alice)
    with pytest.raises(NetworkError, match="主持人"):
        net.update_project(g.id, name="改名", actor=bob)
    with pytest.raises(NetworkError, match="主持人"):
        net.delete_project(g.id, actor=bob)
    with pytest.raises(NetworkError, match="主持人不能退出"):
        net.leave_project(g.id, actor=alice)
    # 退出：bob 的 Agent 一并移出，之后看不到项目与群聊
    chat = net.project_chat(g.id, actor=alice)
    net.leave_project(g.id, actor=bob)
    assert net.store.projects[g.id].member_ids == [a.id]
    assert net.snapshot(bob)["projects"] == [] and all(c["id"] != chat.id for c in net.snapshot(bob)["conversations"])
    with pytest.raises(NetworkError, match="unknown conversation"):
        net.conversation_detail(chat.id, actor=bob)
    events = [m.text for m in chat.messages if m.role == "event"]
    assert events[0].startswith("项目开始与他人共享")
    assert "bob@x.io 加入了项目" in events and "B 离开了项目（所有者已退出）" in events
    assert "bob@x.io 退出了项目" in events
    assert not net.store.projects[g.id].shared  # 最后一个参与者走了：回到只有所有者


def test_host_removes_participant_and_any_agent(tmp_path: Path):
    net = Network(ScriptedRuntime(lambda call: "ok"), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    b1, b2 = (net.create_agent(n, n, [], [], actor=bob) for n in ("B1", "B2"))
    g, _ = joint(net, alice, "bob@x.io", bob)
    assert b1.id in g.member_ids  # joint() 替 bob 加了助理
    net.add_member(g.id, b2.id, actor=bob)
    net.remove_member(g.id, b2.id, actor=alice)  # 主持人能移出任何 Agent
    assert net.store.projects[g.id].member_ids == [b1.id]
    net.remove_participant(g.id, bob, actor=alice)
    assert net.store.projects[g.id].member_ids == [] and net.store.projects[g.id].participants == []
    assert net.snapshot(bob)["projects"] == []


# ================= 联合项目：可见性 =================
def _cross_handler(call: ScriptCall) -> str:
    """A（alice 的）被 @ 后委托 B（bob 的）；B 交付；A 验收后回复。"""
    if is_task(call):
        call.use("web_search", {"query": "B 的检索"})
        return "B 的结论"
    if call.can_delegate and call.turn == 1:
        call.say("A 的思考过程")
        call.tool("delegate", agent="B", mission="查竞品", expected_outcome="摘要")
        return "已委托 B"
    return "A 汇总完成"


def test_cross_owner_delegation_follows_the_conversation(tmp_path: Path):
    """不变量 1、2、13：委托跟着它所在的对话走——群里的人都看得到委托本身（交代、状态、交付、工具记录、实时过程）；
    不在项目里的人看不到；带原始工具参数的运行事件只给 Agent 的所有者。"""
    net = Network(ScriptedRuntime(_cross_handler), tmp_path, seed=False)
    alice, bob, carol, eve = users(net, "alice@x.io", "bob@x.io", "carol@x.io", "eve@x.io")
    a = net.create_agent("A", "a", [], ["delegate", "web.research"], actor=alice)
    b = net.create_agent("B", "b", [], ["web.research"], actor=bob)
    c = net.create_agent("C", "c", [], [], actor=carol)
    g, chat = joint(net, alice, "bob@x.io", bob, [a.id])
    net.invite(g.id, "carol@x.io", actor=alice)
    net.respond_invitation(g.id, True, actor=carol)
    net.add_member(g.id, c.id, actor=carol)
    assert b.id in g.member_ids and c.id in g.member_ids
    net.send_message(chat.id, "@A 研究一下", background=False, actor=carol)  # 任何参与者能 @ 任何成员
    t = next(iter(net.store.tasks.values()))
    assert t.status == TaskStatus.COMPLETED and sorted(t.owners) == sorted([alice, bob])
    assert t.granted_authority == ["web.research"]  # 跨所有者的委托：权限照样只收窄
    # 委托跟着群聊走：两端的所有者、群里别的人都看得到；不在项目里的人看不到
    for u in (alice, bob, carol):
        d = net.task_detail(t.id, u)
        assert d["id"] == t.id and d["result"]["report"] == "B 的结论" and d["evidence"]
    with pytest.raises(NetworkError, match="unknown task"):
        net.task_detail(t.id, eve)

    # 群聊：所有人都看到 A 的最终回复、过程和它发起的委托
    view = lambda u: net.conversation_detail(chat.id, u)  # noqa: E731
    reply = lambda u: next(m for m in view(u)["messages"] if m["role"] == "agent" and m["text"] == "已委托 B")  # noqa: E731
    assert reply(alice)["steps"] and reply(alice)["task_ids"] == [t.id]
    assert reply(carol)["steps"] == reply(alice)["steps"] and reply(carol)["task_ids"] == [t.id]
    assert reply(bob)["task_ids"] == [t.id] and reply(bob)["steps"] == reply(alice)["steps"]
    assert any(st["kind"] == "tool" and st["tool"].endswith("delegate") and st["brief"] == "B" for st in reply(carol)["steps"])  # 看得到交给了谁
    assert [x["id"] for x in view(carol)["tasks"]] == [t.id] == [x["id"] for x in view(bob)["tasks"]]
    assert "audience" not in reply(alice) and "private_to" not in reply(alice)
    # 事件流同样过滤
    evs = net.bus.since(0)
    seen = lambda u, typ: [e for e in evs if e.type == typ and net.event_visible(e.type, e.data, u)]  # noqa: E731
    assert seen(alice, "task.created") and seen(bob, "task.created") and seen(carol, "task.created")
    assert not seen(eve, "task.created")
    progress_of = lambda u: {e.data["context_id"] for e in seen(u, "run.progress")}  # noqa: E731
    for u in (alice, bob, carol):                                 # 席位与委托里的过程都给群里的人
        assert progress_of(u) == {f"{chat.id}/{a.id}", t.id}
    assert progress_of(eve) == set()
    msg_events = [net.event_view(e.type, e.data, carol) for e in evs if e.type == "message.added"]
    assert any(m and m["message"]["steps"] for m in msg_events)
    # 带原始工具参数的运行事件（tool.call、runtime.invoke）仍只给 Agent 的所有者：放开的只有压过的 run.progress
    raw = [e for e in evs if e.type in ("tool.call", "runtime.invoke") and e.data.get("context_id") == f"{chat.id}/{a.id}"]
    assert raw and all(net.event_visible(e.type, e.data, alice) for e in raw)
    assert not any(net.event_visible(e.type, e.data, u) for e in raw for u in (bob, carol))
    raw_t = [e for e in evs if e.type in ("tool.call", "runtime.invoke") and e.data.get("context_id") == t.id]
    assert raw_t and all(net.event_visible(e.type, e.data, bob) for e in raw_t)          # 执行方 B 的所有者
    assert not any(net.event_visible(e.type, e.data, u) for e in raw_t for u in (alice, carol))


def test_seat_failure_shown_to_the_conversation_resume_by_the_asker(tmp_path: Path):
    """失败说明跟着对话走：群里的人都看得到；续接只给 @ 它的人（所有者没 @ 它也续不了）。"""
    def handler(call: ScriptCall) -> str:
        call.fail("RATE_LIMIT: slow down")
        return ""

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    g, chat = joint(net, bob, "alice@x.io", alice)
    assert a.id in g.member_ids  # 第一个 Agent 是助理：人进项目时自动加入
    net.send_message(chat.id, "@A 做事", background=False, actor=bob)
    roles = lambda u: [m["role"] for m in net.conversation_detail(chat.id, u)["messages"]]  # noqa: E731
    assert "system" in roles(alice) and "system" in roles(bob)
    assert net.conversation_detail(chat.id, bob)["blocked"] is True is net.conversation_detail(chat.id, alice)["blocked"]
    assert net.conversation_detail(chat.id, bob)["resumable"] == [a.id]       # @ 它的是 bob
    assert net.conversation_detail(chat.id, alice)["resumable"] == []
    with pytest.raises(NetworkError, match="不需要继续"):
        net.resume_conversation(chat.id, actor=alice)  # 所有者没 @ 它：续不了
    assert net.resume_conversation(chat.id, actor=bob) == [a.id]


def test_proposal_reviewed_by_proposer_owner(tmp_path: Path):
    def handler(call: ScriptCall) -> str:
        if call.can_delegate and call.turn == 1:
            call.tool("propose_agent", name="NewOne", description="新成员", reason="缺人")
            return "提议了"
        return "ok"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    a = net.create_agent("A", "a", [], ["delegate"], actor=alice)
    g, chat = joint(net, bob, "alice@x.io", alice)  # bob 主持
    assert a.id in g.member_ids  # 第一个 Agent 是助理：人进项目时自动加入
    net.send_message(chat.id, "@A 开始", background=False, actor=bob)
    p = next(iter(net.store.proposals.values()))
    assert p.owner_id == alice
    assert net.board(bob)["proposals"] == [] and len(net.board(alice)["proposals"]) == 1
    with pytest.raises(NetworkError, match="unknown proposal"):
        net.approve_proposal(p.id, actor=bob)
    new = net.approve_proposal(p.id, actor=alice)
    assert new.owner_id == alice and new.id in net.store.projects[g.id].member_ids


def test_retry_task_only_by_the_asker(tmp_path: Path):
    """续接委托只给委托链起点上 @ 它的人：执行方 B 的所有者 bob 看得到它失败了，但续不了。"""
    def handler(call: ScriptCall) -> str:
        if is_task(call):
            call.fail("RATE_LIMIT: no")
        if call.can_delegate and call.turn == 1:
            call.tool("delegate", agent="B", mission="m", expected_outcome="o")
        return "ok"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    a = net.create_agent("A", "a", [], ["delegate"], actor=alice)
    b = net.create_agent("B", "b", [], [], actor=bob)
    g, chat = joint(net, alice, "bob@x.io", bob, [a.id])
    assert b.id in g.member_ids  # 第一个 Agent 是助理：人进项目时自动加入
    net.send_message(chat.id, "@A go", background=False, actor=alice)
    t = next(iter(net.store.tasks.values()))
    assert t.status == TaskStatus.FAILED
    assert net.task_detail(t.id, bob)["retryable"] is False and net.task_detail(t.id, alice)["retryable"] is True
    with pytest.raises(NetworkError, match="只有 @ 它的人"):
        net.retry_task(t.id, actor=bob)
    net.retry_task(t.id, actor=alice)


# ================= 私有目录：有别人的项目里只挂能给这里的人看的（不变量 22） =================
def test_home_in_shared_project_hides_notes_from_elsewhere(tmp_path: Path):
    """不变量 22：有别人的项目里私有目录照常挂载，但别处写的笔记（没有标签的老文件按“只有所有者”）不挂。"""
    seen: list[set[str]] = []

    def handler(call: ScriptCall) -> str:
        home = call.cwd / "agent-home"
        seen.append({p.name for p in home.rglob("*") if p.is_file()} if home.exists() else set())
        if home.exists():
            (home / "from-joint.md").write_text("x", encoding="utf-8")
        return "ok"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    a = net.create_agent("A", "a", [], ["file.write"], actor=alice)
    (net.agent_home(a.id) / "secret.md").write_text("alice 的内部笔记", encoding="utf-8")
    g, chat = joint(net, bob, "alice@x.io", alice)
    assert a.id in g.member_ids  # 第一个 Agent 是助理：人进项目时自动加入
    net.send_message(chat.id, "@A 1", background=False, actor=bob)
    assert seen == [set()]
    assert "`secret.md`" in net.runtime.calls[-1].prompt and "open_note" in net.runtime.calls[-1].prompt
    assert (net.agent_home(a.id) / "from-joint.md").exists()
    net.send_message(chat.id, "@A 2", background=False, actor=bob)
    assert seen[-1] == {"from-joint.md"}  # 在这里写的，这里的人都在场：挂
    # 只有所有者的项目、私聊：全都挂
    inner = net.create_project("I", "", [a.id], actor=alice)
    net.send_message(net.project_chat(inner.id, actor=alice).id, "@A 3", background=False, actor=alice)
    assert seen[-1] == {"secret.md", "from-joint.md"}


# ================= 项目档案 =================
def test_archive_brief_decisions_refs_pushed_to_seats_and_tasks(tmp_path: Path):
    prompts: dict[str, list[str]] = {}

    def handler(call: ScriptCall) -> str:
        prompts.setdefault(call.context_id, []).append(call.prompt)
        files = sorted(p.name for p in (call.cwd / "project").iterdir()) if (call.cwd / "project").exists() else []
        prompts[call.context_id].append("FILES:" + ",".join(files))
        if is_task(call):
            return "B 结论"
        if call.can_delegate and call.turn == 1:
            call.tool("record_decision", text="只做日本市场", reason="资源有限")
            call.tool("delegate", agent="B", mission="查日本", expected_outcome="摘要")
            return "委托了"
        return "完成"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], ["delegate"], actor=alice)
    b = net.create_agent("B", "b", [], [], actor=alice)
    g = net.create_project("G", "", [a.id, b.id], actor=alice)
    net.set_brief(g.id, "目标：评估出海机会。范围：亚洲。", actor=alice)
    net.add_ref(g.id, "前端仓库", "~/code/web", "只读参考", actor=alice)
    net.publish_file(g.id, "背景.md", "背景资料".encode(), actor=alice)
    chat = net.project_chat(g.id, actor=alice)
    net.send_message(chat.id, "@A 开始", background=False, actor=alice)
    seat = prompts[f"{chat.id}/{a.id}"]
    assert "目标：评估出海机会" in seat[0] and "前端仓库：~/code/web" in seat[0] and "背景.md" in seat[0]
    assert seat[1] == "FILES:背景.md"
    task = next(v for k, v in prompts.items() if k.startswith("task-"))
    assert "目标：评估出海机会" in task[0] and "只做日本市场" in task[0]  # 委托任务也拿到档案（含刚记录的决定）
    # 档案在这一轮里变了（A 记录了决定）：下一轮重新推送；没变的轮次不推送
    assert "只做日本市场" in seat[2]
    net.send_message(chat.id, "@A 没变化", background=False, actor=alice)
    assert "项目档案" not in seat[-2]
    d = net.store.projects[g.id].decisions[0]
    assert d.by_agent == a.id and d.status == "active"
    assert any("A 记录了决定" in m.text for m in chat.messages if m.role == "event")
    net.record_decision(g.id, "改做韩国市场", supersedes=d.id, actor=alice)
    assert d.status == "superseded"
    net.send_message(chat.id, "@A 继续", background=False, actor=alice)
    latest = seat[-2]
    assert "改做韩国市场" in latest and "只做日本市场" not in latest
    # 档案文件只读：运行里改了也不会保存
    log = (tmp_path / "projects" / g.id / "log.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["action"] for x in log][:3] == ["brief.set", "ref.add", "file.publish"]


def test_archive_writes_only_through_network(tmp_path: Path):
    """不变量 17。"""
    def handler(call: ScriptCall) -> str:
        (call.cwd / "project" / "背景.md").write_text("被 Agent 改了", encoding="utf-8")
        (call.cwd / "report.md").write_text("A 的报告", encoding="utf-8")
        (call.cwd / "agent-home" / "private.md").write_text("私有", encoding="utf-8")
        out = [call.tool("publish_file", path="report.md"),
               call.tool("publish_file", path="../../state.json"),
               # 带根不带盘符：Windows 上不算 is_absolute()，拼上去却指向本盘的 state.json
               call.tool("publish_file", path="/" + (tmp_path / "state.json").relative_to(tmp_path.anchor).as_posix()),
               call.tool("publish_file", path="agent-home/private.md"),
               call.tool("publish_file", path="project/背景.md")]
        return "\n".join(out)

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], ["file.write"], actor=alice)  # 没有 delegate 也有档案工具
    g = net.create_project("G", "", [a.id], actor=alice)
    net.publish_file(g.id, "背景.md", "原文".encode(), actor=alice)
    chat = net.project_chat(g.id, actor=alice)
    net.send_message(chat.id, "@A 写", background=False, actor=alice)
    files = net.store.project_dir(g.id)
    assert (files / "背景.md").read_text(encoding="utf-8") == "原文"
    assert (files / "report.md").read_text(encoding="utf-8") == "A 的报告"
    reply = chat.messages[-1].text.splitlines()
    assert reply[0].startswith("已发布") and all(x.startswith("找不到") for x in reply[1:])
    assert not (tmp_path / "conversations" / chat.id / a.id / "project").exists()  # 只读副本运行后移除
    assert net.store.tasks == {} and not net.runtime.calls[0].can_delegate
    with pytest.raises(NetworkError, match="文件名无效"):
        net.publish_file(g.id, "../..", b"x", actor=alice)
    assert net.publish_file(g.id, "../../evil.md", b"x", actor=alice) == "evil.md"
    assert (files / "evil.md").exists() and not (tmp_path / "evil.md").exists()


def test_brief_host_only_suggestions(tmp_path: Path):
    def handler(call: ScriptCall) -> str:
        return call.tool("propose_brief", text="新的目标：只做 B2B", reason="用户反馈")

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    b = net.create_agent("B", "b", [], [], actor=bob)
    g, chat = joint(net, alice, "bob@x.io", bob)
    assert b.id in g.member_ids  # 第一个 Agent 是助理：人进项目时自动加入
    net.set_brief(g.id, "原 brief", actor=alice)
    with pytest.raises(NetworkError, match="主持人"):
        net.set_brief(g.id, "bob 想改", actor=bob)
    with pytest.raises(NetworkError, match="最多"):
        net.set_brief(g.id, "x" * 4001, actor=alice)
    net.suggest_brief(g.id, "bob 的版本", "更准确", actor=bob)
    net.send_message(chat.id, "@B 改 brief", background=False, actor=bob)
    gg = net.store.projects[g.id]
    assert gg.brief == "原 brief" and [s.by_agent for s in gg.suggestions] == [None, b.id]
    assert len(net.board(alice)["suggestions"]) == 2 and net.board(bob)["suggestions"] == []
    with pytest.raises(NetworkError, match="主持人"):
        net.decide_suggestion(g.id, gg.suggestions[1].id, True, actor=bob)
    net.decide_suggestion(g.id, gg.suggestions[1].id, True, actor=alice)
    net.decide_suggestion(g.id, gg.suggestions[0].id, False, actor=alice)
    assert gg.brief == "新的目标：只做 B2B" and [s.status for s in gg.suggestions] == ["rejected", "accepted"]
    # 参与者能记录、撤销决定（人可以撤销 Agent 记录的），也能添加资源引用
    d = net.record_decision(g.id, "周五前交付", actor=bob)
    net.revoke_decision(g.id, d.id, actor=alice)
    assert d.status == "revoked"
    ref = net.add_ref(g.id, "P", "~/p", actor=bob)
    assert ref in g.refs and ref.location == "~/p"


def test_archive_api(tmp_path: Path):
    net = Network(ScriptedRuntime(lambda call: "ok"), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    auth.register(net.store, "eve@x.io", "password-123")
    ca, cb, ce = client(net, "alice@x.io"), client(net, "bob@x.io"), client(net, "eve@x.io")
    g = ca.post("/api/projects", json={"name": "J"}).json()
    assert (g["kind"], g["shared"]) == ("internal", False)
    assert ca.post(f"/api/projects/{g['id']}/invitations", json={"email": "bob@x.io"}).status_code == 200
    assert ca.get(f"/api/projects/{g['id']}").json()["shared"]  # 发出邀请就算共享
    assert cb.get(f"/api/projects/{g['id']}").status_code == 404
    assert cb.get("/api/network").json()["invitations"][0]["host"] == "alice@x.io"
    assert cb.post(f"/api/projects/{g['id']}/invitation", json={"accept": True}).status_code == 200
    assert ca.put(f"/api/projects/{g['id']}/brief", json={"text": "目标"}).json()["brief"] == "目标"
    assert cb.put(f"/api/projects/{g['id']}/brief", json={"text": "x"}).status_code == 409
    ca.post(f"/api/projects/{g['id']}/files", json={"name": "a.md", "content": "内容"})
    r = cb.get(f"/api/projects/{g['id']}/files/a.md")
    assert r.status_code == 200 and r.text == "内容" and "attachment" in r.headers["content-disposition"]
    assert ce.get(f"/api/projects/{g['id']}/files/a.md").status_code == 404
    d = cb.post(f"/api/projects/{g['id']}/decisions", json={"text": "定了"}).json()["decisions"][0]
    assert d["by_user"] == bob
    assert ce.post(f"/api/projects/{g['id']}/decisions", json={"text": "x"}).status_code == 404
    assert cb.post(f"/api/projects/{g['id']}/leave").status_code == 200
    assert cb.get(f"/api/projects/{g['id']}").status_code == 404
    assert cb.get(f"/api/projects/{g['id']}/files/a.md").status_code == 404


@pytest.mark.parametrize("role", ["host", "participant", "invited", "outsider", "former"])
def test_any_user_can_add_ref_via_api_without_reading_project(tmp_path: Path, role: str):
    """不变量 13、17：添加链接不要求加入项目，只返回新增引用，不泄露原有资料，仍记录实际添加者。"""
    net = Network(ScriptedRuntime(lambda call: "ok"), tmp_path, seed=False)
    host, writer = users(net, "host@x.io", "writer@x.io")
    h = client(net, "host@x.io")
    project = net.create_project("资料", "", [], actor=host)
    net.set_brief(project.id, "项目内部说明", actor=host)
    net.add_ref(project.id, "内部链接", "https://private.example.com", actor=host)
    if role in ("participant", "invited", "former"):
        net.invite(project.id, "writer@x.io", actor=host)
    if role in ("participant", "former"):
        net.respond_invitation(project.id, True, actor=writer)
    if role == "former":
        net.leave_project(project.id, actor=writer)
    actor = host if role == "host" else writer
    email = "host@x.io" if role == "host" else "writer@x.io"
    caller = client(net, email)
    path = f"/api/projects/{project.id}/refs"
    body = {"name": "需求文档", "location": "https://docs.example.com/prd", "note": "需求说明"}
    before = project.archive_rev
    r = caller.post(path, json=body)
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"ref"}
    ref = r.json()["ref"]
    assert {key: ref[key] for key in body} == body
    assert "项目内部说明" not in r.text and "private.example.com" not in r.text
    assert h.get(f"/api/projects/{project.id}").json()["refs"][-1] == ref
    assert project.archive_rev == before + 1
    log = [json.loads(line) for line in (net.store.project_dir(project.id).parent / "log.jsonl")
           .read_text(encoding="utf-8").splitlines()]
    assert [(e["by_user"], e["ref"]) for e in log if e.get("ref") == ref["id"]] == [(actor, ref["id"])]
    assert any(f"{email} 引用了资源「需求文档」" in m.text
               for m in net.project_chat(project.id, actor=host).messages)
    if role in ("invited", "outsider", "former"):
        assert caller.get(f"/api/projects/{project.id}").status_code == 404
        assert caller.delete(f"{path}/{ref['id']}").status_code == 404
    elif role == "participant":
        assert caller.delete(f"{path}/{ref['id']}").status_code == 409
    assert caller.post("/api/projects/prj-missing/refs", json=body).status_code == 404
    assert len(project.refs) == 2


def test_add_ref_still_requires_authentication(tmp_path: Path):
    """添加链接取消项目权限校验，但保留调用鉴权，未登录不能写入。"""
    from fastapi.testclient import TestClient
    from matrix.server import create_app

    net = Network(ScriptedRuntime(lambda call: "ok"), tmp_path, seed=False)
    host, = users(net, "host@x.io")
    project = net.create_project("资料", "", [], actor=host)
    r = TestClient(create_app(net)).post(f"/api/projects/{project.id}/refs",
                                       json={"name": "文档", "location": "https://example.com"})
    assert r.status_code == 401
    assert project.refs == [] and project.archive_rev == 0


def test_project_files_report_last_updater(tmp_path: Path):
    """项目页的资产列表：每个文件带最近一次发布它的人 / Agent；删除后再发布以新的为准。"""
    net = Network(ScriptedRuntime(lambda call: "完成"), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    g = net.create_project("G", "", [a.id], actor=alice)
    net.publish_file(g.id, "a.md", b"1", actor=alice)
    net.publish_file(g.id, "b.md", b"2", actor=alice, agent_id=a.id)
    net.publish_file(g.id, "a.md", b"3", actor=alice, agent_id=a.id)  # 覆盖：更新人换成 Agent
    files = {f["name"]: f for f in net.project_detail(g.id, actor=alice)["files"]}
    assert files["a.md"]["by_agent"] == a.id and files["b.md"]["by_agent"] == a.id
    net.delete_file(g.id, "b.md", actor=alice)
    net.publish_file(g.id, "b.md", b"4", actor=alice)
    files = {f["name"]: f for f in net.project_detail(g.id, actor=alice)["files"]}
    assert files["b.md"]["by_agent"] is None and files["b.md"]["by_user"] == alice


def test_process_follows_conversation_live_and_session(tmp_path: Path):
    """过程跟着对话走、没有例外：群聊里的人看得到实时过程，这一轮读过别处的来源时也照样看得到；
    看得到过程不等于能终止；项目会话的过程给开会话的人；过程里没有工具输出与思考。"""
    from matrix import flow
    from matrix.engine import _step, seat_id

    def handler(call: ScriptCall) -> str:
        call.use("web_search", {"query": "差旅标准"})
        return "按标准办"

    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    a = net.create_agent("A", "a", [], ["web.research"], actor=alice)
    g, chat = joint(net, alice, "bob@x.io", bob, [a.id])

    # 正在跑的一轮：bob 看得到实时过程，看不到停止
    sid = seat_id(chat.id, a.id)
    net.send_message(chat.id, "@A 看看", background=False, actor=bob)
    step = {"kind": "tool", "tool": "web_search", "brief": "差旅标准", "status": "running"}
    ev = {"context": "seat", "context_id": sid, "agent_id": a.id, "conversation_id": chat.id, "step": step}
    with net._lock:
        net._running.add(sid)
        net._live[sid] = [step]
    try:
        d = net.conversation_detail(chat.id, bob)
        assert d["live"] == {a.id: [step]} and d["stoppable"] == [a.id]           # bob @ 了它：bob 能停
        assert net.conversation_detail(chat.id, alice)["stoppable"] == []         # 所有者没 @ 它：停不了
        assert net.event_view("run.progress", ev, bob) is not None
        # 这一轮读过 alice 私下的笔记：实时过程照样给群里的人（回复本身仍先给 alice 确认，不变量 22）
        chat.seats[a.id].session_sources = [flow.ME]
        assert net.conversation_detail(chat.id, bob)["live"] == {a.id: [step]}
        assert net.event_view("run.progress", ev, bob) is not None
        # 但还没交付的正文（中途的话、逐字输出、草稿）和工作目录要等 alice 确认：不然确认形同虚设
        said = {"kind": "text", "text": "根据 alice 的笔记，报 12 万"}
        with net._lock:
            net._live[sid] = [step, said]
            net._drafts[sid] = {"stream_id": "st-1", "text": "根据 alice"}
        d = net.conversation_detail(chat.id, bob)
        assert d["live"] == {a.id: [step]} and d["typing"] == {} and d["workdirs"] == []
        assert net.conversation_detail(chat.id, alice)["live"] == {a.id: [step, said]}
        assert net.conversation_detail(chat.id, alice)["typing"] == {a.id: {"stream_id": "st-1", "text": "根据 alice"}}
        assert net.event_view("run.progress", {**ev, "step": said}, bob) is None
        assert net.event_view("message.delta", {**ev, "text": "根据"}, bob) is None
        assert net.event_view("message.delta", {**ev, "text": "根据"}, alice) is not None
        with pytest.raises(NetworkError, match="确认后才能看"):
            net.workdir_files("seat", sid, actor=bob)
        # 终止只给 @ 它的人：所有者 alice 没 @ 它，停不了；bob 能停
        with pytest.raises(NetworkError, match="只有 @ 它的人"):
            net.stop_run(sid, actor=alice)
        with net._lock:
            net._stops[sid] = threading.Event()
        net.stop_run(sid, actor=bob)
        assert net._stops[sid].is_set()
    finally:
        with net._lock:
            net._running.discard(sid)
            net._live.pop(sid, None)
            net._stops.pop(sid, None)
            net._drafts.pop(sid, None)
            chat.seats[a.id].session_sources = []

    # 项目会话：开会话的人看得到主持人 Agent 的过程；主持人看不到这个会话
    conv = net.create_session(g.id, actor=bob, agent=a.id)
    net.send_message(conv.id, "差旅怎么报", background=False, actor=bob)
    msg = next(m for m in net.conversation_detail(conv.id, bob)["messages"] if m["role"] == "agent")
    assert msg["steps"] and any(st.get("tool") == "web_search" for st in msg["steps"])
    with pytest.raises(NetworkError, match="unknown conversation"):
        net.conversation_detail(conv.id, alice)

    # 过程条目：思考与工具输出都不进
    assert _step({"type": "thinking", "text": "内心独白"}) is None
    assert _step({"type": "tool_result", "callId": "c1", "status": "completed", "output": "机密数据"}) == {
        "kind": "result", "call_id": "c1", "status": "completed"}


def test_process_visible_for_device_remote_and_released_replies(tmp_path: Path):
    """过程跟着对话走，没有例外：端侧 Agent、外部平台 Agent（公共与否）、所有者确认后才发出的回复，
    群里的人都看得到过程；不在项目里的人看不到。"""
    from matrix.engine import seat_id
    from matrix.models import Message

    net = Network(ScriptedRuntime(lambda call: "好的"), tmp_path, seed=False)
    alice, bob, eve = users(net, "alice@x.io", "bob@x.io", "eve@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    g, chat = joint(net, alice, "bob@x.io", bob, [a.id])
    steps = [{"kind": "tool", "tool": "read_file", "brief": "notes/客户A.md", "status": "completed"}]
    released = Message(id="msg-held", role="agent", agent_id=a.id, text="建议报 12 万", steps=steps,
                       wake=["读取笔记 notes/客户A.md"], private_to=[alice])
    chat.messages = [*chat.messages, released]
    view = lambda u: next(m for m in net.conversation_detail(chat.id, u)["messages"] if m["id"] == "msg-held")  # noqa: E731
    ev = {"context": "seat", "context_id": seat_id(chat.id, a.id), "agent_id": a.id, "conversation_id": chat.id,
          "step": steps[0]}
    for setup in ({}, {"device_runtime": "dev-1"}, {"remote": {"platform": "corp"}}):
        a.device_runtime, a.remote = setup.get("device_runtime"), setup.get("remote")
        assert view(bob)["steps"] == steps and view(bob)["wake"] == released.wake, setup
        assert net.event_view("run.progress", ev, bob) is not None, setup
        assert net.event_view("message.delta", {**ev, "text": "x"}, bob) is not None, setup
        assert net.event_view("run.progress", ev, eve) is None, setup  # 看不到对话就看不到过程


def test_steering_follows_who_asked(tmp_path: Path):
    """终止、续接只给 @ 它的人：项目会话里没 @ 的消息交给默认成员，开会话的人就是问的人；
    这一轮没有在回答任何人（定时等）时退回到所有者；委托跟着委托链起点上问的人。"""
    from matrix.engine import seat_id
    from matrix.models import Delegation, Task, TaskStatus

    net = Network(ScriptedRuntime(lambda call: "好的"), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    g, chat = joint(net, alice, "bob@x.io", bob, [a.id])
    conv = net.create_session(g.id, actor=bob, agent=a.id)
    m = net.send_message(conv.id, "差旅怎么报", background=False, actor=bob)  # 没 @：交给默认成员
    with net._lock:
        assert conv.seats[a.id].reply_to == [m.id]
        assert net.may_steer_seat(conv, a, bob) and not net.may_steer_seat(conv, a, alice)
        conv.seats[a.id].reply_to = []                                     # 没有在回答谁：退回到所有者
        assert net.may_steer_seat(conv, a, alice) and not net.may_steer_seat(conv, a, bob)
    # 问的人离开了项目：不再算数，退回到所有者（不然谁都停不了）
    asked0 = net.send_message(chat.id, "@A 再看看", background=False, actor=bob)
    with net._lock:
        chat.seats[a.id].reply_to = [asked0.id]
        assert net.may_steer_seat(chat, a, bob) and not net.may_steer_seat(chat, a, alice)
        g.participants.remove(bob)
        assert net.may_steer_seat(chat, a, alice)
        g.participants.append(bob)
    # 网络内部错误的失败说明也跟着对话走；续接给问的 bob
    net._internal_error("seat", seat_id(chat.id, a.id), RuntimeError("boom"))
    for u in (alice, bob):
        assert any("网络内部错误" in x["text"] for x in net.conversation_detail(chat.id, u)["messages"] if x["role"] == "system")
    assert net.conversation_detail(chat.id, bob)["resumable"] == [a.id]
    assert net.conversation_detail(chat.id, alice)["resumable"] == []
    lv = lambda u: net.conversation_view(chat, u)  # noqa: E731
    assert lv(alice)["blocked"] and lv(bob)["resumable"] == [a.id] and lv(alice)["resumable"] == []
    with net._lock:
        chat.seats[a.id].blocked = None
    t = Task(id="task-steer01", conversation_id=chat.id, project_id=g.id, delegator_id=a.id, delegatee_id=a.id,
             parent_task_id=None, depth=1, status=TaskStatus.RUNNING, owners=[alice],
             delegation=Delegation(mission="m", authority=[], constraints=[], expected_outcome="o"))
    asked = net.send_message(chat.id, "@A 查一下", background=False, actor=bob)
    t.reply_to = [asked.id]
    with net._lock:
        net.store.tasks[t.id] = t
        net._stops[t.id] = threading.Event()
    try:
        assert net.task_detail(t.id, bob)["stoppable"] and not net.task_detail(t.id, alice)["stoppable"]
        with pytest.raises(NetworkError, match="只有 @ 它的人"):
            net.stop_run(t.id, actor=alice)
        net.stop_run(t.id, actor=bob)
        assert net._stops[t.id].is_set() and seat_id(chat.id, a.id)
    finally:
        with net._lock:
            net._stops.pop(t.id, None)
