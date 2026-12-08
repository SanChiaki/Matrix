"""定时任务 R4（docs/scheduled-tasks.md 第 10 节）：Agent 的定时工具——schedule 能建项目定时、update_schedule、
cancel_schedule、list_schedules、wake_me；建、改、删只在有下发人的轮次，按下发人的权限（不变量 29）。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from matrix import auth
from matrix.engine import Network
from matrix.runtime import ScriptCall, ScriptedRuntime

MONDAY_9 = time.mktime((2026, 10, 26, 9, 0, 0, 0, 0, -1))


class Bot:
    """按这一轮 @ 它的人最后一句话调工具；到点的一轮按 on_fire 调工具。results 记下工具的返回。"""

    def __init__(self) -> None:
        self.results: list[str] = []
        self.prompts: list[str] = []
        self.plans: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        self.on_fire: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, call: ScriptCall) -> str:
        self.prompts.append(call.prompt)
        if "到点了" in call.prompt:
            for name, args in self.on_fire:
                self.results.append(call.tool(name, **args))
            return "看过了"
        said = [line.split("：", 1)[1].strip() for line in call.prompt.splitlines() if "（@ 你）：" in line]
        for text in said[-1:]:
            for key, steps in self.plans.items():
                if key in text:
                    for name, args in steps:
                        self.results.append(call.tool(name, **args))
        return "好的"


def users(net: Network, *emails: str) -> list[str]:
    return [auth.register(net.store, e, "password-123")[0].id for e in emails]


def shared(tmp_path: Path):
    """alice 主持的项目 P：alice 的 W、bob 的 B 是成员，carol 也是参与者。角色 dev（研发）= W、B。"""
    bot = Bot()
    net = Network(ScriptedRuntime(bot), tmp_path, seed=False)
    alice, bob, carol = users(net, "alice@x.io", "bob@x.io", "carol@x.io")
    w = net.create_agent("W", "写周报", [], [], actor=alice)
    b = net.create_agent("B", "后端", [], [], actor=bob)
    g = net.create_project("P", "", [w.id], actor=alice)
    for who, email in ((bob, "bob@x.io"), (carol, "carol@x.io")):
        net.invite(g.id, email, actor=alice)
        net.respond_invitation(g.id, True, actor=who)
    net.add_member(g.id, b.id, actor=bob)
    net.set_project_roles(g.id, {"dev": {"name": "研发", "members": [w.id, b.id]}}, actor=alice)
    for s in list(net.store.schedules.values()):
        s.enabled = False
    return net, bot, g, (alice, bob, carol), (w, b)


def say(net: Network, conv_id: str, text: str, actor: str) -> None:
    net.send_message(conv_id, text, actor=actor, background=False)


def test_agent_builds_a_project_routine_for_whoever_asked(tmp_path: Path):
    """群聊里 bob 让 W 建一个按角色叫人、推给两个人的周报：记在 bob 名下（创建人是下发人），建的 Agent 记下来；
    返回里有 id；群聊里留一条“bob 让 W 新建了”；list_schedules 列得出。到点的那一轮没有下发人：建、改、删都被拒，
    list_schedules 照常。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    chat = net._project_chat(g)
    bot.plans = {"周报": [("schedule", {"title": "周报", "instruction": "汇总本周进展", "cron": "0 9 * * 1",
                                        "role": "研发", "recipients": "alice@x.io, bob@x.io"})],
                 "看看": [("list_schedules", {})]}
    say(net, chat.id, "@W 每周一 9 点出周报", bob)
    assert bot.results[-1].startswith("已新建定时 sched-"), bot.results[-1]
    s = next(x for x in net.store.schedules.values() if x.scope == "project")
    assert s.owner_id == bob and s.created_by == w.id and s.role == "dev" and s.recipients == [alice, bob]
    assert s.id in bot.results[-1] and "推送给 alice@x.io、bob@x.io" in bot.results[-1]
    conv = net.store.conversations[s.conversation_id]
    # 用词和“定时任务”页一致：执行角色、运行在 … 会话
    assert "执行角色「研发」" in bot.results[-1] and f"运行在「{conv.title}」会话" in bot.results[-1], bot.results[-1]
    assert conv.kind == "routine" and not net.can_see_conv(conv, carol)
    assert any(m.role == "event" and "bob@x.io 让 W 新建了定时任务「周报」" in m.text for m in chat.messages)
    assert net.routine(s.id, bob)["by"] == "W 按 bob@x.io 的话建的"
    say(net, chat.id, "@W 看看定时", carol)
    assert s.id in bot.results[-1] and "角色「研发」" in bot.results[-1]

    bot.on_fire = [("schedule", {"title": "再来", "instruction": "x", "after_minutes": "5"}),
                   ("update_schedule", {"schedule_id": s.id, "title": "改名"}),
                   ("cancel_schedule", {"schedule_id": s.id}),
                   ("list_schedules", {})]
    bot.results.clear()
    assert net.run_schedules(MONDAY_9) == 1
    net.wait_quiet()
    refused = [r for r in bot.results if "这一轮没有人交代给你" in r]
    assert len(refused) == 6  # W、B 各三次
    assert sum(s.id in r for r in bot.results) == 2  # 两个都列得出
    assert s.title == "周报" and list(net.store.schedules) == [s.id]


