"""设备 Agent 关联 dsh 工作区（docs/device-runtimes.md 第 4.1 节）：读 dsh 的登记、上报、绑定、在工作区里跑。"""
import base64
import json
import threading
from pathlib import Path

import pytest

from matrix import auth
from matrix.connector.client import Connector
from matrix.connector.drivers.base import RunOutcome
from matrix.connector.drivers.dsh import read_workspaces, session_elsewhere
from matrix.device import (FEATURE_WORKSPACES, HELLO_OK, PROTOCOL, RUN_REQUEST, RUN_RESULT, DeviceRuntime, MemoryLink,
                           capabilities_from_hello)
from matrix.engine import Network, NetworkError
from matrix.runtime import RunRequest, ScriptedRuntime, dsh_session_dirname
from tests.test_device import connector
from tests.test_users import users


def registry(home: Path, records: dict, order: list[str], default: str | None = None) -> None:
    """按 dsh-workspace 的默认存储（`storages/workspace.json`，single 布局）写一份登记。"""
    (home / "storages").mkdir(parents=True, exist_ok=True)
    state = {"initialized": True, "workspaceIds": order, "archivedSessionIds": [], "pinnedSessionIds": []}
    if default:
        state["defaultWorkspaceId"] = default
    doc = {"unit": {"name": "workspace", "version": 2}, "global": state, "tables": {"workspaces": records}}
    (home / "storages" / "workspace.json").write_text(json.dumps(doc), encoding="utf-8")


def rec(path: Path, title: str) -> dict:
    return {"path": str(path), "title": title, "sessionIds": [], "createdAt": "x", "updatedAt": "x"}


