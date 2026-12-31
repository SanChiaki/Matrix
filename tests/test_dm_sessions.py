"""和 Agent 私聊开多个会话：每个（用户, Agent）一个主会话（助理对话、定时、早报、IM 落在它上面），另开的会话
记录、模型会话、工作目录都隔离，长期记忆在 Agent 的私有目录里（所有对话共用）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from matrix.engine import DEFAULT_SESSION_TITLE, Network, NetworkError
from matrix.runtime import ScriptCall, ScriptedRuntime
from matrix.store import Store
from tests.test_users import client, users


def _net(tmp_path: Path, handler=lambda call: "好的"):
    net = Network(ScriptedRuntime(handler), tmp_path, seed=False)
    alice, bob = users(net, "alice@x.io", "bob@x.io")
    a = net.create_agent("A", "a", [], [], actor=alice)
    return net, alice, bob, a


def test_new_session_is_separate_and_primary_stays(tmp_path: Path):
    """另开的会话：标题先是“新会话”、发第一条消息后按内容起；记录、工作目录与主会话分开；
    不带 new 打开的始终是主会话。"""
    net, alice, bob, a = _net(tmp_path)
    main = net.direct_chat(a.id, actor=alice)
    assert main.primary and net.direct_chat(a.id, actor=alice).id == main.id
    s1 = net.direct_chat(a.id, actor=alice, new=True)
    assert net.direct_chat(a.id, actor=alice, new=True).id == s1.id          # 还没发过消息：不堆空会话
    net.send_message(s1.id, "帮我整理一下差旅报销的规则", background=False, actor=alice)
    s2 = net.direct_chat(a.id, actor=alice, new=True, title="周报")
    assert not s1.primary and not s2.primary and len({main.id, s1.id, s2.id}) == 3
    assert s2.title == "周报"
    assert net.direct_chat(a.id, actor=alice).id == main.id                   # 不带 new：还是主会话
    net.send_message(main.id, "你好", background=False, actor=alice)
    assert s1.title != DEFAULT_SESSION_TITLE and "差旅" in s1.title            # 按第一条消息起标题
    assert main.title == a.name                                               # 主会话不改名
    assert all(m.text != "你好" for m in s1.messages)                          # 记录分开
    with net._lock:
        assert main.seats[a.id].workdir != s1.seats[a.id].workdir             # 工作目录分开
    ctx = {c.context_id: c.session_id for c in net.runtime.calls}            # 模型会话分开：各自的执行上下文、各自的会话
    assert f"{main.id}/{a.id}" in ctx and f"{s1.id}/{a.id}" in ctx
    assert ctx[f"{main.id}/{a.id}"] != ctx[f"{s1.id}/{a.id}"]
    # 别人看不到
    with pytest.raises(NetworkError, match="unknown conversation"):
        net.conversation_detail(s1.id, bob)


def test_session_without_primary_creates_primary_first(tmp_path: Path):
    """还没有主会话时 new=True 先建好主会话，再另开一个（带上要的标题）。"""
    net, alice, bob, a = _net(tmp_path)
    first = net.direct_chat(a.id, actor=alice, new=True, title="合同审阅")
    assert not first.primary and first.title == "合同审阅"
    with net._lock:
        assert net._dm_of(a.id, alice) is not None and net._dm_of(a.id, alice).id != first.id


def test_no_new_session_when_chat_is_off(tmp_path: Path):
    """Agent 关了私聊：不能另开会话（不等到发第一条才报错）。"""
    net, alice, bob, a = _net(tmp_path)
    net.direct_chat(a.id, actor=alice)
    a.chat_enabled = False
    with pytest.raises(NetworkError, match="未开放私聊"):
        net.direct_chat(a.id, actor=alice, new=True)
    assert net.direct_chat(a.id, actor=alice).primary                        # 已有的主会话照样打开（看记录）


def test_home_schedules_stay_on_primary(tmp_path: Path):
    """助理的主会话就是 home：另开的会话不会抢走 home_id；另开的助理会话照样是助理对话。"""
    net = Network(ScriptedRuntime(lambda call: "好的"), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    helper = net.ensure_assistant(alice) or net.assistant_of(alice)
    home = net.home_of(alice)
    extra = net.direct_chat(helper.id, actor=alice, new=True)
    extra.updated_at = home.updated_at + 100                                  # 另开的更“新”也不影响
    assert net.home_of(alice).id == home.id
    with net._lock:
        assert net._dm_of(helper.id, alice).id == home.id
    assert net.conversation_detail(extra.id, alice)["is_home"]


def test_rename_archive_delete_only_extra_sessions(tmp_path: Path):
    """另开的会话能改名、归档、恢复、归档后删除；主会话不能改名、归档、删除。"""
    net, alice, bob, a = _net(tmp_path)
    main = net.direct_chat(a.id, actor=alice)
    s = net.direct_chat(a.id, actor=alice, new=True)
    net.update_session(s.id, title="合同审阅", actor=alice)
    assert s.title == "合同审阅"
    with pytest.raises(NetworkError, match="对象不能换"):
        net.update_session(s.id, agent="B", actor=alice)
    with pytest.raises(NetworkError, match="主会话随 Agent 存在"):
        net.update_session(main.id, archived=True, actor=alice)
    net.update_session(s.id, archived=True, actor=alice)
    net.update_session(s.id, archived=False, actor=alice)
    assert not s.archived
    net.update_session(s.id, archived=True, actor=alice)
    net.delete_conversation(s.id, actor=alice)
    assert s.id not in net.store.conversations and main.id in net.store.conversations
    with pytest.raises(NetworkError, match="不能删除"):
        net.delete_conversation(main.id, actor=alice)


def test_cannot_restore_when_agent_no_longer_chats(tmp_path: Path):
    net, alice, bob, a = _net(tmp_path)
    net.direct_chat(a.id, actor=alice)
    s = net.direct_chat(a.id, actor=alice, new=True)
    net.update_session(s.id, archived=True, actor=alice)
    a.chat_enabled = False
    with pytest.raises(NetworkError, match="已不能私聊"):
        net.update_session(s.id, archived=False, actor=alice)


def test_migration_marks_primary_and_keeps_extra_sessions(tmp_path: Path):
    """有主会话时另开的会话重启后照常保留；没有主会话标记的旧数据：最近活跃的那个成为主会话，其余照旧归档为只读。"""
    net, alice, bob, a = _net(tmp_path)
    main = net.direct_chat(a.id, actor=alice)
    s = net.direct_chat(a.id, actor=alice, new=True)
    net.store.save()
    st = Store(tmp_path)
    assert st.conversations[main.id].primary and not st.conversations[s.id].archived
    for c in st.conversations.values():                                       # 模拟旧数据：没有主会话标记，两个都活着
        c.primary = False
    st.conversations[main.id].updated_at = st.conversations[s.id].updated_at + 10
    st.save()
    st2 = Store(tmp_path)
    assert st2.conversations[main.id].primary and not st2.conversations[main.id].archived
    assert st2.conversations[s.id].archived and not st2.conversations[s.id].primary


def test_http_new_session(tmp_path: Path):
    """POST /api/conversations {agent_id, new: true} 另开会话；不带 new 是主会话；PATCH /api/sessions 能改名归档。"""
    net, alice, bob, a = _net(tmp_path)
    c = client(net, "alice@x.io")
    main = c.post("/api/conversations", json={"agent_id": a.id}).json()
    new = c.post("/api/conversations", json={"agent_id": a.id, "new": True}).json()
    assert main["primary"] and not new["primary"] and new["kind"] == "dm" and new["title"] == DEFAULT_SESSION_TITLE
    assert c.post("/api/conversations", json={"agent_id": a.id}).json()["id"] == main["id"]
    r = c.patch(f"/api/sessions/{new['id']}", json={"title": "合同审阅"})
    assert r.status_code == 200 and r.json()["title"] == "合同审阅"
    assert c.patch(f"/api/sessions/{main['id']}", json={"archived": True}).status_code == 409
    other = client(net, "bob@x.io")
    assert other.post("/api/conversations", json={"agent_id": a.id, "new": True}).status_code == 404


def test_delete_live_session(tmp_path: Path):
    net, alice, bob, a = _net(tmp_path)
    c, other = client(net, "alice@x.io"), client(net, "bob@x.io")
    main = net.direct_chat(a.id, actor=alice)
    child = net.direct_chat(a.id, actor=alice, new=True)
    url = f"/api/conversations/{child.id}"
    assert other.delete(url).status_code == 404
    for status in ("thinking", "waiting"):
        child.status = status
        assert c.delete(url).status_code == 409
        assert not child.archived
    child.status = "idle"
    assert c.delete(url).status_code == 200
    assert c.delete(url).status_code == c.get(url).status_code == 404
    for archived in (False, True):
        main.archived = archived
        assert c.delete(f"/api/conversations/{main.id}").status_code == 409
    assert main.id in net.store.conversations


def test_failed_delete_preserves_session(tmp_path: Path, monkeypatch):
    net, alice, bob, a = _net(tmp_path)
    child = net.direct_chat(a.id, actor=alice, new=True)
    attachment = tmp_path / "attachments" / child.id / "sample"
    attachment.parent.mkdir(parents=True, exist_ok=True)
    attachment.write_bytes(b"test")

    def fail():
        raise OSError("disk full")

    monkeypatch.setattr(net.store, "save", fail)
    with pytest.raises(OSError, match="disk full"):
        net.delete_conversation(child.id, actor=alice)
    assert net.visible_conv(child.id, alice) is child
    assert attachment.read_bytes() == b"test"


def test_private_dir_is_the_shared_memory(tmp_path: Path):
    """长期记忆在 Agent 的私有目录里：主会话里写进私有目录的，另开的会话里读得到（工作目录本身是分开的）。"""
    def handler(call: ScriptCall) -> str:
        home = Path(call.cwd) / "agent-home"
        if "记住：客户偏好" in call.prompt:
            (home / "notes.md").write_text("客户偏好周三开会", encoding="utf-8")
            return "记下了"
        f = home / "notes.md"
        return f.read_text(encoding="utf-8") if f.exists() else "没有笔记"

    net, alice, bob, a = _net(tmp_path, handler)
    main = net.direct_chat(a.id, actor=alice)
    s = net.direct_chat(a.id, actor=alice, new=True)
    net.send_message(main.id, "记住：客户偏好周三开会", background=False, actor=alice)
    net.send_message(s.id, "客户偏好什么时间开会？", background=False, actor=alice)
    assert next(m for m in reversed(s.messages) if m.role == "agent").text == "客户偏好周三开会"