def test_tool_permissions_follow_the_requester(tmp_path: Path):
    """改、删按下发人在第 6 节的权限：carol 不是推送人也不是主持人，让 W 改、删都被拒；bob 是推送人，能改能删。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    chat = net._project_chat(g)
    v = net.create_routine(bob, "周报", "汇总", project_id=g.id, cron="0 9 * * 1", agent_id="W", recipients=["bob@x.io"])
    bot.plans = {"改": [("update_schedule", {"schedule_id": v["id"], "cron": "0 10 * * 1", "recipients": "all"})],
                 "删": [("cancel_schedule", {"schedule_id": v["id"]})]}
    say(net, chat.id, "@W 改一下", carol)
    assert "只有推送人和主持人能改" in bot.results[-1]
    say(net, chat.id, "@W 删了吧", carol)
    assert "只有推送人和主持人能改" in bot.results[-1] and v["id"] in net.store.schedules
    say(net, chat.id, "@W 改一下", bob)
    s = net.store.schedules[v["id"]]
    assert bot.results[-1].startswith("已改好定时") and s.cron == "0 10 * * 1" and s.recipients is None
    say(net, chat.id, "@W 删了吧", bob)
    assert bot.results[-1] == "已删掉定时「周报」。" and v["id"] not in net.store.schedules


def test_tools_only_reach_routines_of_where_they_are(tmp_path: Path):
    """不变量 22：私聊里只碰得到个人定时，项目里只碰得到这个项目的；在私聊里建的是个人定时，推送会话默认就是这个私聊，
    不能选角色、推给别人。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    v = net.create_routine(alice, "周报", "汇总", project_id=g.id, cron="0 9 * * 1", agent_id="W")
    x = net.create_agent("X", "杂事", [], [], actor=alice)  # W 是 alice 的助理（第一个 Agent）：和 X 的私聊不是助理对话
    dm = net.direct_chat(x.id, actor=alice)
    bot.plans = {"看看": [("list_schedules", {})],
                 "改": [("update_schedule", {"schedule_id": v["id"], "title": "x"})],
                 "提醒": [("schedule", {"title": "提醒", "instruction": "提醒我交周报", "at": "2030-01-01 09:00"})],
                 "角色": [("schedule", {"title": "x", "instruction": "x", "cron": "0 9 * * *", "role": "研发"})],
                 "项目": [("schedule", {"title": "x", "instruction": "x", "cron": "0 9 * * *", "project": "P"})]}
    say(net, dm.id, "看看定时", alice)
    assert v["id"] not in bot.results[-1]
    say(net, dm.id, "改一下", alice)
    assert "这里没有定时" in bot.results[-1]
    say(net, dm.id, "提醒我", alice)
    s = next(x for x in net.store.schedules.values() if x.title == "提醒")
    assert s.scope == "personal" and s.owner_id == alice and s.agent_id == x.id and s.conversation_id == ""  # 私聊主会话
    assert s.at == time.mktime((2030, 1, 1, 9, 0, 0, 0, 0, -1)) and s.created_by == x.id
    assert any(m.role == "event" and "新建了定时「提醒」" in m.text for m in dm.messages)
    say(net, dm.id, "按角色", alice)
    assert "个人定时没有角色" in bot.results[-1]
    say(net, dm.id, "建到项目里", alice)
    assert "这里是私聊" in bot.results[-1]


