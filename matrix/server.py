"""FastAPI 服务：REST + SSE 事件流 + 静态页面 + 运行时回调端点。

/api/* 需要登录（邮箱 + 密码，或部署方在 login.json 里配的公司账号，HttpOnly cookie）；每个用户只看得到自己的数据与对自己开放的 Agent。
这仍是最简实现（无 HTTPS、无 CSRF 令牌、无登录限流），只监听 127.0.0.1，不要暴露到公网。
/internal/* 由 MCP 服务与 dsh 审批插件调用，凭运行时调用期间才有效的执行上下文令牌识别调用方。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import shutil
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
import uvicorn
from pydantic import BaseModel, Field, field_validator, model_validator

from . import auth, compat
from .device import BLOCKING, HELLO, PROTOCOL, DeviceRuntime, WebSocketLink, capabilities_from_hello
from .sandboxes import hello_message as sandbox_hello, provider_named, sandbox_config
from .engine import HookRateLimited, NeedsConfirm, Network, NetworkError, StagingRefused
from . import mcp_sse
from .remote_agents import PlatformCatalog
from .file_sources import SOURCE_ID, SourceCatalog
from .connector_catalog import ConnectorCatalog
from .web_fetch import FetchConfig
from .im.bridge import ImBridge
from .login.base import LoginError
from .login.service import FLOW_COOKIE, FLOW_TTL_S, LoginService
from .model_catalog import CatalogConflict, ModelCatalog
from .plugins import PluginCatalog
from .models import ATTACHMENT_LIMIT, ATTACHMENTS_PER_MESSAGE, DESCRIPTION_LIMIT, FILE_LIMIT, HARNESSES, User, add_harnesses
from .runtime import DshRuntime, ScriptedRuntime
from .scripted import scenario_handler

STATIC = Path(__file__).parent / "static"
CONNECT_INSTALL = Path(__file__).parent / "connect_install"  # matrix-connect 的安装脚本（docs/device-runtimes.md 第 2.7 节）
# 连接器独立程序的下载：部署方放在 MATRIX_CONNECT_DIST 目录里的直接给；没有就转到这里（MATRIX_CONNECT_RELEASE 可改，设成 off 不转）
CONNECT_RELEASE = "https://github.com/SanChiaki/Matrix/releases/latest/download"
CONNECT_ASSET = re.compile(r"matrix-connect-(macos|linux|windows)-(x64|arm64)\.(tar\.gz|zip)(\.sha256)?")
# 插件页面里 ../_matrix/<名字> 取到的网络自带文件：桥客户端，和主界面同一份设计变量（docs/design-system.md）
FRAME_ASSETS = {"_matrix/sdk.js": ("plugin-sdk.js", "text/javascript"),
                "_matrix/tokens.css": ("tokens.css", "text/css")}


class NoCacheStaticFiles(StaticFiles):
    """前端仍在快速迭代：不设缓存头时浏览器会拿 ETag 复用旧的 app.js / style.css，
    刷新页面看到的还是改动前的样式。这里一律要求重新校验（仍保留 304 省流量的能力）。"""

    def file_response(self, *args: Any, **kwargs: Any):  # noqa: ANN401
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


def prometheus_text(m: dict[str, Any]) -> str:
    """存储指标 → Prometheus 文本格式（M2）。耗时按 summary 给：分位数、总和、次数。"""
    lines = [f'matrix_store_info{{backend="{m.get("backend", "")}"}} 1',
             "# TYPE matrix_store_bytes gauge", f"matrix_store_bytes {m.get('bytes', 0)}"]
    for name, key, what in (("matrix_store_save_seconds", "save", "一次保存在锁内的耗时"),
                            ("matrix_lock_wait_seconds", "lock_wait", "等全局锁的时间（只计真的等了的）")):
        t = m.get(key) or {}
        lines += [f"# HELP {name} {what}", f"# TYPE {name} summary",
                  f'{name}{{quantile="0.5"}} {t.get("p50_s", 0)}', f'{name}{{quantile="0.99"}} {t.get("p99_s", 0)}',
                  f"{name}_sum {t.get('total_s', 0)}", f"{name}_count {t.get('count', 0)}",
                  f"# TYPE {name}_max gauge", f"{name}_max {t.get('max_s', 0)}"]
    return "\n".join(lines) + "\n"


def resume_seq(since: int, last_event_id: str | None, last_seq: int) -> int:
    """SSE 续接点。浏览器自动重连时带 Last-Event-ID；事件序号不持久化，
    服务重启后序号从 0 重新计数，客户端手里的序号比当前还大时从头补发，否则会一直收不到事件。"""
    seq = since
    if last_event_id and last_event_id.isdigit():
        seq = int(last_event_id)
    return 0 if seq > last_seq else max(0, seq)


class PluginInstallIn(BaseModel):
    name: str = Field(max_length=64)
    confirm: bool = False
    digest: str | None = Field(None, max_length=64)


class PluginUrlIn(BaseModel):
    url: str = Field(max_length=2048)
    confirm: bool = False
    digest: str | None = Field(None, max_length=64)


class PluginRefreshIn(BaseModel):
    confirm: bool = False
    digest: str | None = Field(None, max_length=64)


class PluginPolicyIn(BaseModel):
    remote: str = "public"
    allow: list[str] = Field(default_factory=list, max_length=200)
    deny: list[str] = Field(default_factory=list, max_length=200)
    hosted_upload: bool = True
    sandbox_catalog: bool = True
    proxy: str = "auto"                  # 远程插件服务的代理模式：auto / env / direct


class CatalogGitIn(BaseModel):
    url: str = Field(max_length=2048)
    ref: str = Field("", max_length=200)
    path: str = Field("", max_length=500)


class RolesIn(BaseModel):
    roles: dict[str, dict] = Field(default_factory=dict)


class SettingsIn(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class StepIn(BaseModel):
    done: bool


class BlueprintPublishIn(BaseModel):
    spec: dict[str, Any]
    confirm: bool = False
    digest: str | None = Field(None, max_length=64)


class BlueprintUseIn(BaseModel):
    name: str = Field("", max_length=60)
    params: dict[str, str] = Field(default_factory=dict)
    roles: dict[str, dict] = Field(default_factory=dict)
    parts: dict[str, Any] | None = None
    project_id: str | None = None
    confirm: bool = False
    digest: str | None = Field(None, max_length=64)


class DecideIn(BaseModel):
    approve: bool
    note: str = Field("", max_length=500)


class TriggerIn(BaseModel):
    enabled: bool


class FrameIn(BaseModel):
    tab: str = Field(max_length=40)


class BridgeIn(BaseModel):
    op: str = Field(max_length=40)
    args: dict[str, Any] = Field(default_factory=dict)


class ModelIn(BaseModel):
    provider: str = Field(max_length=80)
    model: str = Field(max_length=120)
    reasoning_effort: str | None = Field(None, max_length=20)


class AgentFileEdit(BaseModel):
    path: str
    original: str
    text: str


class AgentProfile(BaseModel):
    instructions: str = Field("", max_length=16000)
    soul: str = Field("", max_length=16000)
    watches: str = Field("", max_length=2000)
    does: str = Field("", max_length=2000)
    reports: str = Field("", max_length=2000)

    @field_validator("soul", "instructions")
    @classmethod
    def rule_text(cls, value: str) -> str:
        from .agent_files import preview
        if "text" not in preview(value.encode()):
            raise ValueError("规则必须是 UTF-8 文本")
        return value


class AgentIn(BaseModel):
    profile: AgentProfile | None = None
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(min_length=2, max_length=DESCRIPTION_LIMIT)
    capabilities: list[str] = Field(default_factory=list, max_length=10)
    authority: list[str] = Field(default_factory=list)
    chat_enabled: bool = True
    model: ModelIn | None = None
    model_preset: str | None = Field(None, max_length=64)  # 预置模型 id（启用模型目录时云侧只能用它）
    device_runtime: str | None = None   # 绑定的设备 id；None = 平台云侧（默认运行时）
    harness: str | None = Field(None, max_length=40)  # 设备上的哪个 harness；None = 设备默认
    workspace: str | None = Field(None, max_length=128)  # 设备上 dsh 的工作区 id；None = 不关联（Matrix 自己的工作目录）
    timeout_s: int | None = Field(None, ge=1)        # 每轮运行超时（秒）；None = 不限制
    max_delegations: int | None = Field(None, ge=1)  # 每次被 @ / 每个任务最多委托几次；None = 不限制


class SkillIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=500)
    body: str = Field("", max_length=64_000)


class SkillFileIn(BaseModel):
    path: str = Field(min_length=1, max_length=200)
    content: str = Field(max_length=200_000)


# 手工写的 MCP 配置：JSON 文本或对象（mcpServers 的写法，见 mcp_client.parse_server_config）
McpConfig = str | dict[str, Any]


class CustomConnectorIn(BaseModel):
    name: str = Field("", max_length=60)                  # 不填就用配置里的服务名
    config: McpConfig | None = Field(None)                # 接入方式：远程 MCP，地址只接受 https 公网地址，或部署方白名单里的内网地址
    url: str = Field("", max_length=2000)                 # 旧写法：单个地址 + 一个请求头
    header: str = Field("", max_length=64)
    value: str = Field("", max_length=4000)               # 只进加密保管，不回显
    agent_ids: list[str] | None = None

    def mcp(self) -> McpConfig:
        if self.config is not None:
            return self.config
        value = self.value.strip()
        return {"url": self.url, "headers": {self.header.strip() or "Authorization": value} if value else {}}


class CustomEditIn(BaseModel):
    name: str = Field("", max_length=60)
    config: McpConfig


class AuthorizeIn(BaseModel):
    connector_id: str = Field(min_length=1, max_length=40)
    values: dict[str, str] = Field(default_factory=dict)  # 授权字段；secret 的只进加密保管，任何接口都不回显
    agent_ids: list[str] | None = None                    # 新授权时勾给哪些 Agent；省略 = 只勾自己的助理


class NeedIn(BaseModel):
    connector_id: str = Field("", max_length=80)          # 目录里的连接器或电脑上的服务名
    purpose: str = Field("", max_length=300)
    name: str = Field("", max_length=60)                  # 自定义连接器：名字与 MCP 配置（请求头的值只能是 ${变量} 模板）
    config: McpConfig | None = None


class NeedEditIn(BaseModel):
    name: str = Field("", max_length=60)
    config: McpConfig
    purpose: str | None = Field(None, max_length=300)


class NeedConnectIn(BaseModel):
    values: dict[str, str] = Field(default_factory=dict)  # 模板里的变量；只进加密保管，不回显
    agent_ids: list[str] | None = None


class GrantIn(BaseModel):
    agent_id: str
    connection_id: str
    grant: Literal["ask", "always", "deny"]


class RefConnectorIn(BaseModel):
    connector_id: str = Field("", max_length=80)


class ConnectorCallIn(BaseModel):
    token: str
    tool: str = ""
    args: dict[str, Any] = Field(default_factory=dict)


class AgentPatch(BaseModel):
    profile_base: AgentProfile | None = None
    profile: AgentProfile | None = None
    name: str | None = Field(None, min_length=2, max_length=80)
    description: str | None = Field(None, min_length=2, max_length=DESCRIPTION_LIMIT)
    capabilities: list[str] | None = None
    authority: list[str] | None = None
    chat_enabled: bool | None = None
    model: ModelIn | None = None  # 显式传 null 表示改回默认模型（model / model_preset 都没给时不改）
    model_preset: str | None = Field(None, max_length=64)
    device_runtime: str | None = None   # 显式传 null 表示改回平台云侧
    harness: str | None = Field(None, max_length=40)
    workspace: str | None = Field(None, max_length=128)  # dsh 工作区 id；显式传 null 表示不再关联
    timeout_s: int | None = Field(None, ge=1)        # 显式传 null 表示改回不限制
    max_delegations: int | None = Field(None, ge=1)
    skills: list[str] | None = Field(None, max_length=50)       # 勾上的“我的技能”
    connections: list[str] | None = Field(None, max_length=50)  # 勾上的“我的连接器”
    subscriptions: list[str] | None = Field(None, max_length=30)  # 订阅的发布物（不变量 23）


class RemoteAgentIn(BaseModel):
    """添加外部平台上的 Agent（docs/remote-agents.md）：平台来自部署方目录，API Key 只进保管库。"""
    platform: str = Field(..., min_length=1, max_length=40)
    agent: str = Field(..., min_length=1, max_length=200)
    api_key: str = Field(..., min_length=1, max_length=4000)
    name: str = Field("", max_length=80)
    description: str = Field("", max_length=DESCRIPTION_LIMIT)
    authority: list[str] | None = None


class ApiKeyIn(BaseModel):
    api_key: str = Field(..., min_length=1, max_length=4000)


class MaintainersIn(BaseModel):
    emails: list[str] = Field(default_factory=list, max_length=20)


class PublicIn(BaseModel):
    """维护人申请设成公共（docs/public-agents.md）：写给管理员的说明、服务面要用的连接器（部署方目录 id）。"""
    note: str = Field("", max_length=1000)
    connectors: list[str] | None = Field(None, max_length=20)


class ReleaseIn(BaseModel):
    """主持人发布（docs/project-publishing.md）：技能包带技能，交付件带档案文件（可带一个插件视图）。读者按邮箱。"""
    name: str = Field(..., min_length=1, max_length=64)
    kind: str = Field(..., pattern="^(method|fact)$")
    title: str = Field(..., min_length=1, max_length=80)
    description: str = Field("", max_length=2000)
    skills: list[str] | None = Field(None, max_length=30)
    files: list[str] | None = Field(None, max_length=30)
    view: dict[str, str] | None = None
    readers: list[str] | None = Field(None, max_length=200)
    public: bool = False
    follow: bool = False


class ReleasePatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=80)
    description: str | None = Field(None, max_length=2000)
    skills: list[str] | None = Field(None, max_length=30)
    files: list[str] | None = Field(None, max_length=30)
    view: dict[str, str] | None = None
    readers: list[str] | None = Field(None, max_length=200)
    public: bool | None = None
    follow: bool | None = None


class SubscribeIn(BaseModel):
    agent_id: str
    on: bool = True


class FeedbackIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class ProposalApprove(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=80)
    description: str | None = Field(None, min_length=2, max_length=DESCRIPTION_LIMIT)
    capabilities: list[str] | None = Field(None, max_length=10)
    authority: list[str] | None = None
    model: ModelIn | None = None
    model_preset: str | None = Field(None, max_length=64)
    note: str = Field("", max_length=500)


class MemberIn(BaseModel):
    agent_id: str


class DeviceIn(BaseModel):
    name: str = Field("", max_length=80)


class EnrollAgentIn(BaseModel):
    """兑换时建好、绑到这台设备上的 Agent（字段同 AgentIn，设备由兑换决定）。"""
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(min_length=2, max_length=DESCRIPTION_LIMIT)
    capabilities: list[str] = Field(default_factory=list, max_length=10)
    authority: list[str] = Field(default_factory=list)
    chat_enabled: bool = True
    harness: str | None = Field(None, max_length=40)  # 设备上的哪个 harness；None = 设备默认
    workspace: str | None = Field(None, max_length=128)  # 设备上 dsh 的工作区 id（setup --agent-workspace 在本机查好的）
    timeout_s: int | None = Field(None, ge=1)
    max_delegations: int | None = Field(None, ge=1)


class PairIn(BaseModel):
    """连接器的配对申请（不需要登录）。字段只用于在批准页展示，超长截断。"""
    name: str = ""
    hostname: str = ""
    harnesses: list[str] = Field(default_factory=list, max_length=16)
    agent: EnrollAgentIn | None = None   # 批准时顺带建好的 Agent（一键创建）


class PairPollIn(BaseModel):
    device_code: str = Field("", max_length=200)


class EnrollIn(BaseModel):
    """签一条一次性配对令牌（docs/device-runtimes.md 第 2.8 节）。"""
    name: str = Field("", max_length=80)          # 设备名；空 = 用连接器报告的
    agent: EnrollAgentIn | None = None


class RedeemIn(BaseModel):
    """连接器凭一次性令牌换设备令牌（不需要登录）。"""
    code: str = Field("", max_length=200)
    name: str = ""
    hostname: str = ""
    harnesses: list[str] = Field(default_factory=list, max_length=16)
    agent: EnrollAgentIn | None = None   # 签令牌时没指定 Agent 时，用设备这边说的


class NoteIn(BaseModel):
    note: str = Field("", max_length=2000)


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field("", max_length=500)
    member_ids: list[str] = Field(default_factory=list)
    default_agent: str | None = Field(None, max_length=100)  # 项目会话的默认回答成员（member_ids 里的一个，id 或名字）


class ReviewIn(BaseModel):
    accept: bool
    feedback: str = Field("", max_length=2000)


class InviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=200)


class RespondIn(BaseModel):
    accept: bool


class BriefIn(BaseModel):
    text: str = Field("", max_length=4000)


class SuggestIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    reason: str = Field("", max_length=1000)


class DecisionRecordIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    reason: str = Field("", max_length=2000)
    supersedes: str | None = None


class RefIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    location: str = Field(min_length=1, max_length=500)
    note: str = Field("", max_length=500)


class AssignIn(BaseModel):
    project_id: str | None = None        # None = 移出项目


class FileIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)   # 可以带目录：设计/方案.md
    content: str = Field(max_length=FILE_LIMIT)


class FolderIn(BaseModel):
    path: str = Field(min_length=1, max_length=300)


class MoveIn(BaseModel):
    src: str = Field(min_length=1, max_length=300)
    dst: str = Field(min_length=1, max_length=300)


class AccessIn(BaseModel):
    """可见范围：都空 = 所有成员可见。"""
    roles: list[str] = Field(default_factory=list, max_length=20)
    agents: list[str] = Field(default_factory=list, max_length=50)


class FileAccessIn(AccessIn):
    path: str = Field(min_length=1, max_length=300)


class ProjectPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    description: str | None = Field(None, max_length=500)
    member_ids: list[str] | None = None
    default_agent: str | None = Field(None, max_length=100)  # 换项目会话的默认回答成员；显式传 null = 不设


class SessionIn(BaseModel):
    title: str = Field("", max_length=120)
    agent: str | None = Field(None, max_length=100)  # 没 @ 时默认回答的成员（项目里的 Agent）；不给 = 已在项目里的助理，或没有
    join: str | None = Field(None, max_length=100)   # 先把自己的助理带进项目（助理 id），它当默认成员


class SessionPatch(BaseModel):
    title: str | None = Field(None, max_length=120)
    archived: bool | None = None
    agent: str | None = Field(None, max_length=100)  # 换这个会话的默认回答成员（项目里的 Agent）；显式传 null = 不要默认成员


class AssistantIn(BaseModel):
    agent_id: str


class HeldIn(BaseModel):
    action: Literal["send", "grant", "rewrite"]


class DraftSendIn(BaseModel):
    text: str | None = Field(None, max_length=4000)  # 主人在确认卡上改过的文本；不写就照草稿发


class ImIn(BaseModel):
    kind: str = Field(..., max_length=32)
    title: str = Field("", max_length=60)
    values: dict[str, str] = Field(default_factory=dict)  # 驱动声明的字段；密钥只进保管库，不回显


class ImPatch(BaseModel):
    title: str | None = Field(None, max_length=60)
    enabled: bool | None = None
    values: dict[str, str] | None = None  # 只改填了的；密钥留空 = 沿用原来的


class ImBindingPatch(BaseModel):
    push: bool | None = None


class ScheduleIn(BaseModel):
    """新建一个个人定时（docs/scheduled-tasks.md）：cron / at / after_minutes 三选一。"""
    title: str = Field(max_length=60)
    instruction: str = Field(max_length=2000)
    cron: str = ""
    at: float | None = None
    after_minutes: int | None = None
    tz: str | None = Field(None, max_length=64)  # 不填用这个人的时区；空字符串 = 服务器时间
    end_at: float | None = None
    agent_id: str | None = None          # 执行的 Agent（自己的）；不填是自己的助理
    conversation: str = "new"            # 推送会话：new（新开一个，默认）| main（私聊主会话）| 和它的某个私聊会话 id


class TzIn(BaseModel):
    tz: str = Field(max_length=64)


class SchedulePatch(BaseModel):
    """只改给了的字段。"""
    enabled: bool | None = None
    title: str | None = Field(None, max_length=60)
    instruction: str | None = Field(None, max_length=2000)
    cron: str | None = None
    at: float | None = None
    after_minutes: int | None = None
    tz: str | None = Field(None, max_length=64)
    end_at: float | None = None
    agent_id: str | None = None
    conversation: str | None = None


class RoutineIn(ScheduleIn):
    """新建一个定时（docs/scheduled-tasks.md 11.1）：不给 project_id 是个人定时（同 ScheduleIn）；
    给了是项目定时：执行者 agent_id 与 role 二选一，recipients 是 "all"（默认）或参与者名单，
    conversation 是 new（新开一个定时会话，默认）| chat（群聊）| 一个项目会话 id。"""
    project_id: str | None = None
    role: str = ""
    recipients: str | list[str] | None = None


class RoutinePatch(SchedulePatch):
    role: str | None = None
    recipients: str | list[str] | None = None


class RoutineAgentIn(BaseModel):
    participate: bool


class ConversationIn(BaseModel):
    """打开对话：project_id → 这个项目的群聊；agent_id → 和它的私聊主会话（第一次打开时创建）；
    agent_id + new=true → 另开一个私聊会话（title 不给时先是“新会话”，发第一条消息后按内容起）。"""
    project_id: str | None = None
    agent_id: str | None = None
    title: str = Field("", max_length=120)
    new: bool = False


class AttachmentIn(BaseModel):
    """上传附件时拿到的说明；网络只认 sha 对应的已上传内容，大小以文件为准。"""
    sha: str = Field(min_length=64, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    mime: str = Field("", max_length=100)


class MessageIn(BaseModel):
    text: str = Field("", max_length=8000)  # 只有附件时可以为空
    mentions: list[str] = Field(default_factory=list, max_length=20)  # 显式 @ 的成员 id；文本里的 @名称 也会识别
    attachments: list[AttachmentIn] = Field(default_factory=list, max_length=ATTACHMENTS_PER_MESSAGE)

    @model_validator(mode="after")
    def not_empty(self) -> "MessageIn":
        if not self.text.strip() and not self.attachments:
            raise ValueError("消息不能为空")
        return self


class ResumeIn(BaseModel):
    agent_id: str | None = None  # 只续接这个席位；省略则续接所有中断的席位
    note: str = Field("", max_length=2000)


class PresetIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    label: str = Field("", max_length=80)
    provider: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=200)
    reasoning_effort: str | None = Field(None, max_length=40)
    description: str = Field("", max_length=300)
    context_window: int | None = Field(None, gt=0)
    max_tokens: int | None = Field(None, gt=0)
    image: bool = False


class ProviderIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field("", max_length=80)
    api: str = Field(min_length=1, max_length=40)
    base_url: str = Field(min_length=1, max_length=500)
    compat: dict[str, Any] | None = None  # dsh 的协议兼容开关，原样下发；形状由 model_catalog.parse_compat 查
    api_key: str | None = Field(None, max_length=4000)  # 只写：空 = 沿用已存的


class CatalogIn(BaseModel):
    """管理后台整份保存的模型目录；rev 是读到时的版本，文件期间被改过就拒绝。"""
    default: str | None = Field(None, max_length=64)
    models: list[PresetIn] = Field(default_factory=list, max_length=100)
    providers: list[ProviderIn] = Field(default_factory=list, max_length=50)
    rev: str = Field("", max_length=64)


class CredentialsIn(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class ResetCheckIn(BaseModel):
    token: str = Field(min_length=1, max_length=200)


class ResetIn(BaseModel):
    token: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class DecisionIn(BaseModel):
    allow: bool
    note: str = Field("", max_length=500)
    scope: Literal["once", "project"] = "once"   # 连接器的申请：只这一轮 / 这个项目里以后都可以


class ApprovalIn(BaseModel):
    token: str
    tool: str = ""
    reason: str = ""


class QuestionIn(BaseModel):
    token: str
    questions: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


class AnswerItemIn(BaseModel):
    id: str = Field(max_length=64)
    selected: list[str] = Field(default_factory=list, max_length=20)
    custom: str = Field("", max_length=4000)


class AnswerIn(BaseModel):
    answers: list[AnswerItemIn] = Field(default_factory=list, max_length=20)
    decline: bool = False                     # 不回答：提问的 Agent 拿到“没有得到回答”
    note: str = Field("", max_length=500)


class ToolCallIn(BaseModel):
    token: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


def current_user(request: Request) -> User:
    """登录用户；没登录 401。

    先认 Matrix 自己的登录 cookie；没有时认外部系统的后端转来的用户凭据（`Authorization: Bearer`，login.json 里
    打开了 api_auth 的入口经登录驱动向身份系统核实），这次请求就等同那个用户本人（docs/login-driver-authoring.md 第八节）。"""
    user = auth.user_of(request.app.state.network.store, request.cookies.get(auth.COOKIE))
    if user is None:
        user = _api_caller(request)
    if user is None:
        raise HTTPException(401, "请先登录")
    return user


def _api_caller(request: Request) -> User | None:
    """外部系统带着用户凭据的请求 → 那个用户；没带凭据返回 None。只认请求头：浏览器不会自己带上它，
    同一主域名下别的页面伪造不了（所以不直接读浏览器带来的共享 cookie）。管理后台不认这种凭据。"""
    if request.headers.get("x-matrix-key") is not None:
        return _key_caller(request)
    head = request.headers.get("authorization", "")
    if not head[:7].lower() == "bearer ":
        return None
    logins: LoginService = request.app.state.login
    if not logins.api_auth_enabled():
        raise HTTPException(401, "这里没有开放用公司账号的凭据调用接口")
    route = getattr(request.scope.get("route"), "path", "") or request.url.path
    if route.startswith("/api/admin"):
        raise HTTPException(403, "管理后台只能在网页上登录后使用")
    network = request.app.state.network
    try:
        p, ident = logins.verify(head[7:], request.headers.get("x-matrix-login") or None)
        user, created = auth.sso_user(network.store, p.id, ident.subject, ident.email, auto_create=p.auto_create,
                                      link_by_email=p.link_by_email, allow_domains=p.allow_domains)
    except (LoginError, auth.AuthError) as e:
        raise HTTPException(401, f"凭据没有通过核实：{e}") from e
    if created:
        network.ensure_assistant(user.id)  # 和公司账号登录一样：第一次来就有账号和助理
    return user


def _key_caller(request: Request) -> User:
    """业务系统的后端凭共享密钥替一个用户调接口（login.json 的 api_keys，临时方案）：`X-Matrix-Key` 对上了，
    就信 `X-Matrix-User` 说的是谁（公司里唯一、不会变的 user_id），按 bind_as 下的绑定对到 Matrix 用户；
    第一次来的人要带 `X-Matrix-User-Email` 建账号。管理后台不认。"""
    logins: LoginService = request.app.state.login
    k = logins.api_key(request.headers.get("x-matrix-key", ""))
    if k is None:
        raise HTTPException(401, "密钥不对，或这里没有开放用密钥调用接口")
    route = getattr(request.scope.get("route"), "path", "") or request.url.path
    if route.startswith("/api/admin"):
        raise HTTPException(403, "管理后台只能在网页上登录后使用")
    subject = request.headers.get("x-matrix-user", "").strip()
    if not subject:
        raise HTTPException(401, "请求头 X-Matrix-User 要写明是哪个用户（他在身份系统里的标识）")
    if len(subject) > 200:   # 标识会存进状态里：不收离谱的长度
        raise HTTPException(401, "请求头 X-Matrix-User 太长（最多 200 个字符）")
    network = request.app.state.network
    try:
        user, created = auth.sso_user(network.store, k.bind_as, subject, request.headers.get("x-matrix-user-email", ""),
                                      auto_create=k.auto_create, link_by_email=k.link_by_email,
                                      allow_domains=k.allow_domains)
    except auth.AuthError as e:
        raise HTTPException(401, f"认不出这个用户：{e}") from e
    if created:
        network.ensure_assistant(user.id)
    return user


# 模块级定义：文件开头的 `from __future__ import annotations` 让注解变成字符串，FastAPI 要在模块作用域解析它
Me = Annotated[User, Depends(current_user)]


async def skill_package(request: Request) -> list[tuple[str, bytes]]:
    """技能包：请求体是 zip（application/zip），或上传文件夹时的 JSON `{files: [{path, data(base64)}]}`。"""
    import base64
    from .models import SKILL_LIMIT
    cap = SKILL_LIMIT * 2  # base64 膨胀
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > cap:
            raise HTTPException(413, f"上传的技能超过 {SKILL_LIMIT // 1_000_000} MB")
    from .skills import SkillError, unzip
    try:
        if "json" in request.headers.get("content-type", ""):
            files = json.loads(bytes(buf)).get("files") or []
            return [(str(f["path"]), base64.b64decode(f["data"], validate=True)) for f in files[:500]]
        return unzip(bytes(buf))
    except (SkillError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise HTTPException(400, str(e) or "上传的技能格式不对") from e


async def plugin_package(request: Request, limit: int | None = None) -> list[tuple[str, bytes]]:
    """插件包（模板同样）：请求体是 zip，或上传文件夹时的 JSON `{files: [{path, data(base64)}]}`。"""
    import base64
    from .models import PLUGIN_FILES, PLUGIN_LIMIT
    from .plugins import PluginError, unzip
    files_max = 1000 if limit else PLUGIN_FILES
    PLUGIN_LIMIT = limit or PLUGIN_LIMIT  # noqa: N806
    cap = PLUGIN_LIMIT * 2  # base64 膨胀
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > cap:
            raise HTTPException(413, f"插件包超过 {PLUGIN_LIMIT // 1_000_000} MB")
    try:
        if "json" in request.headers.get("content-type", ""):
            files = json.loads(bytes(buf)).get("files") or []
            return [(str(f["path"]), base64.b64decode(f["data"], validate=True)) for f in files[:files_max + 1]]
        return unzip(bytes(buf), PLUGIN_LIMIT, files_max)
    except (PluginError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise HTTPException(400, str(e) or "插件包格式不对") from e


# 插件页面的响应头（不变量 20）：直接打开也在沙箱里（不透明来源、没有登录 cookie），不能联网、不能被别的站点嵌入，
# 不带 Referer（地址里有帧令牌）。
PLUGIN_FRAME_HEADERS = {
    "Content-Security-Policy": ("sandbox allow-scripts allow-forms; default-src 'none'; script-src 'self' 'unsafe-inline'; "
                                "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; "
                                "connect-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'; "
                                "frame-ancestors 'self'"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def create_app(network: Network, im: ImBridge | None = None, login: LoginService | None = None) -> FastAPI:
    """im：IM 桥。不传时建一个不连 IM 的（测试与只看 REST 的场合）；服务进程里由 main() 建好并 start()。
    login：公司账号登录（部署方的 login.json）。不传时读 `<data>/login.json`，没有这个文件就只有邮箱密码。"""
    im = im or ImBridge(network)
    logins = login or LoginService(network.store.root / "login.json")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        im.stop()
        # 事件流阻塞在线程里等事件，uvicorn 取消不了线程：不主动唤醒，进程会卡在关闭阶段，
        # 浏览器那头的连接也一直不断，EventSource 就不会触发重连。
        network.bus.close()
        network.services.stop_all()  # 插件服务进程随服务一起退出（不变量 24）

    app = FastAPI(title="Matrix", lifespan=lifespan)
    app.mount("/static", NoCacheStaticFiles(directory=STATIC), name="static")
    store = network.store

    @app.exception_handler(NetworkError)
    async def _net_err(_: Request, e: NetworkError) -> JSONResponse:
        msg = str(e)
        if isinstance(e, NeedsConfirm):  # 安装前要主持人确认的事：一条条给界面，确认时带回 digest
            return JSONResponse({"detail": msg, "confirm": e.items, "digest": e.digest}, status_code=409)
        return JSONResponse({"detail": msg}, status_code=404 if msg.startswith("unknown ") else 409)

    @app.exception_handler(auth.AuthError)
    async def _auth_err(_: Request, e: auth.AuthError) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=400)

    app.state.network = network
    app.state.im = im
    app.state.login = logins

    # 对外只经 HTTPS 的反向代理时，部署方设 MATRIX_COOKIE_SECURE=on：cookie 带 Secure，浏览器不会经明文 HTTP 发它
    secure_cookie = (compat.env("COOKIE_SECURE") or "").strip().lower() in ("1", "on", "true", "yes")

    def set_cookie(resp: Response, token: str) -> None:
        resp.set_cookie(auth.COOKIE, token, httponly=True, samesite="lax", max_age=auth.SESSION_MAX_S, path="/",
                        secure=secure_cookie)

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/about")
    def about() -> FileResponse:
        """产品简介页：静态内容，不需要登录。"""
        return FileResponse(STATIC / "about.html")

    @app.get("/admin")
    def admin_page() -> FileResponse:
        """管理后台页面：页面本身是静态的，数据经 /api/admin/*，只给管理员。"""
        return FileResponse(STATIC / "admin.html")

    @app.get("/api/info")
    def info() -> dict:
        return {"runtime": network.runtime.name, "limits": network.limits.__dict__,
                "default_model": getattr(network.runtime, "default_model", lambda: None)(),
                "has_users": bool(store.users), "has_unclaimed": not store.users and bool(store.agents),
                "harnesses": HARNESSES, "attachment_limit": ATTACHMENT_LIMIT, "login": logins.public()}

    # ---- 用户与登录 ----
    @app.post("/api/auth/register")
    def register(body: CredentialsIn, response: Response) -> dict:
        if not logins.password_login:
            raise auth.AuthError("这里用公司账号登录，不能用邮箱注册")
        user, token, first = auth.register(store, body.email, body.password)
        set_cookie(response, token)
        claimed = first and bool(store.agents)
        network.ensure_assistant(user.id)  # 注册即有助理（认领了旧数据、已有 Agent 的不补建）
        return {**store.users[user.id].public(), "claimed_existing": claimed}

    @app.post("/api/auth/login")
    def login(body: CredentialsIn, response: Response) -> dict:
        user, token = auth.login(store, body.email, body.password)
        # 部署方关了邮箱密码时，只留管理员（应急）
        if not logins.password_login and not network.is_admin(user.id):
            auth.logout(store, token)
            raise auth.AuthError("这里用公司账号登录")
        set_cookie(response, token)
        return user.public()

    # 公司账号登录（docs/login-driver-authoring.md）：发起时跳去身份系统，回调时由登录驱动认人，再发 Matrix 自己的登录 cookie。
    # 两个都是浏览器直接打开的地址，出错时带着原因回到登录页（原因在 # 后面，不进服务器日志）
    def sso_failed(why: str) -> RedirectResponse:
        resp = RedirectResponse("/#login_error=" + quote(why[:300], safe=""), status_code=303)
        resp.delete_cookie(FLOW_COOKIE, path="/api/auth/sso")
        return resp

    @app.get("/api/auth/sso/{provider}/start")
    def sso_start(provider: str, request: Request) -> RedirectResponse:
        try:
            url, key = logins.begin(provider, str(request.base_url))
        except LoginError as e:
            return sso_failed(str(e))
        resp = RedirectResponse(url, status_code=303)
        # 只在回调时带回来；Lax：从身份系统跳回来（顶层导航、GET）时浏览器会带上
        resp.set_cookie(FLOW_COOKIE, key, httponly=True, samesite="lax", max_age=FLOW_TTL_S, path="/api/auth/sso",
                        secure=request.url.scheme == "https")
        return resp

    @app.get("/api/auth/sso/{provider}/callback")
    def sso_callback(provider: str, request: Request) -> RedirectResponse:
        try:
            p, ident = logins.complete(provider, request.cookies.get(FLOW_COOKIE), dict(request.query_params))
            user, token, _ = auth.sso_login(store, p.id, ident.subject, ident.email, auto_create=p.auto_create,
                                            link_by_email=p.link_by_email, allow_domains=p.allow_domains)
        except (LoginError, auth.AuthError) as e:
            return sso_failed(str(e))
        network.ensure_assistant(user.id)  # 和注册一样：进来就有助理
        resp = RedirectResponse("/", status_code=303)
        resp.delete_cookie(FLOW_COOKIE, path="/api/auth/sso")
        set_cookie(resp, token)
        return resp

    # 重置密码：令牌在链接的 # 后面（不进服务器日志与 Referer），页面用 POST 交上来
    @app.post("/api/auth/reset/check")
    def reset_check(body: ResetCheckIn) -> dict:
        return {"email": auth.reset_info(store, body.token)}

    @app.post("/api/auth/reset")
    def reset(body: ResetIn, response: Response) -> dict:
        user, token = auth.reset_password(store, body.token, body.password)
        set_cookie(response, token)
        return user.public()

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response) -> dict:
        auth.logout(store, request.cookies.get(auth.COOKIE))
        response.delete_cookie(auth.COOKIE, path="/")
        return {"ok": True}

    @app.put("/api/me/tz")
    def set_my_tz(body: TzIn, user: Me) -> dict:
        """前端报上浏览器的时区：定时任务的默认时区（注册时的早报一并改过来）。"""
        return network.set_user_tz(user.id, body.tz)

    @app.get("/api/me")
    def whoami(user: Me) -> dict:
        network.ensure_assistant(user.id)  # 有了这个功能之前注册、还没有 Agent 的人：补一个助理
        own = [a for a in store.agents.values() if a.owner_id == user.id]
        home = network.home_of(user.id)
        return {**store.users[user.id].public(), "agent_count": len(own), "home_id": home.id if home else None,
                "admin": network.is_admin(user.id)}

    # ---- 管理后台（只看用量，不看内容；不是管理员按不存在处理） ----
    @app.get("/api/admin/usage")
    def admin_usage(user: Me, days: int = Query(30, ge=1, le=90)) -> dict:
        return network.admin_usage(user.id, days)

    @app.get("/api/admin/storage")
    def admin_storage(user: Me) -> dict:
        """存储的指标（只有数字，不含内容）：每次保存的耗时、等锁的时间、状态有多大。"""
        if not network.is_admin(user.id):
            raise HTTPException(404, "unknown admin")
        with network.store.lock:
            usage = network.storage_usage()
        top = sorted(usage["by_user"].items(), key=lambda x: -x[1])[:20]
        files = {"backend": network.blobs.describe() if network.blobs else "legacy（每个对话一个目录）",
                 "attachments": usage["files"], "bytes": usage["total"],
                 "top_users": [{"email": store.users[u].email if u in store.users else u, "bytes": b} for u, b in top]}
        return {**network.store.metrics(), "files": files}

    @app.get("/metrics")
    def prometheus_metrics(request: Request) -> PlainTextResponse:
        """Prometheus 格式的同一组指标。管理员登录可看；抓取程序用部署方设的 MATRIX_METRICS_TOKEN（Bearer）。
        两样都没有时按不存在处理。"""
        want = compat.env("METRICS_TOKEN")
        got = request.headers.get("authorization", "")
        ok = bool(want) and secrets.compare_digest(got.encode(), f"Bearer {want}".encode())
        if not ok:
            u = auth.user_of(store, request.cookies.get(auth.COOKIE))
            ok = u is not None and network.is_admin(u.id)
        if not ok:
            raise HTTPException(404, "Not Found")
        return PlainTextResponse(prometheus_text(network.store.metrics()), media_type="text/plain; version=0.0.4")

    @app.post("/api/admin/users/{user_id}/reset")
    def admin_reset_password(user_id: str, user: Me) -> dict:
        """给忘了密码的人发一条一次性重置链接：令牌只在这里返回一次，管理员把链接转给本人。"""
        if not network.is_admin(user.id):
            raise HTTPException(404, "unknown admin")
        if user_id not in store.users:
            raise HTTPException(404, "unknown user")
        token, expires_at = auth.issue_reset(store, user_id, by=user.id)
        return {"token": token, "path": f"/#reset={token}", "expires_at": expires_at}

    @app.get("/api/admin/models")
    def admin_models(user: Me) -> dict:
        return network.admin_models(user.id)

    @app.put("/api/admin/models")
    def admin_save_models(body: CatalogIn, user: Me) -> dict:
        data = {"default": body.default or None, "models": [m.model_dump() for m in body.models],
                "providers": [p.model_dump(exclude={"api_key"}) for p in body.providers]}
        keys = {p.id.strip(): p.api_key.strip() for p in body.providers if p.api_key and p.api_key.strip()}
        try:
            return network.admin_save_models(user.id, data, body.rev, keys)
        except CatalogConflict as e:
            raise HTTPException(409, str(e)) from e

    @app.get("/api/network")
    def snapshot(user: Me) -> dict:
        return network.snapshot(user.id)

    @app.get("/api/board")
    def board(user: Me) -> dict:
        return network.board(user.id)

    # ---- Agent ----
    @app.post("/api/agents")
    def create_agent(body: AgentIn, user: Me) -> dict:
        a = network.create_agent(**body.model_dump(), actor=user.id)
        return network.agent_view(a, user.id)

    async def read_agent_package(request: Request):
        import zipfile
        import zlib
        from . import agent_package

        buf = bytearray()
        async for chunk in request.stream():
            buf.extend(chunk)
            if len(buf) > agent_package.LIMIT * 2:
                raise HTTPException(413, "Agent 包过大")
        try:
            payload, files, manifest = await run_in_threadpool(
                agent_package.unpack, bytes(buf), "json" in request.headers.get("content-type", ""))
            draft = agent_package.definition(files, manifest["root"])
            draft["profile"] = AgentProfile(**draft["profile"]).model_dump()
            if not all(isinstance(draft[k], str) for k in ("name", "description")) or not (
                isinstance(draft["capabilities"], list) and all(isinstance(v, str) for v in draft["capabilities"])
            ):
                raise ValueError
            return payload, files, manifest, draft
        except agent_package.AmbiguousRoot as exc:
            raise HTTPException(400, "找到多个 Agent 定义目录，请只选择其中一个目录再导入。") from exc
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, zipfile.BadZipFile,
                RuntimeError, EOFError, zlib.error) as exc:
            raise HTTPException(400, "请检查路径、重复文件、ZIP 格式及顶层定义的 UTF-8 编码。最多 1000 个文件、20 MB。") from exc

    @app.post("/api/agents/upload")
    async def preview_agent(request: Request, user: Me) -> dict:
        _, _, manifest, draft = await read_agent_package(request)
        return {**draft, "manifest": manifest}

    @app.post("/api/agents/import")
    async def import_agent(request: Request, user: Me) -> dict:
        payload, files, _, draft = await read_agent_package(request)
        try:
            body = AgentIn.model_validate(payload.get("agent"))
            if "selected" not in payload and "profile" not in body.model_fields_set:
                body.profile = AgentProfile.model_validate(draft["profile"])
        except ValueError as exc:
            raise HTTPException(422, "请检查名称、描述、能力和工作规则的格式或长度") from exc
        if body.device_runtime:
            raise HTTPException(400, "文件导入仅支持云端 Agent，请选择云端运行")
        if "selected" in payload:
            # 选择式导入的规则和初始记忆取自表单，未勾选的源文件不能落入私有目录。
            from .agent_package import attachments
            selected = payload["selected"]
            allowed = {k for k in attachments(files) if k.lower() != "memory.md"}
            if not isinstance(selected, list) or not all(isinstance(k, str) and k in allowed for k in selected):
                raise HTTPException(422, "请选择包内可导入的附带文件")
            files = {k: files[k] for k in selected}
            if payload.get("memory"):
                files["MEMORY.md"] = payload["memory"].encode()
        a = await run_in_threadpool(network.create_agent, **body.model_dump(), actor=user.id, initial_files=files)
        return network.agent_view(a, user.id)

    @app.post("/api/agents/{agent_id}/upload")
    async def preview_existing_agent(agent_id: str, request: Request, user: Me) -> dict:
        _, files, manifest, draft = await read_agent_package(request)
        manifest["conflicts"] = await run_in_threadpool(network.import_agent_files, agent_id, user.id, files)
        return {**draft, "manifest": manifest}

    @app.post("/api/agents/{agent_id}/import")
    async def import_existing_agent(agent_id: str, request: Request, user: Me) -> dict:
        from .agent_package import attachments
        payload, files, _, _ = await read_agent_package(request)
        selected, overwrite = payload.get("selected", []), payload.get("overwrite", [])
        patch = payload.get("patch", {})
        try:
            if (not isinstance(patch, dict) or patch.keys() - {"name", "description", "capabilities", "profile"}
                    or not all(isinstance(v, list) and all(isinstance(k, str) for k in v)
                               for v in (selected, overwrite))
                    or set(overwrite) - set(selected) or set(selected) - attachments(files).keys()):
                raise ValueError
            fields = AgentPatch.model_validate(patch).model_dump(exclude_unset=True, exclude_none=True)
            if not selected and not fields:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(422, "请检查选中的文件、名称和规则，至少选择一项") from exc
        a = await run_in_threadpool(network.import_agent_files, agent_id, user.id,
                                    {k: files[k] for k in selected}, fields, overwrite)
        return network.agent_view(a, user.id)

    @app.get("/api/agents/{agent_id}/files")
    def agent_files(agent_id: str, user: Me, source: str = "", path: str = "") -> JSONResponse:
        return JSONResponse(network.agent_files(agent_id, user.id, source, path),
                            headers={"Cache-Control": "private, no-store"})

    @app.put("/api/agents/{agent_id}/files")
    def edit_agent_file(agent_id: str, body: AgentFileEdit, user: Me) -> dict:
        a = network.edit_agent_file(agent_id, user.id, **body.model_dump())
        return network.agent_view(a, user.id)

    @app.get("/api/agents/{agent_id}/export")
    def export_agent(agent_id: str, user: Me) -> Response:
        data = network.export_agent(agent_id, user.id)
        return Response(data, media_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="matrix-agent.zip"', "Cache-Control": "no-store"})

    @app.patch("/api/agents/{agent_id}")
    def update_agent(agent_id: str, body: AgentPatch, user: Me) -> dict:
        a = network.update_agent(agent_id, actor=user.id, **body.model_dump(exclude_unset=True))
        return network.agent_view(a, user.id)

    @app.get("/api/models")
    def models(user: Me) -> dict:
        """云侧预置模型目录（部署方维护 models.json，改了就生效）；active=False 时云侧照旧自由填写。"""
        return {**network.models.public(),
                "runtime_default": getattr(network.runtime, "default_model", lambda: None)()}

    @app.delete("/api/agents/{agent_id}")
    def delete_agent(agent_id: str, user: Me) -> dict:
        network.delete_agent(agent_id, actor=user.id)
        return {"ok": True}

    @app.get("/api/agents/{agent_id}/ledger")
    def agent_ledger(agent_id: str, user: Me) -> list[dict]:
        network.visible_agent(agent_id, user.id)  # 只有所有者 / 维护人；公共 Agent 的服务面只给用量（不变量 27）
        return network.ledger(agent_id)

    # ---- 外部平台 Agent（docs/remote-agents.md，不变量 28） ----
    @app.get("/api/agent-platforms")
    def agent_platforms(user: Me) -> list[dict]:
        return network.platform_catalog()

    @app.post("/api/remote-agents")
    def add_remote_agent(body: RemoteAgentIn, user: Me) -> dict:
        a = network.add_remote_agent(**body.model_dump(), actor=user.id)
        return network.agent_view(a, user.id)

    @app.put("/api/agents/{agent_id}/remote/api-key")
    def set_remote_api_key(agent_id: str, body: ApiKeyIn, user: Me) -> dict:
        return network.agent_view(network.set_remote_api_key(agent_id, body.api_key, actor=user.id), user.id)

    @app.post("/api/agents/{agent_id}/remote/key")
    def issue_remote_key(agent_id: str, user: Me) -> dict:
        return network.issue_remote_key(agent_id, actor=user.id)  # 只在这里返回一次

    @app.post("/mcp/remote")
    async def remote_mcp(request: Request) -> Response:
        """外部平台回调 Matrix 的 MCP（Agent 级配置）：凭 Matrix 签的密钥 + 平台会话 id，不走登录（不变量 28）。"""
        auth_header = request.headers.get("authorization", "")
        key = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        try:
            msg = await request.json()
        except ValueError:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "不是 JSON"}}, 400)
        if not isinstance(msg, dict):
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "一次一条请求"}}, 400)
        sessions = [request.headers.get(h, "") for h in network.remote_session_headers()]
        sid = next((x for x in sessions if x), "")
        try:
            out = await asyncio.to_thread(network.remote_mcp, key, sid, msg)  # 可能要等流里报出会话 id
        except NetworkError:
            return JSONResponse({"detail": "unknown key"}, status_code=401)
        if out is None:
            return Response(status_code=202)
        return JSONResponse(out)

    @app.post("/mcp/remote/files")
    async def remote_stage_file(request: Request, name: str = Query("", max_length=200)) -> JSONResponse:
        """外部平台 Agent 暂存要发的文件：请求体就是文件内容（类型取 Content-Type），返回 file_id，同一轮里
        send_file(file_id=…) 发给对话里的人。认证同 /mcp/remote（不变量 28）：先认密钥与这一轮，再收请求体。"""
        auth_header = request.headers.get("authorization", "")
        key = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        sid = next((x for x in (request.headers.get(h, "") for h in network.remote_session_headers()) if x), "")
        try:
            ctx = await asyncio.to_thread(network.remote_staging_round, key, sid)  # 可能要等流里报出会话 id
            too_big = StagingRefused(f"文件超过上限 {ATTACHMENT_LIMIT // 1_000_000} MB", 413)
            declared = request.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > ATTACHMENT_LIMIT:
                raise too_big
            buf = bytearray()
            async for chunk in request.stream():
                buf += chunk
                if len(buf) > ATTACHMENT_LIMIT:
                    raise too_big
            out = await run_in_threadpool(network.stage_remote_file, ctx, name, bytes(buf),
                                          request.headers.get("content-type", ""))
        except StagingRefused as e:
            return JSONResponse({"detail": str(e)}, status_code=e.status)
        return JSONResponse(out)

    @app.get("/mcp/remote/files/{sha}")
    async def remote_fetch_file(sha: str, request: Request) -> Response:
        """外部平台 Agent 取这一轮拿得到的文件（对话附件、委托方转交的、它委托出去已交付的）。认证同 /mcp/remote（不变量 28）。"""
        auth_header = request.headers.get("authorization", "")
        key = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        sid = next((x for x in (request.headers.get(h, "") for h in network.remote_session_headers()) if x), "")
        try:
            f, meta = await asyncio.to_thread(network.remote_file, key, sid, sha)
        except StagingRefused as e:
            return JSONResponse({"detail": str(e)}, status_code=e.status)
        return FileResponse(f, media_type=meta["mime"], filename=meta["name"], content_disposition_type="attachment",
                            headers={"X-Content-Type-Options": "nosniff", "X-File-Sha256": meta["sha"]})

    @app.get("/mcp/remote/links/{token}")
    async def remote_link_file(token: str) -> Response:
        """短期下载链接（docs/files-across-platforms.md）：Matrix 随对话请求或经 export_file 交给平台的，令牌就是凭证，
        只在签它的那一轮里有效，只能取那一个文件。平台带不了请求头时用。"""
        try:
            f, meta = await asyncio.to_thread(network.link_file, token)
        except StagingRefused as e:
            return JSONResponse({"detail": str(e)}, status_code=e.status)
        return FileResponse(f, media_type=meta.get("mime") or "application/octet-stream", filename=meta["name"],
                            content_disposition_type="attachment",
                            headers={"X-Content-Type-Options": "nosniff", "X-File-Sha256": meta["sha"],
                                     "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    mcp_sse.install(app, network)  # 同一个地址的旧版传输（HTTP+SSE）：GET 开流，消息发到流里给的地址

    # ---- 公共 Agent（docs/public-agents.md，不变量 27） ----
    @app.get("/api/public-agents")
    def public_agents(user: Me) -> list[dict]:
        return network.public_agents(user.id)

    @app.put("/api/agents/{agent_id}/maintainers")
    def set_maintainers(agent_id: str, body: MaintainersIn, user: Me) -> dict:
        return network.agent_view(network.set_maintainers(agent_id, body.emails, actor=user.id), user.id)

    @app.post("/api/agents/{agent_id}/public")
    def request_public(agent_id: str, body: PublicIn, user: Me) -> dict:
        a = network.request_public(agent_id, body.note, body.connectors, actor=user.id)
        return network.agent_view(a, user.id)

    @app.delete("/api/agents/{agent_id}/public")
    def withdraw_public(agent_id: str, user: Me) -> dict:
        return network.agent_view(network.withdraw_public(agent_id, actor=user.id), user.id)

    @app.get("/api/agents/{agent_id}/public/usage")
    def public_usage(agent_id: str, user: Me, days: int = Query(30, ge=1, le=90)) -> dict:
        return network.public_usage(agent_id, days, actor=user.id)

    @app.get("/api/admin/public-agents")
    def admin_public_agents(user: Me) -> list[dict]:
        return network.public_requests(user.id)

    @app.post("/api/admin/public-agents/{agent_id}/approve")
    def admin_approve_public(agent_id: str, user: Me) -> list[dict]:
        network.review_public(agent_id, True, actor=user.id)
        return network.public_requests(user.id)

    @app.post("/api/admin/public-agents/{agent_id}/reject")
    def admin_reject_public(agent_id: str, user: Me) -> list[dict]:
        network.review_public(agent_id, False, actor=user.id)
        return network.public_requests(user.id)

    # ---- 项目 ----
    @app.post("/api/projects")
    def create_project(body: ProjectIn, user: Me) -> dict:
        return network.create_project(**body.model_dump(), actor=user.id).to_dict()

    @app.patch("/api/projects/{project_id}")
    def update_project(project_id: str, body: ProjectPatch, user: Me) -> dict:
        return network.update_project(project_id, actor=user.id, **body.model_dump(exclude_unset=True)).to_dict()

    @app.post("/api/projects/{project_id}/members")
    def add_member(project_id: str, body: MemberIn, user: Me) -> dict:
        return network.add_member(project_id, body.agent_id, actor=user.id).to_dict()

    @app.delete("/api/projects/{project_id}/members/{agent_id}")
    def remove_member(project_id: str, agent_id: str, user: Me) -> dict:
        return network.remove_member(project_id, agent_id, actor=user.id).to_dict()

    @app.delete("/api/projects/{project_id}")
    def delete_project(project_id: str, user: Me) -> dict:
        network.delete_project(project_id, actor=user.id)
        return {"ok": True}

    @app.get("/api/projects/{project_id}")
    def project_detail(project_id: str, user: Me) -> dict:
        return network.project_detail(project_id, actor=user.id)

    # ---- 联合项目：邀请 → 接受；退出、移出；私有目录挂载 ----
    @app.post("/api/projects/{project_id}/invitations")
    def invite(project_id: str, body: InviteIn, user: Me) -> dict:
        return network.project_detail(network.invite(project_id, body.email, actor=user.id).id, actor=user.id)

    @app.post("/api/projects/{project_id}/invitation")
    def respond(project_id: str, body: RespondIn, user: Me) -> dict:
        g = network.respond_invitation(project_id, body.accept, actor=user.id)
        return network.project_detail(g.id, actor=user.id) if g else {"ok": True}

    @app.post("/api/projects/{project_id}/leave")
    def leave(project_id: str, user: Me) -> dict:
        network.leave_project(project_id, actor=user.id)
        return {"ok": True}

    @app.delete("/api/projects/{project_id}/participants/{user_id}")
    def remove_participant(project_id: str, user_id: str, user: Me) -> dict:
        network.remove_participant(project_id, user_id, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    # ---- 项目档案 ----
    @app.put("/api/projects/{project_id}/brief")
    def set_brief(project_id: str, body: BriefIn, user: Me) -> dict:
        network.set_brief(project_id, body.text, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/brief/confirm")
    def confirm_brief(project_id: str, user: Me) -> dict:
        network.confirm_brief(project_id, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/suggestions")
    def suggest(project_id: str, body: SuggestIn, user: Me) -> dict:
        network.suggest_brief(project_id, body.text, body.reason, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/suggestions/{suggestion_id}")
    def decide_suggestion(project_id: str, suggestion_id: str, body: RespondIn, user: Me) -> dict:
        network.decide_suggestion(project_id, suggestion_id, body.accept, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/decisions")
    def record_decision(project_id: str, body: DecisionRecordIn, user: Me) -> dict:
        network.record_decision(project_id, body.text, body.reason, body.supersedes, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.delete("/api/projects/{project_id}/decisions/{decision_id}")
    def revoke_decision(project_id: str, decision_id: str, user: Me) -> dict:
        network.revoke_decision(project_id, decision_id, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/refs")
    def add_ref(project_id: str, body: RefIn, user: Me) -> dict:
        ref = network.add_ref(project_id, body.name, body.location, body.note, actor=user.id)
        return {"ref": asdict(ref)}

    @app.delete("/api/projects/{project_id}/refs/{ref_id}")
    def remove_ref(project_id: str, ref_id: str, user: Me) -> dict:
        network.remove_ref(project_id, ref_id, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/files")
    async def publish_file(project_id: str, request: Request, user: Me,
                           name: str | None = Query(None, min_length=1, max_length=300)) -> dict:
        """上传一份资料，任何类型。请求体就是文件内容（不用 multipart，同附件上传），名字在 `?name=`（可以带目录）；
        也收 JSON `{name, content}`（文本内容，给脚本用）。超过 FILE_LIMIT 413。"""
        await run_in_threadpool(network.visible_project, project_id, user.id)  # 先查可见性，不收看不到的项目的内容
        too_big = HTTPException(413, f"文件超过上限 {FILE_LIMIT // 1_000_000} MB")
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > FILE_LIMIT * (2 if name is None else 1):
            raise too_big
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            if len(buf) > FILE_LIMIT * (2 if name is None else 1):  # JSON 里的文本会有转义，留些余量，真正的上限在 publish_file
                raise too_big
        if name is None:
            try:
                body = FileIn.model_validate_json(bytes(buf))
            except ValueError as e:
                raise HTTPException(422, "要么在 ?name= 给文件名、请求体是文件内容，要么发 JSON {name, content}") from e
            name, data = body.name, body.content.encode("utf-8")
        else:
            data = bytes(buf)
        await run_in_threadpool(network.publish_file, project_id, name, data, user.id)
        return await run_in_threadpool(network.project_detail, project_id, user.id)

    @app.post("/api/projects/{project_id}/folders")
    def create_folder(project_id: str, body: FolderIn, user: Me) -> dict:
        network.create_folder(project_id, body.path, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/moves")
    def move_file(project_id: str, body: MoveIn, user: Me) -> dict:
        network.move_file(project_id, body.src, body.dst, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.put("/api/projects/{project_id}/file-access")
    def set_file_access(project_id: str, body: FileAccessIn, user: Me) -> dict:
        network.set_file_access(project_id, body.path, {"roles": body.roles, "agents": body.agents}, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.get("/api/projects/{project_id}/files/{name:path}")
    def read_file(project_id: str, name: str, user: Me) -> FileResponse:
        path = network.project_file(project_id, name, actor=user.id)
        # 一律当作附件下载，不在本站点内渲染（文件可能来自其他参与方或 Agent）
        return FileResponse(path, filename=path.name, content_disposition_type="attachment",
                            headers={"X-Content-Type-Options": "nosniff"})

    @app.delete("/api/projects/{project_id}/files/{name:path}")
    def delete_file(project_id: str, name: str, user: Me) -> dict:
        network.delete_file(project_id, name, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    # ---- 项目技能（项目档案的一部分）与项目的连接器面板（项目不持有凭证） ----
    @app.get("/api/projects/{project_id}/skills/{name}")
    def project_skill(project_id: str, name: str, user: Me) -> dict:
        return network.project_skill(project_id, name, actor=user.id)

    @app.put("/api/projects/{project_id}/skills")
    def save_project_skill(project_id: str, body: SkillIn, user: Me) -> dict:
        network.save_project_skill(project_id, body.name, body.description, body.body, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/skills/upload")
    async def upload_project_skill(project_id: str, request: Request, user: Me) -> dict:
        await run_in_threadpool(network.hosted_project, project_id, user.id)  # 先查权限，不收无权者的内容
        entries = await skill_package(request)
        return await run_in_threadpool(network.upload_project_skill, project_id, entries, user.id)

    @app.post("/api/projects/{project_id}/skills/{name}/files")
    def add_project_skill_file(project_id: str, name: str, body: SkillFileIn, user: Me) -> dict:
        return network.add_project_skill_file(project_id, name, body.path, body.content.encode(), actor=user.id)

    @app.put("/api/projects/{project_id}/skills/{name}/access")
    def set_skill_access(project_id: str, name: str, body: AccessIn, user: Me) -> dict:
        network.set_skill_access(project_id, name, {"roles": body.roles, "agents": body.agents}, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.delete("/api/projects/{project_id}/skills/{name}")
    def delete_project_skill(project_id: str, name: str, user: Me) -> dict:
        network.delete_project_skill(project_id, name, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/needs")
    def add_need(project_id: str, body: NeedIn, user: Me) -> dict:
        network.add_connector_need(project_id, body.connector_id, body.purpose, actor=user.id,
                                   config=body.config, name=body.name)
        return network.project_detail(project_id, actor=user.id)

    @app.put("/api/projects/{project_id}/needs/{need_id}")
    def edit_need(project_id: str, need_id: str, body: NeedEditIn, user: Me) -> dict:
        network.edit_connector_need(project_id, need_id, body.config, body.purpose, body.name, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/needs/{need_id}/connect")
    async def connect_need(project_id: str, need_id: str, body: NeedConnectIn, user: Me) -> dict:
        # 会试连外部服务：放到线程里
        return await asyncio.to_thread(network.connect_custom_need, project_id, need_id, body.values, user.id,
                                       body.agent_ids)

    @app.delete("/api/projects/{project_id}/needs/{need_id}")
    def remove_need(project_id: str, need_id: str, user: Me) -> dict:
        network.remove_connector_need(project_id, need_id, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.put("/api/projects/{project_id}/grants")
    def connector_grant(project_id: str, body: GrantIn, user: Me) -> dict:
        """共享项目里我的 Agent 怎么用我的某个连接器：用到时问（默认）/ 这个项目里都可以 / 不行。"""
        network.set_connector_grant(project_id, body.agent_id, body.connection_id, body.grant, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.put("/api/projects/{project_id}/refs/{ref_id}/tab")
    def ref_tab(project_id: str, ref_id: str, body: TriggerIn, user: Me) -> dict:
        """主持人把资料里的一条链接设成 / 取消项目页上的外部页面标签（`{enabled}`）。"""
        network.set_ref_tab(project_id, ref_id, body.enabled, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.put("/api/projects/{project_id}/refs/{ref_id}/connector")
    def ref_connector(project_id: str, ref_id: str, body: RefConnectorIn, user: Me) -> dict:
        network.set_ref_connector(project_id, ref_id, body.connector_id, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.delete("/api/projects/{project_id}/connector-usage/{connector_id}")
    def clear_usage(project_id: str, connector_id: str, user: Me) -> dict:
        network.clear_connector_usage(project_id, connector_id, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    # ---- 我的技能、我的连接器（只有自己看得到） ----
    @app.get("/api/me/skills")
    def my_skills(user: Me) -> list[dict]:
        return network.my_skills(user.id)

    @app.get("/api/me/skills/{name}")
    def my_skill(name: str, user: Me) -> dict:
        return network.my_skill(name, user.id)

    @app.put("/api/me/skills")
    def save_my_skill(body: SkillIn, user: Me) -> dict:
        return network.save_my_skill(body.name, body.description, body.body, user.id)

    @app.post("/api/me/skills/upload")
    async def upload_my_skill(request: Request, user: Me) -> dict:
        entries = await skill_package(request)
        return await run_in_threadpool(network.upload_my_skill, entries, user.id)

    @app.post("/api/me/skills/{name}/files")
    def add_my_skill_file(name: str, body: SkillFileIn, user: Me) -> dict:
        return network.add_my_skill_file(name, body.path, body.content.encode(), user.id)

    @app.delete("/api/me/skills/{name}")
    def delete_my_skill(name: str, user: Me) -> dict:
        network.delete_my_skill(name, user.id)
        return {"ok": True}

    @app.get("/api/connectors")
    def connector_catalog(user: Me) -> list[dict]:
        """部署方提供的云端连接器（名字、描述、要填什么）。地址与接入方式不对外。"""
        return network.connector_catalog()

    @app.get("/api/me/connections")
    def my_connections(user: Me) -> list[dict]:
        return network.my_connections(user.id)

    @app.post("/api/me/connections")
    async def authorize(body: AuthorizeIn, user: Me) -> dict:
        # 会试连外部服务：放到线程里
        return await asyncio.to_thread(network.authorize_connector, body.connector_id, body.values, user.id,
                                       body.agent_ids)

    @app.post("/api/me/connections/custom")
    async def add_custom(body: CustomConnectorIn, user: Me) -> dict:
        return await asyncio.to_thread(network.add_custom_connector, body.name, body.mcp(), user.id, body.agent_ids)

    @app.put("/api/me/connections/{connection_id}/custom")
    async def edit_custom(connection_id: str, body: CustomEditIn, user: Me) -> dict:
        return await asyncio.to_thread(network.edit_custom_connector, connection_id, body.name, body.config, user.id)

    @app.post("/api/me/connections/{connection_id}/check")
    async def recheck(connection_id: str, user: Me) -> dict:
        return await asyncio.to_thread(network.recheck_connection, connection_id, user.id)

    @app.delete("/api/me/connections/{connection_id}")
    def revoke(connection_id: str, user: Me) -> dict:
        network.revoke_connection(connection_id, user.id)
        return {"ok": True}

    @app.get("/api/me/connections/{connection_id}/calls")
    def connection_calls(connection_id: str, user: Me) -> list[dict]:
        return network.connection_calls(connection_id, user.id)

    # ---- 对话 ----
    # ---- 项目会话：人和自己的助理在项目里的私下对话，只有这个人看得到（不变量 18） ----
    # ---- 项目插件（docs/project-plugins.md） ----
    @app.get("/api/plugins")
    def plugin_catalog(user: Me) -> list[dict]:
        return network.plugin_catalog()

    @app.post("/api/projects/{project_id}/plugins")
    def install_plugin(project_id: str, body: PluginInstallIn, user: Me) -> dict:
        return network.install_plugin(project_id, body.name, body.confirm, actor=user.id, digest=body.digest)

    @app.post("/api/projects/{project_id}/plugins/url")
    def install_plugin_url(project_id: str, body: PluginUrlIn, user: Me) -> dict:
        return network.install_plugin_url(project_id, body.url, body.confirm, actor=user.id, digest=body.digest)

    @app.post("/api/projects/{project_id}/plugins/{name}/refresh")
    def refresh_plugin(project_id: str, name: str, body: PluginRefreshIn, user: Me) -> dict:
        return network.refresh_plugin(project_id, name, body.confirm, actor=user.id, digest=body.digest)

    @app.post("/api/projects/{project_id}/plugins/{name}/secret")
    def reset_plugin_secret(project_id: str, name: str, user: Me) -> dict:
        return {"secret": network.reset_plugin_secret(project_id, name, actor=user.id)}

    # ---- 上架申请：任何人提交插件包，管理员审核后进部署方目录（docs/plugin-install.md） ----
    @app.post("/api/plugin-submissions")
    async def submit_plugin(request: Request, user: Me, note: str = Query("", max_length=500)) -> dict:
        entries = await plugin_package(request)
        return await run_in_threadpool(network.submit_plugin, entries, note, user.id)

    @app.get("/api/plugin-submissions")
    def my_plugin_submissions(user: Me) -> list[dict]:
        return network.my_plugin_submissions(user.id)

    @app.get("/api/admin/plugins")
    def admin_plugins(user: Me) -> dict:
        return network.admin_plugins(user.id)

    @app.put("/api/admin/plugins/policy")
    def admin_plugin_policy(body: PluginPolicyIn, user: Me) -> dict:
        return network.admin_save_plugin_policy(user.id, body.model_dump())

    @app.post("/api/admin/plugins/catalog/git")
    def admin_catalog_git(body: CatalogGitIn, user: Me) -> dict:
        return network.admin_catalog_git(user.id, body.url, body.ref, body.path)

    @app.post("/api/admin/plugins/catalog/upload")
    async def admin_catalog_upload(request: Request, user: Me) -> dict:
        if not network.is_admin(user.id):
            raise HTTPException(404, "unknown admin")
        entries = await plugin_package(request)
        return await run_in_threadpool(network.admin_catalog_upload, user.id, entries)

    @app.post("/api/admin/plugins/catalog/{name}/refresh")
    def admin_catalog_refresh(name: str, user: Me) -> dict:
        return network.admin_catalog_refresh(user.id, name)

    @app.delete("/api/admin/plugins/catalog/{name}")
    def admin_catalog_remove(name: str, user: Me) -> dict:
        return network.admin_catalog_remove(user.id, name)

    @app.get("/api/admin/plugins/submissions/{sid}/file")
    def admin_submission_file(sid: str, user: Me, path: str = Query(..., max_length=500)) -> dict:
        return {"path": path, "text": network.admin_submission_file(user.id, sid, path)}

    @app.post("/api/admin/plugins/submissions/{sid}")
    def admin_decide_submission(sid: str, body: DecideIn, user: Me) -> dict:
        return network.admin_decide_submission(user.id, sid, body.approve, body.note)

    # ---- 角色、插件设置与模板（docs/blueprints.md） ----
    @app.put("/api/projects/{project_id}/roles")
    def set_roles(project_id: str, body: RolesIn, user: Me) -> dict:
        return network.project_view(network.set_project_roles(project_id, body.roles, actor=user.id), user.id)

    @app.put("/api/projects/{project_id}/plugins/{name}/settings")
    def set_plugin_settings(project_id: str, name: str, body: SettingsIn, user: Me) -> dict:
        return network.set_plugin_settings(project_id, name, body.values, actor=user.id)

    @app.put("/api/projects/{project_id}/setup-steps/{step_id}")
    def set_setup_step(project_id: str, step_id: str, body: StepIn, user: Me) -> dict:
        return network.project_view(network.set_setup_step(project_id, step_id, body.done, actor=user.id), user.id)

    @app.get("/api/projects/{project_id}/blueprint-draft")
    def blueprint_draft(project_id: str, user: Me) -> dict:
        return network.blueprint_draft(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/blueprints")
    def publish_blueprint(project_id: str, body: BlueprintPublishIn, user: Me) -> dict:
        return network.publish_blueprint(project_id, body.spec, body.confirm, body.digest, actor=user.id)

    @app.get("/api/blueprints")
    def blueprint_list(user: Me) -> list[dict]:
        return network.blueprint_list(user.id)

    @app.get("/api/blueprints/{bid}")
    def blueprint_detail(bid: str, user: Me) -> dict:
        return network.blueprint_detail(bid, user.id)

    @app.post("/api/blueprints/{bid}/projects")
    def use_blueprint(bid: str, body: BlueprintUseIn, user: Me) -> dict:
        return network.create_project_from_blueprint(bid, body.name, body.params, body.roles, body.confirm, body.digest,
                                                     actor=user.id, parts=body.parts, project_id=body.project_id)

    @app.post("/api/blueprints/{bid}/withdraw")
    def withdraw_blueprint(bid: str, user: Me) -> dict:
        return network.withdraw_blueprint(bid, actor=user.id)

    @app.post("/api/admin/blueprints")
    async def admin_blueprint_upload(request: Request, user: Me) -> dict:
        if not network.is_admin(user.id):
            raise HTTPException(404, "unknown admin")
        entries = await plugin_package(request, limit=10_000_000)
        return await run_in_threadpool(network.admin_blueprint_upload, user.id, entries)

    @app.post("/api/projects/{project_id}/plugins/upload")
    async def upload_plugin(project_id: str, request: Request, user: Me, confirm: bool = False,
                            digest: str | None = Query(None, max_length=64)) -> dict:
        await run_in_threadpool(network.hosted_project, project_id, user.id)  # 先查权限，不收无权者的内容
        entries = await plugin_package(request)
        return await run_in_threadpool(network.upload_plugin, project_id, entries, confirm, user.id, digest)

    @app.delete("/api/projects/{project_id}/plugins/{name}")
    def uninstall_plugin(project_id: str, name: str, user: Me) -> dict:
        network.uninstall_plugin(project_id, name, actor=user.id)
        return network.project_detail(project_id, actor=user.id)

    @app.put("/api/projects/{project_id}/plugins/{name}")
    def set_plugin_enabled(project_id: str, name: str, body: TriggerIn, user: Me) -> dict:
        """启用 / 停用整个插件（只有主持人）；停用保留包、记录与触发设置。"""
        return network.set_plugin_enabled(project_id, name, body.enabled, actor=user.id)

    @app.put("/api/projects/{project_id}/plugins/{name}/triggers/{key}")
    def set_plugin_trigger(project_id: str, name: str, key: str, body: TriggerIn, user: Me) -> dict:
        return network.set_plugin_trigger(project_id, name, key, body.enabled, actor=user.id)

    @app.post("/api/projects/{project_id}/plugins/{name}/triggers/{key}/hook")
    def reset_plugin_hook(project_id: str, name: str, key: str, user: Me) -> dict:
        """明文令牌只在这里出现一次；网络只存哈希。"""
        return {"path": f"/hooks/{network.reset_plugin_hook(project_id, name, key, actor=user.id)}"}

    @app.get("/api/projects/{project_id}/plugins/{name}/records/{table}")
    def plugin_records(project_id: str, name: str, table: str, user: Me, q: str = "", limit: int = 200) -> list[dict]:
        return network.plugin_records(project_id, name, table, q, None, limit, actor=user.id)

    @app.post("/api/projects/{project_id}/plugins/{name}/frame")
    def plugin_frame(project_id: str, name: str, body: FrameIn, user: Me) -> dict:
        return {"src": f"/plugin-frame/{network.plugin_frame(project_id, name, body.tab, actor=user.id)}"}

    @app.post("/api/projects/{project_id}/plugins/{name}/bridge")
    def plugin_bridge(project_id: str, name: str, body: BridgeIn, user: Me) -> dict:
        """插件页面的唯一出口：父页面把 iframe 的 postMessage 原样转到这里，网络按插件申请的能力与看的人的可见性执行。"""
        return {"result": network.plugin_bridge(project_id, name, body.op, body.args, actor=user.id)}

    @app.post("/api/plugin-drafts/{draft_id}/send")
    def send_plugin_draft(draft_id: str, user: Me) -> dict:
        """确认卡上的“发送”：只有父页面能调（插件页面拿不到登录凭证，桥里也没有这个操作）。"""
        msg = network.send_plugin_draft(draft_id, actor=user.id)
        return {"id": msg.id}

    @app.get("/plugin-frame/{token}/{path:path}")
    def plugin_frame_file(token: str, path: str) -> FileResponse:
        try:
            if path in FRAME_ASSETS:  # 给插件页面用的桥客户端与设计变量，和插件文件同源（同一个令牌）
                network.plugin_frame_check(token)
                return FileResponse(STATIC / FRAME_ASSETS[path][0], headers=PLUGIN_FRAME_HEADERS,
                                    media_type=FRAME_ASSETS[path][1])
            return FileResponse(network.plugin_frame_file(token, path), headers=PLUGIN_FRAME_HEADERS)
        except NetworkError:
            raise HTTPException(404, "not found") from None

    # ---- 发布与订阅（docs/project-publishing.md，不变量 23） ----
    @app.get("/api/releases")
    def releases(user: Me) -> list[dict]:
        return network.releases_for(user.id)

    @app.get("/api/releases/{release_id}")
    def release(release_id: str, user: Me) -> dict:
        return network.release_detail(release_id, actor=user.id)

    @app.get("/api/releases/{release_id}/files/{name:path}")
    def release_file(release_id: str, name: str, user: Me) -> FileResponse:
        path = network.release_file(release_id, name, actor=user.id)
        # 同项目文件：一律当作附件下载，不在本站点内渲染
        return FileResponse(path, filename=path.name, content_disposition_type="attachment",
                            headers={"X-Content-Type-Options": "nosniff"})

    @app.post("/api/releases/{release_id}/subscribe")
    def subscribe_release(release_id: str, body: SubscribeIn, user: Me) -> dict:
        network.set_subscription(release_id, body.agent_id, body.on, actor=user.id)
        return network.release_detail(release_id, actor=user.id)

    @app.post("/api/releases/{release_id}/feedback")
    def release_feedback(release_id: str, body: FeedbackIn, user: Me) -> dict:
        return network.release_feedback(release_id, body.text, actor=user.id)

    @app.post("/api/releases/{release_id}/frame")
    def release_frame(release_id: str, user: Me) -> dict:
        return {"src": f"/release-frame/{network.release_frame(release_id, actor=user.id)}"}

    @app.post("/api/releases/{release_id}/bridge")
    def release_bridge(release_id: str, body: BridgeIn, user: Me) -> dict:
        """发布物里的插件页面：只读这个版本的快照（父页面代转）。"""
        return {"result": network.release_bridge(release_id, body.op, body.args, actor=user.id)}

    @app.get("/release-frame/{token}/{path:path}")
    def release_frame_file(token: str, path: str) -> FileResponse:
        try:
            if path in FRAME_ASSETS:
                network.release_frame_check(token)
                return FileResponse(STATIC / FRAME_ASSETS[path][0], headers=PLUGIN_FRAME_HEADERS,
                                    media_type=FRAME_ASSETS[path][1])
            return FileResponse(network.release_frame_file(token, path), headers=PLUGIN_FRAME_HEADERS)
        except NetworkError:
            raise HTTPException(404, "not found") from None

    @app.post("/api/projects/{project_id}/releases")
    def create_release(project_id: str, body: ReleaseIn, user: Me) -> dict:
        r = network.create_release(project_id, actor=user.id, **body.model_dump())
        return network.release_detail(r.id, actor=user.id)

    @app.patch("/api/projects/{project_id}/releases/{release_id}")
    def update_release(project_id: str, release_id: str, body: ReleasePatch, user: Me) -> dict:
        r = network.update_release(project_id, release_id, actor=user.id, **body.model_dump(exclude_unset=True))
        return network.release_detail(r.id, actor=user.id)

    @app.post("/api/projects/{project_id}/releases/{release_id}/publish")
    def publish_release(project_id: str, release_id: str, user: Me) -> dict:
        r = network.publish_release_version(project_id, release_id, actor=user.id)
        return network.release_detail(r.id, actor=user.id)

    @app.delete("/api/projects/{project_id}/releases/{release_id}")
    def withdraw_release(project_id: str, release_id: str, user: Me) -> dict:
        r = network.withdraw_release(project_id, release_id, actor=user.id)
        return network.release_detail(r.id, actor=user.id)

    @app.get("/api/agents/{agent_id}/guest-rounds")
    def guest_rounds(agent_id: str, user: Me) -> list[dict]:
        """我的 Agent 在别人的项目会话里被 @ 的那几轮。"""
        return network.guest_rounds(agent_id, actor=user.id)

    @app.post("/hooks/{token}")
    async def plugin_webhook(token: str, request: Request) -> dict:
        """外部系统的回调：不需要登录，令牌就是授权（主持人在插件页里生成、可重置）。请求体是 JSON，最多 64 KB。"""
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            if len(buf) > 64_000:
                raise HTTPException(413, "请求体最多 64 KB")
        try:
            payload = json.loads(bytes(buf) or b"{}")
        except ValueError:
            raise HTTPException(400, "请求体要是 JSON") from None
        try:
            return await run_in_threadpool(network.plugin_webhook, token, payload)
        except HookRateLimited as e:
            raise HTTPException(429, str(e)) from None
        except NetworkError as e:
            raise HTTPException(404 if str(e).startswith("unknown ") else 409, str(e)) from None

    @app.get("/api/projects/{project_id}/sessions")
    def list_sessions(project_id: str, user: Me) -> list:
        return network.sessions(project_id, actor=user.id)

    @app.post("/api/projects/{project_id}/sessions")
    def create_session(project_id: str, body: SessionIn, user: Me) -> dict:
        return network.create_session(project_id, body.title, actor=user.id, join=body.join,
                                      agent=body.agent).to_dict(full=False)

    @app.patch("/api/sessions/{conv_id}")
    def update_session(conv_id: str, body: SessionPatch, user: Me) -> dict:
        extra = {"agent": body.agent} if "agent" in body.model_fields_set else {}
        return network.update_session(conv_id, body.title, body.archived, actor=user.id, **extra).to_dict(full=False)

    # ---- 助理对话：起草的消息（只有主人能发、能丢）与主人的定时 ----
    @app.post("/api/drafts/{draft_id}/send")
    def send_draft(draft_id: str, body: DraftSendIn, user: Me) -> dict:
        msg = network.send_draft(draft_id, body.text, actor=user.id)
        return {"id": msg.id}

    @app.post("/api/drafts/{draft_id}/discard")
    def discard_draft(draft_id: str, user: Me) -> dict:
        network.discard_draft(draft_id, actor=user.id)
        return {"ok": True}

    # ---- IM：在 IM 里和自己的助理单聊（不变量 25）。个人机器人只给主人；部署方的人人能绑定、只有管理员能改 ----
    @app.get("/api/me/im")
    def my_im(user: Me) -> dict:
        return im.my_channels(user.id)

    @app.post("/api/me/im")
    def add_im(body: ImIn, user: Me) -> dict:
        return im.create_channel(body.kind, body.values, user.id, title=body.title)

    @app.patch("/api/me/im/{channel_id}")
    def patch_im(channel_id: str, body: ImPatch, user: Me) -> dict:
        return im.update_channel(channel_id, user.id, values=body.values, title=body.title, enabled=body.enabled)

    @app.post("/api/me/im/{channel_id}/reconnect")
    def reconnect_im(channel_id: str, user: Me) -> dict:
        return im.reconnect(channel_id, user.id)

    @app.delete("/api/me/im/{channel_id}")
    def delete_im(channel_id: str, user: Me) -> dict:
        im.delete_channel(channel_id, user.id)
        return {"ok": True}

    @app.post("/api/me/im/{channel_id}/code")
    def im_code(channel_id: str, user: Me) -> dict:
        return im.issue_code(channel_id, user.id)

    @app.patch("/api/me/im-bindings/{binding_id}")
    def patch_im_binding(binding_id: str, body: ImBindingPatch, user: Me) -> dict:
        im.update_binding(binding_id, user.id, push=body.push)
        return {"ok": True}

    @app.delete("/api/me/im-bindings/{binding_id}")
    def delete_im_binding(binding_id: str, user: Me) -> dict:
        im.delete_binding(binding_id, user.id)
        return {"ok": True}

    @app.get("/api/admin/im")
    def admin_im(user: Me) -> dict:
        return im.admin_channels(user.id)

    @app.post("/api/admin/im")
    def admin_add_im(body: ImIn, user: Me) -> dict:
        return im.create_channel(body.kind, body.values, user.id, title=body.title, shared=True)

    # ---- 用到别处资料、等所有者确认的回复与交付（不变量 22）：只有 Agent 的所有者能决定，别人一律 404 ----
    @app.post("/api/held/{held_id}")
    def decide_held(held_id: str, body: HeldIn, user: Me) -> dict:
        h = network.decide_held(held_id, body.action, actor=user.id)
        return {"id": h.id, "status": h.status}

    @app.get("/api/schedules")
    def list_schedules(user: Me) -> list:
        return network.schedules(user.id)

    @app.post("/api/schedules")
    def create_schedule(body: ScheduleIn, user: Me) -> dict:
        return network.create_schedule(user.id, body.title, body.instruction, cron=body.cron, at=body.at,
                                       after_minutes=body.after_minutes, tz=body.tz, end_at=body.end_at,
                                       agent_id=body.agent_id, conversation=body.conversation)

    @app.get("/api/schedules/preview")
    def preview_schedule(cron: str, user: Me, tz: str = "", n: int = 3) -> list:
        return network.schedule_preview(cron, tz, n)

    @app.get("/api/schedules/{schedule_id}/runs")
    def schedule_runs(schedule_id: str, user: Me, limit: int = 50) -> list:
        return network.schedule_runs(schedule_id, actor=user.id, limit=limit)

    @app.patch("/api/schedules/{schedule_id}")
    def update_schedule(schedule_id: str, body: SchedulePatch, user: Me) -> dict:
        return network.update_schedule(schedule_id, body.model_dump(exclude_unset=True), actor=user.id)

    @app.delete("/api/schedules/{schedule_id}")
    def delete_schedule(schedule_id: str, user: Me) -> dict:
        network.delete_schedule(schedule_id, actor=user.id)
        return {"ok": True}

    # ---- 定时任务（个人与项目，docs/scheduled-tasks.md 11.1）：/api/schedules 是个人定时的旧接口，结构不变 ----
    @app.get("/api/routines")
    def list_routines(user: Me, scope: str = "", project_id: str = "", filter: str = "") -> list:
        return network.routines(user.id, scope=scope, project_id=project_id, filter=filter)

    @app.post("/api/routines")
    def create_routine(body: RoutineIn, user: Me) -> dict:
        return network.create_routine(user.id, body.title, body.instruction, project_id=body.project_id or "",
                                      cron=body.cron, at=body.at, after_minutes=body.after_minutes, tz=body.tz,
                                      end_at=body.end_at, agent_id=body.agent_id, role=body.role,
                                      recipients=body.recipients, conversation=body.conversation)

    @app.get("/api/routines/preview")
    def preview_routine(cron: str, user: Me, tz: str = "", n: int = 3) -> list:
        return network.schedule_preview(cron, tz, n)

    @app.get("/api/routines/{routine_id}")
    def get_routine(routine_id: str, user: Me) -> dict:
        return network.routine(routine_id, actor=user.id)

    @app.patch("/api/routines/{routine_id}")
    def update_routine(routine_id: str, body: RoutinePatch, user: Me) -> dict:
        return network.update_routine(routine_id, body.model_dump(exclude_unset=True), actor=user.id)

    @app.delete("/api/routines/{routine_id}")
    def delete_routine(routine_id: str, user: Me) -> dict:
        network.delete_routine(routine_id, actor=user.id)
        return {"ok": True}

    @app.put("/api/routines/{routine_id}/agents/{agent_id}")
    def routine_agent(routine_id: str, agent_id: str, body: RoutineAgentIn, user: Me) -> dict:
        return network.set_routine_agent(routine_id, agent_id, body.participate, actor=user.id)

    @app.post("/api/routines/{routine_id}/run")
    def run_routine(routine_id: str, user: Me) -> dict:
        return network.run_routine_now(routine_id, actor=user.id)

    @app.get("/api/routines/{routine_id}/runs")
    def routine_runs(routine_id: str, user: Me, limit: int = 50) -> list:
        return network.routine_runs(routine_id, actor=user.id, limit=limit)

    @app.put("/api/me/assistant")
    def set_assistant(body: AssistantIn, user: Me) -> dict:
        network.set_assistant(body.agent_id, actor=user.id)
        return network.store.users[user.id].public()

    @app.post("/api/conversations")
    def create_conversation(body: ConversationIn, user: Me) -> dict:
        return network.create_conversation(body.project_id, body.agent_id, body.title, actor=user.id,
                                           new=body.new).to_dict(full=False)

    @app.get("/api/conversations/{conv_id}")
    def conversation(conv_id: str, user: Me) -> dict:
        return network.conversation_detail(conv_id, actor=user.id)

    @app.delete("/api/conversations/{conv_id}")
    def delete_conversation(conv_id: str, user: Me) -> dict:
        network.delete_conversation(conv_id, actor=user.id)
        return {"ok": True}

    @app.post("/api/conversations/{conv_id}/clear")
    def clear_conversation(conv_id: str, user: Me) -> dict:
        network.clear_conversation(conv_id, actor=user.id)
        return {"ok": True}

    @app.post("/api/conversations/{conv_id}/messages")
    def send(conv_id: str, body: MessageIn, user: Me) -> dict:
        seq = network.bus.last_seq  # 发之前的序号：GET /api/events?since= 从这里接，这条消息引起的事件一条不漏
        m = network.send_message(conv_id, body.text, body.mentions, actor=user.id,
                                 attachments=[a.model_dump() for a in body.attachments])
        return {"id": m.id, "role": m.role, "text": m.text, "mentions": m.mentions, "ts": m.ts,
                "attachments": m.attachments, "answers": m.answers, "seq": seq}

    # ---- 对话附件：先上传，再随消息发出；看不到对话的人上传、下载一律 404 ----
    @app.post("/api/conversations/{conv_id}/attachments")
    async def upload_attachment(conv_id: str, request: Request, user: Me,
                                name: str = Query(min_length=1, max_length=200)) -> dict:
        """请求体就是文件内容（不用 multipart，少一个依赖），类型取 Content-Type。超过上限 413。"""
        await run_in_threadpool(network.visible_conv, conv_id, user.id)  # 先查可见性，不收看不到的对话的内容
        too_big = HTTPException(413, f"附件超过上限 {ATTACHMENT_LIMIT // 1_000_000} MB")
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > ATTACHMENT_LIMIT:
            raise too_big
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            if len(buf) > ATTACHMENT_LIMIT:
                raise too_big
        return await run_in_threadpool(network.upload_attachment, conv_id, name, bytes(buf),
                                       request.headers.get("content-type", ""), user.id)

    @app.get("/api/conversations/{conv_id}/attachments/{sha}")
    def attachment(conv_id: str, sha: str, user: Me) -> FileResponse:
        path, meta = network.attachment_file(conv_id, sha, actor=user.id)
        # 一律当作附件下载，不在本站点内渲染（内容来自别的参与者）
        return FileResponse(path, filename=meta["name"], media_type=meta["mime"], content_disposition_type="attachment",
                            headers={"X-Content-Type-Options": "nosniff"})

    @app.post("/api/conversations/{conv_id}/resume")
    def resume(conv_id: str, body: ResumeIn, user: Me) -> dict:
        return {"resumed": network.resume_conversation(conv_id, body.agent_id, body.note, actor=user.id)}

    # ---- 用户任务（看板） ----
    @app.get("/api/requests/{request_id}")
    def request_detail(request_id: str, user: Me) -> dict:
        return network.request_detail(request_id, actor=user.id)

    @app.post("/api/requests/{request_id}/review")
    def review_request(request_id: str, body: ReviewIn, user: Me) -> dict:
        network.review_request(request_id, body.accept, body.feedback, actor=user.id)
        return network.request_detail(request_id, actor=user.id)

    @app.put("/api/requests/{request_id}/project")
    def assign_request(request_id: str, body: AssignIn, user: Me) -> dict:
        network.assign_request(request_id, body.project_id, actor=user.id)
        return network.request_detail(request_id, actor=user.id)

    @app.post("/api/requests/{request_id}/cancel")
    def cancel_request(request_id: str, user: Me) -> dict:
        network.cancel_request(request_id, actor=user.id)
        return network.request_detail(request_id, actor=user.id)

    # ---- 委托与知识 ----
    @app.get("/api/tasks/{task_id}")
    def task(task_id: str, user: Me) -> dict:
        return network.task_detail(task_id, actor=user.id)

    # ---- 工作目录（只读）：Agent 的所有者看产物 ----
    def _download(path, name: str | None = None) -> FileResponse:
        return FileResponse(path, filename=name or path.name, content_disposition_type="attachment",
                            headers={"X-Content-Type-Options": "nosniff"})

    @app.get("/api/tasks/{task_id}/files")
    def task_files(task_id: str, user: Me) -> dict:
        return network.workdir_files("task", task_id, actor=user.id)

    @app.get("/api/tasks/{task_id}/files/{path:path}")
    def task_file(task_id: str, path: str, user: Me) -> FileResponse:
        return _download(*network.workdir_download("task", task_id, path, actor=user.id))

    @app.get("/api/conversations/{conv_id}/seats/{agent_id}/files")
    def seat_files(conv_id: str, agent_id: str, user: Me) -> dict:
        return network.workdir_files("seat", f"{conv_id}/{agent_id}", actor=user.id)

    @app.get("/api/conversations/{conv_id}/seats/{agent_id}/files/{path:path}")
    def seat_file(conv_id: str, agent_id: str, path: str, user: Me) -> FileResponse:
        return _download(*network.workdir_download("seat", f"{conv_id}/{agent_id}", path, actor=user.id))

    @app.post("/api/conversations/{conv_id}/seats/{agent_id}/stop")
    def stop_seat(conv_id: str, agent_id: str, user: Me) -> dict:
        """终止这个席位正在跑的一轮（只有 Agent 的所有者能）。"""
        network.stop_run(f"{conv_id}/{agent_id}", actor=user.id)
        return {"ok": True}

    @app.post("/api/tasks/{task_id}/stop")
    def stop_task(task_id: str, user: Me) -> dict:
        """终止这个委托正在跑的一轮（只有执行者 Agent 的所有者能）。"""
        network.stop_run(task_id, actor=user.id)
        return {"ok": True}

    @app.post("/api/tasks/{task_id}/retry")
    def retry(task_id: str, body: NoteIn, user: Me) -> dict:
        t = network.retry_task(task_id, body.note, actor=user.id)
        with network._lock:
            return network._task_dict(t)

    @app.get("/api/knowledge/{key}")
    def knowledge(key: str, user: Me) -> dict:
        return network.knowledge_item(key, actor=user.id).to_dict(content=True)

    # ---- 人审核：Agent 提议、工作区外溢申请 ----
    @app.post("/api/proposals/{proposal_id}/approve")
    def approve(proposal_id: str, body: ProposalApprove, user: Me) -> dict:
        a = network.approve_proposal(proposal_id, **body.model_dump(), actor=user.id)
        return network.agent_view(a, user.id)

    @app.post("/api/proposals/{proposal_id}/install")
    def install_proposed(proposal_id: str, body: NoteIn, user: Me) -> dict:
        return network.install_proposed_plugin(proposal_id, body.note, actor=user.id)

    @app.post("/api/proposals/{proposal_id}/reject")
    def reject(proposal_id: str, body: NoteIn, user: Me) -> dict:
        return network.reject_proposal(proposal_id, body.note, actor=user.id).to_dict()

    @app.post("/api/approvals/{approval_id}")
    def decide(approval_id: str, body: DecisionIn, user: Me) -> dict:
        ap = network.decide_approval(approval_id, body.allow, actor=user.id, note=body.note, scope=body.scope)
        with network._lock:
            return network._scrub_reply_to(ap.to_dict(), user.id)

    @app.post("/api/questions/{question_id}")
    def answer(question_id: str, body: AnswerIn, user: Me) -> dict:
        q = network.answer_question(question_id, [a.model_dump() for a in body.answers], actor=user.id,
                                    decline=body.decline, note=body.note)
        with network._lock:
            return network.question_view(q, user.id)

    # ---- 事件流（按用户过滤） ----
    @app.get("/api/events")
    async def events(request: Request, user: Me, since: int = 0,
                     conversation: list[str] = Query(default=[], max_length=20),
                     until: Literal["idle"] | None = None) -> StreamingResponse:
        """这个用户看得到的事件（SSE）。conversation=…（可以给几个）：只推这些对话的事件，先按对话筛再按人过滤；
        看不到的对话 404。until=idle（只能和一个 conversation 一起用）：这个对话回到 idle（或被删）就结束。
        逐字输出（message.delta）是临时事件：没有 id 行、seq 为 null、不能补发，只推连上之后的。"""
        convs = set(conversation)
        if until and len(convs) != 1:
            raise HTTPException(422, "until=idle 要和一个 conversation 一起用")
        start = resume_seq(since, request.headers.get("last-event-id"), network.bus.last_seq)
        busy = False  # until=idle：这个对话在 since 那一刻在忙，或流里见到它忙了，之后的 idle 才算做完。
        # 以 since 那一刻为准：连上之前就做完的，补推完那条 idle 就关
        for cid in convs:  # 先查可见性：看不到的对话不悄悄推空流
            c = await run_in_threadpool(network.visible_conv, cid, user.id)
            if until:
                busy = network.status_at(cid, start, c.status) != "idle"

        tstart = network.bus.last_tseq  # 临时事件不补发：只推连上之后的

        async def stream():
            nonlocal busy
            seq, tseq = start, tstart
            yield "retry: 2000\n\n"
            wrote = time.monotonic()
            while not network.bus.closed:
                evs, temps = await asyncio.to_thread(network.bus.wait_any, seq, tseq, 15.0)
                if time.monotonic() - wrote >= 15.0:  # 别处一直有事件、这条连接却没推什么时也要保活
                    yield ": keepalive\n\n"
                    wrote = time.monotonic()
                for t, ev in temps:  # 逐字输出：没有 id 行（不影响 Last-Event-ID 续接），seq 为 null
                    tseq = t
                    if convs and network.event_conversation(ev.data) not in convs:
                        continue
                    data = network.event_view(ev.type, ev.data, user.id)
                    if data is not None:
                        out = {"seq": None, "type": ev.type, "ts": ev.ts, "data": data}
                        yield f"data: {json.dumps(out, ensure_ascii=False)}\n\n"
                        wrote = time.monotonic()
                for ev in evs:
                    seq = ev.seq
                    cid = network.event_conversation(ev.data) if convs else None
                    if convs and cid not in convs:
                        continue
                    data = network.event_view(ev.type, ev.data, user.id)  # 过滤并裁剪成这个用户能看的部分
                    if data is not None:
                        out = {**ev.to_dict(), "data": data}
                        yield f"id: {ev.seq}\ndata: {json.dumps(out, ensure_ascii=False)}\n\n"
                        wrote = time.monotonic()
                    if until and ev.type == "conversation.deleted":
                        return
                    if until and ev.type == "conversation.updated":
                        if (ev.data.get("conversation") or {}).get("status") != "idle":
                            busy = True
                        elif busy:
                            return

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ---- 端侧连接器 ----
    @app.get("/api/devices")
    def devices(user: Me) -> list[dict]:
        # 在线以连接本身为准：没有绑 Agent 的设备连上来也应该显示在线
        return [{**d.public(), "online": d.id in network._runtimes}
                for d in store.devices.values() if d.user_id == user.id]

    @app.post("/api/devices")
    def create_device(body: DeviceIn, user: Me) -> dict:
        """签发一个连接器令牌。明文只在这里返回一次，之后只能看到设备列表。"""
        dev, token = auth.issue_device_token(store, user.id, body.name)
        return {**dev.public(), "token": token}

    # 连接器的免依赖安装：安装脚本与独立程序，不需要登录（电脑上还没有任何凭据）。脚本里没有密钥，服务器地址由命令行给
    @app.get("/connect/install.sh")
    def connect_install_sh() -> PlainTextResponse:
        return PlainTextResponse((CONNECT_INSTALL / "install.sh").read_text(encoding="utf-8"),
                                 media_type="text/x-shellscript; charset=utf-8")

    @app.get("/connect/install.ps1")
    def connect_install_ps1() -> PlainTextResponse:
        return PlainTextResponse((CONNECT_INSTALL / "install.ps1").read_text(encoding="utf-8"),
                                 media_type="text/plain; charset=utf-8")

    @app.get("/connect/dist/{asset}")
    def connect_dist(asset: str) -> Response:
        if not CONNECT_ASSET.fullmatch(asset):
            raise HTTPException(404, "没有这个安装包")
        local = compat.env("CONNECT_DIST")
        if local and (Path(local) / asset).is_file():
            return FileResponse(Path(local) / asset, media_type="text/plain" if asset.endswith(".sha256") else None)
        release = compat.env("CONNECT_RELEASE", CONNECT_RELEASE) or ""
        if release.lower() in ("", "off", "none"):
            raise HTTPException(404, "这台服务器没有放 matrix-connect 的安装包（MATRIX_CONNECT_DIST）")
        return RedirectResponse(f"{release.rstrip('/')}/{asset}", status_code=302)

    # 设备码配对：连接器申请与轮询不需要登录（它还没有令牌）；看与批准需要登录，批准的人就是设备的所有者
    pairings = network.pairings

    def _pairing(code: str, user: User) -> tuple[str, dict]:
        try:
            return pairings.lookup(code, user.id)
        except auth.PairingLimit as e:
            raise HTTPException(429, str(e)) from e
        except auth.AuthError as e:
            raise HTTPException(404, str(e)) from e

    @app.post("/api/devices/pair")
    def pair_start(body: PairIn) -> dict:
        harnesses = list(dict.fromkeys(h for h in body.harnesses if h in HARNESSES))
        try:
            agent = body.agent.model_dump() if body.agent else None
            if agent and agent["harness"] and agent["harness"] not in harnesses:
                why = "这台设备上没有它" if agent["harness"] in HARNESSES else "服务器不认得它（MATRIX_HARNESSES）"
                raise HTTPException(400, f"Agent 要绑的 harness {agent['harness']}：{why}")
            p = pairings.start(body.name.strip()[:80], body.hostname.strip()[:80], harnesses, agent)
        except auth.PairingLimit as e:
            raise HTTPException(429, str(e)) from e
        return {**p, "verify_path": f"/#pair={p['user_code']}"}

    @app.post("/api/devices/pair/poll")
    def pair_poll(body: PairPollIn) -> dict:
        return pairings.poll(body.device_code)

    @app.get("/api/devices/pair/{code}")
    def pair_view(code: str, user: Me) -> dict:
        return pairings.view(_pairing(code, user)[1])

    @app.post("/api/devices/pair/{code}/approve")
    def pair_approve(code: str, body: DeviceIn, user: Me) -> dict:
        spec = _pairing(code, user)[1].get("agent")  # 统一 404 / 429
        made: dict = {}
        dev = pairings.approve(store, code, user.id, body.name,
                               bind=lambda d: made.update(_bound_agent(spec, d.id, user.id)) or made)
        return {**dev.public(), "online": False, "agent_id": made.get("agent_id"), "agent_name": made.get("agent_name")}

    def _bound_agent(spec: dict | None, device_id: str, user_id: str) -> dict:
        """一键创建：配对成功时把规格里的 Agent 建好、绑到这台设备上，所有者是批准 / 签令牌的人。
        返回 {agent_id, agent_name}（没有规格时为空）。Agent 名全站唯一，而同一个业务系统的每个用户带来的是同一个名字：
        重名时加上所有者邮箱的前缀、再重名加序号，不让第二个人起就批准失败。建不成由调用方吊销刚签的设备。"""
        if not spec:
            return {}
        with store.lock:
            base = spec["name"].strip()
            who = auth.email_of(store, user_id).split("@")[0][:30]
            names = [base, *([f"{base[:48]}·{who}"] if who else []),
                     *(f"{base[:48]}·{who} {i}" if who else f"{base[:70]} {i}" for i in range(2, 50))]
            name = next((n for n in names if store.agent_by_name(n) is None), base)
            a = network.create_agent(**{**spec, "name": name}, device_runtime=device_id, actor=user_id)
        return {"agent_id": a.id, "agent_name": a.name}

    @app.post("/api/devices/pair/{code}/deny")
    def pair_deny(code: str, user: Me) -> dict:
        _pairing(code, user)
        pairings.deny(code, user.id)
        return {"ok": True}

    # 一次性配对令牌：签令牌要登录（业务系统的后端可以凭 api_keys 替用户签），兑换不需要（设备还没有令牌）
    enrollments = network.enrollments

    @app.post("/api/devices/enroll")
    def enroll_issue(body: EnrollIn, user: Me) -> dict:
        agent = body.agent.model_dump() if body.agent else None
        if agent and agent["harness"] and agent["harness"] not in HARNESSES:
            raise HTTPException(400, f"未知的 harness：{agent['harness']}")
        try:
            e = enrollments.issue(user.id, body.name.strip()[:80], agent)
        except auth.PairingLimit as err:
            raise HTTPException(429, str(err)) from err
        return e

    @app.post("/api/devices/enroll/redeem")
    def enroll_redeem(body: RedeemIn) -> dict:
        try:
            e = enrollments.take(body.code)
        except auth.AuthError as err:
            raise HTTPException(404, str(err)) from err
        harnesses = list(dict.fromkeys(h for h in body.harnesses if h in HARNESSES))
        spec = e["agent"] or (body.agent.model_dump() if body.agent else None)  # 签令牌的人指定的优先
        want = (spec or {}).get("harness")
        if want and harnesses and want not in harnesses:
            enrollments.put_back(e)  # 设备上没装这个 harness：令牌留着，装好后再兑换
            raise HTTPException(400, f"这台设备上没有 {want}（它报告的是 {'、'.join(harnesses)}）")
        dev, token = auth.issue_device_token(store, e["user_id"], e["name"] or body.name.strip()[:80])
        with store.lock:
            dev.hostname, dev.harnesses = body.hostname.strip()[:80], harnesses
            store.save()
        try:
            made = _bound_agent(spec, dev.id, e["user_id"])
        except NetworkError:
            auth.revoke_device(store, dev.id, e["user_id"])  # 不留下一台没有 Agent 的半成品
            enrollments.put_back(e)
            raise
        return {"status": "approved", "token": token, "device_id": dev.id, "device_name": dev.name,
                "email": auth.email_of(store, e["user_id"]),
                "agent_id": made.get("agent_id"), "agent_name": made.get("agent_name")}

    @app.delete("/api/devices/{device_id}")
    def delete_device(device_id: str, user: Me) -> dict:
        auth.revoke_device(store, device_id, user.id)
        network.unregister_runtime(device_id)  # 在线的连接随之失效
        return {"ok": True}

    @app.websocket("/api/devices/connect")
    async def device_connect(ws: WebSocket, token: str = "") -> None:
        """连接器出站连上来。令牌走 query（浏览器的 WebSocket 带不了自定义头）；
        连接只代表这台设备，身份仍由网络按用户与执行上下文认定。"""
        dev = auth.device_of(store, token)
        if dev is None:
            await ws.close(code=1008)
            return
        await ws.accept()
        link = WebSocketLink(ws, asyncio.get_running_loop())  # 运行线程经这个循环发消息
        try:
            await ws.send_json({"type": HELLO, "protocol": PROTOCOL, "device_id": dev.id})
            info = capabilities_from_hello(await ws.receive_json())
        except Exception:  # noqa: BLE001 —— 握手内容不合法 / 断开
            await ws.close(code=1008)
            return
        rt = DeviceRuntime(link, info)
        link.on_message = rt.on_message
        network.register_runtime(dev.id, rt)
        with store.lock:
            dev.last_seen_at = time.time()
            store.save()
        network.bus.emit("device.connected", device_id=dev.id, runtime=info.runtime)
        try:
            await _pump(ws, rt)
        finally:
            network.unregister_runtime(dev.id, rt)
            network.bus.emit("device.disconnected", device_id=dev.id)

    async def _pump(ws: WebSocket, rt: DeviceRuntime) -> None:
        """一条连接的接收循环（端侧设备与云侧沙箱共用）。"""
        pending: set[asyncio.Task] = set()

        async def answer(msg: dict) -> None:
            """工具调用 / 审批放到线程里处理：审批要等人，publish_file 还要经这条连接回读文件，
            在接收循环里同步处理会卡住整条连接甚至死锁。"""
            reply = await asyncio.to_thread(rt.on_message, msg)
            if reply is not None:
                try:
                    await ws.send_json(reply)
                except (WebSocketDisconnect, RuntimeError):
                    pass

        try:
            while True:
                msg = await ws.receive_json()
                if msg.get("type") in BLOCKING:
                    task = asyncio.create_task(answer(msg))
                    pending.add(task)
                    task.add_done_callback(pending.discard)
                    continue
                reply = rt.on_message(msg)
                if reply is not None:
                    await ws.send_json(reply)
        except (WebSocketDisconnect, RuntimeError):
            pass

    @app.websocket("/api/sandbox/connect")
    async def sandbox_connect(ws: WebSocket, token: str = "", credential: str = "") -> None:
        """云侧沙箱客户端连回来（docs/cloud-runtime.md 4.4，阶段 1a）。不是用户设备：不走设备配对与令牌，
        不出现在“设备”页。一次性启动令牌换执行单元凭证（用过即废）；断线后凭凭证重连。这条连接只代表那一个执行单元。"""
        hub = network.sandbox_hub
        grant = hub.by_credential(credential) if credential else hub.redeem(token)
        if grant is None or network.sandbox is None:
            await ws.close(code=1008)
            return
        await ws.accept()
        link = WebSocketLink(ws, asyncio.get_running_loop())
        try:
            await ws.send_json(sandbox_hello(grant))
            hello = await ws.receive_json()
            rt = hub.accept(grant, link, hello)
        except Exception:  # noqa: BLE001 —— 握手内容不合法 / 断开
            await ws.close(code=1008)
            return
        link.on_message = rt.on_message
        try:
            await _pump(ws, rt)
        finally:
            hub.detach(grant.unit, rt)

    # ---- 运行时回调（凭执行上下文令牌，不走登录） ----
    @app.post("/internal/tools")
    async def tools(body: ToolCallIn) -> dict:
        # 工具调用会碰持久化与锁，放到线程里跑，不阻塞事件循环
        text, is_error = await asyncio.to_thread(network.handle_tool, body.token, body.tool, body.args)
        return {"text": text, "is_error": is_error}

    # 云端连接器：运行时经 mcp_connectors.py 回调。网络按令牌认定这一轮能用哪些，带上凭证代为调用
    @app.post("/internal/connectors/list")
    async def connector_list(body: ConnectorCallIn) -> dict:
        return {"tools": await asyncio.to_thread(network.connector_tools, body.token)}

    @app.post("/internal/connectors/call")
    async def connector_call(body: ConnectorCallIn) -> dict:
        text, is_error = await asyncio.to_thread(network.connector_call, body.token, body.tool, body.args)
        return {"text": text, "is_error": is_error}

    @app.post("/internal/approval")
    async def approval(body: ApprovalIn) -> dict:
        # 阻塞到 Agent 所有者决定或超时；dsh 那头的应答插件一直等着
        outcome = await asyncio.to_thread(network.request_approval, body.token, body.tool, body.reason)
        return {"outcome": outcome}

    @app.post("/internal/question")
    async def question(body: QuestionIn) -> dict:
        # Agent 提问（ask_user_question）：阻塞到有人（或委托方）回答、问题作废或超时；dsh 那头的应答插件一直等着
        return await asyncio.to_thread(network.request_question, body.token, body.questions)

    return app
class MatrixServer(uvicorn.Server):
    """收到退出信号就唤醒事件流。uvicorn 要等所有连接结束才执行 lifespan 关闭，
    只靠 lifespan 的话事件流会一直拖到优雅关闭超时才被强行切断。"""

    def __init__(self, config: uvicorn.Config, network: Network):
        super().__init__(config)
        self.network = network

    def handle_exit(self, sig: int, frame: Any) -> None:
        self.network.bus.close()
        super().handle_exit(sig, frame)


def build_network(runtime_name: str, data: str, port: int, dsh_bin: str = "dsh", seed: bool = False,
                  models: str | None = None, connectors: str | None = None, plugins: str | None = None,
                  admins: str | None = None, fetch: str | None = None, platforms: str | None = None,
                  sandbox: str | None = None, host: str = "127.0.0.1", store: str | None = None,
                  file_sources: str | None = None) -> Network:
    """seed：全新数据目录是否预置种子 Agent。服务默认不预置——用户登录后自己创建；CLI 演练时预置。
    models：云侧预置模型目录文件；None = `<data>/models.json`（没有这个文件就不启用目录）。
    admins：管理员邮箱，逗号分隔；None = 最早注册的那个人。
    fetch：抓取白名单文件；None = `<data>/fetch.json`（没有这个文件就用 dsh 自带的 web_fetch）。
    sandbox：云侧执行面的沙箱后端（off / local；None = 读 MATRIX_CLOUD_SANDBOX，默认 off，docs/cloud-runtime.md 阶段 1a）。"""
    runtime = DshRuntime(dsh_bin) if runtime_name == "dsh" else ScriptedRuntime(scenario_handler)
    return Network(runtime, Path(data).resolve(), tool_url=f"http://127.0.0.1:{port}/internal/tools", seed=seed,
                   models=ModelCatalog(Path(models).resolve()) if models else None,
                   connectors=ConnectorCatalog(Path(connectors).resolve()) if connectors else None,
                   plugins=PluginCatalog(Path(plugins).resolve()) if plugins else None,
                   admins=(admins or "").split(","),
                   fetch=FetchConfig(Path(fetch).resolve()) if fetch else None,
                   platforms=PlatformCatalog(Path(platforms).resolve()) if platforms else None,
                   file_sources=SourceCatalog(Path(file_sources).resolve()) if file_sources else None,
                   sandbox=provider_named(sandbox if sandbox is not None else sandbox_config()["backend"]),
                   sandbox_url=f"ws://127.0.0.1:{port}/api/sandbox/connect",
                   # 出口网关把沙箱连接转给核心：核心监听在哪就连哪（容器里核心只监听内部网络的地址，沙箱网络上没有它）
                   sandbox_limits={"gateway_core": f"{'127.0.0.1' if host in ('0.0.0.0', '::', '') else host}:{port}"},
                   store_url=store)


def file_source_secret(argv: list[str]) -> None:
    """matrix file-source-secret <来源 id> [--data D] [--delete]：密钥从标准输入读（不进命令行、不进 shell 历史），
    存进保管库 file-source-<id>；auth 是 secret 的来源取文件时带上它。"""
    from .vault import Vault
    p = argparse.ArgumentParser(prog="matrix file-source-secret")
    p.add_argument("source")
    p.add_argument("--data", default=None)
    p.add_argument("--delete", action="store_true")
    a = p.parse_args(argv)
    if not SOURCE_ID.match(a.source):
        raise SystemExit(f"来源 id 不合法：{a.source!r}")
    vault = Vault(Path(a.data or compat.data_dir()).resolve())
    if a.delete:
        vault.delete(f"file-source-{a.source}")
        print(f"已删掉来源 {a.source} 的密钥")
        return
    value = sys.stdin.readline().strip()
    if not value:
        raise SystemExit("标准输入里没有密钥")
    vault.put(f"file-source-{a.source}", {"value": value})
    print(f"已存好来源 {a.source} 的密钥（保管库 file-source-{a.source}）")


def main() -> None:
    from . import utf8_stdio
    utf8_stdio()
    if sys.argv[1:2] == ["migrate"] and sys.argv[2:3] and sys.argv[2] in ("state", "verify", "blobs"):
        from .storage_cli import main as storage_main   # 存储迁移（docs/reference/storage.md）
        storage_main(sys.argv[2], sys.argv[3:])
    if sys.argv[1:2] and sys.argv[1] in ("export-state", "backup-db"):
        from .storage_cli import main as storage_main
        storage_main(sys.argv[1], sys.argv[2:])
    if sys.argv[1:2] == ["file-source-secret"]:   # 给外部文件来源存密钥（docs/files-across-platforms.md 第 4 节）
        file_source_secret(sys.argv[2:])
        return
    if sys.argv[1:2] == ["migrate"]:   # matrix migrate workdirs | export | purge-legacy（docs/cloud-runtime.md 第 10 节）
        from .migrate import main as migrate_main
        migrate_main(sys.argv[2:])
        return
    p = argparse.ArgumentParser(description="Matrix：Agent 协作网络")
    p.add_argument("--runtime", choices=["dsh", "scripted"], default="dsh")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--data", default=None, help="数据目录；默认 MATRIX_DATA，没有就用 .matrix（只有改名前的 .agentnet 时沿用它）")
    p.add_argument("--dsh-bin", default="dsh")
    p.add_argument("--models", default=compat.env("MODELS"),
                   help="云侧预置模型目录（JSON，改了就生效）；默认 <data>/models.json，没有就不限制")
    p.add_argument("--connectors", default=compat.env("CONNECTORS"),
                   help="云端连接器目录（JSON，改了就生效）；默认 <data>/connectors.json，没有就不提供云端连接器")
    p.add_argument("--plugins", default=compat.env("PLUGINS"),
                   help="项目插件目录（JSON，改了就生效）；默认 <data>/plugins.json，没有就只能上传插件包")
    p.add_argument("--fetch", default=compat.env("FETCH"),
                   help="抓取白名单（JSON，改了就生效）；默认 <data>/fetch.json，没有就用 dsh 自带的 web_fetch（只抓公网）")
    p.add_argument("--platforms", default=compat.env("PLATFORMS"),
                   help="外部 Agent 平台目录（JSON，改了就生效）；默认 <data>/agent-platforms.json，没有就不能接外部平台的 Agent")
    p.add_argument("--file-sources", default=compat.env("FILE_SOURCES"),
                   help="外部文件来源目录（JSON，改了就生效，docs/files-across-platforms.md）；默认 <data>/file-sources.json，"
                        "没有就没有 fetch_file")
    p.add_argument("--login", default=compat.env("LOGIN"),
                   help="公司账号登录的配置（JSON，改了就生效）；默认 <data>/login.json，没有就只有邮箱密码")
    p.add_argument("--harnesses", default=compat.env("HARNESSES"),
                   help="追加的自定义 harness（外部驱动，docs/device-driver-authoring.md）：id=显示名,id2；默认只有内置的三个")
    p.add_argument("--admins", default=compat.env("ADMINS"),
                   help="管理员邮箱（逗号分隔），能看 /admin 管理后台；默认最早注册的那个人")
    # 只在容器里改：容器内监听 0.0.0.0 才能被同一 compose 网络里的反向代理访问；端口不对宿主机发布
    p.add_argument("--host", default=compat.env("HOST", "127.0.0.1"))
    p.add_argument("--store", default=None,
                   help="状态存在哪：json（state.json）/ sqlite（<data>/matrix.db）/ sqlite:<路径> / postgresql://…；"
                        "默认读 MATRIX_STORE，没有就是 json。库是空的而有 state.json 时首次启动自动导入（docs/reference/storage.md）")
    p.add_argument("--sandbox", default=None, choices=["off", "local", "docker"],
                   help="云侧执行面：local = 每个执行单元一个本机子进程沙箱（外层 bwrap）；docker = 每个执行单元一个容器，"
                        "经沙箱管理器 matrix-sandboxd（MATRIX_SANDBOXD_SOCKET）；默认读 MATRIX_CLOUD_SANDBOX，没有就 off")
    args = p.parse_args()
    args.data = args.data or compat.data_dir()
    try:
        add_harnesses(args.harnesses)
    except ValueError as e:
        p.error(str(e))

    network = build_network(args.runtime, args.data, args.port, args.dsh_bin, models=args.models,
                            connectors=args.connectors, plugins=args.plugins, admins=args.admins, fetch=args.fetch,
                            platforms=args.platforms, sandbox=args.sandbox, host=args.host, store=args.store,
                            file_sources=args.file_sources)
    if network.sandbox is not None:
        rep = network.sandbox_report()
        print(f"[matrix] 云侧执行面：{rep['backend']} 后端（{rep['note']}）")
    print(f"Matrix → http://127.0.0.1:{args.port}  (runtime={network.runtime.name}, data={args.data})")
    st = network.store.metrics()
    print(f"状态存储：{st['backend']}（{st['path']}，从 {network.store.loaded_from or '全新'} 读入）")
    if args.runtime == "dsh" and shutil.which(args.dsh_bin) is None:  # 不然启动正常，到第一轮才 FileNotFoundError
        print(f"[matrix] 警告：找不到 dsh（--dsh-bin {args.dsh_bin}，PATH={os.environ.get('PATH', '')}）："
              f"云侧 Agent 每一轮都会失败。装好 dsh 或用 --dsh-bin 指到它，再跑 matrix-dsh-check 确认", file=sys.stderr)
    if args.runtime == "dsh":  # 云侧运行有没有读隔离（MATRIX_CLOUD_ISOLATION，docs/cloud-runtime.md 第 8 节阶段 0）
        iso = network.cloud_isolation()
        print(f"云侧读隔离（{iso['mode']}）：{'有' if iso['active'] else '没有'}。{iso['note']}",
              file=sys.stdout if iso["active"] else sys.stderr)
    catalog = network.models
    if catalog.active:
        print(f"预置模型：{catalog.path}（{len(catalog.presets())} 个）")
    if network.connectors.specs():
        print(f"云端连接器：{network.connectors.path}（{len(network.connectors.specs())} 个）")
    if (policy := network.fetch.policy()) is not None:
        print(f"抓取白名单：{network.fetch.path}（{'、'.join(policy.allow_entries()) or '空'}"
              f"{'' if policy.public else '，不抓公网'}{'，替代自带的 web_fetch' if policy.replace_builtin else ''}）")
    if network.platforms.items():
        print(f"外部 Agent 平台：{network.platforms.path}（{len(network.platforms.items())} 个）")
    if network.file_sources.items():
        print(f"外部文件来源：{network.file_sources.path}（{len(network.file_sources.items())} 个）")
    for problem in network.file_config_problems():
        print(f"[matrix] 文件来源配置：{problem}")
    if network.plugin_dir_catalog.items():
        print(f"项目插件目录：{network.plugin_dir_catalog.path}（{len(network.plugin_dir_catalog.items())} 个）")
    network.start_scheduler()
    im = ImBridge(network)
    im.start()
    if im.driver_errors:
        print(f"有 IM 驱动没加载上：{im.driver_errors}")
    login = LoginService(Path(args.login).resolve() if args.login else network.store.root / "login.json")
    if login.providers():
        print(f"公司账号登录：{login.path}（{'、'.join(p.name for p in login.providers())}"
              f"{'' if login.password_login else '，邮箱密码只留给管理员'}）")
    if login.driver_errors:
        print(f"有登录驱动没加载上：{login.driver_errors}")
    # 端侧 Agent 用 publish_file 发布时，连接器把整个文件 base64 放在一条消息里回传：默认 16 MiB 装不下 FILE_LIMIT 的文件，
    # 超了 uvicorn 会直接断开这条连接
    config = uvicorn.Config(create_app(network, im, login), host=args.host, port=args.port, log_level="warning",
                            timeout_graceful_shutdown=3, ws_max_size=FILE_LIMIT * 4 // 3 + 1_000_000)
    try:
        MatrixServer(config, network).run()
    finally:
        network.store.close()   # 数据库存储：事件落完、关连接


if __name__ == "__main__":
    main()
