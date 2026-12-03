"""给业务系统的接口文档（docs/api-for-business-systems.md）要和代码对得上：写了的接口都在，请求体的字段都写了。"""
import re
from pathlib import Path

from matrix import server
from matrix.engine import Network
from matrix.runtime import ScriptedRuntime

DOC = Path(__file__).resolve().parent.parent / "docs" / "api-for-business-systems.md"


def test_documented_endpoints_exist(tmp_path: Path):
    """每个 `#### METHOD /路径` 小节对应一条真的路由。"""
    app = server.create_app(Network(ScriptedRuntime(lambda call: "ok"), tmp_path, seed=False))
    routes = {(m, r.path) for r in app.routes for m in getattr(r, "methods", None) or ()}
    heads = re.findall(r"^#### `(GET|POST|PATCH|PUT|DELETE) (/api/[^`]+)`", DOC.read_text(encoding="utf-8"), re.M)
    assert len(heads) >= 25
    missing = [f"{m} {p}" for m, p in heads if (m, p) not in routes]
    assert not missing, f"文档里写了、代码里没有的接口：{missing}"


def test_documented_request_fields_cover_the_models():
    """请求体模型里的字段都在对应小节里写了（新加字段要同步改文档）。只给 Matrix 网页用的字段列在 skip 里。"""
    text = DOC.read_text(encoding="utf-8")
    sections = {m.group(1): m.group(2) for m in re.finditer(r"^#### `([A-Z]+ /api/[^`]+)`(.*?)(?=^#### |^### |^## |\Z)",
                                                             text, re.M | re.S)}
    skip = {"model", "device_runtime", "harness", "skills", "connections", "subscriptions", "join"}
    cases = {
        "POST /api/agents": server.AgentIn, "PATCH /api/agents/{agent_id}": server.AgentPatch,
        "POST /api/projects": server.ProjectIn, "PATCH /api/projects/{project_id}": server.ProjectPatch,
        "POST /api/projects/{project_id}/members": server.MemberIn,
        "POST /api/projects/{project_id}/refs": server.RefIn,
        "POST /api/projects/{project_id}/invitations": server.InviteIn,
        "POST /api/projects/{project_id}/invitation": server.RespondIn,
        "POST /api/projects/{project_id}/sessions": server.SessionIn,
        "PATCH /api/sessions/{conv_id}": server.SessionPatch,
        "POST /api/conversations/{conv_id}/messages": server.MessageIn,
        "POST /api/questions/{question_id}": server.AnswerIn,
        "POST /api/conversations": server.ConversationIn,
    }
    for head, model in cases.items():
        body = sections[head]
        missing = [f for f in model.model_fields if f not in skip and f"`{f}`" not in body]
        assert not missing, f"{head} 的文档没写这些请求字段：{missing}"


CONV_DOC = DOC.parent / "conversation-api.md"


def test_conversation_doc_endpoints_exist(tmp_path: Path):
    """会话接口文档（docs/conversation-api.md）第五节的每个 `### 5.N `METHOD /路径`` 对应一条真的路由。"""
    app = server.create_app(Network(ScriptedRuntime(lambda call: "ok"), tmp_path, seed=False))
    routes = {(m, r.path) for r in app.routes for m in getattr(r, "methods", None) or ()}
    heads = re.findall(r"^### 5\.\d+ `(GET|POST|PATCH|PUT|DELETE) (/api/[^`]+)`", CONV_DOC.read_text(encoding="utf-8"), re.M)
    assert len(heads) >= 12
    missing = [f"{m} {p}" for m, p in heads if (m, p) not in routes]
    assert not missing, f"文档里写了、代码里没有的接口：{missing}"


def test_conversation_doc_request_fields_cover_the_models():
    """会话接口的请求体字段都在对应小节里写了（新加字段要同步改文档）。"""
    text = CONV_DOC.read_text(encoding="utf-8")
    sections = {m.group(1): m.group(2) for m in re.finditer(r"^### 5\.\d+ `([A-Z]+ /api/[^`]+)`(.*?)(?=^### |^## |\Z)",
                                                             text, re.M | re.S)}
    cases = {
        "POST /api/projects/{project_id}/sessions": server.SessionIn,
        "PATCH /api/sessions/{conv_id}": server.SessionPatch,
        "POST /api/conversations/{conv_id}/messages": server.MessageIn,
        "POST /api/questions/{question_id}": server.AnswerIn,
        "POST /api/conversations/{conv_id}/resume": server.ResumeIn,
        "POST /api/conversations": server.ConversationIn,
    }
    for head, model in cases.items():
        body = sections[head]
        missing = [f for f in model.model_fields if f"`{f}`" not in body]
        assert not missing, f"{head} 的文档没写这些请求字段：{missing}"
    assert "`selected`" in sections["POST /api/questions/{question_id}"]  # AnswerItemIn


def test_every_event_type_is_documented():
    """代码里发出的每种事件，都在 api-for-business-systems.md 的“事件参考”里写了结构（新加事件要同步改文档）。"""
    src = Path(server.__file__).resolve().parent
    code = "\n".join(p.read_text(encoding="utf-8") for p in [*src.glob("*.py"), *src.glob("im/*.py")])
    types = set()
    for m in re.finditer(r'bus\.(?:emit|publish)\(\s*("[a-z_.]+"(?:\s+if\s+[^"]+?\s+else\s+"[a-z_.]+")?)', code):
        types.update(re.findall(r'"([a-z_]+\.[a-z_]+)"', m.group(1)))
    assert len(types) >= 45
    text = DOC.read_text(encoding="utf-8")
    ref = text[text.index("#### 事件参考"):]
    missing = sorted(t for t in types if f"`{t}`" not in ref)
    assert not missing, f"这些事件没写进事件参考：{missing}"


TASK_DOC = DOC.parent / "task-tracking-api.md"


def test_task_tracking_doc_endpoints_exist(tmp_path: Path):
    """任务全览文档（docs/task-tracking-api.md）标题里写的接口都在；要请求体的接口字段都写了。"""
    app = server.create_app(Network(ScriptedRuntime(lambda call: "ok"), tmp_path, seed=False))
    routes = {(m, r.path.replace(":path}", "}")) for r in app.routes for m in getattr(r, "methods", None) or ()}
    text = TASK_DOC.read_text(encoding="utf-8")
    heads = [h for line in text.splitlines() if line.startswith("#")
             for h in re.findall(r"`(GET|POST|PATCH|PUT|DELETE) (/api/[^`]+)`", line)]
    assert len(heads) >= 10
    missing = [f"{m} {p}" for m, p in heads if (m, p) not in routes]
    assert not missing, f"文档里写了、代码里没有的接口：{missing}"
    sections = {m.group(1): m.group(2) for m in re.finditer(r"^#{3,4} [^`\n]*`([A-Z]+ /api/[^`]+)`(.*?)(?=^#{2,4} |\Z)",
                                                             text, re.M | re.S)}
    cases = {"POST /api/requests/{request_id}/review": server.ReviewIn,
             "PUT /api/requests/{request_id}/project": server.AssignIn,
             "POST /api/tasks/{task_id}/retry": server.NoteIn}
    for head, model in cases.items():
        missing = [f for f in model.model_fields if f"`{f}`" not in sections[head]]
        assert not missing, f"{head} 的文档没写这些请求字段：{missing}"
