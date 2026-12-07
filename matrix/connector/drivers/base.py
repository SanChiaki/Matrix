"""端侧驱动接口（docs/device-runtimes.md 第 2.3 节）。

一个驱动只做一件事：把一次 `run.request` 落成本机 harness 的一次执行，边跑边报告过程，
需要网络工具或审批时通过 `RunCtx` 回到连接器。驱动不解析 URL、不持有令牌、不自己批准。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from ...runtime import RuntimeCapabilities
from ...runtime import watch_process as guard  # noqa: F401 —— 驱动用它执行超时与取消


@dataclass
class RunSpec:
    """连接器从 `run.request` 解析出来的这一轮。名称与协议字段一一对应。"""

    run_id: str
    agent_id: str
    context_id: str
    prompt: str
    workdir: Path                     # 本机解出来的工作目录（由 workdir_ref + 根目录拼成）
    authority: list[str]
    tool_names: list[str]
    session_id: str | None = None
    model: dict[str, str] | None = None
    harness: str | None = None        # 用哪个驱动；None = 连接器的默认驱动
    timeout_s: float | None = None    # 这一轮最长跑多久（Agent 设置）；None = 不限制
    # 这一轮允许用的、本机 AI 工具里配置的服务名（电脑上的连接器）。驱动只开这些、其余关掉；
    # None = 旧服务端没发这个字段，保持旧行为（不干预）
    connectors: list[str] | None = None
    questions: bool = False           # 这一轮能不能提问（ask_user_question 经网络转给人或委托方）；旧服务端不发 = 不能
    # 云侧沙箱客户端才有：run.request 另带的 llm_provider、env（模型密钥）、fetch（抓取白名单）、cloud_connectors。端侧永远为空
    cloud: dict[str, Any] = field(default_factory=dict)
    # 端侧 dsh 在 Agent 关联的工作区里跑时（docs/device-runtimes.md 第 4.1 节）：workdir 是工作区目录，
    # Matrix 下发的副本、私有目录、覆盖层放在这里（工作区里的 .matrix/）。None = 都在 workdir 里（照旧）
    mounts: Path | None = None
    workspace: str | None = None      # dsh 工作区 id（run.request 原样带来的）

    @property
    def mount_root(self) -> Path:
        return self.mounts or self.workdir


@dataclass
class RunOutcome:
    session_id: str = ""
    final_text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    ok: bool = True
    error: str | None = None


class RunCtx(Protocol):
    """驱动在运行期间能用的三件事。"""

    def emit(self, event: dict[str, Any]) -> None: ...          # 过程事件（run.event）
    def call_tool(self, name: str, args: dict[str, Any]) -> tuple[str, bool]: ...  # run.request.tool_names 之内
    def ask_approval(self, tool: str, reason: str) -> str: ...  # allowed-once | rejected | cancelled | unavailable
    def ask_question(self, questions: list[dict[str, Any]]) -> dict[str, Any]: ...  # {answers} | {error}
    # 云端连接器（只在云侧沙箱客户端里有）：列工具、调用
    def list_connectors(self) -> list[dict[str, Any]]: ...
    def call_connector(self, name: str, args: dict[str, Any]) -> tuple[str, bool]: ...


class Driver(Protocol):
    name: str

    def capabilities(self) -> RuntimeCapabilities: ...
    def available(self) -> bool: ...                              # harness 是否装在本机
    def services(self) -> list[str]: ...                          # 这个 AI 工具里用户配置的服务名（不含配置与凭证）
    def run(self, spec: RunSpec, ctx: RunCtx, cancel: threading.Event) -> RunOutcome: ...


class DriverError(RuntimeError):
    pass


def event_text(ev: dict[str, Any]) -> str | None:
    """把各家的事件压成一个可读的进度行；取不到返回 None。"""
    if ev.get("type") in ("text", "assistant_text"):
        return ev.get("text")
    return None


__all__ = ["Driver", "DriverError", "RunCtx", "RunOutcome", "RunSpec", "Callable", "event_text"]