def test_assistant_can_build_a_project_routine_from_home(tmp_path: Path):
    """助理对话里写 project 是主人参与的那个项目的项目定时：执行者默认是助理自己（它在项目里），也可以写项目里别人的 Agent；
    写主人没参与的项目被拒。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    home = net.home_of(alice)  # W 是 alice 的助理
    bot.plans = {"周报": [("schedule", {"title": "周报", "instruction": "汇总", "cron": "0 9 * * 1", "project": "P"}),
                          ("schedule", {"title": "接口", "instruction": "看接口", "cron": "0 9 * * 1", "project": "P",
                                        "agent": "B", "conversation": "chat"}),
                          ("schedule", {"title": "x", "instruction": "x", "cron": "0 9 * * 1", "project": "Q"})]}
    say(net, home.id, "在 P 里出周报", alice)
    assert bot.results[-3].startswith("已新建定时") and bot.results[-2].startswith("已新建定时")
    assert "没有参与项目 'Q'" in bot.results[-1]
    mine = {x.title: x for x in net.store.schedules.values() if x.scope == "project"}
    assert mine["周报"].agent_id == w.id and net.store.conversations[mine["周报"].conversation_id].kind == "routine"
    assert mine["接口"].agent_id == b.id and mine["接口"].conversation_id == net._project_chat(g).id
    assert any(m.role == "event" and "新建了定时「周报」" in m.text for m in home.messages)


def test_triggered_messages_have_no_requester(tmp_path: Path):
    """插件的触发代表启用人发的消息叫来的一轮没有下发人：不能建定时。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    chat = net._project_chat(g)
    bot.plans = {"周报": [("schedule", {"title": "周报", "instruction": "x", "cron": "0 9 * * 1"})]}
    net.send_message(chat.id, "@W 出周报", actor=alice, via="CRM", triggered=True, background=False)
    assert "这一轮没有人交代给你" in bot.results[-1]
    assert not any(x.scope == "project" for x in net.store.schedules.values())


