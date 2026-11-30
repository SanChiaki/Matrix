"""事件流按会话过滤：GET /api/events?conversation=…&until=idle&since=…；会话与发消息的返回带 seq。"""
from __future__ import annotations

import json
from pathlib import Path

from matrix.engine import Network
from matrix.runtime import ScriptedRuntime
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
    """项目会话第一条消息会自动起标题：那条 conversation.updated 还是 idle，不能据此关流；要等这一轮做完。"""
    net, alice, bob, a, b, g, chat = _net(tmp_path)
    c = client(net, "bob@x.io")
    conv = c.post(f"/api/projects/{g.id}/sessions", json={"agent": a.id}).json()
    sent = c.post(f"/api/conversations/{conv['id']}/messages", json={"text": "@A 研究一下"}).json()
    evs = _events(c, conversation=conv["id"], since=sent["seq"], until="idle")
    ups = [e["data"]["conversation"] for e in evs if e["type"] == "conversation.updated"]
    assert ups[0]["title"]  # 起标题的那条先到（事件本身是 idle；推出去的是推送那一刻的会话视图）
    assert sum(1 for e in net.bus.since(sent["seq"]) if e.type == "conversation.updated"
               and e.data["conversation"]["id"] == conv["id"] and e.data["conversation"]["status"] == "idle") >= 2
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
