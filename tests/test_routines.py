"""定时任务 R1（docs/scheduled-tasks.md）：时间（时区、夏令时、1 分钟）、执行记录、错过补跑、上一次没跑完就跳过、
推送会话（新开 / 主会话 / 已有）、人在界面上建与改、插件的定时触发只共用调度器而行为不变、旧数据能读。"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from matrix import plugins as pluginfs
from matrix import routines as rt
from matrix.engine import NOTHING_NEW, Network, NetworkError
from matrix.models import Schedule
from matrix.runtime import ScriptCall
from matrix.server import create_app
from tests.test_assistant import Home, is_home, network
from tests.test_plugins import package, setup
from tests.test_users import users

MONDAY_9 = time.mktime((2026, 10, 26, 9, 0, 0, 0, 0, -1))  # 本地时间周一 9:00


def utc(*a: int) -> float:
    return datetime(*a, tzinfo=timezone.utc).timestamp()


def assistant_net(tmp_path: Path, handler=None):
    h = handler or Home()
    net = network(tmp_path, h)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    asst = net.ensure_assistant(alice)
    for s in list(net.store.schedules.values()):  # 默认的早报不掺和
        s.enabled = False
    return net, h, alice, bob, asst


# ================= 时间 =================
def test_cron_with_time_zones_dst_and_one_minute():
    """时区按墙上时间算；夏令时拨快跳过的那一分钟不触发，拨慢重复的那一小时只算第一次；最低间隔 1 分钟。"""
    t = utc(2026, 10, 26, 0, 0)  # 北京时间 08:00
    nxt = rt.next_after("0 9 * * 1-5", t, "Asia/Shanghai")
    assert rt.wall(nxt, "Asia/Shanghai") == datetime(2026, 10, 26, 9, 0) and nxt == utc(2026, 10, 26, 1, 0)
    assert [rt.wall(x, "UTC").minute for x in rt.upcoming("* * * * *", t, "UTC")] == [1, 2, 3]
    spring = rt.upcoming("30 2 * * *", utc(2026, 3, 7, 12), "America/New_York")  # 3 月 8 日 2:30 不存在
    assert [rt.wall(x, "America/New_York").day for x in spring] == [9, 10, 11]
    fall = rt.upcoming("30 1 * * *", utc(2026, 10, 31, 12), "America/New_York", 2)  # 11 月 1 日 1:30 有两次
    assert [rt.wall(x, "America/New_York").day for x in fall] == [1, 2]
    assert not rt.due(rt.parse("30 1 * * *"), fall[0] + 3600, "America/New_York")  # 重复的那一次不算
    assert rt.grace("0 9 * * *", MONDAY_9) == rt.GRACE_MAX_S and rt.grace("*/10 * * * *", MONDAY_9) == 300
    with pytest.raises(rt.RoutineTimeError, match="时区"):
        rt.zone("Mars/Base")
    assert rt.next_after("0 0 30 2 *", t) is None


# ================= 人在界面上建、改 =================
def test_people_create_and_edit_schedules_in_the_ui(tmp_path: Path):
    """不变量 21：人在“助理与定时”里建任意定时：执行 Agent 默认是自己的助理、推送会话默认新开一个；
    能改时间、指令、时区、推送会话、执行 Agent；只能用自己的 Agent、自己的私聊会话；别人一律 404。"""
    net, h, alice, bob, asst = assistant_net(tmp_path)
    c = TestClient(create_app(net))
    c.post("/api/auth/login", json={"email": "alice@x.io", "password": "password-123"})
    r = c.post("/api/schedules", json={"title": "周报", "instruction": "整理本周进展", "cron": "0 17 * * 5",
                                       "tz": "Asia/Shanghai"})
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["agent_id"] == asst.id and v["created_by"] == "user" and v["when"] == "每周五 17:00（Asia/Shanghai）"
    conv = net.store.conversations[v["conversation_id"]]
    assert conv.kind == "dm" and not conv.primary and conv.routine_id == v["id"] and conv.title == "定时：周报"
    assert rt.wall(v["next_run_at"], "Asia/Shanghai").strftime("%a %H:%M") == "Fri 17:00"
    assert len(c.get(f"/api/schedules/preview?cron=*/5+*+*+*+*&tz=UTC").json()) == 3
    assert c.post("/api/schedules", json={"title": "x", "instruction": "y", "cron": "0 9 * * *", "tz": "Mars/X"}).status_code == 409
    assert c.post("/api/schedules", json={"title": "x", "instruction": "y"}).status_code == 409  # 时间三选一
    assert c.post("/api/schedules", json={"title": "x", "instruction": "y", "at": time.time() - 5}).status_code == 409
    main = c.post("/api/schedules", json={"title": "提醒", "instruction": "喝水", "after_minutes": 1,
                                          "conversation": "main"}).json()
    assert main["conversation_id"] == "" and main["conversation"]["primary"] and main["when"].endswith("一次")
    # 改：时间、指令、时区（revision + 1）；只改开关不加
    p = c.patch(f"/api/schedules/{v['id']}", json={"cron": "30 8 * * 1-5", "instruction": "整理昨天的进展",
                                                   "tz": "UTC"}).json()
    assert p["when"] == "工作日 08:30（UTC）" and p["revision"] == 2 and p["instruction"] == "整理昨天的进展"
    assert c.patch(f"/api/schedules/{v['id']}", json={"enabled": False}).json()["paused_reason"] == "user"
    assert net.store.schedules[v["id"]].revision == 2
    c.patch(f"/api/schedules/{v['id']}", json={"enabled": True})
    # 换执行 Agent：推送会话是和旧 Agent 的私聊，跟着换成和新 Agent 新开的
    other = net.create_agent("研究员", "r", [], [], actor=alice)
    p = c.patch(f"/api/schedules/{v['id']}", json={"agent_id": other.id}).json()
    nconv = net.store.conversations[p["conversation_id"]]
    assert nconv.agent_id == other.id and nconv.id != conv.id and p["revision"] == 3
    # 别人的 Agent、别人的会话都不行
    bob_agent = net.create_agent("Bob 的", "b", [], [], actor=bob)
    assert c.patch(f"/api/schedules/{v['id']}", json={"agent_id": bob_agent.id}).status_code == 409
    assert c.post("/api/schedules", json={"title": "x", "instruction": "y", "cron": "0 9 * * *",
                                          "conversation": net.home_of(bob).id}).status_code == 409
    # 只属于主人
    b = TestClient(create_app(net))
    b.post("/api/auth/login", json={"email": "bob@x.io", "password": "password-123"})
    assert b.get(f"/api/schedules/{v['id']}/runs").status_code == 404
    assert b.patch(f"/api/schedules/{v['id']}", json={"title": "改"}).status_code == 404
    assert all(x["owner_id"] == alice for x in c.get("/api/schedules").json())


# ================= 到点：推送会话、执行记录 =================
def test_fires_into_the_push_session_and_records_runs(tmp_path: Path):
    """不变量 21：到点在推送会话里唤醒执行 Agent（新开的会话、不是主会话）；执行记录回填结果；没有新情况不发；
    推送会话被归档就停用（conversation_gone），选一个会话再打开；过了结束时间自动停用。"""
    net, h, alice, bob, asst = assistant_net(tmp_path)
    v = net.create_schedule(alice, "提醒", "提醒我看邮件", cron="0 9 * * *")
    conv = net.store.conversations[v["conversation_id"]]
    home = net.home_of(alice)
    before = len(home.messages)
    assert net.run_schedules(MONDAY_9) == 1
    net.wait_quiet()
    assert conv.messages[-1].role == "agent" and conv.messages[-1].wake == ["定时「提醒」"]
    assert len(home.messages) == before  # 不落在主会话
    run, = net.schedule_runs(v["id"], actor=alice)
    assert run["status"] == "done" and run["conversation_id"] == conv.id and run["scheduled_for"] == MONDAY_9
    assert not net.store.requests  # 定时轮次没有下发人，不能登记用户任务
    # 早报：没有新情况
    brief = net.create_schedule(alice, "早报", "看看有什么新情况", cron="0 10 * * *")
    bconv = net.store.conversations[brief["conversation_id"]]
    net.run_schedules(MONDAY_9 + 3600)
    net.wait_quiet()
    assert not bconv.messages and net.schedule_runs(brief["id"], actor=alice)[0]["status"] == "nothing_new"
    # 推送会话归档了：这次失败并停用，要先选一个会话
    conv.archived = True
    net.run_schedules(MONDAY_9 + 86400)
    s = net.store.schedules[v["id"]]
    assert not s.enabled and s.paused_reason == "conversation_gone"
    assert any("推送会话不在了" in m.text for m in home.messages)  # 停用要告诉主人
    with pytest.raises(NetworkError, match="推送会话"):
        net.set_schedule_enabled(s.id, True, actor=alice)
    net.update_schedule(s.id, {"conversation": "main", "enabled": True}, actor=alice)
    assert s.enabled and s.conversation_id == ""
    # 结束时间
    net.update_schedule(s.id, {"end_at": time.time() + 60}, actor=alice)
    net.run_schedules(time.time() + 120)
    assert not s.enabled and s.paused_reason == "ended"


def test_missed_runs_catch_up_once_within_grace(tmp_path: Path):
    """停机错过的：只补最近一次、只在宽限内补（提示词里说明是补的）；超过宽限记“错过”、不补；不补建定时之前的到点。"""
    net, h, alice, bob, asst = assistant_net(tmp_path)
    v = net.create_schedule(alice, "提醒", "提醒我看邮件", cron="0 9 * * *", conversation="main")
    s = net.store.schedules[v["id"]]
    assert net.run_schedules(MONDAY_9 + 600) == 0  # 建之前的到点不补
    s.created_at, s.last_due = MONDAY_9 - 86400, MONDAY_9 - 86400
    assert net.run_schedules(MONDAY_9 + 600) == 1  # 晚了 10 分钟：补
    net.wait_quiet()
    assert net.run_schedules(MONDAY_9 + 660) == 0
    run = net.schedule_runs(s.id, actor=alice)[0]
    assert run["catch_up"] and run["scheduled_for"] == MONDAY_9 and run["status"] == "done"
    assert any("服务停着错过了，现在补上" in p for p in h.prompts)
    assert net.run_schedules(MONDAY_9 + 86400 + 3 * 3600) == 0  # 晚了 3 小时：超过宽限
    assert net.schedule_runs(s.id, actor=alice)[0]["status"] == "missed"
    s.catch_up = False
    net.run_schedules(MONDAY_9 + 2 * 86400 + 60)
    assert net.schedule_runs(s.id, actor=alice)[0]["status"] == "missed"
    # 一次性的：晚了很久不补
    once = net.create_schedule(alice, "一次", "开会", after_minutes=1, conversation="main")
    assert net.run_schedules(time.time() + 3 * 3600) == 0
    o = net.store.schedules[once["id"]]
    assert not o.enabled and net.schedule_runs(o.id, actor=alice)[0]["status"] == "missed"


def test_overlap_skips_while_the_last_run_is_still_going(tmp_path: Path):
    """最低间隔 1 分钟：上一次唤醒的那一轮还没跑完，这次到点记“跳过”，收件箱里不堆；跑完后照常。"""
    gate, entered = threading.Event(), threading.Event()
    home = Home()

    def handler(call: ScriptCall) -> str:
        if is_home(call) and "到点了" in call.prompt:
            entered.set()
            gate.wait(10)
            return "看过了"
        return home(call)

    net, _, alice, bob, asst = assistant_net(tmp_path, handler)
    v = net.create_schedule(alice, "盯着", "看一眼 CI", cron="* * * * *")
    t0 = MONDAY_9
    net.run_schedules(t0)
    assert entered.wait(5)
    net.run_schedules(t0 + 60)
    net.run_schedules(t0 + 120)
    seat = net.store.conversations[v["conversation_id"]].seats[asst.id]
    assert not seat.inbox
    statuses = [r["status"] for r in net.schedule_runs(v["id"], actor=alice)]
    assert statuses == ["skipped", "skipped", "delivered"]
    gate.set()
    net.wait_quiet()
    net.run_schedules(t0 + 180)
    net.wait_quiet()
    assert [r["status"] for r in net.schedule_runs(v["id"], actor=alice)][:2] == ["done", "skipped"]


def test_tool_created_schedule_lands_in_the_home(tmp_path: Path):
    """不变量 21：助理按主人的话用工具建的定时落在助理对话本身；after_minutes 最低 1 分钟。"""
    h = Home()
    net, _, alice, bob, asst = assistant_net(tmp_path, h)
    home = net.home_of(alice)
    h.plans = {"1 分钟后提醒我": [("schedule", {"title": "快", "instruction": "提醒我", "after_minutes": "1"})]}
    net.send_message(home.id, "1 分钟后提醒我", actor=alice, background=False)
    assert "已新建定时" in h.results[-1]
    s = next(x for x in net.store.schedules.values() if x.title == "快")
    assert s.conversation_id == "" and s.created_by == asst.id


# ================= 插件的定时触发：只共用调度器 =================
def test_plugin_schedule_triggers_keep_their_behavior(tmp_path: Path):
    """不变量 20：插件的定时触发到点照旧以启用人的名义发 user 消息（带 via）、同一分钟一次、停机错过的不补；
    多了执行记录。清单里的最小间隔仍是 10 分钟。"""
    net, runtime, host, sales, g = setup(tmp_path)
    net.upload_plugin(g.id, package(), actor=host)
    net.set_plugin_trigger(g.id, "deals", "weekly", True, actor=host)
    monday9 = time.mktime((2026, 10, 26, 9, 0, 5, 0, 0, -1))
    assert net.run_schedules(monday9) == 1 and net.run_schedules(monday9 + 30) == 0
    assert net.run_schedules(monday9 + 600) == 0  # 错过的不补
    net.wait_quiet()
    msg = [m for m in net.project_chat(g.id, actor=host).messages if m.via][-1]
    assert msg.role == "user" and msg.user_id == host and msg.text == "@Sales 周报"
    runs = [r for r in net.store.routine_runs.values() if r.routine_id == f"plugin:{g.id}:deals:weekly"]
    assert len(runs) == 1 and runs[0].status == "delivered" and runs[0].scheduled_for == int(monday9 // 60) * 60
    with pytest.raises(Exception, match="10 分钟"):
        from matrix import plugins as pluginfs
        pluginfs.parse_cron("* * * * *")


# ================= 旧数据 =================
def test_old_schedules_load_and_runs_persist(tmp_path: Path):
    """旧 state.json 里的定时（有 day / fires_today / last_minute，没有新字段）照常读、照常到点；执行记录存得下来。"""
    net, h, alice, bob, asst = assistant_net(tmp_path)
    net.store.save()
    path = net.store.root / "state.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["schedules"] = [{"id": "sched-old", "owner_id": alice, "agent_id": asst.id, "title": "旧的",
                         "instruction": "看看", "cron": "0 9 * * *", "at": None, "enabled": True,
                         "created_by": "user", "last_minute": None, "last_fired": None, "day": "",
                         "fires_today": 0, "failures": 0, "error": "", "created_at": MONDAY_9 - 86400}]
    path.write_text(json.dumps(raw), encoding="utf-8")
    from matrix.runtime import ScriptedRuntime
    net2 = Network(ScriptedRuntime(h), net.store.root, seed=False)
    s = net2.store.schedules["sched-old"]
    assert isinstance(s, Schedule) and s.conversation_id == "" and s.tz == "" and s.catch_up
    assert net2.run_schedules(MONDAY_9) == 1
    net2.wait_quiet()
    net2.store.save()
    net3 = Network(ScriptedRuntime(h), net.store.root, seed=False)
    assert [r.status for r in net3.store.routine_runs.values() if r.routine_id == "sched-old"] == ["done"]
    assert NOTHING_NEW


# ================= 审查修正 =================
def test_feb_29_is_found_years_ahead():
    """2 月 29 日最长要等 8 年（2100 年不闰）：不能当成“永远不会到点”。"""
    assert rt.next_after("0 9 29 2 *", utc(2026, 12, 3), "UTC") == utc(2028, 2, 29, 9)
    assert rt.next_after("0 0 29 2 *", utc(2096, 3, 1), "UTC") == utc(2104, 2, 29)


def test_failed_edit_changes_nothing(tmp_path: Path):
    """PATCH 校验没过（409）：一个字段都不改，也不留下为它新开的会话。"""
    net, h, alice, bob, asst = assistant_net(tmp_path)
    other = net.ensure_assistant(bob)
    v = net.create_schedule(alice, "周报", "整理本周进展", cron="0 17 * * 5", conversation="main")
    s = net.store.schedules[v["id"]]
    before, convs = s.to_dict(), set(net.store.conversations)
    with pytest.raises(NetworkError, match="自己的 Agent"):
        net.update_schedule(s.id, {"cron": "*/5 * * * *", "title": "改了", "agent_id": other.id}, actor=alice)
    assert s.to_dict() == before and set(net.store.conversations) == convs
    once = net.create_schedule(alice, "一次", "开会", after_minutes=1, conversation="main")
    o = net.store.schedules[once["id"]]
    o.last_fired, o.enabled = time.time(), False
    before = o.to_dict()
    with pytest.raises(NetworkError, match="到过点"):
        net.update_schedule(o.id, {"title": "改名", "conversation": "new", "enabled": True}, actor=alice)
    assert o.to_dict() == before and set(net.store.conversations) == convs
    assert not net._pending_convs


def test_keep_conversation_follows_a_new_agent(tmp_path: Path):
    """换执行 Agent 时传 conversation=keep：原来的会话是和旧 Agent 的私聊，跟着换成和新 Agent 的新会话。"""
    net, h, alice, bob, asst = assistant_net(tmp_path)
    b = net.create_agent("B", "b", [], [], actor=alice)
    v = net.create_schedule(alice, "周报", "整理本周进展", cron="0 17 * * 5")
    v2 = net.update_schedule(v["id"], {"agent_id": b.id, "conversation": "keep"}, actor=alice)
    conv = net.store.conversations[v2["conversation_id"]]
    assert v2["conversation_id"] != v["conversation_id"] and conv.agent_id == b.id


def test_reenabling_does_not_count_the_paused_time_as_missed(tmp_path: Path):
    """停用期间的到点不算错过：重新打开后不补跑、不记“错过”。"""
    net, h, alice, bob, asst = assistant_net(tmp_path)
    hour_ago = time.localtime(time.time() - 3600)
    v = net.create_schedule(alice, "提醒", "看邮件", cron=f"{hour_ago.tm_min} {hour_ago.tm_hour} * * *",
                            conversation="main")
    s = net.store.schedules[v["id"]]
    net.set_schedule_enabled(s.id, False, actor=alice)
    s.last_due = time.time() - 3 * 86400  # 停之前最后一次处理是三天前
    net.set_schedule_enabled(s.id, True, actor=alice)
    assert net.run_schedules() == 0 and not net.schedule_runs(s.id, actor=alice)


def test_missed_and_ended_are_saved_without_a_fire(tmp_path: Path):
    """只记了“错过”或停用、没有触发的那一分钟也落盘：重启后不再记一遍。"""
    from matrix.runtime import ScriptedRuntime
    net, h, alice, bob, asst = assistant_net(tmp_path)
    ago = time.localtime(time.time() - 3 * 3600)  # 最近一次到点在 3 小时前：超过宽限（不随跑测试的时刻变）
    v = net.create_schedule(alice, "提醒", "看邮件", cron=f"{ago.tm_min} {ago.tm_hour} * * *", conversation="main")
    s = net.store.schedules[v["id"]]
    s.last_due = MONDAY_9 - 86400
    ended = net.create_schedule(alice, "到期", "看看", cron="0 10 * * *", end_at=time.time() + 60, conversation="main")
    assert net.run_schedules(MONDAY_9 + 4 * 3600) == 0  # 超过宽限：记错过
    net.run_schedules(time.time() + 120)  # 过了结束时间
    net2 = Network(ScriptedRuntime(h), net.store.root, seed=False)
    missed = [r.status for r in net2.store.routine_runs.values() if r.routine_id == s.id]
    assert missed and set(missed) == {"missed"}  # 10 月那次，加上到现在为止最近的一次
    assert not net2.store.schedules[ended["id"]].enabled
    net2.run_schedules(MONDAY_9 + 4 * 3600)
    net2.run_schedules(time.time() + 120)
    assert len([r for r in net2.store.routine_runs.values() if r.routine_id == s.id]) == len(missed)


def test_upgrade_does_not_replay_old_schedules(tmp_path: Path):
    """R1 之前的数据没有 last_due：从上次触发（或读入的时候）算起，升级后不补跑、不记“错过”。"""
    from matrix.runtime import ScriptedRuntime
    net, h, alice, bob, asst = assistant_net(tmp_path)
    net.store.save()
    path = net.store.root / "state.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    hour_ago = time.localtime(time.time() - 3600)
    old = {"owner_id": alice, "agent_id": asst.id, "instruction": "看看", "at": None, "enabled": True,
           "created_by": "signup", "last_fired": None, "day": "", "fires_today": 0, "failures": 0, "error": "",
           "created_at": time.time() - 30 * 86400, "cron": f"{hour_ago.tm_min} {hour_ago.tm_hour} * * *"}
    raw["schedules"] = [{**old, "id": "sched-a", "title": "早报", "last_minute": None},
                        {**old, "id": "sched-b", "title": "一小时前触发过", "last_minute": int((time.time() - 3600) // 60)}]
    path.write_text(json.dumps(raw), encoding="utf-8")
    net2 = Network(ScriptedRuntime(h), net.store.root, seed=False)
    assert net2.run_schedules() == 0 and not net2.store.routine_runs


def test_failed_scheduled_round_is_not_replayed_and_does_not_block(tmp_path: Path):
    """只由定时唤醒的一轮出错：记为出错、算进连续失败；不放回收件箱（不重跑过时的指令），也不卡住席位——
    下次到点照常再跑，一次临时错误不会让每分钟的定时两分钟内就被停用。人终止的不算失败。"""
    home, fail = Home(), {"on": True}

    def handler(call: ScriptCall) -> str:
        if is_home(call) and "到点了" in call.prompt and fail["on"]:
            raise RuntimeError("模型挂了")
        return home(call)

    net, _, alice, bob, asst = assistant_net(tmp_path, handler)
    v = net.create_schedule(alice, "提醒", "看邮件", cron="* * * * *")
    net.run_schedules(MONDAY_9)
    net.wait_quiet()
    conv = net.store.conversations[v["conversation_id"]]
    seat = conv.seats[asst.id]
    assert not seat.blocked and not [it for it in seat.inbox if it.get("kind") == "schedule"]
    assert net.schedule_runs(v["id"], actor=alice)[0]["status"] == "error"
    assert "下次到点会照常再跑" in conv.messages[-1].text
    s = net.store.schedules[v["id"]]
    assert s.failures == 1 and s.enabled
    fail["on"] = False
    net.run_schedules(MONDAY_9 + 60)
    net.wait_quiet()
    assert net.schedule_runs(v["id"], actor=alice)[0]["status"] == "done" and s.failures == 0
    # 人终止的：记 stopped，不算失败
    run = net.store.runs_of(s.id)[-1]
    s.failures = 2
    net._finish_schedule_runs([{"kind": "schedule", "run_id": run.id}], "stopped", "被人终止")
    assert run.status == "stopped" and s.failures == 2 and s.enabled


def test_no_catch_up_for_a_due_time_before_the_start(tmp_path: Path):
    """建定时那一分钟已经过了调度：这一分钟的到点不在“起点”之后，下一分钟不当成补跑。"""
    net, h, alice, bob, asst = assistant_net(tmp_path)
    now = time.time()
    t = time.localtime(now)
    v = net.create_schedule(alice, "提醒", "看邮件", cron=f"{t.tm_min} {t.tm_hour} * * *", conversation="main")
    assert net.run_schedules(int(now // 60) * 60 + 61) == 0 and not net.schedule_runs(v["id"], actor=alice)


def test_end_time_checks(tmp_path: Path):
    """过了结束时间的定时也能改名字（没动的结束时间不再校验）；一次性的到点时间不能晚于结束时间。"""
    net, h, alice, bob, asst = assistant_net(tmp_path)
    v = net.create_schedule(alice, "提醒", "看邮件", cron="0 9 * * *", end_at=time.time() + 60, conversation="main")
    s = net.store.schedules[v["id"]]
    s.end_at = time.time() - 10
    net.run_schedules()
    assert net.update_schedule(s.id, {"title": "改名", "tz": "", "end_at": s.end_at}, actor=alice)["title"] == "改名"
    with pytest.raises(NetworkError, match="结束时间之后"):
        net.create_schedule(alice, "一次", "开会", at=time.time() + 7200, end_at=time.time() + 3600)


def test_run_records_are_capped_indexed_and_cleaned(tmp_path: Path):
    """每个定时只留最近 ROUTINE_RUNS_KEPT 条；按定时 id 索引；卸载插件、删项目时插件触发的记录一并删。"""
    from matrix.engine import ROUTINE_RUNS_KEPT
    net, h, alice, bob, asst = assistant_net(tmp_path)
    v = net.create_schedule(alice, "提醒", "看邮件", cron="* * * * *", conversation="main")
    with net._lock:
        for i in range(ROUTINE_RUNS_KEPT + 10):
            net._record_run(v["id"], alice, MONDAY_9 + i * 60, status="done")
    runs = net.store.runs_of(v["id"])
    assert len(runs) == ROUTINE_RUNS_KEPT and runs[0].scheduled_for == MONDAY_9 + 600
    assert len([r for r in net.store.routine_runs.values() if r.routine_id == v["id"]]) == ROUTINE_RUNS_KEPT
    pnet, runtime, host, sales, g = setup(tmp_path / "p")
    pnet.upload_plugin(g.id, package(), actor=host)
    pnet.set_plugin_trigger(g.id, "deals", "weekly", True, actor=host)
    pnet.run_schedules(time.mktime((2026, 10, 26, 9, 0, 5, 0, 0, -1)))
    pnet.wait_quiet()
    assert pnet.store.runs_of(f"plugin:{g.id}:deals:weekly")
    pnet.uninstall_plugin(g.id, "deals", actor=host)
    assert not pnet.store.runs_of(f"plugin:{g.id}:deals:weekly") and not pnet.store.routine_runs


def test_user_time_zone_is_the_default(tmp_path: Path):
    """前端报上浏览器的时区：注册时的早报改到这个时区；之后不指定时区建的定时（界面、助理的工具）用它。"""
    h = Home()
    net, _, alice, bob, asst = assistant_net(tmp_path, h)
    brief = next(x for x in net.store.schedules.values() if x.created_by == "signup")
    assert brief.tz == ""
    c = TestClient(create_app(net))
    c.post("/api/auth/login", json={"email": "alice@x.io", "password": "password-123"})
    assert c.put("/api/me/tz", json={"tz": "Mars/Base"}).status_code == 409
    assert c.put("/api/me/tz", json={"tz": "Asia/Shanghai"}).status_code == 200
    assert c.get("/api/me").json()["tz"] == "Asia/Shanghai"
    assert brief.tz == "Asia/Shanghai" and brief.revision == 2
    v = c.post("/api/schedules", json={"title": "x", "instruction": "y", "cron": "0 8 * * *"}).json()
    assert v["tz"] == "Asia/Shanghai"
    assert c.post("/api/schedules", json={"title": "x", "instruction": "y", "cron": "0 8 * * *", "tz": ""}).json()["tz"] == ""
    home = net.home_of(alice)
    h.plans = {"每天 8 点提醒我": [("schedule", {"title": "八点", "instruction": "提醒我", "cron": "0 8 * * *"})]}
    net.send_message(home.id, "每天 8 点提醒我", actor=alice, background=False)
    assert next(x for x in net.store.schedules.values() if x.title == "八点").tz == "Asia/Shanghai"


def test_a_stale_delivered_run_does_not_block_later_fires(tmp_path: Path):
    """“上一次还在跑”只看正在跑的那一轮里有没有这个定时；没正常结束的执行记录收尾时记为出错。"""
    net, h, alice, bob, asst = assistant_net(tmp_path)
    v = net.create_schedule(alice, "提醒", "看邮件", cron="* * * * *")
    net.run_schedules(MONDAY_9)
    net.wait_quiet()
    conv_id = v["conversation_id"]
    sid = f"{conv_id}/{asst.id}"
    run = net.store.routine_runs[net.schedule_runs(v["id"], actor=alice)[0]["id"]]
    run.status = "delivered"  # 像是那一轮没走到收尾
    with net._lock:
        net._running.add(sid)  # 席位正在跑别的（比如主人在聊天）
    try:
        assert net._fire_schedule(v["id"], MONDAY_9 + 60)
    finally:
        with net._lock:
            net._running.discard(sid)
    net._kick("seat", sid)
    net.wait_quiet()
    assert net.schedule_runs(v["id"], actor=alice)[0]["status"] == "done"
    with net._lock:
        net._seat_runs[sid] = {run.id}
    net._close_seat_runs(sid)
    assert run.status == "error" and sid not in net._seat_runs


def test_time_zones_work_without_a_system_tz_database():
    """Windows 与精简镜像没有系统的时区库：靠 tzdata 包也认得出 IANA 时区名（zoneinfo 先找系统的，找不到用它）。"""
    import zoneinfo
    saved = list(zoneinfo.TZPATH)
    zoneinfo.reset_tzpath([])
    try:
        for name in ("Asia/Shanghai", "UTC", "America/New_York"):
            zoneinfo.ZoneInfo.no_cache(name)
            rt.zone(name)
    finally:
        zoneinfo.reset_tzpath(saved)


def test_a_finished_run_awaiting_round_cleanup_is_not_still_running(tmp_path: Path):
    """结果先记下、一轮收尾在后：中间又到点的不算“上一次还在跑”（慢机器上会碰到）。"""
    net, h, alice, bob, asst = assistant_net(tmp_path)
    v = net.create_schedule(alice, "提醒", "看邮件", cron="* * * * *")
    net.run_schedules(MONDAY_9)
    net.wait_quiet()
    sid = f"{v['conversation_id']}/{asst.id}"
    run = net.store.routine_runs[net.schedule_runs(v["id"], actor=alice)[0]["id"]]
    assert run.status == "done"
    with net._lock:
        net._seat_runs[sid] = {run.id}  # 这一轮还没走到收尾
    try:
        net.run_schedules(MONDAY_9 + 60)
        assert net.schedule_runs(v["id"], actor=alice)[0]["status"] in ("delivered", "done")
    finally:
        with net._lock:
            net._seat_runs.pop(sid, None)
    net.wait_quiet()


@pytest.mark.parametrize(("cron", "text"), [
    ("0 9 * * 1-5", "工作日 09:00"), ("0 8 * * *", "每天 08:00"), ("0 9 * * 1", "每周一 09:00"), ("30 8 * * 7", "每周日 08:30"),
    ("0 9 * * 0,6", "周末 09:00"), ("30 7 * * 1,3,5", "周一、周三、周五 07:30"), ("0 9 * * 1-3", "周一到周三 09:00"),
    ("0 8 1 * *", "每月 1 号 08:00"), ("0 8 1,15 * *", "每月 1、15 号 08:00"), ("0 9 1-5,10 * *", "每月 1 号到 5 号、10 号 09:00"),
    ("0 9 1 * 1", "每月 1 号或每周一 09:00"), ("0 0 1 1 *", "1 月 1 号 00:00"), ("0 9 * 1-6 *", "1 月到 6 月的每天 09:00"),
    ("* * * * *", "每分钟"), ("*/15 * * * *", "每 15 分钟"), ("5 * * * *", "每小时第 5 分"),
    ("*/15 9-18 * * 1-5", "工作日 9 点到 18 点，每 15 分钟"), ("0 9-18 * * *", "9 点到 18 点，整点"), ("0 */2 * * *", "每 2 小时，整点"),
    ("15 9,12,18 * * *", "9、12、18 点，第 15 分"), ("30 9-17/2 * * *", "9 点到 17 点每 2 小时，第 30 分"),
    ("0 9 */2 * *", "每月 1 号起每 2 天 09:00"), ("0 9 */2 1 *", "1 月 1 号起每 2 天 09:00"),
    ("0 9 * * */2", "周二、周四、周六、周日 09:00"), ("0 9 * * 5-7", "周五到周日 09:00"), ("0 9 * * 1-5/2", "周一、周三、周五 09:00"),
    ("0 9 * * 1-3,5", "周一到周三、周五 09:00"), ("0 9 1 * 0-6", "每月 1 号 09:00"),
])
def test_cron_is_described_in_words(cron, text):
    """列表、详情、群聊事件里的时间都是文字，不出现 cron 符号。"""
    assert rt.describe(cron) == text


def test_every_cron_the_form_can_build_is_described_without_symbols():
    """表单“自己组合”能拼出来的写法（每段 6 种）都说得成文字：里面没有 * , - / 这些符号。"""
    import itertools
    import random
    field = {"min": (0, 59), "hour": (0, 23), "dom": (1, 31), "mon": (1, 12), "dow": (0, 6)}
    def tokens(lo, hi, dow=False):
        out = ["*", str(lo + 1), f"{lo}-{lo + 3}", f"{lo},{lo + 2}"]
        return out if dow else out + ["*/2", f"{lo}-{hi}/3"]
    rnd = random.Random(7)
    combos = list(itertools.product(*(tokens(lo, hi, k == "dow") for k, (lo, hi) in field.items())))
    for parts in rnd.sample(combos, 400):
        text = rt.describe(" ".join(parts))
        assert not set(text) & set("*,/-"), (parts, text)


@pytest.mark.parametrize("dow", ["*", "0-6", "1-7", "0-7"])
def test_weekday_covering_every_day_means_unrestricted(dow):
    """星期写成 0-6、1-7 和 * 一样是“不限”：只看日期（和文字说法“每月 1 号”一致），不是“1 号或每天”。"""
    parsed = pluginfs.parse_cron(f"0 9 1 * {dow}", min_gap=False)
    second = time.strptime("2026-12-02 09:00", "%Y-%m-%d %H:%M")
    first = time.strptime("2026-12-01 09:00", "%Y-%m-%d %H:%M")
    assert pluginfs.cron_match(parsed, first) and not pluginfs.cron_match(parsed, second)
