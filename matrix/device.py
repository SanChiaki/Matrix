"""端侧运行时：用户电脑上的连接器（见 docs/device-runtimes.md 第 2 节）。

分两层：

- **协议**：服务器与连接器之间的一组消息（本文件顶部）。传输无关，测试用内存链路，线上用出站 WebSocket。
- **DeviceRuntime**：实现 `AgentRuntime`，把 `RunRequest` 变成 `run.request` 发出去，等待 `run.result`；
  期间把 `run.event` 转成进度、把 `tool.call` / `approval.request` 交回网络。

连接器那一侧（各 harness 的驱动）不在这个进程里；它只需要实现同一组消息。

不变量：
- 身份由网络认定（不变量 10）：连接器不提供身份，`tool.call` 交给执行上下文令牌对应的 handler。
- 权限只收窄（不变量 1）：`run.request.authority` 是网络算好的有效权限，连接器不得放大。
- 外溢审批由 Agent 的所有者决定（不变量 14）：连接器只转发，不自行批准。
"""

from __future__ import annotations

import asyncio
import base64
import threading
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from .compat import current_call
from .models import AUTHORITIES
from .runtime import (ENFORCED, STOPPED_ERROR, Material, RunRequest, RunResult, RuntimeCapabilities)

# ---- 消息（服务器 → 连接器）----
HELLO = "hello"                    # {protocol, token, runtime}
RUN_REQUEST = "run.request"        # {run_id, agent_id, context_id, conversation_id, session_id, workdir_ref,
                                   #  prompt, authority, tool_names, model, materials, home, harness}
                                   #  harness: 用设备上的哪个 harness；null = 默认（握手里的第一个）
                                   #  materials: [{path, data(base64)}] —— 项目文件与委托材料的只读副本（旧连接器：整份内联）
                                   #  manifest: [{path, sha, size}] —— 同上，只给清单（连接器声明了 materials-cache）：
                                   #    本机缓存里没有的，再用 material.fetch 按 sha 分块取
                                   #  home: "rw" | "ro" | null —— 私有目录怎么挂载；目录本身在连接器本机，不经过网络
                                   #  connectors: [服务名] —— 这一轮允许用的、那个 AI 工具里配置的服务；驱动只开这些，
                                   #  其余一律关掉（空 = 全关）。旧服务端不发这个字段
                                   #  workspace: dsh 工作区 id —— Agent 关联了工作区时才有：dsh 在那个工作区的目录里跑，
                                   #  目录由连接器按 id 现读本机 dsh 的登记（网络不给路径）；旧连接器忽略它，照旧在 workdir_ref 里跑
CANCEL = "cancel"                  # {run_id}
SHUTDOWN = "shutdown"

# ---- 消息（连接器 → 服务器）----
HELLO_OK = "hello.ok"              # {runtime, capabilities, runtimes?}
                                   #  runtimes: [{runtime, capabilities, connectors?}] —— 一台设备上的多个 harness，
                                   #  第一个是默认；旧连接器不带，等于只有 runtime 这一个
                                   #  connectors: [服务名] —— 这个 AI 工具里用户自己配置的服务（只有名字，不带配置与凭证）
                                   #  workspaces: [{id, title, path, default}] —— dsh 登记的工作区（只有 dsh 报；只读）
RUN_EVENT = "run.event"            # {run_id, event}  —— 与 RunRequest.on_event 的事件同形
RUN_RESULT = "run.result"          # {run_id, session_id, final_text, tool_calls, usage, ok, error}
TOOL_CALL = "tool.call"            # {run_id, call_id, name, args}
APPROVAL_REQUEST = "approval.request"  # {run_id, call_id, tool, reason}
MATERIAL_FETCH = "material.fetch"  # {run_id, call_id, sha, offset} —— 取这一轮清单里的一份材料，回执 {data(base64), total} 或 {error}
QUESTION_REQUEST = "question.request"  # {run_id, call_id, questions} —— Agent 提问（ask_user_question），回执 {answers} 或 {error}
FILE_FETCH = "file.fetch"          # {run_id, call_id, path, dir?} —— 服务器要读端侧工作目录里的文件（publish_file）
                                   #  dir: "zip"（只发给沙箱客户端）—— 是目录时打成 zip，回执带 zip: true