# ================= 读 dsh 的登记 =================
def test_read_workspaces_follows_dsh_order_and_skips_bad_records(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    registry(tmp_path / "home", {"w-b": rec(b, "B"), "w-a": rec(a, "default-workspace"), "../x": rec(a, "坏 id"),
                                 "w-c": {"title": "没有目录"}}, ["w-a", "w-b"], default="w-a")
    got = read_workspaces(tmp_path / "home")
    assert [w["id"] for w in got] == ["w-a", "w-b"]
    assert got[0] == {"id": "w-a", "title": "default-workspace", "path": str(a), "default": True}
    assert got[1]["default"] is False


def test_read_workspaces_per_record_layout_and_missing(tmp_path):
    assert read_workspaces(tmp_path / "nothing") == []
    d = tmp_path / "home" / "storages" / "workspace"
    (d / "workspaces").mkdir(parents=True)
    (d / "global.json").write_text(json.dumps({"version": 2, "record": {"workspaceIds": ["w1"]}}), encoding="utf-8")
    (d / "workspaces" / "w1.json").write_text(json.dumps({"version": 2, "record": rec(tmp_path, "项目")}),
                                              encoding="utf-8")
    assert [(w["id"], w["title"]) for w in read_workspaces(tmp_path / "home")] == [("w1", "项目")]
    (tmp_path / "bad" / "storages").mkdir(parents=True)
    (tmp_path / "bad" / "storages" / "workspace.json").write_text("{坏", encoding="utf-8")
    assert read_workspaces(tmp_path / "bad") == []


def test_session_elsewhere_only_when_found_under_another_directory(tmp_path):
    home, ws, other = tmp_path / "home", tmp_path / "ws", tmp_path / "old"
    ws.mkdir()
    other.mkdir()
    assert session_elsewhere(home, ws, "s1") is False  # 哪儿都没有：交给 dsh 报错
    (home / "sessions" / dsh_session_dirname(other.resolve()) / "s1").mkdir(parents=True)
    assert session_elsewhere(home, ws, "s1") is True
    (home / "sessions" / dsh_session_dirname(ws.resolve()) / "s1").mkdir(parents=True)
    assert session_elsewhere(home, ws, "s1") is False
    assert session_elsewhere(home, ws, "../x") is False


# ================= 连接器 =================
class FakeDsh:
    """只认工作区 id 的假 dsh 驱动：记下每一轮的 spec。"""
    name = "dsh"

    def __init__(self, spaces: dict[str, Path], hold: threading.Event | None = None):
        self.spaces = spaces
        self.specs = []
        self.hold = hold
        self.running = 0
        self.overlap = False

    def capabilities(self):
        from matrix.runtime import RuntimeCapabilities
        return RuntimeCapabilities.all_enforced("dsh", placement="device")

    def available(self):
        return True

    def workspaces(self):
        return [{"id": k, "title": k.upper(), "path": str(v), "default": False} for k, v in self.spaces.items()]

    def workspace_path(self, wid):
        p = self.spaces.get(wid)
        return p if p is not None and p.is_dir() else None

    def run(self, spec, ctx, cancel):
        self.running += 1
        self.overlap = self.overlap or self.running > 1
        self.specs.append(spec)
        if self.hold is not None:
            self.hold.wait(5)
        self.running -= 1
        return RunOutcome(session_id="s", final_text="ok")


def run_msg(run_id="r1", ctx="conv", workspace=None, **kw):
    m = {"type": RUN_REQUEST, "run_id": run_id, "agent_id": "a", "context_id": ctx, "prompt": "p",
         "workdir_ref": f"a/{ctx}", "authority": [], "tool_names": [], "harness": "dsh", **kw}
    if workspace:
        m["workspace"] = workspace
    return m


def wait_results(sent, n):
    import time
    for _ in range(500):
        got = [m for m in sent if m.get("type") == RUN_RESULT]
        if len(got) >= n:
            return got
        time.sleep(0.01)
    raise AssertionError(f"只等到 {len(got)} 个结果")


def test_hello_reports_dsh_workspaces_and_the_feature(tmp_path):
    (tmp_path / "p").mkdir()
    c = Connector(FakeDsh({"w1": tmp_path / "p"}), tmp_path / "root")
    h = c.hello_message()
    assert FEATURE_WORKSPACES in h["features"]
    assert h["runtimes"][0]["workspaces"] == [{"id": "w1", "title": "W1", "path": str(tmp_path / "p"), "default": False}]
    info = capabilities_from_hello(h)
    assert info.workspaces == {"dsh": h["runtimes"][0]["workspaces"]}
    c.close()


def test_run_in_workspace_puts_matrix_files_under_hidden_dir(tmp_path):
    ws = tmp_path / "proj"
    (ws / "project").mkdir(parents=True)
    (ws / "project" / "mine.txt").write_text("用户自己的", encoding="utf-8")  # 用户自己的 project/ 不能被当成副本清掉
    d = FakeDsh({"w1": ws})
    c = Connector(d, tmp_path / "root")
    sent = []
    c.send = sent.append
    mats = [{"path": "project/brief.md", "data": base64.b64encode("目标".encode()).decode()}]
    c._start(run_msg(workspace="w1", materials=mats, home="rw"))
    res = wait_results(sent, 1)[0]
    assert res["ok"], res
    spec = d.specs[0]
    assert spec.workdir == ws and spec.mounts == ws / ".matrix" and spec.workspace == "w1"
    assert (ws / ".matrix" / "project" / "brief.md").read_text(encoding="utf-8") == "目标"
    assert (ws / "project" / "mine.txt").read_text(encoding="utf-8") == "用户自己的"
    assert "*" in (ws / ".matrix" / ".gitignore").read_text(encoding="utf-8")
    assert not (tmp_path / "root" / "a" / "conv").exists()  # 没有另建 Matrix 的工作目录
    # file.fetch：工作区里的文件可以发布，.matrix/ 里的不行
    (ws / "report.md").write_text("产物", encoding="utf-8")
    c._runs["r2"] = type("R", (), {"workdir": ws})()
    c._fetch({"call_id": "f1", "run_id": "r2", "path": "report.md"})
    c._fetch({"call_id": "f2", "run_id": "r2", "path": ".matrix/project/brief.md"})
    replies = {m["reply_to"]: m for m in sent if "reply_to" in m}
    assert base64.b64decode(replies["f1"]["data"]).decode() == "产物"
    assert "error" in replies["f2"]
    c.close()


def test_unknown_workspace_or_other_harness_fails_the_run(tmp_path):
    from matrix.connector.drivers.claude import ClaudeDriver
    c = Connector([FakeDsh({}), ClaudeDriver()], tmp_path / "root")
    sent = []
    c.send = sent.append
    c._start(run_msg("r1", workspace="gone"))
    c._start(run_msg("r2", workspace="w1", harness="claude-code"))
    got = {m["run_id"]: m for m in wait_results(sent, 2)}
    assert not got["r1"]["ok"] and "没有工作区 gone" in got["r1"]["error"]
    assert not got["r2"]["ok"] and "只有 dsh" in got["r2"]["error"]
    c.close()


def test_runs_in_the_same_workspace_queue(tmp_path):
    ws = tmp_path / "proj"
    ws.mkdir()
    hold = threading.Event()
    d = FakeDsh({"w1": ws}, hold=hold)
    c = Connector(d, tmp_path / "root")
    sent = []
    c.send = sent.append
    c._start(run_msg("r1", "c1", workspace="w1"))
    c._start(run_msg("r2", "c2", workspace="w1"))
    threading.Timer(0.2, hold.set).start()
    wait_results(sent, 2)
    assert len(d.specs) == 2 and not d.overlap
    c.close()


# ================= 服务端 =================
def ws_hello(spaces: list[dict] | None, harness="dsh", features=(FEATURE_WORKSPACES,)):
    item = {"runtime": harness, "capabilities": {"enforcement": {}}}
    if spaces is not None:
        item["workspaces"] = spaces
    return capabilities_from_hello({"type": HELLO_OK, "protocol": PROTOCOL, "runtime": harness, "runtimes": [item],
                                    "features": list(features)})


def test_device_runtime_sends_workspace_only_to_new_connectors():
    rt = DeviceRuntime(MemoryLink(serve=lambda m: None), ws_hello([]))
    calls = connector(rt)
    res = rt.run(RunRequest(agent_id="a", context_id="c", prompt="p", cwd=None, authority=[], workspace="w1"))
    assert res.ok and calls[0]["workspace"] == "w1"
    old = DeviceRuntime(MemoryLink(serve=lambda m: None), ws_hello([], features=()))
    connector(old)
    res = old.run(RunRequest(agent_id="a", context_id="c", prompt="p", cwd=None, authority=[], workspace="w1"))
    assert not res.ok and "太旧" in res.error


def test_agent_workspace_is_checked_stored_and_sent(tmp_path):
    net = Network(ScriptedRuntime(lambda c: "cloud"), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    dev, _ = auth.issue_device_token(net.store, alice, "laptop")
    # 还没连过：先按格式收下（一键创建时）
    a = net.create_agent("Local", "端侧", [], [], actor=alice, device_runtime=dev.id, harness="dsh", workspace="w1")
    assert a.workspace == "w1"
    with pytest.raises(NetworkError, match="只有跑在设备上"):
        net.create_agent("Cloud", "云端", [], [], actor=alice, workspace="w1")
    rt = DeviceRuntime(MemoryLink(serve=lambda m: None),
                       ws_hello([{"id": "w1", "title": "项目", "path": "/p"}, {"id": "w2", "title": "另一个", "path": "/q"}]))
    connector(rt, script=lambda msg, deliver: deliver({"type": RUN_RESULT, "run_id": msg["run_id"], "final_text": "done"}))
    net.register_runtime(dev.id, rt)
    assert [w["id"] for w in net.store.devices[dev.id].workspaces["dsh"]] == ["w1", "w2"]
    assert net.store.devices[dev.id].public()["workspaces"]["dsh"][1]["title"] == "另一个"
    with pytest.raises(NetworkError, match="没有这个工作区"):
        net.update_agent(a.id, actor=alice, workspace="w9")
    net.update_agent(a.id, actor=alice, workspace="w2")
    dm = net.direct_chat(a.id, actor=alice)
    net.send_message(dm.id, "在吗", actor=alice, background=False)
    sent = [m for m in rt.link.sent if m["type"] == RUN_REQUEST][-1]
    assert sent["workspace"] == "w2" and "./.matrix/" in sent["prompt"]
    # 换 harness：工作区是那个 dsh 的，清掉
    net.update_agent(a.id, actor=alice, harness="dsh", workspace=None)
    assert net.store.agents[a.id].workspace is None
    net.send_message(dm.id, "再来", actor=alice, background=False)
    sent = [m for m in rt.link.sent if m["type"] == RUN_REQUEST][-1]
    assert "workspace" not in sent and "./.matrix/" not in sent["prompt"]
    net.update_agent(a.id, actor=alice, workspace="w1")
    net.update_agent(a.id, actor=alice, device_runtime=None)
    assert net.store.agents[a.id].workspace is None


def test_only_dsh_agents_get_a_workspace(tmp_path):
    net = Network(ScriptedRuntime(lambda c: "cloud"), tmp_path, seed=False)
    alice, = users(net, "alice@x.io")
    dev, _ = auth.issue_device_token(net.store, alice, "laptop")
    net.register_runtime(dev.id, DeviceRuntime(MemoryLink(serve=lambda m: None), ws_hello(None, harness="claude-code")))
    with pytest.raises(NetworkError, match="只有 dsh 有工作区"):
        net.create_agent("C", "端侧", [], [], actor=alice, device_runtime=dev.id, workspace="w1")


def test_dsh_in_a_workspace_keeps_its_files_under_matrix_dir(tmp_path, monkeypatch):
    """dsh 在工作区目录里启动；覆盖层、技能目录、事件文件都在 .matrix/ 下；换了工作区的会话不续接。"""
    from matrix.connector.drivers.dsh import DshDriver
    from tests.test_connector import Ctx, fake_bin, spec

    home = tmp_path / "dshhome"
    monkeypatch.setenv("DSH_HOME", str(home))
    ws = tmp_path / "proj"
    ws.mkdir()
    (home / "sessions" / dsh_session_dirname((tmp_path / "old").resolve()) / "s-old").mkdir(parents=True)
    rec_file = tmp_path / "argv.json"
    body = ("import os\n"
            f"open({str(rec_file)!r}, 'w', encoding='utf-8').write(json.dumps({{'argv': sys.argv, 'cwd': os.getcwd()}}))\n"
            "print(json.dumps({'type': 'final', 'text': 'x'}))\n")
    d = DshDriver(dsh_bin=fake_bin(tmp_path, "dsh", body), bridge_url="http://127.0.0.1:1")
    d.mcp_plugins = lambda: {}
    s = spec(tmp_path, workdir=ws, mounts=ws / ".matrix", workspace="w1", session_id="s-old")
    d.run(s, Ctx(), threading.Event())
    got = json.loads(rec_file.read_text(encoding="utf-8"))
    assert Path(got["cwd"]).resolve() == ws.resolve()
    assert "--session-id" not in got["argv"]  # 会话记在别的目录下：dsh 不肯续接，从新会话开始
    patch = got["argv"][got["argv"].index("--patch") + 1]
    assert Path(patch).resolve() == (ws / ".matrix" / ".dsh-authority.yml").resolve()
    overlay = Path(patch).read_text(encoding="utf-8")
    skills = str((ws / ".matrix" / "skills").resolve())
    assert skills in overlay or skills.replace("\\", "\\\\") in overlay  # Windows 上 YAML 里的反斜杠是转义过的
    assert not (ws / ".dsh-authority.yml").exists() and not (ws / "dsh-events.jsonl").exists()
