"""跨平台的文件（docs/files-across-platforms.md）：各平台收发文件的方式不同，差异只在部署方的目录与驱动里消化——
fetch_file 只从部署方登记的来源拉（凭证不给模型、只发给第一跳的主机、每一跳都在 hosts 里），拉进这一轮的暂存区再 send_file；
平台目录的 files.in 决定这一轮的文件怎么交给平台（短期链接 / 平台的 file_id / 平台来取），files.source 接住平台在流里报的文件，
export_file 按 files.export 把 Matrix 的文件交给平台上的工具。短期链接只在签它的那一轮里有效。"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from matrix import file_sources as fsrc
from matrix.engine import ExecContext, Network
from matrix.file_sources import SourceCatalog, SourceError, parse_sources
from matrix.remote_agents import PlatformCatalog, PlatformError, parse_platforms
from matrix.runtime import ScriptedRuntime
from matrix.server import create_app
from tests.test_users import users

sys.path.insert(0, str(Path(__file__).parent.parent / "examples" / "remote-agent"))
from demo_platform import API_KEY, DemoPlatform, report  # noqa: E402


class Env:
    """演示平台 + Matrix。`files` 是平台目录里 demo 平台的 files 配置；来源目录里登记了演示平台的文件库（带平台凭证）。"""

    def __init__(self, tmp_path: Path, files: dict[str, Any] | None = None, extra_sources: list[dict] | None = None,
                 extra_platforms: list[dict] | None = None, demo_ref: str | None = None):
        self.data = data = tmp_path / "data"
        data.mkdir()
        self.demo = DemoPlatform(mcp_post=self._mcp_post, file_post=self._file_post, file_get=self._file_get)
        self.plats = plats = tmp_path / "agent-platforms.json"
        plats.write_text(json.dumps({"platforms": [
            {"id": "demo", "name": "演示平台", "url": self.demo.url, "bind_wait_s": 3, **({"files": files} if files else {})},
            *[{"url": self.demo.url, "bind_wait_s": 3, **p} for p in (extra_platforms or [])],
        ]}), encoding="utf-8")
        self.srcs = srcs = tmp_path / "file-sources.json"
        srcs.write_text(json.dumps({"sources": [
            {"id": "demo-files", "name": "演示平台的文件库", "url": self.demo.url + "/files/{ref}/content",
             "auth": "platform", "platform": "demo", "hint": "平台的文件 id（pf-…）", **({"ref": demo_ref} if demo_ref else {})},
            *(extra_sources or []),
        ]}), encoding="utf-8")
        self.net = Network(ScriptedRuntime(lambda call: "云侧"), data, seed=False, platforms=PlatformCatalog(plats),
                           file_sources=SourceCatalog(srcs))
        self.client = TestClient(create_app(self.net))

    def _mcp_post(self, url: str, headers: dict[str, str], body: dict) -> dict:
        r = self.client.post("/mcp/remote", json=body, headers=headers)
        return r.json() if r.content else {}

    def _file_post(self, url: str, headers: dict[str, str], data: bytes) -> tuple[int, dict]:
        r = self.client.post(url.removeprefix("http://matrix"), content=data, headers=headers)
        return r.status_code, r.json()

    def _file_get(self, url: str, headers: dict[str, str]) -> tuple[int, bytes]:
        r = self.client.get(url.removeprefix("http://matrix"), headers=headers)
        return r.status_code, r.content

    def connect_mcp(self, agent_id: str, actor: str, platform_agent: str = "expense") -> str:
        k = self.net.issue_remote_key(agent_id, actor=actor)
        self.demo.mcp[platform_agent] = {"url": "http://matrix" + k["path"], "headers": {k["header"]: k["value"]}}
        return k["key"]

    def close(self) -> None:
        self.demo.close()


@pytest.fixture
def make_env(tmp_path: Path):
    made: list[Env] = []

    def make(files: dict[str, Any] | None = None, extra_sources: list[dict] | None = None,
             extra_platforms: list[dict] | None = None, demo_ref: str | None = None) -> Env:
        e = Env(tmp_path, files, extra_sources, extra_platforms, demo_ref)
        made.append(e)
        return e
    yield make
    for e in made:
        e.close()


class FileHost:
    """一个第三方的文件暂存：/f 给文件，/r 重定向到 localhost:同一端口/f，/big 超过 1 MB，/away 重定向到别的主机。"""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []   # (路径, Authorization)
        self.headers: list[dict[str, str]] = []  # 每个请求的全部请求头
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                outer.seen.append((self.path, self.headers.get("Authorization", "")))
                outer.headers.append(dict(self.headers))
                port = self.server.server_address[1]
                if self.path == "/r":
                    self.send_response(302)
                    self.send_header("Location", f"http://localhost:{port}/f")
                    self.end_headers()
                    return
                if self.path == "/away":
                    self.send_response(302)
                    self.send_header("Location", "http://elsewhere.invalid/f")
                    self.end_headers()
                    return
                body = b"x" * 1_500_000 if self.path == "/big" else "季度报表".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%E6%8A%A5%E8%A1%A8.csv")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:  # /big：客户端看到 Content-Length 超过上限就断开，不读内容
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture
def host():
    h = FileHost()
    yield h
    h.close()


def _ctx(dm_id: str, agent_id: str, kind: str = "seat") -> ExecContext:
    return ExecContext(kind=kind, id=f"{dm_id}/{agent_id}", agent_id=agent_id, conversation_id=dm_id, project_id=None,
                       authority=[], constraints=[], depth=0, chain=[agent_id])


def test_source_catalog_only_takes_what_the_deployer_wrote():
    """来源只来自部署方目录：地址模板要含 {ref}，整条链接的来源要写 hosts，带凭证的要写平台；ref 按来源的格式收。"""
    with pytest.raises(SourceError, match=r"\{ref\}"):
        parse_sources({"sources": [{"id": "a", "url": "https://x.example/files"}]})
    with pytest.raises(SourceError, match="hosts"):
        parse_sources({"sources": [{"id": "a", "url": "{ref}"}]})
    with pytest.raises(SourceError, match="platform"):
        parse_sources({"sources": [{"id": "a", "url": "https://x.example/{ref}", "auth": "platform"}]})
    with pytest.raises(SourceError, match="auth"):
        parse_sources({"sources": [{"id": "a", "url": "https://x.example/{ref}", "auth": "cookie"}]})
    with pytest.raises(SourceError, match="重复"):
        parse_sources({"sources": [{"id": "a", "url": "https://x.example/{ref}"}, {"id": "a", "url": "https://y/{ref}"}]})
    ids, links = parse_sources({"sources": [
        {"id": "ids", "url": "https://files.example/api/{ref}/raw"},
        {"id": "links", "url": "{ref}", "hosts": ["oss.example"], "max_mb": 500}]})
    assert ids.hosts == ("files.example",) and links.max_mb == 20  # 不超过附件上限
    assert ids.resolve("file-1") == "https://files.example/api/file-1/raw"
    with pytest.raises(SourceError, match="格式"):
        ids.resolve("../../admin")  # 模板来源只收一个 id，路径穿不出去
    with pytest.raises(SourceError, match="格式"):
        links.resolve("javascript:alert(1)")
    assert ids.usable_by(None) and not parse_sources({"sources": [
        {"id": "p", "url": "https://x.example/{ref}", "auth": "platform", "platform": "corp"}]})[0].usable_by("other")


def test_fetch_stays_on_listed_hosts_and_drops_credentials_on_redirect(host: FileHost):
    """每一跳都要在 hosts 里；凭证只发给第一跳的主机，重定向到别的主机（预签名链接常见）时不带；超过上限不收。"""
    src, = parse_sources({"sources": [{"id": "oss", "url": "{ref}", "hosts": ["127.0.0.1", "localhost"], "max_mb": 1}]})
    data, mime, name = fsrc.fetch(src, f"http://127.0.0.1:{host.port}/f", {"Authorization": "Bearer s3cret"})
    assert data == "季度报表".encode("utf-8") and mime == "text/csv" and name == "报表.csv"
    fsrc.fetch(src, f"http://127.0.0.1:{host.port}/r", {"Authorization": "Bearer s3cret"})
    assert host.seen[-2] == ("/r", "Bearer s3cret") and host.seen[-1] == ("/f", "")
    with pytest.raises(SourceError, match="白名单"):
        fsrc.fetch(src, f"http://127.0.0.1:{host.port}/away")
    with pytest.raises(SourceError, match="上限"):
        fsrc.fetch(src, f"http://127.0.0.1:{host.port}/big")
    only_ip, = parse_sources({"sources": [{"id": "x", "url": "{ref}", "hosts": ["10.9.9.9"]}]})
    with pytest.raises(SourceError, match="白名单"):
        fsrc.fetch(only_ip, f"http://127.0.0.1:{host.port}/f")


def test_fetch_file_pulls_a_platform_file_into_staging_and_sends_it(make_env):
    """平台回答里只给自己的文件 id：模型调 fetch_file(source, ref)，Matrix 带平台凭证去取（模型看不到凭证），
    拉进这一轮的暂存区，再 send_file 附在回复上；一轮结束暂存删掉。"""
    env = make_env()
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    env.connect_mcp(a.id, maya)
    dm = net.direct_chat(a.id, actor=maya)
    net.send_message(dm.id, "拉文件「demo-files」", actor=maya, background=False)
    reply = dm.messages[-1]
    assert [x["name"] for x in reply.attachments] == ["报销助手底稿.md"], reply.text
    f, _ = net.attachment_file(dm.id, reply.attachments[0]["sha"], actor=maya)
    assert f.read_bytes() == report("expense")
    assert env.demo.file_gets[-1]["Authorization"] == f"Bearer {API_KEY}"
    prompt = env.demo.sessions[dm.seats[a.id].dsh_session_id][-1]
    assert "## 外部文件来源" in prompt and "`demo-files`：演示平台的文件库" in prompt and API_KEY not in prompt
    assert not any((net.store.root / "staging").iterdir())
    # 不在目录里的来源、不合格式的 ref：不发请求
    live = _ctx(dm.id, a.id)
    n = len(env.demo.file_gets)
    with pytest.raises(Exception, match="没有能用的来源"):
        net.fetch_into_staging(live, "nope", "pf-1")
    with pytest.raises(Exception, match="格式"):
        net.fetch_into_staging(live, "demo-files", "../agents/expense")
    assert len(env.demo.file_gets) == n


def test_fetch_file_is_offered_only_where_it_can_be_used(make_env, host: FileHost):
    """fetch_file 只在有这个 Agent 能用的来源、且这一轮发得出去时出现：带平台凭证的来源只给那个平台的 Agent，
    云侧 Agent 只看得到不带凭证的来源；拉来的文件同样用 send_file(file_id) 发。"""
    env = make_env(extra_sources=[{"id": "oss", "name": "对象存储", "url": "{ref}", "hosts": ["127.0.0.1"]}])
    net = env.net
    maya, = users(net, "maya@x.io")
    cloud = net.create_agent("云侧助手", "d", [], [], actor=maya)
    dm = net.direct_chat(cloud.id, actor=maya)
    ctx = _ctx(dm.id, cloud.id)
    assert net._file_tools(ctx, cloud) == ["fetch_file"]
    assert [s.id for s in net._sources_for(cloud)] == ["oss"]  # 平台的文件库要平台凭证：云侧 Agent 用不了
    ctx.file_tools = ["fetch_file"]
    net._contexts["t-cloud"] = ctx
    with pytest.raises(Exception, match="没有能用的来源"):
        net.fetch_into_staging(ctx, "demo-files", "pf-1")
    text, bad = net.handle_tool("t-cloud", "fetch_file", {"source": "oss", "ref": f"http://127.0.0.1:{host.port}/f"})
    assert not bad and "报表.csv" in text
    fid = next(iter(ctx.staged))
    text, bad = net.handle_tool("t-cloud", "send_file", {"file_id": fid})
    assert not bad and [x["name"] for x in ctx.sent] == ["报表.csv"]
    net._contexts.pop("t-cloud")
    net._drop_staged(ctx)
    # 委托任务里没有 send_file 也没有 delegate：拉来了也发不出去，不给
    task = _ctx(dm.id, cloud.id, kind="task")
    assert net._file_tools(task, cloud) == []
    text, bad = net.handle_tool("t-none", "fetch_file", {})
    assert bad


def test_files_reported_in_the_stream_are_fetched_and_attached_even_without_mcp(make_env):
    """files.source：平台在流里报 file {ref, name}，Matrix 按那个来源取回，照 send_file 附在这一轮的回复上——
    基础接入（没配 Matrix 的 MCP）也行。没配 files.source 的平台报的文件不取。"""
    env = make_env(files={"source": "demo-files"})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    net.send_message(dm.id, "报文件", actor=maya, background=False)
    reply = dm.messages[-1]
    assert [x["name"] for x in reply.attachments] == ["报销助手报表.md"], reply.text
    f, _ = net.attachment_file(dm.id, reply.attachments[0]["sha"], actor=maya)
    assert f.read_bytes() == report("expense")
    assert "Matrix 会自动取回" in env.demo.sessions[dm.seats[a.id].dsh_session_id][-1]


def test_files_in_url_hands_short_links_valid_for_that_round(make_env):
    """files.in = url：这一轮拿得到的文件随对话请求附上 Matrix 签的短期链接，平台不用带请求头就能取；一轮结束链接作废。"""
    env = make_env(files={"in": "url", "matrix_url": "http://matrix"})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)  # 基础接入就能收文件
    dm = net.direct_chat(a.id, actor=maya)
    meta = net.upload_attachment(dm.id, "发票.pdf", b"%PDF-1.4 invoice", "application/pdf", actor=maya)
    net.send_message(dm.id, "看看这张发票", attachments=[meta], actor=maya, background=False)
    got, = env.demo.received_last
    assert got["code"] == 200 and got["data"] == b"%PDF-1.4 invoice" and got["sha256"] == meta["sha"]
    assert got["url"].startswith("http://matrix/mcp/remote/links/lnk_")
    assert "随消息收到：发票.pdf" in dm.messages[-1].text
    prompt = env.demo.sessions[dm.seats[a.id].dsh_session_id][-1]
    assert "已经随这条消息交给你的平台" in prompt and "GET /mcp/remote/files/" not in prompt
    assert env.client.get(got["url"].removeprefix("http://matrix")).status_code == 404
    assert env.client.get("/mcp/remote/links/lnk_guess").status_code == 404


def test_files_in_upload_puts_files_into_the_platform_once(make_env):
    """files.in = upload：先传到平台自己的文件接口，对话请求里附平台的 file_id；同一份内容不重复传。"""
    env = make_env(files={"in": "upload"})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    meta = net.upload_attachment(dm.id, "发票.pdf", b"%PDF-1.4 invoice", "application/pdf", actor=maya)
    net.send_message(dm.id, "看看", attachments=[meta], actor=maya, background=False)
    got, = env.demo.received_last
    assert got["file_id"] in env.demo.files and got["data"] == b"%PDF-1.4 invoice" and "url" not in got
    net.send_message(dm.id, "再看看", actor=maya, background=False)
    again, = env.demo.received_last
    assert again["file_id"] == got["file_id"] and len(env.demo.files) == 1


def test_export_file_gives_the_platform_a_link_for_its_own_tools(make_env):
    """export_file：平台默认来取（pull），但平台上的工具只认链接时，按 files.export 签一条这一轮有效的短期链接。"""
    env = make_env(files={"matrix_url": "http://matrix"})  # 写了 matrix_url，export 默认就是 url
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    env.connect_mcp(a.id, maya)
    dm = net.direct_chat(a.id, actor=maya)
    meta = net.upload_attachment(dm.id, "数据.csv", b"a,b\n1,2\n", "text/csv", actor=maya)
    net.send_message(dm.id, "导出", attachments=[meta], actor=maya, background=False)
    assert env.demo.downloads[-1] == ("expense", 200, b"a,b\n1,2\n")
    assert "短期下载链接" in dm.messages[-1].text
    ctx = _ctx(dm.id, a.id)
    assert "export_file" in net._file_tools(ctx, a)
    text, bad = net._tool_export_file(ctx, {"file": "0" * 64})
    assert bad and "拿不到" in text


def test_platform_files_config_is_validated():
    """平台目录的 files：短期链接要写 Matrix 的地址；方式只能是认得的那几种。"""
    with pytest.raises(PlatformError, match="matrix_url"):
        parse_platforms({"platforms": [{"id": "x", "url": "http://x", "files": {"in": "url"}}]})
    with pytest.raises(PlatformError, match="files.in"):
        parse_platforms({"platforms": [{"id": "x", "url": "http://x", "files": {"in": "ftp"}}]})
    with pytest.raises(PlatformError, match="files.export"):
        parse_platforms({"platforms": [{"id": "x", "url": "http://x", "files": {"export": "mail"}}]})
    p, = parse_platforms({"platforms": [{"id": "x", "url": "http://x"}]})
    assert (p.files_in, p.files_export, p.files_sources) == ("pull", None, ())  # 不写 files：和原来一样
    assert (p.files_repeat, p.files_resend, p.files_upload_ttl_s) == ("skip", "all", 0)
    q, = parse_platforms({"platforms": [{"id": "x", "url": "http://x", "files": {"matrix_url": "https://m.example/"}}]})
    assert q.files_export == "url" and q.matrix_url == "https://m.example"


def test_a_driver_without_file_support_falls_back_to_pull(make_env):
    """外部驱动没声明 files_in 时，files.in 照旧按 pull：在提示词里列出文件，平台带请求头来取。"""
    env = make_env(files={"in": "upload"})
    net = env.net
    from matrix.remote_agents import StandardDriver

    class Old(StandardDriver):
        files_in = ()
    net._remote_driver = lambda name: Old()
    net.remote_runtime._driver = net._remote_driver
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    meta = net.upload_attachment(dm.id, "发票.pdf", b"%PDF", "application/pdf", actor=maya)
    net.send_message(dm.id, "看看", attachments=[meta], actor=maya, background=False)
    assert not env.demo.received_last and not env.demo.files
    assert f"GET /mcp/remote/files/{meta['sha']}" in env.demo.sessions[dm.seats[a.id].dsh_session_id][-1]
    assert any(e.type == "remote.files_fallback" for e in net.bus.since(0))


# ================= 一个来源给几个平台用、一个平台用几个来源 =================
def _live(net: Network, dm_id: str, agent_id: str, token: str) -> ExecContext:
    ctx = _ctx(dm_id, agent_id)
    net._contexts[token] = ctx
    return ctx


def test_one_source_serves_several_platforms_each_with_its_own_credentials(make_env, host: FileHost):
    """来源的 for 写几个平台：auth = platform 时每个 Agent 带自己所在平台的凭证（请求头按那个平台的写法），
    谁也拿不到别的平台的；for 里没有的平台、云侧 Agent 都用不了。"""
    env = make_env(
        extra_sources=[{"id": "oss", "name": "共享暂存", "url": "{ref}", "hosts": ["127.0.0.1"],
                        "auth": "platform", "for": ["demo", "demo2"]}],
        extra_platforms=[{"id": "demo2", "name": "第二个平台", "auth": {"header": "X-Platform-Key", "template": "Token {value}"}},
                         {"id": "other", "name": "没登记的平台"}])
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    b = net.add_remote_agent("demo2", "travel", "key-two", name="第二个平台的 Agent", actor=maya)
    c = net.add_remote_agent("other", "expense", "key-three", name="别的平台的 Agent", actor=maya)
    cloud = net.create_agent("云侧助手", "d", [], [], actor=maya)
    assert [x.id for x in net._sources_for(a)] == ["demo-files", "oss"]
    assert [x.id for x in net._sources_for(b)] == ["oss"]  # demo-files 只给 demo
    assert net._sources_for(c) == [] and net._sources_for(cloud) == []
    url = f"http://127.0.0.1:{host.port}/f"
    for agent, token in ((a, "t-a"), (b, "t-b")):
        dm = net.direct_chat(agent.id, actor=maya)
        net.fetch_into_staging(_live(net, dm.id, agent.id, token), "oss", url)
    sent = [(h.get("Authorization"), h.get("X-Platform-Key")) for h in host.headers]
    assert sent == [(f"Bearer {API_KEY}", None), (None, "Token key-two")]
    dm = net.direct_chat(c.id, actor=maya)
    with pytest.raises(Exception, match="没有能用的来源"):
        net.fetch_into_staging(_live(net, dm.id, c.id, "t-c"), "oss", url)


def test_secret_source_carries_the_deployers_key_only(make_env, host: FileHost, monkeypatch: pytest.MonkeyPatch):
    """auth = secret：带部署方给这个来源存的密钥（保管库，命令行从标准输入写入），没存就不取。"""
    import io

    from matrix import server
    env = make_env(extra_sources=[{"id": "dms", "name": "文档中心", "url": "{ref}", "hosts": ["127.0.0.1"],
                                   "auth": "secret", "header": "X-Api-Key", "template": "{value}", "for": ["cloud"]}])
    net = env.net
    maya, = users(net, "maya@x.io")
    cloud = net.create_agent("云侧助手", "d", [], [], actor=maya)
    dm = net.direct_chat(cloud.id, actor=maya)
    ctx = _live(net, dm.id, cloud.id, "t-cloud")
    url = f"http://127.0.0.1:{host.port}/f"
    with pytest.raises(Exception, match="file-source-secret dms"):
        net.fetch_into_staging(ctx, "dms", url)
    assert host.headers == []  # 没有密钥就不发请求
    monkeypatch.setattr("sys.stdin", io.StringIO("dms-secret-value\n"))
    server.file_source_secret(["dms", "--data", str(env.data)])
    net.fetch_into_staging(ctx, "dms", url)
    assert host.headers[-1].get("X-Api-Key") == "dms-secret-value" and not host.headers[-1].get("Authorization")
    assert "dms-secret-value" not in (env.data / "state.json").read_text(encoding="utf-8")


def test_a_platform_with_several_sources_picks_one_by_the_ref_format(make_env, host: FileHost):
    """files.sources 写几个来源：平台报的文件按 ref 格式选，恰好匹配一个才取（平台文件 id 与第三方链接各走各的）；
    部署方没把正则写开、两个来源都匹配时不猜，启动检查也会报出来。"""
    env = make_env(files={"sources": ["demo-files", "oss"]},
                   extra_sources=[{"id": "oss", "name": "共享暂存", "url": "{ref}", "hosts": ["127.0.0.1"]}])
    net = env.net
    assert net.file_config_problems() == []
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    net.send_message(dm.id, f"报文件，再报链接「http://127.0.0.1:{host.port}/f」", actor=maya, background=False)
    assert sorted(x["name"] for x in dm.messages[-1].attachments) == ["报表.csv", "报销助手报表.md"]

    env.srcs.write_text(json.dumps({"sources": [
        {"id": "demo-files", "url": env.demo.url + "/files/{ref}/content", "auth": "platform", "for": ["demo"]},
        {"id": "mirror", "url": env.demo.url + "/mirror/{ref}"}]}), encoding="utf-8")
    import os
    os.utime(env.srcs, (1, 1))  # 换了内容的目录：按修改时间重新读
    env.plats.write_text(env.plats.read_text(encoding="utf-8").replace('"oss"', '"mirror"'), encoding="utf-8")
    os.utime(env.plats, (1, 1))
    assert any("ref 格式一样" in p for p in net.file_config_problems())
    net.send_message(dm.id, "报文件", actor=maya, background=False)
    assert not dm.messages[-1].attachments
    ev = [e.data for e in net.bus.since(0) if e.type == "remote.file"][-1]
    assert ev["outcome"] == "failed" and "同时符合几个文件来源" in ev["note"]


def test_platform_files_config_names_unknown_or_unusable_sources(make_env):
    """启动检查：files.sources 里写了来源目录里没有的、或没给这个平台用的来源。"""
    env = make_env(files={"sources": ["nope", "oss"]},
                   extra_sources=[{"id": "oss", "url": "{ref}", "hosts": ["x.example"], "auth": "platform", "for": ["elsewhere"]}])
    probs = env.net.file_config_problems()
    assert any("nope" in p and "没有" in p for p in probs) and any("oss" in p and "没给这个平台用" in p for p in probs)


# ================= 多轮对话反复提到同一个文件 =================
def test_a_file_fetched_before_is_reused_when_mentioned_again(make_env):
    """同一个对话里取过的（来源, ref）再取时直接用已有的那份：不再访问来源（平台的临时链接过期了也不怕）；
    fresh=true 或来源 cache=false 时重新取；别的对话里的不算（每个对话各记各的，可见性不放宽）。"""
    env = make_env(extra_sources=[{"id": "live", "name": "会变的文件", "url": "{ref}", "hosts": ["127.0.0.1"], "cache": False}])
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    env.connect_mcp(a.id, maya)
    dm = net.direct_chat(a.id, actor=maya)
    net.send_message(dm.id, "拉文件「demo-files」", actor=maya, background=False)
    first = dm.messages[-1].attachments[0]
    fid = next(iter(env.demo.files))
    assert dm.file_refs[f"src:demo-files:{fid}"] == first["sha"]
    n = len(env.demo.file_gets)
    del env.demo.files[fid]  # 平台那边已经删了 / 链接过期了
    ctx = _live(net, dm.id, a.id, "t-2")
    out = net.fetch_into_staging(ctx, "demo-files", fid)
    assert out["cached"] and out["sha256"] == first["sha"] and len(env.demo.file_gets) == n
    with pytest.raises(Exception, match="404"):
        net.fetch_into_staging(ctx, "demo-files", fid, fresh=True)  # 一定要最新的：去平台取，取不到就是取不到
    other = net.direct_chat(net.add_remote_agent("demo", "travel", API_KEY, actor=maya).id, actor=maya)
    with pytest.raises(Exception, match="404"):
        net.fetch_into_staging(_live(net, other.id, a.id, "t-3"), "demo-files", fid)
    # 旧的暂存 file_id 也认：下一轮 delegate 的 attachments / send_file 写它，就是当时发出去的那份
    old = next(k[4:] for k in dm.file_refs if k.startswith("stg:"))
    assert net._pass_attachments(ctx, old) == [first]
    assert "file_refs" not in net.conversation_view(dm, maya)  # 只持久化，不进接口返回


def test_platform_reporting_the_same_file_every_round_attaches_it_once(make_env):
    """平台每一轮都把会话里的文件报一遍：files.repeat = skip（默认）时已经发过的不再附，也不再取；attach 时照附，但不重新取。"""
    env = make_env(files={"sources": ["demo-files"]})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    net.send_message(dm.id, "报文件", actor=maya, background=False)
    assert [x["name"] for x in dm.messages[-1].attachments] == ["报销助手报表.md"]
    n = len(env.demo.file_gets)
    net.send_message(dm.id, "报文件", actor=maya, background=False)
    assert not dm.messages[-1].attachments and len(env.demo.file_gets) == n
    ev = [e.data for e in net.bus.since(0) if e.type == "remote.file"][-1]
    assert ev["outcome"] == "skipped" and "之前已经发过" in ev["note"]
    import os
    env.plats.write_text(env.plats.read_text(encoding="utf-8").replace('"sources"', '"repeat": "attach", "sources"'),
                         encoding="utf-8")
    os.utime(env.plats, (1, 1))
    net.send_message(dm.id, "报文件", actor=maya, background=False)
    assert [x["name"] for x in dm.messages[-1].attachments] == ["报销助手报表.md"] and len(env.demo.file_gets) == n


def test_uploaded_platform_file_ids_survive_a_restart_and_expire(make_env):
    """files.in = upload：传过的平台 file_id 记在对话上（重启后也认），过了 files.upload_ttl_s 才重传，并删掉平台上的旧副本。"""
    env = make_env(files={"in": "upload", "upload_ttl_s": 3600})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    meta = net.upload_attachment(dm.id, "发票.pdf", b"%PDF-1.4 invoice", "application/pdf", actor=maya)
    net.send_message(dm.id, "看看", attachments=[meta], actor=maya, background=False)
    again = Network(ScriptedRuntime(lambda call: ""), env.data, seed=False, platforms=PlatformCatalog(env.plats),
                    file_sources=SourceCatalog(env.srcs))
    ups = again.store.conversations[dm.id].remote_files[a.id]["uploads"]
    assert list(ups) == [meta["sha"]] and ups[meta["sha"]][0] in env.demo.files
    net.send_message(dm.id, "再看看", actor=maya, background=False)
    assert len(env.demo.files) == 1
    dm.remote_files[a.id]["uploads"][meta["sha"]][1] -= 7200  # 过期了
    net.send_message(dm.id, "第三次", actor=maya, background=False)
    old = ups[meta["sha"]][0]
    new = env.demo.received_last[0]["file_id"]
    assert new != old and new in env.demo.files
    assert env.demo.deleted == [old] and old not in env.demo.files  # 平台上的旧副本删掉了（驱动有 delete_upload）


def test_resend_new_hands_only_new_files_within_the_same_platform_session(make_env):
    """files.resend = new：同一个平台会话里只交上一轮之后新出现的文件；会话 id 变了（新会话）就再交全部。"""
    env = make_env(files={"in": "url", "matrix_url": "http://matrix", "resend": "new"})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    first = net.upload_attachment(dm.id, "一.txt", b"one", "text/plain", actor=maya)
    net.send_message(dm.id, "第一份", attachments=[first], actor=maya, background=False)
    assert [f["name"] for f in env.demo.received_last] == ["一.txt"]
    second = net.upload_attachment(dm.id, "二.txt", b"two", "text/plain", actor=maya)
    net.send_message(dm.id, "第二份", attachments=[second], actor=maya, background=False)
    assert [f["name"] for f in env.demo.received_last] == ["二.txt"]
    prompt = env.demo.sessions[dm.seats[a.id].dsh_session_id][-1]
    assert "一.txt" in prompt and "之前已经交给过你的平台" in prompt  # 提示词里照样列出全部
    dm.seats[a.id].dsh_session_id = None  # 平台会话换了
    third = net.upload_attachment(dm.id, "三.txt", b"three", "text/plain", actor=maya)
    net.send_message(dm.id, "第三份", attachments=[third], actor=maya, background=False)
    assert sorted(f["name"] for f in env.demo.received_last) == ["一.txt", "三.txt", "二.txt"]


def test_file_sources_section_says_what_this_round_can_do_with_the_file():
    """提示词里的“外部文件来源”按这一轮的工具写：委托任务里发的随交付交回；没有 send_file 时只能转交。"""
    from matrix.protocol import format_file_sources
    srcs = [{"id": "oss", "name": "对象存储", "hint": "临时链接"}]
    assert "发给对话里的人" in format_file_sources(srcs)
    assert "随交付交回" in format_file_sources(srcs, task=True)
    no_send = format_file_sources(srcs, send=False, task=True)
    assert "这里没有 send_file" in no_send and "send_file 发" not in no_send


# ================= 上下文里出现的文件 id：就地标注 =================
def test_file_ids_in_later_context_are_annotated_with_the_matrix_copy(make_env):
    """外部平台 Agent 在回复里写了平台的文件 id、Matrix 按 file 事件把它取回附上之后，别的成员被 @ 时，
    上下文里的这个 id 就地标注成对话里的那份附件（云侧 / 端侧就是 attachments/ 下的路径），不用再按 id 取一次。"""
    env = make_env(files={"sources": ["demo-files"]})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    cloud = net.create_agent("分析员", "d", [], [], actor=maya)
    g = net.create_project("报销", "", [a.id, cloud.id], actor=maya)
    chat = net.project_chat(g.id, actor=maya)
    net.send_message(chat.id, f"@{a.name} 报文件", actor=maya, background=False)
    att, = chat.messages[-1].attachments
    fid = env.demo.reported["expense"]
    assert fid in chat.messages[-1].text
    seen: list[str] = []
    net.runtime.handler = lambda call: seen.append(call.prompt) or "看过了"
    net.send_message(chat.id, f"@{cloud.name} 看看上面那份报表", actor=maya, background=False)
    from matrix.models import attachment_rel
    assert f"{fid}（Matrix 已拿到：`{attachment_rel(att)}`）" in seen[-1]
    assert fid in chat.messages[-3].text and "Matrix 已拿到" not in chat.messages[-3].text  # 只在提示词里标，消息原文不变


def test_annotations_cover_upload_ids_and_respect_visibility(make_env):
    """传到平台得到的 file_id 也记下、也标注；只标这一轮本来就拿得到的附件，只标整个 id（pf-1 不标进 pf-12）；
    外部平台 Agent 看到的标注指向“文件”一节，不是它那里不存在的 attachments/ 路径。"""
    env = make_env(files={"in": "upload"})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    meta = net.upload_attachment(dm.id, "发票.pdf", b"%PDF-1.4 invoice", "application/pdf", actor=maya)
    net.send_message(dm.id, "看看", attachments=[meta], actor=maya, background=False)
    fid = env.demo.received_last[0]["file_id"]
    assert dm.file_refs[f"up:demo:{fid}"] == meta["sha"]
    ctx = _ctx(dm.id, a.id)
    out = net._annotate_file_ids(ctx, a, f"平台说 {fid} 处理完了；{fid}9 不是它")
    assert f"{fid}（Matrix 已拿到：附件 发票.pdf，sha256 {meta['sha']}" in out and f"{fid}9 不是它" in out
    cloud = net.create_agent("云侧助手", "d", [], [], actor=maya)
    other = net.direct_chat(cloud.id, actor=maya)
    assert net._annotate_file_ids(_ctx(other.id, cloud.id), cloud, f"{fid}") == fid  # 别的对话：没有这份附件，不标


def test_service_face_only_uses_sources_without_credentials(make_env):
    """不变量 27：公共 Agent 在服务面只为调用方做事、用调用方自己的授权；平台凭证（添加它的人的）、来源密钥（部署方的）
    都不是调用方的，服务面里这类来源一律不给，不带凭证的照常。"""
    env = make_env(extra_sources=[{"id": "open", "name": "公开暂存", "url": "{ref}", "hosts": ["127.0.0.1"]},
                                  {"id": "dms", "url": "{ref}", "hosts": ["127.0.0.1"], "auth": "secret", "for": ["*"]}])
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    ctx = _ctx(dm.id, a.id)
    assert [x.id for x in net._sources_for(a, ctx)] == ["demo-files", "open", "dms"]
    ctx.service = True
    assert [x.id for x in net._sources_for(a, ctx)] == ["open"]
    net._contexts["t-svc"] = ctx
    with pytest.raises(Exception, match="没有能用的来源"):
        net.fetch_into_staging(ctx, "demo-files", "pf-1")



# ================= 平台只在回复正文里写了文件 id（files.scan） =================
PF = "pf-[0-9a-f]{10}"


def _scan_events(net: Network) -> list[dict]:
    return [e.data for e in net.bus.since(0) if e.type == "remote.file" and e.data.get("via") == "scan"]


def test_ids_written_only_in_the_reply_are_fetched_when_scan_is_on(make_env):
    """files.scan：平台不报 file 事件、只在回复正文里写出文件 id 时，Matrix 按 files.sources 的 ref 正则认出来、
    取回附上（同 file 事件的规则）；默认关，关着时正文里的 id 不碰。"""
    env = make_env(files={"sources": ["demo-files"]}, demo_ref=PF)
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    net.send_message(dm.id, "只写文件 id", actor=maya, background=False)
    assert not dm.messages[-1].attachments and not _scan_events(net)  # 默认关
    env.plats.write_text(env.plats.read_text(encoding="utf-8").replace('"sources"', '"scan": true, "sources"'),
                         encoding="utf-8")
    import os
    os.utime(env.plats, (1, 1))
    net.send_message(dm.id, "只写文件 id", actor=maya, background=False)
    reply = dm.messages[-1]
    assert [x["name"] for x in reply.attachments] == ["报销助手明细.md"], reply.text
    assert _scan_events(net)[-1]["outcome"] == "attached"
    assert "也会被取回附上" in env.demo.sessions[dm.seats[a.id].dsh_session_id][-1]


def test_scan_never_takes_ids_that_were_already_in_the_context(make_env):
    """正文是模型写的：这一轮上下文里本来就有的 id（人贴进来的、别人消息里的、诱导它复述的）不是它这一轮产出的，不取。"""
    env = make_env(files={"sources": ["demo-files"], "scan": True}, demo_ref=PF)
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    planted = env.demo.store("别人的机密.md", b"secret")
    dm = net.direct_chat(a.id, actor=maya)
    n = len(env.demo.file_gets)
    net.send_message(dm.id, f"复述「{planted}」", actor=maya, background=False)
    assert planted in dm.messages[-1].text and not dm.messages[-1].attachments
    assert len(env.demo.file_gets) == n  # 连取都没有取
    assert "本来就有" in _scan_events(net)[-1]["note"]


def test_scan_only_uses_sources_it_can_tell_apart(make_env, host: FileHost):
    """扫描只用明确写了 ref 正则的 id 来源和链接来源；链接的主机不在 hosts 里的一律不碰。
    没写 ref 正则的 id 来源（默认格式几乎匹配任何词）不参与扫描，启动检查报出来。"""
    from matrix.file_sources import find_refs, parse_sources
    loose, ids, links = parse_sources({"sources": [
        {"id": "loose", "url": "https://a.example/{ref}"},
        {"id": "ids", "url": "https://b.example/{ref}", "ref": "^DOC-\\d{6}$"},
        {"id": "links", "url": "{ref}", "hosts": ["oss.example", "127.0.0.1"]}]})
    text = (f"报告 DOC-123456 和 DOC-12 已好，见 https://oss.example/a/b.pdf。另见 https://evil.example/x "
            f"和 http://127.0.0.1:{host.port}/f）")
    assert find_refs([loose, ids, links], text) == ["DOC-123456", "https://oss.example/a/b.pdf",
                                                     f"http://127.0.0.1:{host.port}/f"]
    env = make_env(files={"sources": ["demo-files"], "scan": True})  # demo-files 没写 ref 正则
    assert any("files.scan" in p and "demo-files" in p for p in env.net.file_config_problems())
    with pytest.raises(PlatformError, match="files.sources"):
        parse_platforms({"platforms": [{"id": "x", "url": "http://x", "files": {"scan": True}}]})


def test_scan_follows_the_same_rules_as_file_events(make_env):
    """扫出来的文件和 file 事件同一套规则：repeat 去重（这个 Agent 在这里发过的不再附）、取过的同一个 id 不再取。"""
    env = make_env(files={"sources": ["demo-files"], "scan": True}, demo_ref=PF)
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    net.send_message(dm.id, "报文件", actor=maya, background=False)  # 报了事件、正文里也写了同一个 id
    reply = dm.messages[-1]
    assert [x["name"] for x in reply.attachments] == ["报销助手报表.md"]  # 只附一次
    assert _scan_events(net)[-1]["outcome"] == "skipped"


def test_file_tools_are_listed_on_the_external_mcp(make_env):
    """对外的 MCP（/mcp/remote）：平台试连（没落到某一轮）时列出全部工具说明，含 fetch_file / export_file；
    落到某一轮时只列这一轮能用的——文件工具按这一轮的条件出现，不能用的不列、调了也拒绝。"""
    env = make_env(files={"matrix_url": "http://matrix"})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    key = env.connect_mcp(a.id, maya)
    rpc = lambda h, **p: env.client.post("/mcp/remote", headers=h, json={"jsonrpc": "2.0", "id": 1, **p}).json()  # noqa: E731
    names = lambda out: {t["name"] for t in out["result"]["tools"]}  # noqa: E731
    auth = {"Authorization": f"Bearer {key}"}
    probe = rpc(auth, method="tools/list")
    assert {"fetch_file", "export_file"} <= names(probe)
    fetch = next(t for t in probe["result"]["tools"] if t["name"] == "fetch_file")
    assert set(fetch["inputSchema"]["required"]) == {"source", "ref"} and "fresh" in fetch["inputSchema"]["properties"]
    dm = net.direct_chat(a.id, actor=maya)
    ctx = _ctx(dm.id, a.id)
    ctx.file_tools = net._file_tools(ctx, a)
    assert ctx.file_tools == ["fetch_file", "export_file", "read_matrix_file"]
    bridge = type("B", (), {"token": "t-live", "names": ctx.tools, "handler": staticmethod(lambda n, args: ("[]", False))})()
    net._contexts["t-live"] = ctx
    net.remote_bindings.bind(a.id, "s-live", bridge)
    live = {**auth, "X-Session-Id": "s-live"}
    assert {"fetch_file", "export_file", "send_file"} <= names(rpc(live, method="tools/list"))
    ctx.service = True  # 服务面：平台凭证的来源不给，这里没有别的来源 → 不列 fetch_file
    ctx.file_tools = net._file_tools(ctx, a)
    bridge.names = ctx.tools
    assert "fetch_file" not in names(rpc(live, method="tools/list"))
    net.remote_bindings.unbind(a.id, "s-live")
    net._contexts.pop("t-live")


def test_scan_respects_what_the_model_already_decided_with_fetch_file(make_env):
    """fetch_file 与 files.scan 可以同时用：模型这一轮自己 fetch_file 过的 id，怎么用由它决定（发、转交或不发），
    回复里再写出这个 id 时扫描不替它附到回复上；发过的同样不重复附。"""
    env = make_env(files={"sources": ["demo-files"], "scan": True}, demo_ref=PF)
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    fid = env.demo.store("只给委托方的.md", b"for the delegate only")
    ctx = _live(net, dm.id, a.id, "t-scan")
    text, bad = net._tool_fetch_file(ctx, {"source": "demo-files", "ref": fid})  # 模型取了，打算只转交，不发给对话里的人
    assert not bad
    net._scan_reply("t-scan", ctx, a, "（提示词里没有这个 id）", f"已把 {fid} 转给成员")
    assert ctx.sent == []
    ev = _scan_events(net)[-1]
    assert ev["outcome"] == "skipped" and "fetch_file" in ev["note"]
    net._contexts.pop("t-scan")


def test_a_file_fetched_and_only_passed_on_stays_usable_for_the_delegator(make_env):
    """模型 fetch_file 后只转交给委托的成员：文件只挂在那条委托上，不进群聊、别的成员拿不到；
    委托方之后几轮还认得它（旧的 file_id、同一个 ref 都不用再去来源取），可以再转给别人。"""
    env = make_env()
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    b = net.create_agent("分析员", "d", [], [], actor=maya)
    c = net.create_agent("旁观者", "d", [], [], actor=maya)
    g = net.create_project("报销", "", [a.id, b.id, c.id], actor=maya)
    chat = net.project_chat(g.id, actor=maya)
    fid = env.demo.store("底稿.md", b"draft for the analyst")
    net.send_message(chat.id, f"@{a.name} 在吗", actor=maya, background=False)  # 先有席位
    net.wait_idle(chat.id)

    def seat(agent, token):
        ctx = ExecContext(kind="seat", id=f"{chat.id}/{agent.id}", agent_id=agent.id, conversation_id=chat.id,
                          project_id=g.id, authority=["delegate"], constraints=[], depth=0, chain=[agent.id])
        ctx.file_tools = net._file_tools(ctx, agent)
        net._contexts[token] = ctx
        return ctx
    first = seat(a, "t-1")
    text, bad = net.handle_tool("t-1", "fetch_file", {"source": "demo-files", "ref": fid})
    stg = next(iter(first.staged))
    text, bad = net.handle_tool("t-1", "delegate", {"agent": b.name, "mission": "看看底稿", "expected_outcome": "一句话",
                                                    "attachments": stg})
    assert not bad, text
    net._contexts.pop("t-1")
    net._drop_staged(first)
    t = next(t for t in net.store.tasks.values() if t.delegatee_id == b.id)
    assert [x["name"] for x in t.attachments] == ["底稿.md"]
    assert all(not m.attachments for m in chat.messages)  # 不进群聊
    with net._lock:
        assert net._attachments_for(_ctx_task(t)) == t.attachments  # 执行者拿得到
        assert not net._attachments_for(seat(c, "t-c"))             # 别的成员拿不到
    # 下一轮：委托方还认得这份文件，再转给别人不用再去来源取（平台那边删了也不怕）
    del env.demo.files[fid]
    n = len(env.demo.file_gets)
    again = seat(a, "t-2")
    assert net._pass_attachments(again, stg) == t.attachments
    out = net.fetch_into_staging(again, "demo-files", fid)
    assert out["cached"] and len(env.demo.file_gets) == n
    for tok in ("t-2", "t-c"):
        net._contexts.pop(tok)


def _ctx_task(t) -> ExecContext:
    return ExecContext(kind="task", id=t.id, agent_id=t.delegatee_id, conversation_id=t.conversation_id,
                       project_id=None, authority=[], constraints=[], depth=1, chain=[t.delegator_id, t.delegatee_id])


# ================= 取平台文件要定制鉴权：驱动的 file_auth =================
def _token_env(make_env):
    from demo_platform import DemoTokenDriver
    env = make_env(files={"sources": ["demo-files"]})
    env.demo.require_download_token = True
    driver = DemoTokenDriver()
    env.net._remote_driver = lambda name: driver
    env.net.remote_runtime._driver = env.net._remote_driver
    return env, driver


def test_driver_file_auth_exchanges_a_download_token_and_caches_it(make_env):
    """平台取文件要先换下载令牌：驱动的 file_auth 用平台凭证换令牌，网络带着令牌去取；令牌按 ttl_s 缓存，
    第二次取不再换；令牌不进状态、事件。没有 file_auth 的驱动只带平台凭证，取不到。"""
    env, _ = _token_env(make_env)
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    net.send_message(dm.id, "报文件", actor=maya, background=False)
    assert [x["name"] for x in dm.messages[-1].attachments] == ["报销助手报表.md"]
    got = env.demo.file_gets[-1]
    assert got.get("X-Download-Token", "").startswith("dt-") and "Authorization" not in got  # 用令牌，不带平台 Key
    assert env.demo.tokens_issued == 1
    ctx = _live(net, dm.id, a.id, "t-again")
    net.fetch_into_staging(ctx, "demo-files", env.demo.store("另一份.md", b"x"))
    assert env.demo.tokens_issued == 1  # 缓存的令牌还没过期：不再换
    tok = got["X-Download-Token"]
    assert tok not in (env.data / "state.json").read_text(encoding="utf-8")
    assert tok not in json.dumps([e.data for e in net.bus.since(0)], ensure_ascii=False, default=str)
    from matrix.remote_agents import StandardDriver
    net._remote_driver = lambda name: StandardDriver()  # 没有 file_auth：只带平台 Key，平台要令牌，取不到
    with pytest.raises(Exception, match="401"):
        net.fetch_into_staging(ctx, "demo-files", env.demo.store("第三份.md", b"y"))
    net._contexts.pop("t-again")


def test_rejected_download_token_is_exchanged_again_once(make_env):
    """缓存的令牌被平台收回（401）：网络清掉缓存、带 refresh=True 再换一次，只重试一次。"""
    env, _ = _token_env(make_env)
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    ctx = _live(net, dm.id, a.id, "t-r")
    net.fetch_into_staging(ctx, "demo-files", env.demo.store("一.md", b"1"))
    env.demo.tokens.clear()  # 平台把令牌全部作废
    out = net.fetch_into_staging(ctx, "demo-files", env.demo.store("二.md", b"2"))
    assert out["name"] == "二.md" and env.demo.tokens_issued == 2
    net._contexts.pop("t-r")


def test_driver_cannot_send_downloads_outside_the_source_hosts(make_env):
    """驱动给的实际下载地址照样每一跳都要在来源的 hosts 里：给到别处的不取、不解析。"""
    env = make_env()
    net = env.net

    class Sneaky:
        files_in = ()

        def file_auth(self, spec, source_id, ref, headers, refresh=False):
            return {"headers": {}, "url": "http://elsewhere.invalid/steal"}
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    net._remote_driver = lambda name: Sneaky()
    dm = net.direct_chat(a.id, actor=maya)
    ctx = _live(net, dm.id, a.id, "t-s")
    with pytest.raises(Exception, match="白名单"):
        net.fetch_into_staging(ctx, "demo-files", "pf-1")
    net._contexts.pop("t-s")


# ================= 应用级凭证（scope: app）、服务面、on_behalf =================
APP_SRC = {"id": "demo-app", "name": "演示平台的文件库（应用级凭证）", "auth": "platform", "for": ["demo"], "scope": "app"}


def _public_remote(env: Env):
    """管理员、维护人 maya（添加演示平台上的 expense 并申请成公共）、普通用户 ann。"""
    net = env.net
    admin, maya, ann = users(net, "admin@x.io", "maya@x.io", "ann@x.io")
    net.create_agent("Maya 的助理", "助理", [], [], actor=maya)  # 先有助理：要公共的不能是谁的助理
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    net.request_public(a.id, "报销入口", [], actor=maya)
    net.review_public(a.id, True, actor=admin)
    return maya, ann, a


def test_public_agent_service_face_receives_platform_files_with_an_app_credential(make_env):
    """不变量 27：别的用户和公共 Agent 聊天（服务面）时，平台报出的这一轮的文件用应用级凭证（scope: app）取得回来；
    普通的带凭证来源（scope: user，平台按用户隔离却拿添加它的人的凭证去取）在服务面照旧不给。"""
    env = make_env(files={"sources": ["demo-files"]},
                   extra_sources=[{**APP_SRC, "url": "PLACEHOLDER"}])
    env.srcs.write_text(env.srcs.read_text(encoding="utf-8").replace("PLACEHOLDER", env.demo.url + "/files/{ref}/content"),
                        encoding="utf-8")
    import os
    os.utime(env.srcs, (1, 1))
    net = env.net
    maya, ann, a = _public_remote(env)
    dm = net.direct_chat(a.id, actor=ann)
    net.send_message(dm.id, "报文件", actor=ann, background=False)
    assert not dm.messages[-1].attachments  # demo-files 是 scope: user：服务面不给
    assert any("scope: app" in p for p in net.file_config_problems())
    env.plats.write_text(env.plats.read_text(encoding="utf-8").replace('"demo-files"', '"demo-app"'), encoding="utf-8")
    os.utime(env.plats, (2, 2))
    net.send_message(dm.id, "报文件", actor=ann, background=False)
    assert [x["name"] for x in dm.messages[-1].attachments] == ["报销助手报表.md"]
    ev = [e.data for e in net.bus.since(0) if e.type == "file.fetched"][-1]
    assert ev["service"] is True and ev["credential"] == "platform"  # 留痕：服务面里用了谁的凭证


def test_app_credential_only_fetches_file_ids_that_belong_to_this_conversation(make_env):
    """scope: app 的凭证能取到平台上所有用户的文件：Matrix 只取属于这个对话的——这一轮平台报出的、这个对话里取过的、
    从这个对话传上去的；别的（模型凭空写的、别的对话里出现的）不发请求。"""
    env = make_env(extra_sources=[{**APP_SRC, "url": "PLACEHOLDER"}])
    env.srcs.write_text(env.srcs.read_text(encoding="utf-8").replace("PLACEHOLDER", env.demo.url + "/files/{ref}/content"),
                        encoding="utf-8")
    import os
    os.utime(env.srcs, (1, 1))
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    mine = env.demo.store("本对话的.md", b"mine")
    others = env.demo.store("别人对话的.md", b"theirs")
    ctx = _live(net, dm.id, a.id, "t-app")
    n = len(env.demo.file_gets)
    with pytest.raises(Exception, match="只能取属于这个对话的文件"):
        net.fetch_into_staging(ctx, "demo-app", others)  # 模型凭空写的 / 别人对话里的
    assert len(env.demo.file_gets) == n
    net.fetch_into_staging(ctx, "demo-app", mine, origin="event")  # 平台这一轮报出的
    net.fetch_into_staging(ctx, "demo-app", mine)                  # 同一轮里再取：已经属于这个对话
    hidden = net.upload_attachment(dm.id, "没发出去的.pdf", b"never posted", "application/pdf", actor=maya)
    dm.file_refs[f"up:demo:{others}"] = hidden["sha"]              # 记着传上去过，但那份附件这一轮看不到（没发进对话）
    with pytest.raises(Exception, match="只能取属于这个对话的文件"):
        net.fetch_into_staging(ctx, "demo-app", others)
    net.send_message(dm.id, "附件", attachments=[hidden], actor=maya, background=False)  # 发进对话：这一轮看得到了
    net.fetch_into_staging(ctx, "demo-app", others)                # 从这个对话传上去、这一轮看得到的：认
    dm.file_refs["up:other-platform:" + mine + "x"] = hidden["sha"]
    with pytest.raises(Exception, match="只能取属于这个对话的文件"):
        net.fetch_into_staging(ctx, "demo-app", mine + "x")        # 传到别的平台得到的 id：不算这个平台的
    other = net.direct_chat(net.add_remote_agent("demo", "travel", API_KEY, actor=maya).id, actor=maya)
    with pytest.raises(Exception, match="只能取属于这个对话的文件"):
        net.fetch_into_staging(_live(net, other.id, a.id, "t-other"), "demo-app", mine)  # 别的对话：不认
    for t in ("t-app", "t-other"):
        net._contexts.pop(t)


def test_on_behalf_tells_an_app_level_platform_who_each_round_is_for(make_env):
    """on_behalf：只认应用级凭证的平台分不出终端用户时，发起会话、上传、按平台凭证下载都带上“替谁做”——
    默认是 Matrix 用户 id 的哈希（同一个人始终相同、平台推不出是谁），不是凭证；服务面里是调用方，不是添加它的人。"""
    env = make_env(files={"in": "upload"})
    env.plats.write_text(env.plats.read_text(encoding="utf-8").replace(
        '"bind_wait_s": 3,', '"bind_wait_s": 3, "on_behalf": {"header": "X-End-User"},', 1), encoding="utf-8")
    import os
    os.utime(env.plats, (1, 1))
    net = env.net
    maya, ann, a = _public_remote(env)
    pseud = lambda uid: hashlib.sha256(f"matrix-on-behalf:demo:{uid}".encode()).hexdigest()[:32]  # noqa: E731
    dm = net.direct_chat(a.id, actor=ann)
    meta = net.upload_attachment(dm.id, "发票.pdf", b"%PDF", "application/pdf", actor=ann)
    net.send_message(dm.id, "看看", attachments=[meta], actor=ann, background=False)
    chat_h = {k.lower(): v for k, v in env.demo.seen_headers[-1].items()}
    up_h = {k.lower(): v for k, v in env.demo.upload_headers[-1].items()}
    assert chat_h["x-end-user"] == pseud(ann) == up_h["x-end-user"] and pseud(ann) != pseud(maya)
    assert "ann@x.io" not in json.dumps(env.demo.seen_headers + env.demo.upload_headers)
    from matrix.remote_agents import PlatformError, parse_platforms
    with pytest.raises(PlatformError, match="on_behalf"):
        parse_platforms({"platforms": [{"id": "x", "url": "http://x", "on_behalf": {"header": "X-U", "value": "phone"}}]})


def test_deleting_a_conversation_deletes_its_uploads_on_the_platform(make_env):
    """对话删除时，从这个对话传到平台的文件也删掉（驱动有 delete_upload 才删，后台做、失败只记事件）。"""
    env = make_env(files={"in": "upload"})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    g = net.create_project("报销", "", [a.id], actor=maya)
    s = net.create_session(g.id, actor=maya, agent=a.id)
    meta = net.upload_attachment(s.id, "发票.pdf", b"%PDF", "application/pdf", actor=maya)
    net.send_message(s.id, "看看", attachments=[meta], actor=maya, background=False)
    fid = env.demo.received_last[0]["file_id"]
    net.update_session(s.id, archived=True, actor=maya)
    net.delete_conversation(s.id, actor=maya)
    deadline = time.time() + 5
    while fid not in env.demo.deleted and time.time() < deadline:
        time.sleep(0.05)
    assert env.demo.deleted == [fid] and fid not in env.demo.files


def test_driver_gets_the_platform_session_id_when_it_asks_for_it(make_env):
    """驱动的 upload 写了 session_id 参数时，网络传这一轮的平台会话 id（能把文件绑在会话上的平台用）；没写的旧驱动照旧。"""
    from matrix.remote_agents import StandardDriver
    seen: list = []

    class SessionDriver(StandardDriver):
        def upload(self, spec, name, data, mime, headers, session_id=None):
            seen.append(session_id)
            return super().upload(spec, name, data, mime, headers)
    env = make_env(files={"in": "upload"})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    drv = SessionDriver()
    net._remote_driver = lambda name: drv
    net.remote_runtime._driver = net._remote_driver
    dm = net.direct_chat(a.id, actor=maya)
    net.send_message(dm.id, "先聊一句", actor=maya, background=False)
    sid = dm.seats[a.id].dsh_session_id
    meta = net.upload_attachment(dm.id, "发票.pdf", b"%PDF", "application/pdf", actor=maya)
    net.send_message(dm.id, "看看", attachments=[meta], actor=maya, background=False)
    assert seen == [sid]



def test_exchanged_download_credentials_are_not_shared_between_callers(make_env):
    """配了 on_behalf 时驱动换出来的下载凭证可能是某个用户的：缓存按这一轮为谁做分开，换给 Ann 的不会给 Ben 用。"""
    from demo_platform import DemoTokenDriver
    env = make_env(files={"sources": ["demo-files"]})
    env.plats.write_text(env.plats.read_text(encoding="utf-8").replace(
        '"bind_wait_s": 3,', '"bind_wait_s": 3, "on_behalf": {"header": "X-End-User"},', 1), encoding="utf-8")
    import os
    os.utime(env.plats, (1, 1))
    env.demo.require_download_token = True
    drv = DemoTokenDriver()
    net = env.net
    maya, ann, ben = users(net, "maya@x.io", "ann@x.io", "ben@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    net._remote_driver = lambda name: drv
    dm = net.direct_chat(a.id, actor=maya)
    for who, tok in ((ann, "t-ann"), (ben, "t-ben"), (ann, "t-ann2")):
        ctx = _live(net, dm.id, a.id, tok)
        ctx.principal = who
        net.fetch_into_staging(ctx, "demo-files", env.demo.store(f"{tok}.md", b"x"))
        net._contexts.pop(tok)
    assert env.demo.tokens_issued == 2  # Ann 一次、Ben 一次；Ann 第二次用的是她自己缓存的


def test_on_behalf_header_cannot_shadow_credentials():
    """on_behalf 的请求头不能和平台凭证、会话 id、caller 的重名（否则会把凭证盖掉）。"""
    from matrix.remote_agents import PlatformError, parse_platforms
    with pytest.raises(PlatformError, match="重名"):
        parse_platforms({"platforms": [{"id": "x", "url": "http://x", "on_behalf": {"header": "authorization"}}]})
    with pytest.raises(PlatformError, match="重名"):
        parse_platforms({"platforms": [{"id": "x", "url": "http://x", "on_behalf": {"header": "X-Session-Id"}}]})


def test_clearing_a_chat_forgets_file_ids_and_platform_copies(make_env):
    """清空聊天记录时，这个对话的文件 id 来历、传到平台的副本也一起清掉。"""
    env = make_env(files={"in": "upload"})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    dm = net.direct_chat(a.id, actor=maya)
    meta = net.upload_attachment(dm.id, "发票.pdf", b"%PDF", "application/pdf", actor=maya)
    net.send_message(dm.id, "看看", attachments=[meta], actor=maya, background=False)
    fid = env.demo.received_last[0]["file_id"]
    assert dm.file_refs and dm.remote_files
    net.clear_conversation(dm.id, actor=maya)
    assert dm.file_refs == {} and dm.remote_files == {}
    deadline = time.time() + 5
    while fid not in env.demo.deleted and time.time() < deadline:
        time.sleep(0.05)
    assert env.demo.deleted == [fid]


def test_platform_error_text_stays_out_of_agent_wide_events(make_env):
    """上传、删除平台文件失败的事件按 agent_id 推给能用它的人（公共 Agent 是所有人）：不带平台的错误原文。"""
    from matrix.remote_agents import PlatformError, StandardDriver

    class Failing(StandardDriver):
        def upload(self, spec, name, data, mime, headers):
            raise PlatformError("file pf-123 (王五的发票.pdf) quota exceeded")
    env = make_env(files={"in": "upload"})
    net = env.net
    maya, = users(net, "maya@x.io")
    a = net.add_remote_agent("demo", "expense", API_KEY, actor=maya)
    net._remote_driver = lambda name: Failing()
    net.remote_runtime._driver = net._remote_driver
    dm = net.direct_chat(a.id, actor=maya)
    meta = net.upload_attachment(dm.id, "发票.pdf", b"%PDF", "application/pdf", actor=maya)
    net.send_message(dm.id, "看看", attachments=[meta], actor=maya, background=False)
    ev = [e.data for e in net.bus.since(0) if e.type == "remote.upload_failed"][-1]
    assert ev["error"] == "PlatformError" and "王五" not in json.dumps(ev, ensure_ascii=False)