# 只在云侧沙箱的连接上（docs/cloud-runtime.md 第 5 节，阶段 1a；旧的端侧客户端永远收不到、也不用发）：
BLOB_PUT = "blob.put"              # {run_id, call_id, sha, offset, data(base64), total} —— 交一块内容（产物、私有目录改动、会话包），
                                   #  回执 {ok} 或 {error}；服务端收齐后校验 sha256
CONNECTOR_CALL = "connector.call"  # {run_id, call_id, op: list|call, name?, args?} —— 云端连接器（网络代调用），
                                   #  回执 {tools} 或 {text, is_error}
# run.request 在沙箱连接上另带：home: "net-rw" | "net-ro"（私有目录由网络持有：材料进、改动出）、
#  checkpoint: {id, files: [{path, sha, size}], session: {sha, size, session_id} | null, limit}、
#  llm_provider、env、fetch、cloud_connectors
# run.result 在沙箱连接上另带：outputs: [{path, sha, size, stored}]、home_changes: {written: [{path, sha, size}], deleted: [path]}、
#  session_pack: {sha, size, session_id}

PROTOCOL = 1
# 连接器在握手（hello.ok.features）里声明的可选能力；不认识的忽略
FEATURE_MATERIALS_CACHE = "materials-cache"  # 材料只收清单、按 sha 缓存、缺的再取
FEATURE_SANDBOX = "sandbox"                  # 云侧沙箱客户端（只在沙箱端点上有意义）
FEATURE_WORKSPACES = "dsh-workspaces"        # 认得 run.request.workspace：在 Agent 关联的 dsh 工作区里跑
MATERIAL_CHUNK = 1 << 20                     # material.fetch 一次最多回多少字节（base64 前）
# 处理时可能长时间阻塞的消息：传输层不能在接收循环里同步处理
BLOCKING = (TOOL_CALL, APPROVAL_REQUEST, QUESTION_REQUEST, MATERIAL_FETCH, BLOB_PUT, CONNECTOR_CALL)
RESULT_EXTRA = ("outputs", "home_changes", "session_pack")


class DeviceError(RuntimeError):
    """连接器不可达 / 拒绝 / 协议错误。"""


class DeviceLink(Protocol):
    """一条与连接器的连接。真实实现是 WebSocket；测试用内存链路。

    - `request(payload, timeout)`：发一条需要回执的消息，阻塞到收到 `{reply_to: ...}` 或超时；
    - `send(payload)`：不需要回执（进度、取消）；
    - `close()`。
    实现方负责重连；本层只关心"这一轮能不能拿到答复"。
    """

    def send(self, payload: dict[str, Any]) -> None: ...
    def request(self, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]: ...
    def close(self) -> None: ...


@dataclass
class DeviceInfo:
    """连接器握手时报告的能力（第 10 节要逐条验证的那几项）。
    `runtime` / `capabilities` 是默认 harness；`runtimes` 是这台设备上的全部 harness（含默认，按报告顺序）。"""
    runtime: str
    capabilities: RuntimeCapabilities
    protocol: int = PROTOCOL
    runtimes: dict[str, RuntimeCapabilities] = field(default_factory=dict)
    # 各 harness 里配置的服务名（电脑上的连接器）；None = 旧客户端，没有报告
    connectors: dict[str, list[str]] | None = None
    features: list[str] = field(default_factory=list)  # 连接器的可选能力（FEATURE_*）；旧客户端为空
    # 各 harness 报告的工作区（目前只有 dsh）：{harness: [{id, title, path, default}]}；旧客户端、没有工作区的 harness 不在里面
    workspaces: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.runtimes:
            self.runtimes = {self.runtime: self.capabilities}

    @property
    def harnesses(self) -> list[str]:
        return list(self.runtimes)

    def capabilities_for(self, harness: str | None) -> RuntimeCapabilities | None:
        """某个 harness 的能力；None = 默认 harness；这台设备没有返回 None。"""
        return self.capabilities if harness is None else self.runtimes.get(harness)