def test_wake_me_comes_back_to_the_same_seat(tmp_path: Path):
    """wake_me 不需要下发人：到点往同一个席位投一条、带上 note，那一轮没有下发人；同一个会话最多 3 个没到点的；
    别人的项目会话里（它的所有者看不到）不能用。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    chat = net._project_chat(g)
    bot.plans = {"等等": [("wake_me", {"after_minutes": "5", "note": "看看构建结果"})] * 4}
    say(net, chat.id, "@W 等等再看", bob)
    assert bot.results[0].startswith("好的") and "最多" not in bot.results[0]
    assert "已经有 3 个还没到点的叫醒" in bot.results[-1]
    wakes = [x for x in net.store.schedules.values() if x.wake]
    assert len(wakes) == 3 and all(x.owner_id == alice and x.conversation_id == chat.id for x in wakes)
    assert any(x["id"] == wakes[0].id for x in net.schedules(alice))  # 所有者在定时列表里看得到、删得了
    for x in wakes[1:]:
        net.delete_schedule(x.id, actor=alice)
    bot.on_fire = [("schedule", {"title": "x", "instruction": "x", "after_minutes": "5"})]
    bot.prompts.clear()
    assert net.run_schedules((wakes[0].at or 0) + 1) == 1
    net.wait_quiet()
    assert any("看看构建结果" in p for p in bot.prompts) and "这一轮没有人交代给你" in bot.results[-1]
    assert chat.messages[-1].role == "agent" and chat.messages[-1].agent_id == w.id
    assert wakes[0].id not in net.store.schedules and not net.store.runs_of(wakes[0].id)  # 用过就删，不占名额

    sess = net.create_session(g.id, actor=bob, agent=b.id)
    bot.results.clear()
    say(net, sess.id, "@W 等等再看", bob)
    assert bot.results and all("所有者看不到" in r for r in bot.results)


def test_wake_is_dropped_when_the_agent_left_the_project(tmp_path: Path):
    """叫醒到点时 Agent 已经不在项目里：不在群聊里说话，取消，所有者的助理对话里留一句；送不到的叫醒不留着重试。
    到过点超过一天还留着的叫醒（旧数据）在 run_schedules 里清掉。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    chat = net._project_chat(g)
    bot.plans = {"等等": [("wake_me", {"after_minutes": "5", "note": "看看构建结果"})]}
    say(net, chat.id, "@W 等等再看", bob)
    wake = next(x for x in net.store.schedules.values() if x.wake)
    net.remove_member(g.id, w.id, actor=alice)
    n = len(chat.messages)
    bot.prompts.clear()
    net.run_schedules((wake.at or 0) + 1)
    net.wait_quiet()
    assert not any("看看构建结果" in p for p in bot.prompts) and len(chat.messages) == n
    assert wake.id not in net.store.schedules
    home = net.home_of(alice)
    assert any(m.role == "event" and "叫醒「看看构建结果」没送到" in m.text and "已不在项目「P」" in m.text
               for m in home.messages)

    old = net.create_schedule(alice, "旧叫醒", "x", at=time.time() + 60, agent_id=w.id)
    s = net.store.schedules[old["id"]]
    s.wake, s.enabled, s.last_fired = True, False, time.time() - 2 * 86400
    keep = net.create_schedule(alice, "人建的", "x", at=time.time() + 60, agent_id=w.id)
    net.store.schedules[keep["id"]].last_fired = time.time() - 2 * 86400  # 人建的一次性定时照旧留着
    net.run_schedules(time.time())
    assert old["id"] not in net.store.schedules and keep["id"] in net.store.schedules


def test_keep_is_only_for_updates(tmp_path: Path):
    """新建时推送会话不能写 keep（工具与接口都拒）：那样建出来的定时没有推送会话。"""
    import pytest
    from matrix.engine import NetworkError
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    bot.plans = {"周报": [("schedule", {"title": "周报", "instruction": "x", "cron": "0 9 * * 1", "conversation": "keep"})]}
    say(net, net._project_chat(g).id, "@W 出周报", bob)
    assert "keep 只在 update_schedule 里用" in bot.results[-1]
    with pytest.raises(NetworkError, match="keep 只在修改时用"):
        net.create_routine(bob, "周报", "x", project_id=g.id, cron="0 9 * * 1", agent_id="W", conversation="keep")
    assert not any(x.scope == "project" for x in net.store.schedules.values())


