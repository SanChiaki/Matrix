"""dsh 驱动：在本机跑 DSH headless（与云侧同一个运行时，但工作目录在本机）。

复用 `matrix.runtime.DshRuntime`：权限仍然由 `--patch` 覆盖层 + 沙箱强制执行；
区别只在于 MCP 工具端点与审批端点指向连接器本地的小桥（见 connector/bridge.py），
由桥经出站连接把 `tool.call` / `approval.request` 送回网络。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

from ...models import CONNECTOR_SERVER, MCP_SERVER
from ...runtime import (ApprovalBridge, ConnectorBridge, DshRuntime, QuestionBridge, RunRequest, RuntimeCapabilities, ToolBridge, argv,
                        dsh_session_dirname, no_window)
from ...gateway import PLACEHOLDER as GATEWAY_PLACEHOLDER
from ...web_fetch import parse_policy
from .base import RunOutcome, RunSpec


class DshDriver:
    name = "dsh"

    def __init__(self, dsh_bin: str = "dsh", bridge_url: str = "", profile: str = "headless",
                 state_dir: Path | None = None):
        """state_dir：云侧沙箱客户端里用（docs/cloud-runtime.md 阶段 1a）——这个执行单元的 dsh 状态目录当 HOME，
        不插审批应答者（云侧不审批，不变量 14）；外面已经是沙箱，不再套 Matrix 的外层。端侧不传。"""
        self.dsh_bin = dsh_bin
        self.bridge_url = bridge_url.rstrip("/")
        self.state_dir = state_dir
        # 端侧：不套外层沙箱，审批照旧上行
        self._runtime = DshRuntime(dsh_bin, profile, hosted=state_dir is not None, isolation="off" if state_dir else None)

    def capabilities(self) -> RuntimeCapabilities:
        if self.state_dir is not None:
            return RuntimeCapabilities.all_enforced("dsh", approval="sandbox-only", sandbox="workspace-write")
        # 与云侧同一套覆盖层与沙箱；审批经连接器上行
        return RuntimeCapabilities.all_enforced("dsh", placement="device",
                                                approval="interactive", sandbox="workspace-write")

    def available(self) -> bool:
        return shutil.which(self.dsh_bin) is not None

    def mcp_plugins(self) -> dict[str, str]:
        """用户自己在 dsh 里配置的 MCP 服务：{服务名: 插件 id}。读组合后的配置（--dump-config），不读凭证。"""
        try:
            out = subprocess.run(argv([self.dsh_bin, self._runtime.profile, "--dump-config"]), capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", timeout=30,
                                 creationflags=no_window()).stdout
        except (OSError, subprocess.SubprocessError):
            return {}
        found: dict[str, str] = {}
        for block in re.split(r"\n(?=- )", "\n" + out):
            if "dsh-mcp-client" not in block:
                continue
            pid = re.search(r"^-\s+id:\s*['\"]?([^'\"\n]+)", block.strip(), re.M) or \
                re.search(r"^\s+- id:\s*['\"]?([^'\"\n]+)", block, re.M)
            server = re.search(r"^\s+serverName:\s*['\"]?([^'\"\n]+)", block, re.M)
            if pid and server and server.group(1).strip() not in (MCP_SERVER, CONNECTOR_SERVER):
                found[server.group(1).strip()] = pid.group(1).strip()
        return found

    def services(self) -> list[str]:
        return [] if self.state_dir is not None else list(self.mcp_plugins())

    # ---- dsh 的工作区（docs/device-runtimes.md 第 4.1 节） ----
    def workspaces(self) -> list[dict]:
        """本机 dsh 登记的工作区：[{id, title, path}]，按 dsh 侧栏的顺序。云侧不报。"""
        return [] if self.state_dir is not None else read_workspaces(dsh_home())

    def workspace_path(self, workspace_id: str) -> Path | None:
        """工作区 id → 它的目录（现读本机登记，不信网络给的路径）；没有这个工作区或目录不在了返回 None。"""
        for w in self.workspaces():
            if w["id"] == workspace_id:
                p = Path(w["path"])
                return p if p.is_dir() else None
        return None

    def run(self, spec: RunSpec, ctx, cancel: threading.Event) -> RunOutcome:
        if not self.bridge_url:
            return RunOutcome(ok=False, error="DRIVER bridge not started: cannot relay network tools")
        tools = ToolBridge(url=f"{self.bridge_url}/internal/tools", token=spec.run_id,
                           handler=ctx.call_tool, timeout_s=1800,
                           names=list(spec.tool_names) or None) if spec.tool_names else None
        approvals = ApprovalBridge(url=f"{self.bridge_url}/internal/approval", token=spec.run_id,
                                   handler=ctx.ask_approval, timeout_s=3600)
        # 提问：等多久由网络决定（席位里等人、委托里先等委托方），这里给一个足够长的上限
        questions = QuestionBridge(url=f"{self.bridge_url}/internal/question", token=spec.run_id,
                                   handler=ctx.ask_question, timeout_s=4 * 3600) if spec.questions else None
        # 电脑上的连接器：网络没允许的 MCP 服务，在覆盖层里按插件 id 关掉（只开这一轮允许的）
        disabled = [pid for name, pid in self.mcp_plugins().items() if name not in spec.connectors] \
            if spec.connectors is not None else []
        if self.state_dir is not None:
            return self._run_cloud(spec, ctx, cancel, tools, questions)
        session_id = spec.session_id
        if session_id and spec.mounts is not None and session_elsewhere(dsh_home(), Path(spec.workdir), session_id):
            # 换了工作区：dsh 不肯在另一个目录里续接这个会话，从新会话开始（私有目录里的长期记忆不受影响）
            session_id = None
        req = RunRequest(agent_id=spec.agent_id, context_id=spec.context_id, prompt=spec.prompt,
                         cwd=Path(spec.workdir), authority=list(spec.authority), mounts=spec.mounts,
                         session_id=session_id, tools=tools, on_event=ctx.emit,
                         timeout_s=spec.timeout_s, model=spec.model, approvals=approvals, cancel=cancel,
                         disabled_plugins=disabled, questions=questions)
        # 超时与取消（人终止）都由 DshRuntime 结束进程；返回值里保留 session，下一轮可以续接，不会丢上下文。
        res = self._runtime.run(req)
        return RunOutcome(session_id=res.session_id, final_text=res.final_text, tool_calls=res.tool_calls,
                          usage=res.usage, ok=res.ok, error=res.error)

    def _run_cloud(self, spec: RunSpec, ctx, cancel: threading.Event, tools, questions) -> RunOutcome:
        """云侧沙箱里的一轮：模型供应商、抓取白名单、云端连接器都来自 run.request（网络算好的），没有审批应答者。"""
        cloud = spec.cloud
        connectors = ConnectorBridge(url=f"{self.bridge_url}/internal/connectors", token=spec.run_id,
                                     list_tools=ctx.list_connectors, call=ctx.call_connector) \
            if cloud.get("cloud_connectors") else None
        fetch = None
        if isinstance(cloud.get("fetch"), dict):
            try:
                fetch = parse_policy(cloud["fetch"])
            except ValueError:
                fetch = None
        env = {str(k): str(v) for k, v in (cloud.get("env") or {}).items()} if isinstance(cloud.get("env"), dict) else {}
        # Agent 的命令里 HOME（dsh 状态目录）只读，只有工作目录与 /tmp 可写：各家工具的缓存放到 /tmp（uv 写不了缓存就装不了包）
        env.setdefault("XDG_CACHE_HOME", "/tmp/.cache")
        env.setdefault("UV_CACHE_DIR", "/tmp/.cache/uv")
        env.setdefault("npm_config_cache", "/tmp/.npm")
        env.setdefault("PIP_CACHE_DIR", "/tmp/.cache/pip")
        llm = cloud.get("llm_provider") if isinstance(cloud.get("llm_provider"), dict) else None
        gw, token = str(cloud.get("gateway") or ""), str(cloud.get("gateway_token") or "")
        if gw and token:
            # 出口网关（阶段 2a）：供应商地址换成网关；Agent 的命令与 dsh 自己出网都经网关的代理（令牌认定这一轮）
            if llm is not None:
                llm = json.loads(json.dumps(llm).replace(GATEWAY_PLACEHOLDER, gw))
            proxy = f"http://sbx:{token}@{gw}"
            host = gw.rsplit(":", 1)[0]
            env.update(HTTPS_PROXY=proxy, HTTP_PROXY=proxy, https_proxy=proxy, http_proxy=proxy,
                       NO_PROXY=f"{host},127.0.0.1,localhost", no_proxy=f"{host},127.0.0.1,localhost",
                       NODE_USE_ENV_PROXY="1")  # 本机小桥（网络工具、提问）在沙箱里的 127.0.0.1，不经代理
            ca = cloud.get("gateway_ca")
            if isinstance(ca, str) and "BEGIN CERTIFICATE" in ca and self.state_dir is not None:
                env.update(trust_env(self.state_dir, ca))
        req = RunRequest(agent_id=spec.agent_id, context_id=spec.context_id, prompt=spec.prompt,
                         cwd=Path(spec.workdir), authority=list(spec.authority), session_id=spec.session_id,
                         tools=tools, on_event=ctx.emit, timeout_s=spec.timeout_s, model=spec.model, cancel=cancel,
                         questions=questions, connectors=connectors, fetch=fetch,
                         llm_provider=llm,
                         env=env, state_dir=self.state_dir, events_file=False)
        res = self._runtime.run(req)
        return RunOutcome(session_id=res.session_id, final_text=res.final_text, tool_calls=res.tool_calls,
                          usage=res.usage, ok=res.ok, error=res.error)


def dsh_home() -> Path:
    """dsh 的数据目录：`$DSH_HOME`，没有就是 `~/.dsh`（与 dsh 自己的解析一致）。"""
    env = os.environ.get("DSH_HOME", "").strip()
    return Path(env).expanduser() if env else Path.home() / ".dsh"


WORKSPACE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")  # 也用来校验会话 id（dsh 两者都是 uuid 一类）
WORKSPACES_MAX = 100


def read_workspaces(home: Path) -> list[dict]:
    """只读 dsh 的工作区登记（`dsh-workspace` 的 `workspace` 存储领域，默认是 `<DSH_HOME>/storages/workspace.json`；
    也认按记录分文件的 `workspace/` 目录）。不写、不加锁：dsh 的存储没有跨进程锁，写入只由 dsh 宿主做。
    读不出来就当没有。"""
    root = home / "storages"
    state: dict = {}
    table: dict = {}
    try:
        single = root / "workspace.json"
        if single.is_file():
            doc = json.loads(single.read_text(encoding="utf-8"))
            state = doc.get("global") or {}
            table = (doc.get("tables") or {}).get("workspaces") or {}
        elif (root / "workspace").is_dir():
            g = root / "workspace" / "global.json"
            state = (json.loads(g.read_text(encoding="utf-8")).get("record") or {}) if g.is_file() else {}
            for f in sorted((root / "workspace" / "workspaces").glob("*.json")):
                table[f.stem] = json.loads(f.read_text(encoding="utf-8")).get("record")
    except (OSError, ValueError, AttributeError):
        return []
    if not isinstance(state, dict) or not isinstance(table, dict):
        return []
    order = [i for i in state.get("workspaceIds") or [] if isinstance(i, str)]
    order += [i for i in table if i not in order]  # 顺序以登记为准；漏在顺序外的排在后面
    out: list[dict] = []
    for wid in order:
        rec = table.get(wid)
        if not WORKSPACE_ID.match(wid) or not isinstance(rec, dict) or not isinstance(rec.get("path"), str):
            continue
        title = rec.get("title") if isinstance(rec.get("title"), str) else ""
        out.append({"id": wid, "title": title.strip()[:120] or Path(rec["path"]).name,
                    "path": rec["path"][:1000], "default": wid == state.get("defaultWorkspaceId")})
        if len(out) >= WORKSPACES_MAX:
            break
    return out


def session_elsewhere(home: Path, cwd: Path, session_id: str) -> bool:
    """这个 dsh 会话记在别的工作目录下（目录名按 dsh 的写法，见 runtime.dsh_session_dirname）。
    只在找得到、且确实在另一个目录下时返回 True；哪儿都找不到时交给 dsh 自己报错。"""
    sessions = home / "sessions"
    if not WORKSPACE_ID.match(session_id) or not sessions.is_dir() or (sessions / dsh_session_dirname(cwd.resolve()) / session_id).is_dir():
        return False
    try:
        return any(x.is_dir() for x in sessions.glob(f"*/{session_id}"))
    except (OSError, ValueError):
        return False


SYSTEM_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/cert.pem")


def trust_env(state: Path, ca_pem: str) -> dict[str, str]:
    """沙箱信任出网 CA（2b，网关解开 HTTPS）：系统证书库 + 出网 CA 合成一个包，交给各家工具认的环境变量
    （Python / requests / pip / uv、curl、git 认 SSL_CERT_FILE 一类；Node 与 npm 认 NODE_EXTRA_CA_CERTS）。"""
    d = state / ".matrix"
    d.mkdir(parents=True, exist_ok=True)
    ca = d / "egress-ca.pem"
    ca.write_text(ca_pem, encoding="utf-8")
    system = next((Path(p).read_text(encoding="utf-8", errors="replace") for p in SYSTEM_BUNDLES if Path(p).is_file()), "")
    bundle = d / "ca-bundle.pem"
    bundle.write_text(system.rstrip() + "\n" + ca_pem, encoding="utf-8")
    b = str(bundle)
    return {"SSL_CERT_FILE": b, "REQUESTS_CA_BUNDLE": b, "CURL_CA_BUNDLE": b, "GIT_SSL_CAINFO": b, "PIP_CERT": b,
            "NODE_EXTRA_CA_CERTS": str(ca)}
