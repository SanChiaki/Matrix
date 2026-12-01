"""逐字输出（打字机效果）：运行时的 text_delta → 临时事件 message.delta（不进事件序列、不落库）、草稿、可见性、
回复的 stream_id、GET /api/events?deltas=1。"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from matrix.engine import Network
from matrix.runtime import ScriptCall, ScriptedRuntime
from tests.test_users import client, joint, users


def _deltas(net: Network, since: int = 0) -> list[dict]:
    return [ev.data for t, ev in list(net.bus._transient) if t > since and ev.type == "message.delta"]


def _net(tmp_path: Path, handler):
    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    g, chat = joint(net, alice, "bob@x.io", bob, [a.id])
    return net, alice, bob, a, g, chat


def test_deltas_are_transient_coalesced_and_link_to_the_reply(tmp_path: Path):
    """逐字输出只走临时事件：不进事件序列、不成过程条目；一段说完是一条过程；回复带上最后一段的 stream_id。"""
    pieces = ["打车", "费凭", "发票", "和行程", "单报销"]

    def handler(call: ScriptCall) -> str:
        call.stream(*pieces)
        return "".join(pieces)

    net, alice, bob, a, g, chat = _net(tmp_path, handler)
    seq, tseq = net.bus.last_seq, net.bus.last_tseq
    net.send_message(chat.id, "@A 打车费怎么报", background=False, actor=alice)
    ds = _deltas(net, tseq)
    assert ds and ds[-1]["done"] and not ds[-1]["discarded"]
    assert "".join(d["text"] for d in ds) == "".join(pieces)                  # 拼起来就是这一段
    assert [d["offset"] for d in ds] == [sum(len(x["text"]) for x in ds[:i]) for i in range(len(ds))]
    assert len(ds) < len(pieces) + 1                                          # 攒着推，不是一个 delta 一条
    assert len({d["stream_id"] for d in ds}) == 1
    assert ds[0]["context"] == "seat" and ds[0]["context_id"] == f"{chat.id}/{a.id}"
    assert not any(e.type == "message.delta" for e in net.bus.since(seq))     # 不进事件序列
    reply = next(m for m in reversed(chat.messages) if m.role == "agent")
    assert reply.stream_id == ds[0]["stream_id"]
    assert [s["text"] for s in reply.steps if s["kind"] == "text"] == ["".join(pieces)]  # 一段一条过程
    assert net.bus.last_seq > seq and not net._drafts


def test_draft_visible_mid_run_and_follows_process_visibility(tmp_path: Path):
    """草稿与 message.delta 跟实时过程同一套可见性：群里的人看得到；端侧 Agent 在有别人的项目里只给所有者。"""
    seen = {}

    def handler(call: ScriptCall) -> str:
        call.stream("正在", "查", end=False)                                  # 还没说完
        seen["bob"] = net.conversation_detail(chat.id, bob)["typing"]
        seen["alice"] = net.conversation_detail(chat.id, alice)["typing"]
        return "正在查"

    net, alice, bob, a, g, chat = _net(tmp_path, handler)
    tseq = net.bus.last_tseq
    net.send_message(chat.id, "@A 看看", background=False, actor=bob)
    sid = _deltas(net, tseq)[0]["stream_id"]
    assert seen["bob"] == {a.id: {"stream_id": sid, "text": "正在查"}} == seen["alice"]
    ds = _deltas(net, tseq)
    assert ds[-1]["done"] and not ds[-1]["discarded"]                         # 只报了 final：成功时那段就是回复
    assert next(m for m in reversed(chat.messages) if m.role == "agent").stream_id == sid
    ev = ds[0]
    assert net.event_view("message.delta", ev, bob) is not None
    a.device_runtime = "dev-1"                                                # 端侧 Agent、共享项目：只给所有者
    assert net.event_view("message.delta", ev, bob) is None
    assert net.event_view("message.delta", ev, alice) is not None
    a.device_runtime = None
    outsider, = users(net, "eve@x.io")
    assert net.event_view("message.delta", ev, outsider) is None


def test_failed_round_discards_the_draft(tmp_path: Path):
    def handler(call: ScriptCall) -> str:
        call.stream("说到一半", end=False)
        call.fail("RUNTIME_ERROR: boom")

    net, alice, bob, a, g, chat = _net(tmp_path, handler)
    tseq = net.bus.last_tseq
    net.send_message(chat.id, "@A 看看", background=False, actor=alice)
    ds = _deltas(net, tseq)
    assert ds[-1]["done"] and ds[-1]["discarded"]
    assert not any(m.role == "agent" and m.stream_id for m in chat.messages)
    assert not net._drafts


def test_events_stream_deltas_only_when_asked(tmp_path: Path):
    """GET /api/events?deltas=1 推 message.delta：没有 id 行、seq 为 null；不带 deltas 时一条也没有。"""
    gate = threading.Event()

    def handler(call: ScriptCall) -> str:
        assert gate.wait(10)
        call.stream("你好", "，这是", "回答")
        return "你好，这是回答"

    net, alice, bob, a, g, chat = _net(tmp_path, handler)
    c = client(net, "bob@x.io")

    def read(params):
        lines = []
        with c.stream("GET", "/api/events", params=params, timeout=30) as r:
            assert r.status_code == 200
            for line in r.iter_lines():
                lines.append(line)
        return lines

    seq = net.bus.last_seq
    threading.Timer(0.5, gate.set).start()
    net.send_message(chat.id, "@A 你好", actor=alice)
    lines = read({"conversation": chat.id, "since": seq, "until": "idle", "deltas": 1})
    datas = [json.loads(x[6:]) for x in lines if x.startswith("data: ")]
    deltas = [d for d in datas if d["type"] == "message.delta"]
    assert deltas and all(d["seq"] is None for d in deltas)
    assert "".join(d["data"]["text"] for d in deltas) == "你好，这是回答"
    ids = [x for x in lines if x.startswith("id: ")]
    assert len(ids) == len(datas) - len(deltas)                               # message.delta 没有 id 行
    assert any(d["type"] == "message.added" and d["data"]["message"].get("stream_id") == deltas[0]["data"]["stream_id"]
               for d in datas)

    gate.clear()
    seq = net.bus.last_seq
    threading.Timer(0.5, gate.set).start()
    net.send_message(chat.id, "@A 再来", actor=alice)
    lines = read({"conversation": chat.id, "since": seq, "until": "idle"})
    assert not any('"message.delta"' in x for x in lines)                     # 不要就不推