def test_rounds_without_requester_list_and_cancel_own_wakes(tmp_path: Path):
    """没有下发人的一轮：私聊按对话的主人列个人定时；项目里按 Agent 的所有者，只列这个项目的；
    自己在这个会话里设的叫醒列得出（标“叫醒自己”），不需要下发人就能取消。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    chat = net._project_chat(g)
    q = net.create_project("Q", "", [w.id], actor=alice)
    other = net.create_routine(alice, "Q 的周报", "x", project_id=q.id, cron="0 9 * * 1", agent_id="W")
    x = net.create_agent("X", "杂事", [], [], actor=alice)
    mine = net.create_schedule(alice, "早报", "x", cron="0 8 * * *", agent_id=x.id)
    bot.plans = {"等等": [("wake_me", {"after_minutes": "600", "note": "再看看"})]}
    say(net, chat.id, "@W 等等再看", bob)
    wake = next(s for s in net.store.schedules.values() if s.wake)
    v = net.create_routine(alice, "群里提醒", "x", project_id=g.id, cron="0 9 * * 1", agent_id="W", conversation="chat")
    bot.on_fire = [("list_schedules", {}), ("cancel_schedule", {"schedule_id": wake.id})]
    bot.results.clear()
    for s in net.store.schedules.values():
        s.enabled = s.id == v["id"]
    assert net.run_schedules(MONDAY_9) == 1
    net.wait_quiet()
    listed, cancelled = bot.results[-2:]
    assert v["id"] in listed and wake.id in listed and "叫醒自己" in listed
    assert other["id"] not in listed and mine["id"] not in listed
    assert cancelled.startswith("已取消叫醒") and wake.id not in net.store.schedules

    net.store.schedules[mine["id"]].enabled = True  # X 的早报到点：在 alice 和 X 的私聊里，列得出 alice 的个人定时
    bot.on_fire = [("list_schedules", {})]
    bot.results.clear()
    net.run_schedules(time.mktime((2026, 10, 26, 8, 0, 0, 0, 0, -1)))
    net.wait_quiet()
    assert mine["id"] in bot.results[-1]


def test_agent_names_resolve_where_they_are_looked_up(tmp_path: Path):
    """个人定时只在交代的人自己的 Agent 里按名字找；项目定时只在项目成员里找，成员可以是别人拉进来的（bob 的 B）；
    项目里有两个同名的（旧数据）要写 id。"""
    import pytest
    from matrix.engine import NetworkError
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    v = net.create_routine(alice, "接口", "x", project_id=g.id, cron="0 9 * * 1", agent_id="b")  # 名字不分大小写
    assert net.store.schedules[v["id"]].agent_id == b.id
    outside = net.create_agent("Z", "x", [], [], actor=bob)
    with pytest.raises(NetworkError, match="不是项目「P」的成员"):
        net.create_routine(alice, "x", "x", project_id=g.id, cron="0 9 * * 1", agent_id="Z")
    x = net.create_agent("X", "杂事", [], [], actor=alice)
    dm = net.direct_chat(x.id, actor=alice)
    bot.plans = {"让 Z": [("schedule", {"title": "x", "instruction": "x", "cron": "0 9 * * *", "agent": "Z"})]}
    say(net, dm.id, "让 Z 每天看看", alice)
    assert "他没有叫 Z 的 Agent" in bot.results[-1]
    net.add_member(g.id, outside.id, actor=bob)
    outside.name = "W"  # 改名查重之前留下的同名
    with pytest.raises(NetworkError, match="2 个叫 W 的成员"):
        net.create_routine(alice, "x", "x", project_id=g.id, cron="0 9 * * 1", agent_id="W")
    assert net.create_routine(alice, "x", "x", project_id=g.id, cron="0 9 * * 1", agent_id=w.id)["id"]


def test_update_here_falls_back_to_a_new_conversation(tmp_path: Path):
    """改个人定时写 conversation=here，但现在的会话不是交代的人和执行 Agent 的私聊：推到主会话的另开一个，并说明；
    已经有自己的会话的沿用，再说一遍也不多开。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    v = net.create_schedule(alice, "早报", "x", cron="0 8 * * *", agent_id=w.id, conversation="main")
    x = net.create_agent("X", "杂事", [], [], actor=alice)
    dm = net.direct_chat(x.id, actor=alice)
    bot.plans = {"放这": [("update_schedule", {"schedule_id": v["id"], "conversation": "here"})],
                 "换给": [("update_schedule", {"schedule_id": v["id"], "agent": "X", "conversation": "here"})]}
    s = net.store.schedules[v["id"]]
    assert s.conversation_id == ""
    say(net, dm.id, "结果放这里", alice)
    assert "结果改放在新开的会话「定时：" in bot.results[-1]
    first = s.conversation_id
    assert first and first != dm.id
    n = len(net.store.conversations)
    say(net, dm.id, "结果放这里", alice)
    assert "仍放在「定时：早报」里" in bot.results[-1]
    assert s.conversation_id == first and len(net.store.conversations) == n
    say(net, dm.id, "换给 X，结果放这里", alice)
    assert s.agent_id == x.id and s.conversation_id in ("", dm.id) and "放不了" not in bot.results[-1]