class DeviceRuntime:
    """一个已连接的端侧运行时。一个连接器可以承载多个 Agent；这里按 Agent 绑定。"""

    def __init__(self, link: DeviceLink, info: DeviceInfo, *, now: Callable[[], float] = time.time,
                 unit: str | None = None, uploads: Any = None):
        """unit：这条连接是云侧沙箱客户端时，它绑定的执行单元（只接受派给这个单元的运行）；uploads：收 blob.put 的地方。"""
        self.name = info.runtime
        self.link = link
        self.info = info
        self.unit = unit
        self.uploads = uploads
        self.generation = 0
        self._now = now
        self._runs: dict[str, threading.Event] = {}
        self._results: dict[str, dict[str, Any]] = {}
        self._by_context: dict[str, str] = {}          # 执行上下文 id -> 正在跑的 run_id
        self._reqs: dict[str, RunRequest] = {}         # run_id -> 这一轮的请求（工具 / 审批 / 事件回调都按它找）
        self._blobs: dict[str, dict[str, Material]] = {}  # run_id -> 这一轮清单里的材料（sha -> 内容），material.fetch 只认这些
        self._fetches: dict[str, tuple[threading.Event, dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._seq = 0

    # ---- AgentRuntime ----
    def capabilities(self, harness: str | None = None) -> RuntimeCapabilities:
        """默认 harness 的能力；指定了但这台设备没有时，按全部不可用处理。"""
        caps = self.info.capabilities_for(harness)
        return caps if caps is not None else RuntimeCapabilities(name=harness or self.name, placement="device")

    def serves(self, harness: str | None) -> bool:
        return self.info.capabilities_for(harness) is not None

    def run(self, req: RunRequest) -> RunResult:
        if self.unit is not None and req.unit != self.unit:  # 沙箱连接只接受派给它那个执行单元的运行（不变量 10）
            return RunResult("", "", ok=False, error=f"TRANSPORT 这个沙箱属于 {self.unit}，不接受 {req.unit} 的运行")
        if getattr(req, "workspace", None) and FEATURE_WORKSPACES not in self.info.features:
            # 旧连接器不认得工作区，会照旧在 Matrix 的目录里跑：宁可不跑，也不在 Agent 以为的目录以外改文件
            return RunResult(req.session_id or "", "", ok=False,
                             error="DRIVER 这台设备上的 matrix-connect 太旧，不支持 dsh 工作区：升级后重启连接器")
        run_id = self._next_run_id()
        done = threading.Event()
        mats = list(getattr(req, "materials", None) or [])
        cached = FEATURE_MATERIALS_CACHE in self.info.features
        with self._lock:
            self._runs[run_id] = done
            self._reqs[run_id] = req
            self._by_context[req.context_id] = run_id
            if cached:  # 这一轮能取的只有清单里的这些（按 sha），轮次结束就不能再取
                self._blobs[run_id] = {m.sha: m for m in [*mats, *(req.blobs if self.unit is not None else [])]}
        payload = {
            "type": RUN_REQUEST, "run_id": run_id,
            "agent_id": req.agent_id, "context_id": req.context_id,
            "session_id": req.session_id, "workdir_ref": self.workdir_ref(req),
            "prompt": req.prompt, "authority": list(req.authority),
            "tool_names": list(req.tools.names or []) if req.tools else [],
            "model": req.model,
            **({"manifest": [{"path": m.path, "sha": m.sha, "size": m.size} for m in mats]} if cached
               else {"materials": [{"path": m.path, "data": m.b64()} for m in mats]}),
            "home": getattr(req, "home", None), "harness": req.harness,
            **({"workspace": req.workspace} if getattr(req, "workspace", None) else {}),
            "timeout_s": req.timeout_s,
            "connectors": list(getattr(req, "local_connectors", None) or []),
            "questions": req.questions is not None,  # 这一轮能不能提问：不能时驱动不挂提问工具
        }
        if self.unit is not None:  # 沙箱连接另带的字段（旧的端侧客户端永远收不到）
            payload.update(req.sandbox)
            payload["cloud_connectors"] = req.connectors is not None and "connector.use" in req.authority
        try:
            self.link.send(payload)
            replied = self._await(done, req)
        except DeviceError as e:
            return RunResult("", "", ok=False, error=f"TRANSPORT device unreachable: {e}")
        finally:
            with self._lock:
                self._runs.pop(run_id, None)
                self._reqs.pop(run_id, None)
                self._blobs.pop(run_id, None)
            if self.uploads is not None:
                self.uploads.end(self._upload_key(run_id))
                if self._by_context.get(req.context_id) == run_id:
                    self._by_context.pop(req.context_id, None)
        if req.cancel is not None and req.cancel.is_set() and not replied:
            self.cancel(run_id)  # 人终止：通知连接器结束 harness，不等它回结果
            return RunResult(req.session_id or "", "", ok=False, error=STOPPED_ERROR)
        if not replied:
            self.cancel(run_id)
            return RunResult("", "", ok=False, error=f"TIMEOUT device did not answer in {req.timeout_s:.0f}s")
        with self._lock:
            data = self._results.pop(run_id, {})
        if data.get("aborted"):
            return RunResult("", "", ok=False, error="TRANSPORT device disconnected")
        return RunResult(
            session_id=data.get("session_id") or req.session_id or "",
            final_text=data.get("final_text", ""),
            tool_calls=[current_call(c) for c in data.get("tool_calls") or []],
            usage=dict(data.get("usage") or {}),
            ok=bool(data.get("ok", True)),
            error=data.get("error"),
            extra={k: data[k] for k in RESULT_EXTRA if k in data} if self.unit is not None else {},
        )

    def _upload_key(self, run_id: str) -> str:
        return f"{id(self)}:{run_id}"

    @staticmethod
    def _await(done: threading.Event, req: RunRequest) -> bool:
        """等结果；超时（None 不限制）或人终止时返回 False。"""
        if req.cancel is None:
            return done.wait(req.timeout_s)
        deadline = time.monotonic() + req.timeout_s if req.timeout_s else None
        while not req.cancel.is_set():
            step = 0.2 if deadline is None else min(0.2, max(0.0, deadline - time.monotonic()))
            if done.wait(step):
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return False
        return done.is_set()

    def abort_all(self) -> None:
        """连接断开：正在等结果的轮次立刻以传输错误结束（不再等超时；超时默认不限制）。"""
        with self._lock:
            pending = list(self._runs.items())
            for run_id, _ in pending:
                self._results[run_id] = {"aborted": True}
        for _, done in pending:
            done.set()

    def cancel(self, run_id: str) -> None:
        try:
            self.link.send({"type": CANCEL, "run_id": run_id})
        except DeviceError:
            pass

    # ---- 连接器发来的消息（由传输层投递）----
    def on_message(self, msg: dict[str, Any], *, on_tool: Callable[[str, dict[str, Any]], tuple[str, bool]] | None = None,
                   on_approval: Callable[[str, str], str] | None = None,
                   on_question: Callable[[list[dict[str, Any]]], dict[str, Any]] | None = None,
                   on_event: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any] | None:
        """处理一条来自连接器的消息；需要回执时返回回执。

        回调不传时用这一轮 RunRequest 自带的（tools / approvals / on_event）：它们绑定的是网络为这一轮签发的
        执行上下文令牌，所以连接器只能以“这台设备上正在跑的某一轮”的身份调用，run_id 不认识就拒绝（不变量 10）。
        tool.call / approval.request 可能阻塞很久（审批等人、publish_file 还要回读文件），
        传输层要在别的线程里调用这里（见 BLOCKING）。"""
        kind = msg.get("type")
        run_id = str(msg.get("run_id", ""))
        with self._lock:
            req = self._reqs.get(run_id)
        if req is not None:
            on_tool = on_tool or (req.tools.handler if req.tools else None)
            on_approval = on_approval or (req.approvals.handler if req.approvals else None)
            on_question = on_question or (req.questions.handler if req.questions else None)
            on_event = on_event or req.on_event
        if kind == RUN_EVENT:
            if on_event is not None:
                on_event(msg.get("event") or {})
        elif kind == TOOL_CALL:
            text, is_error = ("没有可用的网络工具", True) if on_tool is None else on_tool(
                str(msg.get("name", "")), dict(msg.get("args") or {}))
            return {"reply_to": msg.get("call_id"), "text": text, "is_error": is_error}
        elif kind == APPROVAL_REQUEST:
            outcome = "unavailable" if on_approval is None else on_approval(
                str(msg.get("tool", "")), str(msg.get("reason", "")))
            return {"reply_to": msg.get("call_id"), "outcome": outcome}
        elif kind == MATERIAL_FETCH:
            with self._lock:
                m = self._blobs.get(run_id, {}).get(str(msg.get("sha", "")))
            off = msg.get("offset", 0)
            if m is None or not isinstance(off, int) or isinstance(off, bool) or not 0 <= off <= m.size:
                return {"reply_to": msg.get("call_id"), "error": "这一轮没有这份材料"}
            try:
                chunk = m.read(off, MATERIAL_CHUNK)
            except OSError as e:  # 文件在这一轮里被删了（主持人删了档案文件）
                return {"reply_to": msg.get("call_id"), "error": f"读不到：{e.strerror or e}"}
            return {"reply_to": msg.get("call_id"), "data": base64.b64encode(chunk).decode(), "total": m.size}
        elif kind == QUESTION_REQUEST:
            raw = msg.get("questions")
            out = {"error": "这一轮不能提问"} if on_question is None or not isinstance(raw, list) else \
                on_question([q for q in raw if isinstance(q, dict)])
            return {"reply_to": msg.get("call_id"), **out}
        elif kind == BLOB_PUT:
            if self.unit is None or self.uploads is None or req is None:
                return {"reply_to": msg.get("call_id"), "error": "这条连接不收内容"}
            try:
                data = base64.b64decode(str(msg.get("data") or ""), validate=True)
            except ValueError:
                return {"reply_to": msg.get("call_id"), "error": "内容不是合法的 base64"}
            err = self.uploads.put(self._upload_key(run_id), str(msg.get("sha", "")), msg.get("offset"), data,
                                   msg.get("total"))
            return {"reply_to": msg.get("call_id"), **({"error": err} if err else {"ok": True})}
        elif kind == CONNECTOR_CALL:
            bridge = req.connectors if req is not None and "connector.use" in req.authority else None
            if self.unit is None or bridge is None:
                return {"reply_to": msg.get("call_id"), "text": "这一轮没有云端连接器", "is_error": True}
            if msg.get("op") == "list":
                return {"reply_to": msg.get("call_id"), "tools": bridge.list_tools()}
            text, is_error = bridge.call(str(msg.get("name", "")), dict(msg.get("args") or {}))
            return {"reply_to": msg.get("call_id"), "text": text, "is_error": is_error}
        elif kind == RUN_RESULT:
            with self._lock:
                self._results[run_id] = msg
                done = self._runs.get(run_id)
            if done is not None:
                done.set()
        elif "reply_to" in msg and run_id == "":  # file.fetch 的回执
            cid = str(msg.get("reply_to", ""))
            with self._lock:
                pending = self._fetches.pop(cid, None)
            if pending is not None:
                pending[1].update(msg)
                pending[0].set()
        return None

    # ---- 读端侧工作目录里的文件（publish_file 用） ----
    def fetch_file(self, context_id: str, path: str, timeout_s: float = 300) -> bytes | None:  # 文件最大到 FILE_LIMIT，慢网要几分钟
        """向连接器要一个文件的字节；不在线 / 越界 / 不存在返回 None。"""
        with self._lock:
            run_id = self._by_context.get(context_id)
        if run_id is None:
            return None
        cid = f"f{uuid.uuid4().hex[:12]}"
        done, box = threading.Event(), {}
        with self._lock:
            self._fetches[cid] = (done, box)
        try:
            self.link.send({"type": FILE_FETCH, "run_id": run_id, "call_id": cid, "path": path})
            if not done.wait(timeout_s):
                return None
        except DeviceError:
            return None
        finally:
            with self._lock:
                self._fetches.pop(cid, None)
        if box.get("error") or not box.get("data"):
            return None
        try:
            return base64.b64decode(box["data"])
        except Exception:  # noqa: BLE001
            return None

    def fetch_path(self, context_id: str | None, path: str, timeout_s: float = 120) -> tuple[bytes, bool] | None:
        """沙箱连接：读工作目录里的文件或目录（目录打成 zip）。context_id=None 时不限于某一轮（沙箱里只有这一个执行单元）。
        返回（字节, 是不是 zip）；不在线 / 越界 / 不存在返回 None。"""
        if self.unit is None:
            return None
        with self._lock:
            run_id = self._by_context.get(context_id) if context_id is not None else ""
        if run_id is None:
            return None
        cid = f"f{uuid.uuid4().hex[:12]}"
        done, box = threading.Event(), {}
        with self._lock:
            self._fetches[cid] = (done, box)
        try:
            self.link.send({"type": FILE_FETCH, "run_id": run_id, "call_id": cid, "path": path, "dir": "zip"})
            if not done.wait(timeout_s):
                return None
        except DeviceError:
            return None
        finally:
            with self._lock:
                self._fetches.pop(cid, None)
        if box.get("error") or "data" not in box:
            return None
        try:
            return base64.b64decode(box["data"]), bool(box.get("zip"))
        except Exception:  # noqa: BLE001
            return None

    def workdir_ref(self, req: RunRequest) -> str:
        """端侧工作目录的引用：网络只保存不透明引用，不拼路径（第 4 节）。
        同一个席位 / 任务续接时必须一致。"""
        return f"{req.agent_id}/{req.context_id}"

    def _next_run_id(self) -> str:
        with self._lock:
            self._seq += 1
            return f"run-{self._seq}-{int(self._now())}"


class WebSocketLink:
    """线上传输：一个已接受的 WebSocket。服务器的运行线程通过 `run_coroutine_threadsafe` 发消息。"""

    def __init__(self, ws: Any, loop: Any = None):
        self._ws = ws
        self._loop = loop
        self.on_message: Callable[[dict[str, Any]], dict[str, Any] | None] = lambda m: None

    def _call(self, coro: Any, timeout_s: float | None = None) -> Any:
        loop = self._loop or asyncio.get_event_loop()
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout_s)

    def send(self, payload: dict[str, Any]) -> None:
        try:
            self._call(self._ws.send_json(payload), 30)
        except Exception as e:  # noqa: BLE001 —— 连接已断
            raise DeviceError(str(e)) from e

    def request(self, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        self.send(payload)
        return {}

    def close(self) -> None:
        try:
            self._call(self._ws.close(), 5)
        except Exception:  # noqa: BLE001
            pass


def capabilities_from_hello(msg: dict[str, Any]) -> DeviceInfo:
    """校验握手回执并转成 DeviceInfo。连接器多报的权限会被裁掉：只认已知权限。"""
    if msg.get("type") != HELLO_OK:
        raise DeviceError(f"expected {HELLO_OK}, got {msg.get('type')!r}")
    proto = msg.get("protocol", PROTOCOL)
    if proto != PROTOCOL:
        raise DeviceError(f"protocol mismatch: connector {proto}, server {PROTOCOL}")
    raw = msg.get("capabilities") or {}
    default = _caps(str(msg.get("runtime") or raw.get("name") or "device"), raw)
    runtimes: dict[str, RuntimeCapabilities] = {}
    connectors: dict[str, list[str]] | None = None
    workspaces: dict[str, list[dict[str, Any]]] = {}
    for item in msg.get("runtimes") or []:
        name = str((item or {}).get("runtime") or "")[:40] if isinstance(item, dict) else ""
        if name and name not in runtimes and len(runtimes) < 16:
            runtimes[name] = _caps(name, item.get("capabilities") or {})
            if isinstance(item.get("connectors"), list):
                connectors = connectors or {}
                connectors[name] = _service_names(item["connectors"])
            if isinstance(item.get("workspaces"), list):
                workspaces[name] = workspace_list(item["workspaces"])
    if default.name in runtimes:   # 默认 harness 以 runtimes 里的那份为准，并排在第一个
        default = runtimes.pop(default.name)
        runtimes = {default.name: default, **runtimes}
    elif runtimes:
        default = next(iter(runtimes.values()))
    features = [str(x)[:40] for x in (msg.get("features") or [])[:16] if isinstance(x, str)]
    return DeviceInfo(runtime=default.name, capabilities=default, protocol=proto, runtimes=runtimes,
                      connectors=connectors, features=features, workspaces=workspaces)


WORKSPACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def workspace_list(raw: list[Any]) -> list[dict[str, Any]]:
    """客户端报告的 dsh 工作区：id 按格式校验，标题与目录限长（只用于展示与选择；运行时连接器按 id 现查目录）。"""
    out: list[dict[str, Any]] = []
    for x in raw:
        if not isinstance(x, dict) or not isinstance(x.get("id"), str) or not WORKSPACE_ID_RE.match(x["id"]):
            continue
        if any(w["id"] == x["id"] for w in out):
            continue
        title = x.get("title") if isinstance(x.get("title"), str) else ""
        path = x.get("path") if isinstance(x.get("path"), str) else ""
        out.append({"id": x["id"], "title": title.strip()[:120] or x["id"], "path": path[:1000],
                    "default": x.get("default") is True})
        if len(out) >= 100:
            break
    return out


def _service_names(raw: list[Any]) -> list[str]:
    """客户端报告的服务名：只收字符串，去重，限长限量（只用于展示与匹配，不进任何命令行）。"""
    out: list[str] = []
    for x in raw:
        name = str(x).strip()[:80] if isinstance(x, str) else ""
        if name and name not in out and len(out) < 100:
            out.append(name)
    return out


def _caps(name: str, raw: dict[str, Any]) -> RuntimeCapabilities:
    """连接器声明的一份能力。多报的权限会被裁掉：只认已知权限。"""
    enforcement = {a: lvl for a, lvl in (raw.get("enforcement") or {}).items()
                   if a in AUTHORITIES and lvl in (ENFORCED, "advisory", "unavailable")}
    return RuntimeCapabilities(name=name, placement="device", enforcement=enforcement,
                               session_resume=bool(raw.get("session_resume", False)),
                               steer=bool(raw.get("steer", False)),
                               approval=str(raw.get("approval") or "none"),
                               sandbox=str(raw.get("sandbox") or "none"),
                               # 旧客户端不报告：技能当文件下发，在提示词里列出（它的 harness 不一定会去找）
                               skills="native" if raw.get("skills") == "native" else "prompt",
                               # 旧客户端不报告：它的驱动不会把提问转回来，当成不能提问
                               questions=bool(raw.get("questions", False)),
                               goals=bool(raw.get("goals", False)))


@dataclass
class MemoryLink:
    """测试用内存链路：把服务器发出的消息交给一个 `serve(msg) -> reply | None` 函数。
    需要回执的消息（tool.call / approval.request）由 serve 同步返回。"""

    serve: Callable[[dict[str, Any]], dict[str, Any] | None]
    sent: list[dict[str, Any]] = field(default_factory=list)

    def send(self, payload: dict[str, Any]) -> None:
        self.sent.append(dict(payload))
        reply = self.serve(dict(payload))
        if reply is not None:  # 连接器主动发来的回执（比如 run.result）交回运行时
            self.on_incoming(reply)

    def request(self, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        self.send(payload)
        return {}

    def close(self) -> None: ...

    on_incoming: Callable[[dict[str, Any]], None] = lambda self, msg: None