def test_lost_wakes_tell_the_owner(tmp_path: Path):
    """停机错过的叫醒不补：删掉，助理对话里记一条“错过了”并发 conversation.updated；项目删了的写会话不在了（不留空的项目名）。
    项目定时只有建、删的 routine.updated 带 count_changed（前端据此重数项目页的个数），到点的不带。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    home = net.home_of(alice)
    chat = net._project_chat(g)
    bot.plans = {"等等": [("wake_me", {"after_minutes": "5", "note": "看看构建结果"})]}
    say(net, chat.id, "@W 等等再看", bob)
    wake = next(x for x in net.store.schedules.values() if x.wake)
    for x in [x for x in net.store.schedules.values() if not x.wake]:  # 只剩这个叫醒：这一次没有别的要保存
        del net.store.schedules[x.id]
    net.store.save()
    seen = _capture(net)
    net.run_schedules((wake.at or 0) + 6 * 3600)  # 停了 6 小时：超过补跑的宽限
    assert wake.id not in net.store.schedules
    again = Network(ScriptedRuntime(bot), tmp_path, seed=False)  # 删掉也落了盘：重启后不会回来（不管存在哪）
    assert wake.id not in again.store.schedules
    assert any(m.role == "event" and "叫醒「看看构建结果」错过了" in m.text for m in home.messages)
    assert any(ev == "conversation.updated" and d["conversation"]["id"] == home.id for ev, d in seen)

    say(net, chat.id, "@W 等等再看", bob)
    wake = next(x for x in net.store.schedules.values() if x.wake)
    net.delete_project(g.id, actor=alice)
    net.run_schedules((wake.at or 0) + 1)
    net.wait_quiet()
    assert wake.id not in net.store.schedules
    note = [m.text for m in home.messages if m.role == "event" and "叫醒" in m.text][-1]
    assert "会话已经不在了" in note and "「」" not in note  # 删项目时群聊归档、脱离项目


def test_failure_notes_go_to_the_assistant_chat(tmp_path: Path):
    """个人定时唤醒的不是助理（X）：连续失败、推送会话不在了的提示记在所有者的助理对话里（不是和 X 的私聊），
    并发 conversation.updated。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    x = net.create_agent("X", "杂事", [], [], actor=alice)
    v = net.create_schedule(alice, "早报", "x", cron="0 8 * * *", agent_id=x.id)
    s = net.store.schedules[v["id"]]
    home = net.home_of(alice)
    seen = _capture(net)
    with net._lock:
        net.store.conversations[s.conversation_id].archived = True
    net.run_schedules(time.mktime((2026, 10, 26, 8, 0, 0, 0, 0, -1)))
    assert s.paused_reason == "conversation_gone"
    assert any(m.role == "event" and "推送会话不在了" in m.text for m in home.messages)
    assert any(ev == "conversation.updated" and d["conversation"]["id"] == home.id for ev, d in seen)

    v2 = net.create_schedule(alice, "晚报", "x", cron="0 20 * * *", agent_id=x.id, conversation="main")
    s2 = net.store.schedules[v2["id"]]
    s2.failures = 2
    with net._lock:
        net._seat(net._dm_of(x.id, alice), x.id).blocked = "运行失败"
    seen.clear()
    net.run_schedules(time.mktime((2026, 10, 26, 20, 0, 0, 0, 0, -1)))
    assert s2.paused_reason == "failures"
    assert any(m.role == "event" and "「晚报」连续 3 次没成功" in m.text for m in home.messages)
    assert any(ev == "conversation.updated" and d["conversation"]["id"] == home.id for ev, d in seen)


def test_failure_note_without_assistant_opens_the_agent_dm(tmp_path: Path):
    """没有助理、也没开过和执行 Agent 的私聊：提示不丢，开一个和它的私聊主会话记在那里；提示指向“定时任务”页。"""
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    x = net.create_agent("X", "杂事", [], [], actor=alice)
    v = net.create_schedule(alice, "早报", "x", cron="0 8 * * *", agent_id=x.id)
    s = net.store.schedules[v["id"]]
    with net._lock:
        net.store.users[alice].assistant_id = None
        net.store.conversations[s.conversation_id].archived = True
        primary = net._dm_of(x.id, alice)
        del net.store.conversations[primary.id]
    seen = _capture(net)
    net.run_schedules(time.mktime((2026, 10, 26, 8, 0, 0, 0, 0, -1)))
    dm = net._dm_of(x.id, alice)
    assert s.paused_reason == "conversation_gone" and dm is not None and dm.id != primary.id
    note = [m.text for m in dm.messages if m.role == "event"][-1]
    assert "推送会话不在了" in note and "到“定时任务”里" in note and "助理与定时" not in note
    assert any(ev == "conversation.updated" and d["conversation"]["id"] == dm.id for ev, d in seen)


def test_wake_is_shown_as_set_by_the_agent_and_only_toggles(tmp_path: Path):
    """叫醒写“W 自己设的叫醒（在「P」里）”，不写“按你的话”（说话的是 bob，记在 alice 名下）；只能开关、删，
    不能改、不能现在跑（跑了就用掉了）。"""
    import pytest
    from matrix.engine import NetworkError
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    chat = net._project_chat(g)
    bot.plans = {"等等": [("wake_me", {"after_minutes": "30", "note": "看看构建结果"})]}
    say(net, chat.id, "@W 等等再看", bob)
    wake = next(x for x in net.store.schedules.values() if x.wake)
    view = net.routine(wake.id, alice)
    assert view["by"] == f"W 自己设的叫醒（在「{chat.title}」里）" and "按" not in view["by"]
    with pytest.raises(NetworkError, match="叫醒不能改"):
        net.update_routine(wake.id, {"title": "x"}, actor=alice)
    with pytest.raises(NetworkError, match="叫醒不能改"):
        net.update_routine(wake.id, {"after_minutes": 5}, actor=alice)
    with pytest.raises(NetworkError, match="叫醒不能现在跑"):
        net.run_routine_now(wake.id, actor=alice)
    net.update_routine(wake.id, {"enabled": False}, actor=alice)
    assert not wake.enabled and wake.id in net.store.schedules and not net.store.runs_of(wake.id)
    net.update_routine(wake.id, {"enabled": True}, actor=alice)
    assert wake.enabled


def test_routine_count_events(tmp_path: Path):
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    seen = _capture(net)
    v = net.create_routine(alice, "周报", "x", project_id=g.id, cron="0 9 * * 1", agent_id="W")
    made = [d for ev, d in seen if ev == "routine.updated"]
    assert made and made[-1].get("count_changed") and made[-1]["project_id"] == g.id
    seen.clear()
    net.run_schedules(MONDAY_9)
    net.wait_quiet()
    fired = [d for ev, d in seen if ev == "routine.updated"]
    assert fired and not any(d.get("count_changed") for d in fired)
    seen.clear()
    net.delete_routine(v["id"], actor=alice)
    assert any(ev == "routine.updated" and d.get("count_changed") and d["project_id"] == g.id for ev, d in seen)


def _capture(net: Network) -> list[tuple[str, dict]]:
    """记下之后发出的事件（类型, 数据）。"""
    seen: list[tuple[str, dict]] = []
    emit = net.bus.emit

    def spy(ev: str, **data: Any) -> Any:
        seen.append((ev, data))
        return emit(ev, **data)
    net.bus.emit = spy  # type: ignore[method-assign]
    return seen


def test_routines_page_entry_points(tmp_path: Path):
    """R3：侧栏顺序是 助理 · 看板 · 定时任务 · 项目 · 模板 · Agent；项目带定时任务的个数（项目页入口）与参与者邮箱（定时消息写出推送人）。"""
    import re
    html = (Path(__file__).parent.parent / "matrix" / "static" / "index.html").read_text(encoding="utf-8")
    nav = html[html.index("<nav"):html.index("</nav>")]
    assert re.findall(r'data-view="(\w+)"', nav)[:6] == ["home", "board", "routines", "projects", "blueprints", "agents"]
    assert 'id="view-routines"' in html
    net, bot, g, (alice, bob, carol), (w, b) = shared(tmp_path)
    net.create_routine(bob, "周报", "汇总", project_id=g.id, cron="0 9 * * 1", role="研发")
    view = next(p for p in net.snapshot(carol)["projects"] if p["id"] == g.id)
    assert view["routine_count"] == 1 and view["participant_emails"][bob] == "bob@x.io"
