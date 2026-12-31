// Matrix UI：网络图 / Agent 管理 / 项目管理 / 对话管理。状态来自 /api/network，事件流驱动刷新。
import { renderMarkdown, mapText } from "./md.js";

const $ = (s, el = document) => el.querySelector(s);
const svgNS = "http://www.w3.org/2000/svg";
const S = { snap: null, view: "network", agentSel: null, projectSel: null, convId: null, conv: null, sel: null, running: new Map() };
const STATUS_CN = { running: "执行中", in_review: "待验收", completed: "已完成", failed: "失败", rejected: "已拒绝",
  idle: "空闲", busy: "运行中", thinking: "思考中", waiting: "等委托", pending: "待审核", approved: "已批准" };
const modelLabel = (m) => m ? `${m.provider} / ${m.model}${m.reasoning_effort ? ` · ${m.reasoning_effort}` : ""}` : "";
// 项目的识别色：tokens.css 里的 --project-1 … --project-6（docs/design-system.md）
const PROJECT_COLORS = [1, 2, 3, 4, 5, 6].map((n) => `var(--project-${n})`);

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pill = (st) => `<span class="pill status ${esc(st)}">${esc(STATUS_CN[st] || st)}</span>`;
const initial = (name) => esc([...String(name || "?").replace(/ Agent$/, "").trim()][0] || "?").toUpperCase();
const avatar = (name, cls = "") => `<span class="avatar ${cls}" aria-hidden="true">${initial(name)}</span>`;
const placeholder = (text) => `<div class="placeholder"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M5 7.5h14M5 12h9M5 16.5h6"/></svg>${text}</div>`;
const tags = (xs, cls = "") => (xs || []).map((x) => `<span class="tag ${cls}">${esc(x)}</span>`).join("") || '<span class="muted">无</span>';
const agent = (id) => S.snap?.agents.find((a) => a.id === id);
const proj = (id) => S.snap?.projects.find((g) => g.id === id);
const aname = (id) => agent(id)?.name || S.conv?.agent_names?.[id] || id || "（未知）";
// 项目的对话（群聊、自己的项目会话）开在项目页的“对话”标签里；私聊、助理和归档的对话在对话视图
const convOf = (id) => !id ? null : S.snap?.conversations.find((x) => x.id === id) || (S.conv && S.conv.id === id && !S.conv.loading ? S.conv : null);
const inProject = (c) => !!c && (c.kind === "project" || c.kind === "session" || c.kind === "routine") && !!c.project_id && !c.archived && !!proj(c.project_id);
// 对话现在看得见吗：对话视图，或者项目页的“对话”标签
const chatShown = () => S.view === "chats"
  || (S.view === "projects" && !!S.convId && S.assets?.pid === S.projectSel && S.assets?.tab === "chat");
const gcolor = (id) => PROJECT_COLORS[Math.max(0, S.snap.projects.findIndex((g) => g.id === id)) % PROJECT_COLORS.length];

// 错误带上 HTTP 状态码（断网、超时为 0）：调用方据此区分“确实不存在”（404）和“这次没拿到”。
// 慢网、网关（如反向代理连不上后端时的 502）下后者很常见，不能当成前者显示。
const API_TIMEOUT_MS = 30000;
// 快捷键的修饰键按系统显示：Mac 是 ⌘，Windows / Linux 是 Ctrl（两种按法都接，见 bindComposer）
const IS_MAC = /mac|iphone|ipad|ipod/i.test(navigator.userAgentData?.platform || navigator.platform || navigator.userAgent);
const MOD_KEY = IS_MAC ? "⌘" : "Ctrl";
const SEND_HINT = `<kbd>${MOD_KEY}</kbd> <kbd>Enter</kbd> 发送`;
const httpError = (message, status) => Object.assign(new Error(message), { status });

async function api(path, opts = {}) {
  if (opts.body && typeof opts.body !== "string" && !(opts.body instanceof Blob)) {  // 文件（附件上传）原样发送
    opts = { ...opts, body: JSON.stringify(opts.body), headers: { "Content-Type": "application/json" } };
  }
  let r;
  try {
    r = await fetch(path, { ...opts, signal: AbortSignal.timeout(opts.timeoutMs || API_TIMEOUT_MS) });
  } catch (e) {
    throw httpError(e?.name === "TimeoutError" ? "请求超时，请检查网络" : "网络连接失败，请检查网络", 0);
  }
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && !path.startsWith("/api/auth/")) {  // 登录过期 / 退出：回到登录页
    showGate("login");
    throw httpError("请先登录", 401);
  }
  if (!r.ok) {
    const d = data.detail;
    throw Object.assign(httpError(typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg).join("；")
      : r.status >= 500 ? `服务暂时不可用（${r.status}），请稍后重试` : `${r.status}`, r.status),
      data.confirm ? { confirm: data.confirm, digest: data.digest } : {});
  }
  return data;
}

// ---------- 登录（注册即有一个助理，不再引导创建第一个 Agent） ----------
function showGate(mode) {
  // 公司账号登录：部署方配了入口就在表单上方列出来；关了邮箱密码时表单收起，只留给管理员（点“管理员用邮箱和密码登录”展开）
  const L = S.info?.login || { providers: [], password: true };
  if (mode === "register" && !L.password) mode = "login";
  S.gate = mode;
  $("#gate").hidden = false;
  document.body.classList.add("gated");
  $("#auth-form").hidden = false;
  const reg = mode === "register", reset = mode === "reset";
  const sso = !reset && L.providers.length > 0, pw = reset || L.password || !sso || S.gatePassword;
  $("#auth-sso").hidden = !sso;
  $("#auth-sso").innerHTML = !sso ? "" : L.providers.map((p) =>
    `<a class="button" href="/api/auth/sso/${encodeURIComponent(p.id)}/start">用${esc(p.name)}登录</a>`).join("");
  $("#auth-title").textContent = reset ? "设置新密码" : reg ? "注册" : "登录";
  $("#auth-sub").textContent = reset ? `为 ${S.reset.email} 设一个新密码，设好后其他地方的登录都会退出。`
    : reg ? (S.info?.has_unclaimed ? "你是第一个注册的人，会接管这里已有的 Agent、项目和对话。"
    : "用邮箱和密码注册一个账号。") : !pw ? "用公司账号登录。" : sso ? "用公司账号登录，或者用邮箱和密码。" : "用邮箱和密码登录。";
  $("#auth-submit").textContent = reset ? "保存并登录" : reg ? "注册并登录" : "登录";
  $("#auth-switch-text").textContent = reg ? "已经有账号？" : "还没有账号？";
  $("#auth-switch").textContent = reg ? "登录" : "注册";
  $("#auth-switch").parentElement.hidden = reset || !L.password;
  $("#auth-forgot").hidden = mode !== "login" || !pw;
  $("#auth-admin").hidden = pw;
  $("#auth-email-field").hidden = reset || !pw;
  $("#auth-pass-field").hidden = $("#auth-submit").hidden = !pw;
  $('label[for="auth-pass"]').textContent = reset ? "新密码" : "密码";
  $("#auth-email").required = !reset && pw;
  $("#auth-pass").required = pw;
  $("#auth-email").value = reset ? S.reset.email : $("#auth-email").value;
  $("#auth-pass").autocomplete = reg || reset ? "new-password" : "current-password";
  $("#auth-error").textContent = "";
  if (pw) (reset ? $("#auth-pass") : $("#auth-email")).focus();
}

function hideGate() {
  S.gate = null;
  $("#gate").hidden = true;
  document.body.classList.remove("gated");
}

async function submitAuth(e) {
  e.preventDefault();
  const password = $("#auth-pass").value;
  try {
    if (S.gate === "reset") {
      await api("/api/auth/reset", { method: "POST", body: { token: S.reset.token, password } });
      S.reset = null;
    } else {
      await api(`/api/auth/${S.gate === "register" ? "register" : "login"}`, { method: "POST",
        body: { email: $("#auth-email").value, password } });
    }
    $("#auth-pass").value = "";
    await enter();
  } catch (err) { $("#auth-error").textContent = err.message; }
}

// 登录后：拿到身份（第一次会带上网络给的助理）
async function enter() {
  S.me = await api("/api/me");
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (!S.me.tz && tz) {  // 第一次：报上浏览器的时区，定时（包括注册时的早报）按它算
    api("/api/me/tz", { method: "PUT", body: { tz } }).then(() => { S.me.tz = tz; S.schedules = null; }).catch(() => {});
  }
  $("#me-email").textContent = S.me.email;
  $("#me-initial").textContent = (S.me.email[0] || "?").toUpperCase();
  $("#me-btn").title = S.me.email;
  $("#admin-link").hidden = !S.me.admin;
  if (!S.started) { S.started = true; await start(); }
  else { await reload(); route(); }
  hideGate();
}

async function init() {
  S.info = await api("/api/info");
  $("#auth-form").addEventListener("submit", submitAuth);
  $("#auth-switch").addEventListener("click", () => showGate(S.gate === "register" ? "login" : "register"));
  $("#logout").addEventListener("click", async () => {
    await api("/api/auth/logout", { method: "POST", body: {} }).catch(() => {});
    location.reload();
  });
  $("#auth-admin-btn").addEventListener("click", () => { S.gatePassword = true; showGate("login"); });
  // 公司账号登录没成：服务器带着原因跳回 /#login_error=<原因>
  const failed = location.hash.match(/^#login_error=(.*)$/);
  if (failed) {
    history.replaceState(null, "", location.pathname + location.search);
    showGate("login");
    try { $("#auth-error").textContent = decodeURIComponent(failed[1]); } catch { $("#auth-error").textContent = "登录没有成功"; }
    return;
  }
  // 管理员发的重置链接：/#reset=<令牌>。令牌在 # 后面，不进服务器日志；读到就从地址栏抹掉
  const m = location.hash.match(/^#reset=([\w-]+)$/);
  if (m) {
    history.replaceState(null, "", location.pathname + location.search);
    try {
      S.reset = { token: m[1], ...(await api("/api/auth/reset/check", { method: "POST", body: { token: m[1] } })) };
      return showGate("reset");
    } catch (err) {
      showGate("login");
      $("#auth-error").textContent = err.message;
      return;
    }
  }
  try { await enter(); }
  catch { showGate(S.info.has_users ? "login" : "register"); }
}

// 浅色 / 深色：初始值在 index.html 的 <head> 里定（避免闪烁）。用户点过就记住；没点过就跟着系统变。
function initTheme() {
  const btn = $("#theme-toggle"), root = document.documentElement;
  const paint = () => {
    $("#theme-label").textContent = root.dataset.theme === "light" ? "切换到深色模式" : "切换到浅色模式";
    // 插件页面跟着换（SDK 收到 theme 事件自己切换）；只发给网络自己的插件框，不发给外部页面标签
    document.querySelectorAll("iframe.plugin-frame").forEach((f) => {
      if (/^\/(plugin|release)-frame\//.test(new URL(f.src, location.href).pathname))
        f.contentWindow?.postMessage({ matrix: 1, event: "theme", data: { theme: root.dataset.theme } }, "*");
    });
  };
  btn.addEventListener("click", () => {
    root.dataset.theme = root.dataset.theme === "light" ? "dark" : "light";
    localStorage.setItem("theme", root.dataset.theme);
    paint();
  });
  matchMedia("(prefers-color-scheme: light)").addEventListener("change", (e) => {
    if (localStorage.getItem("theme")) return;
    root.dataset.theme = e.matches ? "light" : "dark";
    paint();
  });
  paint();
}

async function start() {
  const info = S.info;
  S.defaultModel = info.default_model;
  $("#runtime").textContent = info.runtime;
  $("#runtime").title = `运行时：${info.runtime}${info.default_model ? `；未单独配置模型的 Agent 使用 ${modelLabel(info.default_model)}` : ""}`;
  $("#board-agent").addEventListener("change", () => { S.boardAgent = $("#board-agent").value; renderBoard(); });
  $("#board-project").addEventListener("change", () => { S.boardProject = $("#board-project").value; renderBoard(); });
  // 走 URL 而不是直接 show()：否则切回对话页时 URL 还停在 "#network"，
  // 刷新后会被路由回网络图。
  document.querySelectorAll(".tab[data-view]").forEach((b) => b.addEventListener("click", () => { location.hash = b.dataset.view; }));
  setupMore();
  setupAccount();
  bindRoutines();
  $("#agent-new").addEventListener("click", () => { S.agentSel = null; S.agentNew = "agent"; renderAgentEditor(true); renderAgents(); });
  // 外部平台的 Agent（docs/remote-agents.md）：部署方登记了平台才出现入口
  api("/api/agent-platforms").then((ps) => { S.platforms = ps; $("#agent-remote").hidden = !ps.length; }).catch(() => { S.platforms = []; });
  $("#agent-remote").addEventListener("click", () => { S.agentSel = null; S.agentNew = "remote"; renderAgentEditor(true); renderAgents(); });
  const upMine = (folder) => pickDefinitionPackage("/api/me/skills", folder).then(async (x) => {
    if (!x) return; S.skillSel = x.name; await loadMine(true); renderSkillsView();
  }).catch((e) => alert(e.message));
  $("#skill-new").addEventListener("click", () => upMine(false));
  $("#conn-custom").addEventListener("click", () => { S.connPanel = "__custom"; S.connSel = null; renderConnectorsView(); $("#cu-name")?.focus(); });
  $("#skill-new-dir").addEventListener("click", () => upMine(true));
  // 设备详情里的服务标签：跳到连接器页并选中它
  document.addEventListener("click", (e) => {
    const t = e.target.closest("[data-conn]");
    if (t) { S.connSel = t.dataset.conn; S.connPanel = null; }
    const tab = e.target.closest("[data-pagetab]");  // 从别处跳到项目页的某个标签
    if (tab) S.pendingTab = tab.dataset.pagetab;
  });
  $("#device-new").addEventListener("click", () => {
    if (S.devicePanel?.token && !confirm("设备授权码还没确认复制，离开后就再也看不到了。确定离开？")) return;
    S.devicePanel = "new"; renderDeviceDetail();
  });
  $("#project-new").addEventListener("click", () => { S.projectSel = null; S.projectNew = true; renderProjectsView(); renderProjectEditor(true); });
  $("#project-quick").addEventListener("click", () => { S.projectSel = null; S.newProject = true; location.hash = "projects"; });
  $("#tab-members").addEventListener("click", () => sideTab("members"));
  initTheme();
  $("#tab-task").addEventListener("click", () => sideTab("task"));
  bindComposer();
  bindAttachments();
  $("#msg-form").addEventListener("submit", sendMsg);
  window.addEventListener("resize", () => S.view === "network" && renderGraph());
  window.addEventListener("hashchange", route);
  await reload();
  loadModels();
  route();
  connect();
}

// 云侧预置模型目录：部署方维护的 models.json，改了即生效。active=false 时云侧照旧自由填写。
async function loadModels() {
  try {
    const m = await api("/api/models");
    const changed = JSON.stringify(m) !== JSON.stringify(S.models);
    S.models = m;
    if (changed && S.view === "agents") renderAgentsView();
  } catch { S.models = S.models || null; }
}

function route() {
  const hash = location.hash.slice(1);
  const PLAIN = ["network", "projects", "blueprints", "releases", "board", "routines", "agents", "skills", "connectors", "devices"];
  // 参照 Raft：#g-<项目> 打开项目的群聊，#dm-<Agent> 打开和它的私聊（第一次打开时创建）
  // #pair=<配对码>：连接器 setup 打开的批准页（docs/device-runtimes.md 第 2.5 节）
  const pair = hash.match(/^pair=([A-Za-z0-9-]{4,16})$/);
  if (pair) {
    S.devicePanel = { pair: pair[1] };
    S.convId = null; S.conv = null;
    show("devices");
    return;
  }
  if ((!hash || hash === "home") && S.me?.assistant_id) {  // 侧栏顶部的“助理”：和助理的私聊（第一次打开时创建）
    location.replace(`#dm-${S.me.assistant_id}`);
    return;
  }
  const m = hash.match(/^(p|dm)-(.+)$/);
  if (m) {
    const body = m[1] === "p" ? { project_id: m[2] } : { agent_id: m[2] };
    const still = () => location.hash === `#${hash}`;
    api("/api/conversations", { method: "POST", body })
      .then((c) => {
        if (!still()) return;
        if (S.snap && !S.snap.conversations.some((x) => x.id === c.id)) S.snap.conversations.push(c);  // 下面的路由要知道它属于哪个项目
        location.replace(`#${c.id}`);
      })
      .catch((err) => { if (still()) { alert(err.message); location.replace("#network"); } });
    return;
  }
  if (deletedConvs.has(hash)) { location.replace("#" + deletedConvs.get(hash)); return; }
  if (hash.startsWith("conv-")) {
    // 先定下 convId 再切视图：hashchange 事件可能晚于哈希变化抵达，
    // 若让 show() 在这里改 URL，会与后续事件撞车并回退到别的视图。
    S.convId = hash;
    const cv = convOf(hash);
    if (inProject(cv)) {  // 项目的群聊和项目会话：项目页的“对话”标签
      S.projectSel = cv.project_id; S.projectEdit = false; S.projectNew = false; S.pendingTab = "chat";
      show("projects");
    } else show("chats");
    if (S.conv?.id !== hash) openConv(hash);
  } else {
    // 切到普通视图时清掉选中的对话，否则 URL 与画面会不一致。
    // #project-<项目> 打开项目页（可收藏、刷新、前进后退）；#projects 是项目列表
    // #project-<项目>/<标签> 打开项目页的某个标签（刷新还在原处）；不带标签就是“对话”
    const page = hash.match(/^project-([^/]+)(?:\/(.+))?$/), rel = hash.match(/^release-(.+)$/), bp = hash.match(/^blueprint-(.+)$/);
    const rts = hash.match(/^routines-(.+)$/);  // #routines-<项目>：“定时任务”页按这个项目筛选（项目页的入口）
    if (rts) { S.routineFilter = { filter: "", project: rts[1] }; S.routines = null; }
    else if (hash === "routines" && S.routineFilter?.project) { S.routineFilter = { ...S.routineFilter, project: "" }; S.routines = null; }  // 侧栏入口：看全部
    if (page?.[2]) S.pendingTab = decodeURIComponent(page[2]);
    S.convId = null; S.conv = null;
    S.projectSel = page ? page[1] : null; S.projectEdit = false;
    if (page) S.projectNew = false;
    S.releaseSel = rel ? rel[1] : null;
    S.blueprintSel = bp ? bp[1] : null;
    if (!rel) S.releaseFrame = null;
    show(rts ? "routines" : page ? "projects" : rel ? "releases" : bp ? "blueprints" : hash === "releases" ? "projects"
      : PLAIN.includes(hash) ? hash : "network");
  }
}

function show(view) {
  S.view = view;
  // 对话不是导航 tab：群聊与私聊常驻左栏，点哪个开哪个。
  const navView = view === "releases" ? "projects" : view;  // 对外页面从“项目”里进，没有自己的入口
  document.querySelectorAll(".tab[data-view]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === navView)));
  const inMore = $(`#more-menu [data-view="${view}"]`);  // 当前视图收在“更多”里：“更多”也亮起，并写出是哪一个
  $("#nav-more").setAttribute("aria-pressed", String(!!inMore));
  $("#more-cur").textContent = inMore ? inMore.textContent.trim() : "";
  document.querySelectorAll(".view").forEach((v) => { v.hidden = v.id !== `view-${view}`; });
  if (view !== "chats" && !(view === "projects" && S.convId)) history.replaceState(null, "", view === "projects" && proj(S.projectSel) ? `#project-${S.projectSel}`
    : view === "releases" && S.releaseSel ? `#release-${S.releaseSel}`
    : view === "blueprints" && S.blueprintSel ? `#blueprint-${S.blueprintSel}`
    : view === "routines" && S.routineFilter?.project ? `#routines-${S.routineFilter.project}` : `#${view}`);
  if (view === "agents") loadModels();
  if (["agents", "skills", "connectors", "projects", "chats", "devices"].includes(view)) loadMine();
  render();
}

async function reload() {
  const snap = await api("/api/network");
  snap.conversations = snap.conversations.filter((c) => !deletedConvs.has(c.id));
  S.snap = snap;
  if (S.me && !agent(S.me.assistant_id)) S.me = await api("/api/me");  // 第一个 Agent 创建 / 助理被删后服务端会重新指定
  if (S.convId) await loadConv(S.convId);
  render();
}

function render() {
  if (!S.snap) return;
  const busy = S.snap.agents.filter((a) => a.status === "busy").length;
  if (!S.linkLost) $("#live").textContent = busy ? `${busy} 个 Agent 运行中` : "全部空闲";
  $("#live").classList.toggle("busy", busy > 0);
  renderConvList();
  const todo = (S.snap.approvals || []).length + (S.snap.questions || []).length + (S.snap.proposals || []).filter((p) => p.status === "pending").length
    + (S.snap.invitations || []).length + (S.snap.drafts || []).length + (S.snap.held || []).length
    + S.snap.projects.filter(isHost).reduce((n, g) => n + (g.suggestions || []).filter((x) => x.status === "pending").length, 0);
  $("#todo-count").hidden = !todo;
  $("#todo-count").textContent = todo;
  $("#todo-count").setAttribute("aria-label", `${todo} 件待处理`);
  ({ network: renderGraph, projects: renderProjectsView, board: loadBoard, agents: renderAgentsView,
     chats: renderChats, devices: renderDevicesView, skills: renderSkillsView, connectors: renderConnectorsView, routines: renderRoutinesView,
     releases: renderReleasesView, blueprints: renderBlueprintsView })[S.view]();
}

const REQ_OPEN = (r) => r.status === "in_progress" || r.status === "in_review";

// ---------- 看板（参照 Raft task board） ----------
// 看板只有人交代的、有交付目标的事（Agent 认定后登记）；Agent 之间的委托只在任务详情里展示。
const BOARD_COLS = [
  { key: "running", title: "进行中", match: (r) => r.status === "in_progress" },
  { key: "in_review", title: "待验收", match: (r) => r.status === "in_review" },
  { key: "completed", title: "已完成", match: (r) => r.status === "completed" },
  { key: "cancelled", title: "已取消", match: (r) => r.status === "cancelled" },  // 取消不是出错：用中性色
];
const REQ_CN = { in_progress: "进行中", in_review: "待验收", completed: "已完成", cancelled: "已取消" };
const reqPillOf = (r) => reqPill(r.status);
const reqPill = (st) => `<span class="pill status ${st === "in_progress" ? "running" : esc(st)}">${REQ_CN[st] || esc(st)}</span>`;

async function loadBoard() {
  try { S.board = await api("/api/board"); } catch { return; }
  renderBoard();
}

function renderBoard() {
  const b = S.board;
  if (!b || S.view !== "board") return;
  // 筛选：接任务的 Agent
  const ids = [...new Set(b.requests.map((r) => r.agent_id))];
  const sel = $("#board-agent"), want = S.boardAgent || "";
  sel.innerHTML = `<option value="">全部 Agent</option>` + ids.map((id) => `<option value="${esc(id)}">${esc(aname(id))}</option>`).join("");
  sel.value = ids.includes(want) ? want : "";
  // 筛选：项目（none = 不属于项目）
  const psel = $("#board-project"), pwant = S.boardProject || "";
  const popts = [["", "全部项目"], ...S.snap.projects.map((pj) => [pj.id, pj.name]), ["none", "不属于项目"]];
  psel.innerHTML = popts.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
  psel.value = popts.some(([v]) => v === pwant) ? pwant : "";
  const inProject = (r) => !psel.value || (psel.value === "none" ? !r.project_id : r.project_id === psel.value);
  const reqs = b.requests.filter((r) => (!sel.value || r.agent_id === sel.value) && inProject(r));

  // 待我处理：工作区外溢申请、共享项目里用我的连接器（我是 Agent 所有者）+ 我对话里的 Agent 提议
  const todo = [
    ...(b.questions || []).map((q) => `<li class="todo-item approval">${questionBody(q, true, true)}</li>`),
    ...b.approvals.map((ap) => `<li class="todo-item approval">${approvalBody(ap, true, true)}</li>`),
    ...b.proposals.map((p) => `<li class="todo-item">${avatar(aname(p.proposer_id), "sm")}<span><b>${esc(aname(p.proposer_id))}</b> ${p.kind === "plugin" ? "提议装插件" : "提议新建"}
      「${esc(p.plugin?.title || p.name)}」</span><a class="button sm" href="#${esc(p.conversation_id)}">去审核</a></li>`),
    ...(b.invitations || []).map((iv) => `<li class="todo-item"><span class="avatar sm group" aria-hidden="true">#</span>
      <span><b>${esc(iv.host)}</b> 邀请你加入项目「${esc(iv.name)}」${iv.description ? `<span class="muted"> · ${esc(iv.description)}</span>` : ""}</span>
      <span class="actions"><button type="button" class="sm" data-inv="${esc(iv.project_id)}" data-ok="1">接受</button>
        <button type="button" class="ghost sm" data-inv="${esc(iv.project_id)}" data-ok="0">拒绝</button></span></li>`),
    ...(b.drafts || []).map((d) => `<li class="todo-item">${avatar(d.agent_name, "sm")}<span><b>${esc(d.agent_name)}</b>
      起草了发往「${esc(d.project_name)}」的消息，等你确认</span><a class="button sm" href="#${esc(d.home_id)}">去确认</a></li>`),
    ...(b.held || []).map((h) => h.conversation_id
      ? `<li class="todo-item">${avatar(h.agent_name, "sm")}<span><b>${esc(h.agent_name)}</b> 在「${esc(h.project_name)}」的回复用到了别处的资料，等你确认</span>
        <a class="button sm" href="#${esc(h.conversation_id)}">去确认</a></li>`
      : heldCard(h).replace('<li class="msg proposal">', '<li class="todo-item held">')),
    ...(b.suggestions || []).map((x) => `<li class="todo-item"><span class="avatar sm group" aria-hidden="true">#</span>
      <span><b>${esc(x.by_agent ? aname(x.by_agent) : "参与者")}</b> ${x.kind === "skill" ? `提议给「${esc(x.project_name)}」新增技能 <code>${esc(x.skill_name)}</code>` : `建议修改「${esc(x.project_name)}」的纲要`}</span>
      <a class="button sm" href="#project-${esc(x.project_id)}" data-pagetab="${x.kind === "skill" ? "skills" : "brief"}">去看看</a></li>`),
  ];
  $("#todo").hidden = !todo.length;
  const editing = $("#todo-list").contains(document.activeElement) && document.activeElement.matches("textarea, input");
  if (!editing) $("#todo-list").innerHTML = todo.join("");
  if (!editing) $("#todo-list").querySelectorAll("[data-inv]").forEach((btn) => btn.addEventListener("click", async () => {
    btn.parentElement.querySelectorAll("button").forEach((x) => { x.disabled = true; });
    try { await api(`/api/projects/${btn.dataset.inv}/invitation`, { method: "POST", body: { accept: btn.dataset.ok === "1" } }); }
    catch (err) { alert(err.message); }
    await loadBoard(); await reload();
  }));
  if (!editing) bindHeld($("#todo-list"), async () => { await loadBoard(); await reload(); });
  if (!editing) bindApprovals($("#todo-list"), loadBoard);
  if (!editing) bindQuestions($("#todo-list"), loadBoard);

  const card = (r) => `<li><button type="button" class="task-card ${S.reqSel === r.id ? "selected" : ""}" data-id="${esc(r.id)}">
      <span class="route">${avatar(r.agent_name, "xs")}<span class="name">${esc(r.agent_name)}</span></span>
      <span class="mission">${esc(r.title)}</span>
      <span class="meta">${r.project_name ? `<span class="proj">${esc(r.project_name)}</span>` : ""}
        <span>${esc(convWhere(r))}</span><span>${time(r.created_at)}</span>
        ${r.requester_id && r.requester_id !== S.me?.id ? `<span>${esc(r.requester)} 下发</span>` : ""}
        ${r.delegations ? `<span>委托 ${r.delegations}</span>` : ""}${r.revisions ? `<span>退回 ${r.revisions}</span>` : ""}</span>
    </button></li>`;
  $("#board-cols").innerHTML = BOARD_COLS.map((col) => {
    const xs = reqs.filter(col.match);
    return `<section class="board-col ${col.key}" aria-label="${col.title}">
      <h3>${col.title}<span class="count">${xs.length}</span></h3>
      <ul>${xs.map(card).join("") || '<li class="empty">无</li>'}</ul></section>`;
  }).join("");
  $("#board-cols").querySelectorAll(".task-card").forEach((btn) => btn.addEventListener("click", () => {
    S.reqSel = btn.dataset.id; S.taskSel = null; renderBoard();
  }));

  const busy = Object.entries(b.ledger || {});
  $("#busy").hidden = !busy.length;
  $("#busy-list").innerHTML = busy.map(([aid, items]) => `<li>${avatar(aname(aid), "sm")}<b>${esc(aname(aid))}</b>
    <span class="muted">同时在做 ${items.length} 件：</span>${items.map((it) => `<span class="tag">${esc(it.kind === "task" ? `委托：${it.what}` : it.what)}${it.user ? ` · ${esc(it.user)}` : ""}</span>`).join("")}</li>`).join("");
  if (S.reqSel && reqs.some((r) => r.id === S.reqSel)) renderRequest($("#board-detail"));
  else $("#board-detail").innerHTML = placeholder("点一张任务卡片，查看交付、验收，以及 Agent 为它发起的委托。");
}

// 任务出自哪里：私聊、项目会话或项目群聊
const convWhere = (r) => r.conversation_kind === "dm" ? "私聊" : r.conversation_kind === "session"
  ? `会话「${r.conversation_title}」` : `群聊「${r.conversation_title}」`;

// 任务的项目归属：项目里的跟随项目；私聊里的由下发的人手动归类
function reqProjectField(r, mine) {
  const label = r.project_name ? esc(r.project_name) : "";
  const hosted = S.snap.projects.filter(isHost);
  if (r.conversation_kind !== "dm" || !mine || !hosted.length)
    return label ? `<p class="muted">项目：${label}${r.conversation_kind === "dm" ? "" : "（跟随项目）"}</p>` : "";
  const opts = [["", "不属于项目"], ...hosted.map((pj) => [pj.id, pj.name])];
  return `<div class="field"><label for="req-proj">项目</label><select id="req-proj">${opts.map(([v, t]) =>
    `<option value="${esc(v)}" ${v === (r.project_id || "") ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></div>`;
}

// 用户任务详情：交代了什么、交付了什么、验收；为它发起的委托点开看（复用委托详情）
async function renderRequest(box = $("#board-detail")) {
  const id = S.reqSel;
  if (!id) return;
  if (box.contains(document.activeElement) && document.activeElement.matches("textarea")) return;  // 正在写退回意见
  const r = await api(`/api/requests/${id}`).catch(() => null);
  if (!r || S.reqSel !== id) return;
  const mine = !r.requester_id || r.requester_id === S.me?.id;
  const open = r.status === "in_progress" || r.status === "in_review";
  const cancelBtn = open && mine ? '<button type="button" class="danger" id="req-cancel">取消这个任务</button>' : "";
  box.innerHTML = `<h2 class="panel-title">${esc(r.title)} ${reqPillOf(r)}</h2>
    <p class="muted">${esc(r.agent_name)} 接下 · ${esc(convWhere(r))} · ${time(r.created_at)}
      ${r.requester_id && !mine ? ` · ${esc(r.requester)} 下发` : ""} · <a href="#${esc(r.conversation_id)}">打开对话</a></p>
    <dl><dt>交代的原话</dt><dd>${esc(r.message)}</dd><dt>交付要求</dt><dd>${esc(r.expected_outcome)}</dd>
      ${r.summary ? `<dt>交付说明</dt><dd class="md">${renderMarkdown(r.summary)}</dd>` : ""}
      ${r.revisions ? `<dt>返工</dt><dd>退回 ${r.revisions} 次${r.feedback ? ` · 最近意见：${esc(r.feedback)}` : ""}</dd>` : ""}</dl>
    ${reqProjectField(r, mine)}
    ${r.status === "in_review" && mine ? `<form id="req-review" class="stack">
      <div class="field"><label for="req-feedback">不满意的话，写明要改什么</label>
      <textarea id="req-feedback" rows="3" placeholder="${esc(r.agent_name)} 会在原会话里修改后重新交付"></textarea></div>
      <div class="actions"><button type="button" id="req-accept">验收通过</button><button type="submit" class="ghost">退回修改</button>${cancelBtn}</div></form>`
      : r.status === "in_review" ? `<p class="hint">等 ${esc(r.requester)} 验收。</p>${cancelBtn ? `<div class="actions">${cancelBtn}</div>` : ""}`
      : cancelBtn ? `<div class="actions">${cancelBtn}</div>` : ""}
    ${r.tasks.length ? `<h3>为它发起的委托 · ${r.tasks.length}</h3><div class="delegs">${r.tasks.map((t) => delegBtn(t, !!t.parent_task_id)).join("")}</div>
      <div id="req-task"></div>` : ""}
    <p class="error" role="alert"></p>`;
  const err = (e) => { $(".error", box).textContent = e.message; };
  const review = async (accept) => {
    try { await api(`/api/requests/${id}/review`, { method: "POST", body: { accept, feedback: accept ? "" : $("#req-feedback").value } }); await loadBoard(); }
    catch (e) { err(e); }
  };
  $("#req-proj", box)?.addEventListener("change", async (e) => {
    try { await api(`/api/requests/${id}/project`, { method: "PUT", body: { project_id: e.target.value || null } }); await loadBoard(); }
    catch (e2) { err(e2); }
  });
  $("#req-accept", box)?.addEventListener("click", () => review(true));
  $("#req-review", box)?.addEventListener("submit", (e) => { e.preventDefault(); review(false); });
  $("#req-cancel", box)?.addEventListener("click", async () => {
    if (!confirm("取消这个任务？Agent 已经在做的委托不会被打断。")) return;
    try { await api(`/api/requests/${id}/cancel`, { method: "POST", body: {} }); await loadBoard(); } catch (e) { err(e); }
  });
  box.querySelectorAll(".deleg").forEach((b) => b.addEventListener("click", () => {
    S.taskSel = b.dataset.id;
    box.querySelectorAll(".deleg").forEach((x) => x.classList.toggle("selected", x === b));
    renderTask($("#req-task"));
  }));
  if (S.taskSel && r.tasks.some((t) => t.id === S.taskSel)) renderTask($("#req-task"));
}

// 刷新节流：结构变化（Agent、项目、对话、委托状态）重拉整个快照；
// 运行过程（run.progress）只重拉当前打开的对话或委托，不碰其它视图。
const throttle = (fn, ms) => {
  let t = null, again = false;
  return () => {
    if (t) { again = true; return; }
    fn();
    t = setTimeout(() => { t = null; if (again) { again = false; fn(); } }, ms);
  };
};
const schedule = throttle(() => reload().catch(() => {}), 250);
const scheduleConv = throttle(() => refreshConv(), 250);
const scheduleTask = throttle(() => renderTask(), 400);
const scheduleThread = throttle(() => { if (chatShown()) renderThread(); }, 150);
// 同服务端 _live 的合并：工具结果只更新对应调用的状态，其余追加，最多留 200 步。
// 快照可能已经带上了这一步（取快照时步骤已记下、事件还没发出）：同一步（kind + call_id + ts）不重复加
function mergeStep(live, step) {
  if (step.kind === "result") {
    const s = [...live].reverse().find((x) => x.call_id === step.call_id);
    if (s) s.status = step.status;
    return;
  }
  if (live.some((x) => x.kind === step.kind && x.call_id === step.call_id && x.ts === step.ts)) return;
  live.push(step);
  if (live.length > 200) live.splice(0, live.length - 200);
}
// 正在打开的对话最近收到的过程步骤：重拉的快照比这些步骤旧时补回去（快照的 seq 之后的）
const stepLog = [];
function replaySteps(c) {
  for (const e of stepLog)
    if (e.conv === c.id && e.seq > (c.seq ?? 0) && c.live?.[e.aid]) mergeStep(c.live[e.aid], e.step);
}

// 逐字输出（临时事件，seq 为 null）：只更新打开着的对话里那个 Agent 的草稿，不碰续接点、不整个重拉。
// offset 对不上（错过了几批）就重拉一次对话，以服务端的草稿为准
function onDelta(d) {
  if (d.context !== "seat" || !chatShown() || S.conv?.id !== d.conversation_id || !S.conv.live) return;
  const typing = (S.conv.typing ||= {});
  const cur = typing[d.agent_id];
  if (d.done) delete typing[d.agent_id];  // 这一段说完：内容接着出现在过程里（run.progress）或回复里
  else if (cur && cur.stream_id === d.stream_id && cur.text.length === d.offset) cur.text += d.text;
  else if (d.offset === 0) typing[d.agent_id] = { stream_id: d.stream_id, text: d.text };
  else { scheduleConv(); return; }
  scheduleThread();
}

function onEvent(ev) {
  if (ev.seq == null) { if (ev.type === "message.delta") onDelta(ev.data); return; }
  S.seq = ev.seq;  // 事件流按序到达：最后收到的就是续接点（服务重启后序号会从头计）
  const d = ev.data;
  if (ev.type === "conversation.deleted") forgetConversation(d.conversation_id);
  if (ev.type === "device.connected" || ev.type === "device.disconnected") {
    // 设备上线会重新报告 harness 与 dsh 工作区：刷新设备列表，Agent 表单里的选项跟着更新（不重画表单）
    api("/api/devices").then((list) => { S.devices = list; if (S.view === "agents") S.syncWorkspace?.(); }).catch(() => {});
  }
  if (ev.type === "task.created" || ev.type === "task.updated") {
    if (d.task.status === "running" || d.task.status === "in_review") S.running.set(d.task.id, d.task);
    else S.running.delete(d.task.id);
  }
  if (ev.type === "run.progress") {
    if (chatShown() && d.conversation_id === S.convId) {
      // 群聊里人人都收得到过程：这一轮已经在显示时就地合进这一步，不再整个重拉对话（只有一轮开始时拉一次）
      if (d.context === "seat" && d.step) {
        stepLog.push({ seq: ev.seq, conv: d.conversation_id, aid: d.agent_id, step: d.step });
        if (stepLog.length > 400) stepLog.splice(0, stepLog.length - 400);
      }
      const live = d.context === "seat" && S.conv?.id === d.conversation_id ? S.conv.live?.[d.agent_id] : null;
      if (live && d.step) { mergeStep(live, d.step); scheduleThread(); } else scheduleConv();
    }
    if (d.context === "task" && d.context_id === S.taskSel) scheduleTask();
    return;
  }
  // 某个 Agent 的这一轮发言到了：它的实时过程就此结束，下一轮的第一步重拉一次，不接在这一轮后面
  if (ev.type === "message.added" && d.message?.agent_id && S.conv?.id === d.conversation_id && S.conv.live) {
    delete S.conv.live[d.message.agent_id];
    if (S.conv.typing) delete S.conv.typing[d.message.agent_id];  // 回复到了：打字中的草稿换成正式消息
  }
  if (ev.type === "request.updated") {
    if (S.view === "board") loadBoard();
    if (chatShown() && d.conversation_id === S.convId) scheduleConv();
    return;
  }
  if (ev.type === "tool.call" || ev.type === "runtime.invoke") return;  // 已由 run.progress 覆盖
  if (ev.type === "plugin.records") {  // 插件记录变了：通知正在看的插件页面自己刷新；插件管理页更新条数
    const f = S.pluginFrame;
    if (f?.el.isConnected && f.pid === d.project_id && f.name === d.plugin)
      f.el.contentWindow?.postMessage({ matrix: 1, event: "records.changed", data: { table: d.table } }, "*");
    if (S.view === "projects" && S.projectSel === d.project_id && S.assets?.tab === "plugins") renderProjectPage();
    return;
  }
  if (ev.type === "plugin.violation") return;
  if (ev.type === "blueprint.updated") {
    if (S.view === "blueprints") S.blueprintSel ? renderBlueprintPage(true) : renderBlueprintsView();
    return;
  }
  if (ev.type === "plugin.catalog" || ev.type === "plugin.submission") {  // 部署方目录 / 我的上架申请变了：插件管理页重新取
    if (ev.type === "plugin.catalog") S.pluginCatalog = undefined; else S.pluginSubs = undefined;
    if (S.view === "projects" && S.assets?.tab === "plugins") renderProjectPage();
    return;
  }
  if (ev.type === "release.updated") {  // 发布物变了（新版本、读者、反馈、撤回）：正在看的地方刷新
    if (S.view === "releases") S.releaseSel === d.release_id ? renderReleasePage() : renderReleasesView();
    if (S.view === "projects" && S.assets?.tab === "releases") renderProjectPage();
    return;
  }
  if (ev.type === "models.updated") { loadModels(); return; }  // 管理后台改了模型目录
  if (ev.type === "schedule.updated" || ev.type === "routine.updated") {  // 定时变了：助理与定时、“定时任务”页、项目页的计数
    if (ev.type === "schedule.updated") loadSchedules();
    if (S.view === "routines") { S.routineRuns = null; loadRoutines(); } else S.routines = null;
    if (d.count_changed && d.project_id) refreshRoutineCount(d.project_id);  // 只有建、删会改个数
    if (S.view === "projects" && S.assets?.tab === "routines" && (!d.project_id || d.project_id === S.assets.pid)) loadProjectRoutines(S.assets);
    return;
  }
  if (ev.type === "im.updated") { loadIm(); return; }
  if (ev.type === "draft.updated" && S.view === "board") loadBoard();
  if (ev.type === "question.updated" && S.view === "board") loadBoard();  // 有问题等我回答 / 问题答了：待我处理刷新
  if (ev.type === "held.updated") {
    if (S.view === "board") loadBoard();
    if (chatShown() && d.held?.conversation_id === S.convId) scheduleConv();
  }
  if (ev.type === "skills.updated" || ev.type === "connection.updated") { loadMine(true).then(schedule); return; }
  if (ev.type === "project.invited" && S.view === "board") loadBoard();
  if (ev.type === "project.left" && d.user_id === S.me?.id && S.conv?.project_id === d.project_id) {
    S.convId = null; S.conv = null; location.hash = "projects";  // 自己退出 / 被移出：离开这个项目
  }
  schedule();
  if (S.taskSel && ev.type === "task.updated" && d.task.id === S.taskSel) scheduleTask();
}

function connect() {
  clearTimeout(S.esRetry);
  S.es?.close();
  const es = S.es = new EventSource(`/api/events?since=${S.seq ?? S.snap.seq}`);
  es.onmessage = (m) => onEvent(JSON.parse(m.data));
  // 断开期间可能漏掉状态，重连后整体对齐一次（会连同当前对话一起重拉）。
  es.onopen = () => {
    S.esRetryN = 0;
    const lost = S.linkLost;
    S.linkLost = false;
    setLink(true);
    if (lost) schedule();
  };
  // 网络错误时浏览器会自己重连（带 Last-Event-ID）；但重连收到非 200（服务重启中、网关 502）时
  // EventSource 直接关闭、不再重试，页面从此不再刷新——这种情况由这里按退避重建连接。
  es.onerror = () => {
    setLink(false);
    if (es.readyState === EventSource.CLOSED && S.es === es) {
      const wait = Math.min(30000, 1000 * 2 ** Math.min(S.esRetryN = (S.esRetryN || 0) + 1, 5));
      S.esRetry = setTimeout(() => { if (S.es === es) connect(); }, wait);
    }
  };
}

// 网络恢复（换网、从休眠唤醒）时不等退避：立刻重连并对齐一次
window.addEventListener("online", () => {
  if (!S.snap) return;
  if (!S.es || S.es.readyState === EventSource.CLOSED) connect();
  schedule();
});

function setLink(ok) {
  if (!ok) S.linkLost = true;
  $("#live").classList.toggle("offline", !ok);
  if (!ok) $("#live").textContent = "连接中断，正在重连…";
  else render();
}

// ================= 网络图 =================
function el(tag, attrs = {}, parent) {
  const n = document.createElementNS(svgNS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (parent) parent.appendChild(n);
  return n;
}

function layout(svg) {
  const W = svg.clientWidth || 800, H = svg.clientHeight || 520;
  const agents = S.snap.agents, pos = {};
  pos.human = { x: 80, y: H / 2 - 16 };
  // Agent 排在面向“人”的椭圆弧上（-105°~105°），人到每个 Agent 的连线都不会穿过别的节点
  const cx = W * 0.38, cy = H / 2 - 16, rx = Math.max(160, W * 0.5), ry = Math.max(120, (H - 190) / 2);
  const n = agents.length, span = (Math.PI * 7) / 12;
  agents.forEach((a, i) => {
    const ang = n === 1 ? 0 : -span + (2 * span * i) / (n - 1);
    pos[a.id] = { x: cx + rx * Math.cos(ang), y: cy + ry * Math.sin(ang) };
  });
  return pos;
}

// 二次曲线，两端按节点半径收缩，箭头落在节点边缘而不是被节点盖住
function curve(p, q, bend = 0.12, trim = 26) {
  const mx = (p.x + q.x) / 2, my = (p.y + q.y) / 2, dx = q.x - p.x, dy = q.y - p.y;
  const cx = mx - dy * bend, cy = my + dx * bend;
  const cut = (a, c) => { const vx = c.x - a.x, vy = c.y - a.y, l = Math.hypot(vx, vy) || 1;
    return { x: a.x + (vx / l) * trim, y: a.y + (vy / l) * trim }; };
  const s = cut(p, { x: cx, y: cy }), e = cut(q, { x: cx, y: cy });
  return { d: `M${s.x},${s.y} Q${cx},${cy} ${e.x},${e.y}`, lx: (mx + cx) / 2, ly: (my + cy) / 2 };
}

function renderGraph() {
  const svg = $("#graph");
  svg.innerHTML = "";
  const pos = layout(svg);
  const defs = el("defs", {}, svg);
  [["arrow", "--edge"], ["arrow-active", "--running"], ["arrow-sel", "--select"]].forEach(([id, c]) => {
    const m = el("marker", { id, viewBox: "0 0 10 10", refX: 10, refY: 5, markerWidth: 6, markerHeight: 6,
      markerUnits: "userSpaceOnUse", orient: "auto-start-reverse" }, defs);
    el("path", { d: "M0,0 L10,5 L0,10 z", style: `fill: var(${c})` }, m);
  });
  const edges = el("g", {}, svg), nodes = el("g", {}, svg);

  // 人 → Agent：可对话（私聊）或在群聊里被 @ 过；参与的对话数决定粗细
  const convCount = {};
  S.snap.conversations.forEach((c) => Object.keys(c.seats || {}).forEach((a) => { convCount[a] = (convCount[a] || 0) + 1; }));
  S.snap.agents.filter((a) => a.chat_enabled).forEach((a) => {
    const c = curve(pos.human, pos[a.id], 0.05);
    const p = el("path", { d: c.d, class: "edge conv", "stroke-width": convCount[a.id] ? 2.5 : 1.5 }, edges);
    el("title", {}, p).textContent = `人 可与 ${a.name} 对话${convCount[a.id] ? `（${convCount[a.id]} 个对话）` : ""}`;
  });

  // 长期委托关系
  S.snap.relations.forEach((r) => {
    if (!pos[r.from] || !pos[r.to]) return;
    const key = `rel:${r.from}:${r.to}`, sel = S.sel === key;
    const c = curve(pos[r.from], pos[r.to]);
    const p = el("path", { d: c.d, class: `edge rel${sel ? " selected" : ""}`, "stroke-width": Math.min(8, 1.5 + r.count),
      "marker-end": `url(#${sel ? "arrow-sel" : "arrow"})`, tabindex: 0, role: "button",
      "aria-label": `${aname(r.from)} 委托 ${aname(r.to)} ${r.count} 次` }, edges);
    p.addEventListener("click", () => selectGraph(key));
    p.addEventListener("keydown", (e) => e.key === "Enter" && selectGraph(key));
    const t = el("text", { x: c.lx, y: c.ly, class: "edge-label" }, edges);
    t.textContent = `×${r.count}`;
  });

  // 活跃委托叠加
  S.snap.active_tasks.forEach((t) => {
    if (!pos[t.delegator_id] || !pos[t.delegatee_id]) return;
    const c = curve(pos[t.delegator_id], pos[t.delegatee_id], 0.2);
    const p = el("path", { d: c.d, class: "edge active", "stroke-width": 3, "marker-end": "url(#arrow-active)" }, edges);
    el("title", {}, p).textContent = `正在委托：${t.delegation.mission}`;
  });

  // 节点
  const human = el("g", { class: "node human", transform: `translate(${pos.human.x},${pos.human.y})` }, nodes);
  el("circle", { r: 20, class: "core" }, human);
  el("text", { class: "glyph" }, human).textContent = "人";
  el("text", { y: 40 }, human).textContent = "你";
  S.snap.agents.forEach((a) => {
    const key = `agent:${a.id}`;
    const g = el("g", { class: `node agent${a.status === "busy" ? " busy" : ""}${S.sel === key ? " selected" : ""}`,
      transform: `translate(${pos[a.id].x},${pos[a.id].y})`, tabindex: 0, role: "button",
      "aria-label": a.status ? `${a.name}，${STATUS_CN[a.status] || a.status}` : a.name }, nodes);
    el("circle", { r: 34, class: "halo" }, g);
    S.snap.projects.filter((gr) => gr.member_ids.includes(a.id)).forEach((gr, i) =>
      el("circle", { r: 23 + i * 4, fill: "none", style: `stroke: ${gcolor(gr.id)}`, "stroke-width": 1.5, opacity: 0.7 }, g));  // 展示属性里的 var() 不生效
    el("circle", { r: 18, class: "core" }, g);
    el("text", { class: "glyph" }, g).textContent = initial(a.name);
    el("text", { y: 46 }, g).textContent = a.name.replace(/ Agent$/, "");
    el("text", { y: 60, class: "sub" }, g).textContent = a.authority.join(" · ") || "无权限";
    g.addEventListener("click", () => selectGraph(key));
    g.addEventListener("keydown", (e) => e.key === "Enter" && selectGraph(key));
  });
  renderNetDetail();
}

function selectGraph(key) { S.sel = S.sel === key ? null : key; renderGraph(); }

function renderNetDetail() {
  const box = $("#net-detail");
  const [kind, a, b] = (S.sel || "").split(":");
  if (kind === "agent" && agent(a)) {
    const x = agent(a);
    const out = S.snap.relations.filter((r) => r.from === a), inn = S.snap.relations.filter((r) => r.to === a);
    const relList = (rs, key) => rs.length ? `<ul class="rel-list">${rs.map((r) =>
      `<li><span>${esc(aname(r[key]))}</span><span class="muted">×${r.count}</span></li>`).join("")}</ul>` : "—";
    box.innerHTML = `<div class="card-head">${avatar(x.name)}<h2 class="panel-title" style="margin:0">${esc(x.name)}</h2>${pill(x.status)}</div>
      <p class="muted" style="margin-top:12px">${esc(x.description)}</p>
      <dl><dt>能力</dt><dd>${tags(x.capabilities)}</dd><dt>自身权限</dt><dd>${tags(x.authority, "ok")}</dd>
      <dt>模型</dt><dd>${modelDd(x)}</dd>
      <dt>可对话</dt><dd>${x.chat_enabled ? "是" : "否"}</dd>
      ${x.created_by.startsWith("proposal:") ? `<dt>来源</dt><dd>由 Agent 提议、人批准创建</dd>` : ""}
      <dt>项目</dt><dd>${tags(S.snap.projects.filter((g) => g.member_ids.includes(a)).map((g) => g.name))}</dd>
      <dt>委托出去</dt><dd>${relList(out, "to")}</dd>
      <dt>被委托</dt><dd>${relList(inn, "from")}</dd></dl>`;
  } else if (kind === "rel") {
    const r = S.snap.relations.find((r) => r.from === a && r.to === b);
    if (!r) { box.innerHTML = ""; return; }
    box.innerHTML = `<h2 class="panel-title">${esc(aname(a))} <span class="muted">→</span> ${esc(aname(b))}</h2>
      <p class="muted">长期委托关系</p>
      <div class="stats"><div class="stat"><b>${r.count}</b><span>委托次数</span></div><div class="stat"><b>${r.completed}</b><span>已完成</span></div>
      <div class="stat"><b>${r.failed}</b><span>失败 / 拒绝</span></div><div class="stat"><b>${r.running}</b><span>进行中</span></div></div>
      <dl><dt>项目</dt><dd>${tags(r.projects.map((g) => proj(g)?.name || "（已删除）"))}</dd>
      <dt>最近</dt><dd>${new Date(r.last_at * 1000).toLocaleString()}</dd></dl>`;
  } else {
    box.innerHTML = "";
  }
  // 概览常驻在图下方的一行，不占弹出框
  $("#net-stats").innerHTML = [[S.snap.agents.length, "Agent"], [S.snap.projects.length, "项目"], [S.snap.conversations.length, "对话"],
    [S.snap.relations.length, "委托关系"], [S.snap.active_tasks.length, "进行中委托"],
    [(S.snap.proposals || []).filter((p) => p.status === "pending").length, "待审核提议"]]
    .map(([n, l]) => `<span><b>${n}</b> ${l}</span>`).join("") + '<span class="muted">点击节点或连线查看详情</span>';
}

// ================= Agent 管理 =================
function renderAgentsView() { renderAgents(); renderAgentEditor(); }

// 卡片上的“对话”：链接到 #g-<项目> / #dm-<Agent>，路由负责打开（私聊第一次打开时创建）
const chatBtn = (hash, label) => `<a class="button ghost sm chat-btn" href="#${esc(hash)}" aria-label="${esc(label)}">
  <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M2.5 4.5a2 2 0 0 1 2-2h7a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2H7l-3 2.5v-2.5h0a1.5 1.5 0 0 1-1.5-1.5z"/></svg>对话</a>`;

function openAgentFiles(agent) {
  const dlg = document.createElement("dialog");
  dlg.className = "preview agent-files";
  dlg.setAttribute("aria-labelledby", "files-title");
  dlg.innerHTML = `<header><h2 id="files-title">${esc(agent.name)} · 文件</h2>
    <button class="ghost sm" data-refresh>刷新</button><button class="ghost sm" data-close>关闭</button></header>
    <div class="files-source"><select aria-label="文件来源" disabled></select>
      <p class="hint" role="status">正在读取文件来源…</p></div>
    <div class="files-layout">
      <section class="files-tree" aria-label="目录"></section>
      <section class="files-reader" aria-label="文件内容">
        <div class="files-path"><button class="ghost sm" data-back>返回目录</button>
          <bdi></bdi><small></small><button class="sm" data-save hidden>保存文件</button></div>
        <textarea aria-label="编辑文件" spellcheck="false" hidden></textarea>
        <pre tabindex="0" aria-live="polite">从左侧目录选择文件</pre>
      </section>
    </div>`;
  document.body.append(dlg);
  const select = $("select", dlg), hint = $(".hint", dlg), tree = $(".files-tree", dlg);
  const title = $("bdi", dlg), size = $("small", dlg), text = $("pre", dlg);
  const endpoint = "/api/agents/" + encodeURIComponent(agent.id) + "/files";
  let version = 0, selected = "", notice = "";
  const editor = $("textarea", dlg), save = $("[data-save]", dlg);
  let original = "", loadedSource = "";
  const discard = () => editor.hidden || save.disabled || confirm("放弃未保存的文件修改？");
  const hideEditor = () => { editor.hidden = save.hidden = true; text.hidden = false; };
  editor.oninput = () => { save.disabled = editor.value === editor.defaultValue; };
  save.onclick = async () => {
    dlg.inert = true;
    try {
      const updated = await api(endpoint, {method: "PUT", body: {path: selected, original, text: editor.value}});
      original = editor.defaultValue = editor.value;
      save.disabled = true;
      size.textContent = fmtSize(new Blob([original]).size);
      hint.textContent = "文件已保存";
      const form = $("#agent-form");
      const key = {"SOUL.md": "soul", "AGENTS.md": "instructions"}[selected];
      if (form?.dataset.key === updated.id && key) {
        const field = form.elements.namedItem(key);
        if (field && field.value === field.defaultValue) {
          field.value = field.defaultValue = original;
          form.dispatchEvent(new CustomEvent("rule-saved", {detail: {key, value: field.value}}));
        }
      }
      await reload();
    } catch (err) {
      hint.textContent = err.message;
    } finally { dlg.inert = false; }
  };
  const fetchFile = path => api(endpoint + "?" + new URLSearchParams({source: select.value, path}));
  const reset = () => {
    hideEditor();
    dlg.classList.remove("reading");
    title.textContent = size.textContent = "";
    text.textContent = "从左侧目录选择文件";
  };
  async function read(button, entry) {
    if (!discard()) return;
    hideEditor();
    const request = ++version;
    tree.querySelector("[aria-current]")?.removeAttribute("aria-current");
    button.setAttribute("aria-current", "true");
    selected = entry.path;
    title.textContent = entry.path;
    size.textContent = fmtSize(entry.size);
    text.textContent = "加载中…";
    text.scrollTop = 0;
    dlg.classList.add("reading");
    if ($("[data-back]", dlg).offsetWidth) $("[data-back]", dlg).focus();
    try {
      const data = await fetchFile(selected);
      if (!dlg.open || request !== version) return;
      const reasons = {large: "文件超过 256 KB，无法预览。", binary: "仅支持预览 UTF-8 文本文件。",
        unavailable: "这份文件没有保存到上次运行的快照中。"};
      if (select.value === "home" && typeof data.text === "string") {
        text.hidden = true;
        editor.hidden = save.hidden = false;
        original = data.text;
        editor.value = editor.defaultValue = original;
        editor.scrollTop = 0;
        save.disabled = true;
      }
      text.textContent = reasons[data.reason] || data.text || "空文件";
    } catch {
      if (request === version) text.textContent = "无法读取文件。文件可能已移动或删除，请刷新后重试。";
    }
  }
  function renderTree(entries, expanded) {
    const root = new Map();
    for (const entry of entries) {
      let children = root;
      const parts = entry.path.split("/");
      parts.forEach((name, index) => {
        if (!children.has(name)) children.set(name, {name, children: new Map()});
        const node = children.get(name);
        if (index === parts.length - 1 && !entry.directory) node.file = entry;
        children = node.children;
      });
    }
    let active;
    function append(parent, children, prefix) {
      const nodes = [...children.values()].sort((a, b) =>
        Number(!!a.file) - Number(!!b.file) || a.name.localeCompare(b.name, "zh-CN", {numeric: true}));
      for (const {name, file, children} of nodes) {
        const path = prefix + name;
        if (file) {
          const btn = document.createElement("button");
          btn.innerHTML = fileIcon(fileExt(name)) + "<bdi></bdi>";
          $("bdi", btn).textContent = name;
          btn.onclick = () => read(btn, file);
          parent.append(btn);
          if (path === selected) active = btn;
        } else {
          const dir = document.createElement("details");
          dir.dataset.path = path;
          dir.innerHTML = `<summary><span class="file-ico folder">${ICON.folder}</span><bdi></bdi></summary><div></div>`;
          $("bdi", dir).textContent = name;
          const sub = $("div", dir);
          if (!children.size) sub.textContent = "空文件夹";
          const fill = () => {
            if (dir.open && !sub.childElementCount) append(sub, children, path + "/");
          };
          dir.ontoggle = fill;
          parent.append(dir);
          if (expanded.has(path) || selected.startsWith(path + "/")) { dir.open = true; fill(); }
        }
      }
    }
    append(tree, root, "");
    if (active) { active.scrollIntoView({block: "nearest"}); active.click(); }
    else if (selected) { selected = ""; text.textContent = "文件已不在当前目录，请重新选择。"; }
  }
  async function load(refresh) {
    const request = ++version;
    const expanded = new Set([...tree.querySelectorAll("details[open]")].map(el => el.dataset.path));
    if (!refresh) { selected = ""; expanded.clear(); }
    hint.textContent = "正在读取文件来源…";
    reset();
    select.disabled = true;
    tree.textContent = "正在加载目录…";
    try {
      if (refresh) {
        const data = await api(endpoint);
        if (!dlg.open || request !== version) return;
        const previous = select.value;
        notice = data.notice;
        select.replaceChildren(...Object.entries(data.sources).map(([id, label]) => new Option(label, id)));
        select.value = Object.hasOwn(data.sources, previous) ? previous : data.sources.home ? "home" : "rules";
        if (select.value !== previous) { selected = ""; expanded.clear(); }
      }
      const data = await fetchFile("");
      if (!dlg.open || request !== version) return;
      loadedSource = select.value;
      const notes = {home: "可编辑 UTF-8 文本。保存 SOUL.md 和 AGENTS.md 会同步更新卡片规则。",
        rules: "来自编辑页已保存的工作规则，按文件名展示。这里不读取运行目录。",
      };
      hint.textContent = [notice, notes[select.value] || (data.checkpoint ? "上次运行结束时保存的产物。" : "这次对话或委托的云端产物。"),
        data.truncated ? "仅显示前 3000 项。" : ""].filter(Boolean).join(" ");
      tree.textContent = data.entries.length ? "" : "这里还没有文件，可切换上方的文件来源。";
      select.disabled = false;
      renderTree(data.entries, expanded);
    } catch {
      if (request !== version) return;
      hint.textContent = "无法加载目录，请刷新重试。";
      tree.replaceChildren();
      select.disabled = !select.options.length;
    }
  }
  select.onchange = () => { if (discard()) load(false); else select.value = loadedSource; };
  $("[data-refresh]", dlg).onclick = () => { if (discard()) load(true); };
  $("[data-back]", dlg).onclick = () => {
    dlg.classList.remove("reading");
    tree.querySelector("[aria-current]")?.focus();
  };
  $("[data-close]", dlg).onclick = () => { if (discard()) dlg.close(); };
  dlg.oncancel = e => { if (dlg.inert || !discard()) e.preventDefault(); };
  dlg.onkeydown = e => { if (e.key === "Escape") e.stopPropagation(); };
  dlg.onclose = () => { version++; dlg.remove(); };
  dlg.showModal();
  load(true);
}

function renderAgents() {
  // 卡片主体选中编辑；底部“对话”按钮直接打开私聊。按钮不能嵌套，所以“对话”是卡片里的另一个按钮。
  // 自己的在前；别人的只出现在和你同在的共享项目里，只能看名片
  const list = [...S.snap.agents].sort((a, b) => (b.mine ? 1 : 0) - (a.mine ? 1 : 0));
  $("#agent-list").innerHTML = list.map((a) => `
    <li class="${S.agentSel === a.id ? "selected" : ""}"><div class="card">
      <button type="button" class="card-main" data-id="${esc(a.id)}" aria-label="编辑 ${esc(a.name)}">
        <div class="card-head">${avatar(a.name)}<span class="name">${esc(a.name)}</span>${a.mine ? '<span class="hint">编辑</span>' : ""}${pill(a.status)}</div>
        <p class="card-desc">${esc(a.description)}</p>
        <div class="card-meta">${tags(a.authority)}${modelTag(a)}</div>
      </button>
      <div class="card-foot"><span>${a.public ? '<span class="vis-tag shared" title="管理员批准的公共 Agent：所有人都能用">公共</span> ' : ""}${!a.mine ? (a.public ? "" : `<span class="vis-tag other">${esc(a.owner_email || "他人")} 的</span>`)
        : a.remote ? `<span class="muted" title="在外部平台上运行">${esc(a.remote.platform_name || "外部平台")}</span>`
        : a.device_runtime ? `<span class="muted" title="在我的电脑上运行">${a.device_online ? esc(a.harness ? harnessLabel(a.harness) : "我的电脑") : "设备离线"}</span>`
        : '<span class="muted">云侧运行</span>'}</span>
        ${a.owner_id === S.me?.id ? `<button type="button" class="ghost sm" data-files="${esc(a.id)}" aria-label="查看 ${esc(a.name)} 的文件">文件</button>` : ""}
        ${!a.mine && !a.public ? '<span class="muted">共享项目里协作</span>' : a.chat_enabled ? chatBtn(`dm-${a.id}`, `和 ${a.name} 私聊`) : '<span class="muted">不开放私聊</span>'}</div>
    </div></li>`).join("") || '<li class="empty">还没有 Agent。点“新建 Agent”创建一个。</li>';
  $("#agent-list").querySelectorAll("[data-files]").forEach(b =>
    b.onclick = () => openAgentFiles(agent(b.dataset.files)));
  $("#agent-list").querySelectorAll(".card-main").forEach((b) =>
    b.addEventListener("click", () => { S.agentSel = b.dataset.id; S.agentNew = false; renderAgents(); renderAgentEditor(true); }));
}

function authorityBoxes(selected) {
  return Object.entries(S.snap.authorities).map(([k, v]) =>
    `<label><input type="checkbox" name="authority" value="${esc(k)}" ${selected.includes(k) ? "checked" : ""}>
      <span class="opt"><code>${esc(k)}</code><small>${esc(v)}</small></span></label>`).join("");
}

function readModel(f) {
  const provider = f.provider.value.trim(), model = f.model.value.trim(), effort = f.effort.value.trim();
  return provider && model ? { provider, model, reasoning_effort: effort || null } : null;
}

// 实际用的模型由服务器算（model_info）：预置 / 自己填的 / 目录默认 / 运行时默认，以及选的是否已下架
const effectiveModel = (a) => a.model_info?.model || (a.device_runtime ? null : S.defaultModel);
const modelSourceCN = { preset: "预置模型", custom: "单独配置", default: "默认模型", runtime: "默认" };
const modelTag = (a) => {
  const i = a.model_info, m = effectiveModel(a);
  if (!m) return "";
  const dflt = !i || i.source === "default" || i.source === "runtime";
  const title = i?.unavailable ? "选的模型已下架，改用默认模型" : modelSourceCN[i?.source || "runtime"];
  return `<span class="tag model${i?.unavailable ? " warn" : ""}" title="${esc(title)}">${esc(i?.label || m.model)}${i?.unavailable ? " · 原选择已下架" : dflt ? " · 默认" : ""}</span>`;
};
function modelDd(a) {
  const i = a.model_info, m = effectiveModel(a);
  if (!m) return a.device_runtime ? 'AI 工具里的默认模型 <span class="muted">（我的电脑上）</span>' : "默认";
  const text = i?.label ? `${i.label} · ${modelLabel(m)}` : modelLabel(m);
  const note = i?.unavailable ? '<span class="hint warn">选的模型已下架，现在用默认模型</span>'
    : i?.source === "default" || i?.source === "runtime" || !i ? ' <span class="muted">（默认）</span>' : "";
  return `${esc(text)}${note}`;
}
const catalogOn = () => !!S.models?.active;
// 预置模型下拉框的选项；sel 是当前选中的 id（"" = 默认）
function presetOptions(sel) {
  const d = S.models.models.find((m) => m.id === S.models.default);
  const dflt = d ? `默认（${d.label}）` : S.defaultModel ? `默认（${modelLabel(S.defaultModel)}）` : "默认";
  return `<option value="">${esc(dflt)}</option>` + S.models.models.map((m) =>
    `<option value="${esc(m.id)}" ${m.id === sel ? "selected" : ""}>${esc(m.label)} · ${esc(m.model)}${m.reasoning_effort ? ` · ${esc(m.reasoning_effort)}` : ""}</option>`).join("");
}

function renderAgentReadonly(box, a) {
  if (a.public) { renderPublicReadonly(box, a); return; }
  box.innerHTML = `<h2 class="panel-title">${avatar(a.name)} ${esc(a.name)}</h2>
    <p class="muted">${esc(a.owner_email || "")} 的 Agent</p>
    <dl><dt>描述</dt><dd>${esc(a.description)}</dd><dt>能力</dt><dd>${tags(a.capabilities)}</dd>
    <dt>自身权限</dt><dd>${tags(a.authority, "ok")}</dd>
    <dt>所在的共享项目</dt><dd>${tags(S.snap.projects.filter((g) => g.member_ids.includes(a.id)).map((g) => g.name))}</dd></dl>
    <p class="hint">它只为它的所有者工作：你可以在共享项目里 @ 它、委托它，它以所有者的名义、用所有者的资源执行。不能私聊，也不能拉进你自己的项目。</p>`;
}

// ---- 公共 Agent（docs/public-agents.md，不变量 27） ----
// 别人看到的：名片 + 负责什么 + 要用哪些连接器（用你自己的授权）+ 私聊。它只为你做事：过程只给你，维护人只看用量。
async function renderPublicReadonly(box, a) {
  const list = await api("/api/public-agents").catch(() => []);
  const x = list.find((p) => p.id === a.id) || { connectors: [], maintainers: [], note: a.public_note || "" };
  box.innerHTML = `<h2 class="panel-title">${avatar(a.name)} ${esc(a.name)} <span class="vis-tag shared">公共</span></h2>
    <p class="muted">由 ${esc(x.maintainers.join("、") || "维护组")} 维护</p>
    <dl><dt>描述</dt><dd>${esc(a.description)}</dd>
    ${x.note ? `<dt>负责</dt><dd>${esc(x.note)}</dd>` : ""}
    <dt>能力</dt><dd>${tags(a.capabilities)}</dd><dt>权限</dt><dd>${tags(a.authority, "ok")}</dd>
    <dt>要用的连接器</dt><dd>${x.connectors.length ? x.connectors.map((c) =>
      `<span class="tag ${c.ready ? "ok" : "warn"}">${esc(c.name)}${c.ready ? "" : " · 你还没连接"}</span>`).join("") : '<span class="muted">无</span>'}</dd></dl>
    <p class="hint">它为当时找它的人做事：用的是你自己的授权（没连接的先到「连接器」页连上），过程只给你看，维护人只看得到用量，看不到对话。
      它不会记住你的事带到别人那里。可以私聊它，也可以把它拉进你的项目、让项目里的成员委托它。</p>
    ${a.chat_enabled ? `<div class="actions">${chatBtn(`dm-${a.id}`, `和 ${a.name} 私聊`)}</div>` : ""}`;
}

// ---- 外部平台的 Agent（docs/remote-agents.md，不变量 28） ----
function renderRemoteNew(force = false) {
  const box = $("#agent-editor"), ps = S.platforms || [];
  const { form: f, kept } = fillEditor(box, `<h2 class="panel-title">接入外部平台的 Agent</h2>
    <p class="muted">公司别的平台上建好的云端 Agent，接进来当成员：能被 @、接委托。它在自己的平台上跑，用它在平台上配的技能与连接器。</p>
    <form class="editor" id="remote-form">
      <div class="field"><label for="rf-platform">平台</label>
        <select id="rf-platform" name="platform">${ps.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("")}</select></div>
      <div class="field"><label for="rf-agent">平台上的 Agent id</label><input id="rf-agent" name="agent" required></div>
      <div class="field"><label for="rf-key" id="rf-key-label">${esc(ps[0]?.auth_label || "平台 API Key")}</label>
        <input id="rf-key" name="api_key" type="password" required autocomplete="off">
        <p class="hint">发起会话用你的 Key，只加密保存，任何接口都不回显。</p></div>
      <div class="field"><label for="rf-name">名称（可空，默认用平台上的）</label><input id="rf-name" name="name"></div>
      <p class="error" role="alert"></p>
      <div class="actions"><button type="submit">接入</button></div>
    </form>`, "remote-form", "remote", force);
  if (kept) return;
  f.platform.addEventListener("change", () => { $("#rf-key-label").textContent = ps.find((p) => p.id === f.platform.value)?.auth_label || "平台 API Key"; });
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const r = await api("/api/remote-agents", { method: "POST", body: {
        platform: f.platform.value, agent: f.agent.value.trim(), api_key: f.api_key.value, name: f.name.value.trim() } });
      S.agentSel = r.id; S.agentNew = false; f.dataset.key = ""; await reload();
    } catch (err) { $(".error", f).textContent = err.message; }
  });
}

function remoteSection(a) {
  const r = a.remote;
  return `<section class="public-box" id="af-remote"><h3>外部平台 · ${esc(r.platform_name || r.platform)}</h3>
    <p class="hint">平台上的 Agent：<code>${esc(r.agent)}</code>。它在自己的平台上运行，Matrix 管不到它在那边做什么，权限按“仅约定”收窄。
      ${r.caller_connector ? `找它的人要先授权连接器 <code>${esc(r.caller_connector)}</code>：网络只把那个人自己的授权透传过去。` : ""}</p>
    <p>${r.key_issued ? (r.mcp_at ? '<span class="tag ok">完整接入：平台连上过 Matrix</span>' : '<span class="tag warn">已签密钥，平台还没连上</span>')
      : '<span class="tag">基础接入：能干活、交付，不能委托</span>'}</p>
    <p class="hint">完整接入：签一把密钥，在平台上这个 Agent 的 MCP 设置里填 Matrix 的地址和密钥，它就能用 Matrix 的网络工具（查成员、委托、档案）。
      只在 Matrix 交给它的那一轮里有效；在平台上直接和它聊天时用不了。</p>
    <div id="af-rkey">${S.remoteKey?.agent === a.id ? remoteKeyBox(S.remoteKey.k) : ""}</div>
    <div class="field"><label for="af-rapi">换 API Key</label><input id="af-rapi" type="password" autocomplete="off" placeholder="不换就留空"></div>
    <p class="error" role="alert" id="af-rerr"></p>
    <div class="actions"><button type="button" class="ghost" id="af-rapi-save">保存 API Key</button>
      <button type="button" id="af-rkey-new">${r.key_issued ? "重签 MCP 密钥（旧的作废）" : "签 MCP 密钥"}</button></div>
  </section>`;
}

// 密钥只显示一次：签完以后界面会因为 Agent 更新而重画，所以先记在页面状态里，离开这个 Agent 就丢掉
const remoteKeyBox = (k) => `<div class="warn-box"><p>只显示这一次，复制到平台上这个 Agent 的 MCP 设置里：</p>
  <dl><dt>地址</dt><dd><code>${esc(location.origin + k.path)}</code>（传输方式选 Streamable HTTP 或 SSE 都行）</dd>
  <dt>请求头</dt><dd><code>${esc(k.header)}: ${esc(k.value)}</code></dd>
  <dt>会话 id</dt><dd>平台回调时要在 <code>${esc(k.session_header)}</code> 里带上平台会话 id（平台自己填）</dd></dl></div>`;

function bindRemoteSection(a) {
  if (S.remoteKey && S.remoteKey.agent !== a.id) S.remoteKey = null;
  const err = (e) => { $("#af-rerr").textContent = e.message; };
  $("#af-rkey-new").addEventListener("click", async () => {
    if (a.remote.key_issued && !confirm("重签后旧密钥立刻作废，平台上要换成新的。继续？")) return;
    try {
      const k = await api(`/api/agents/${a.id}/remote/key`, { method: "POST" });
      S.remoteKey = { agent: a.id, k };
      const box = $("#af-rkey");
      if (box) box.innerHTML = remoteKeyBox(k);
    } catch (e) { err(e); }
  });
  $("#af-rapi-save").addEventListener("click", async () => {
    const v = $("#af-rapi").value;
    if (!v) return;
    try { await api(`/api/agents/${a.id}/remote/api-key`, { method: "PUT", body: { api_key: v } }); $("#af-rapi").value = ""; err({ message: "已保存" }); }
    catch (e) { err(e); }
  });
}

function publicSection(a) {
  const st = a.public ? "approved" : a.public_status;
  const owner = a.owner_id === S.me?.id;
  const status = st === "approved" ? `<span class="tag ok">公共</span>${a.public_wider?.length
      ? ` <span class="tag warn" title="放宽的权限要管理员再批准才对服务面生效">待批准：${esc(a.public_wider.join("、"))}</span>` : ""}`
    : st === "pending" ? '<span class="tag warn">等管理员批准</span>' : '<span class="muted">个人的</span>';
  return `<section class="public-box" id="af-public"><h3>公共 Agent</h3>
    <p class="hint">长期负责一个系统、给所有人用的 Agent 设成公共（管理员批准）。别人私聊它、把它拉进项目时，它只为那个人做事：
      用那个人自己的授权，私有目录只读、改动不写回，过程只给那个人看；你们维护人只看用量。私有目录在你们私聊里整理，就是公共资料。</p>
    <p>状态：${status}</p>
    <div class="field"><label for="af-maint">维护人</label>
      <input id="af-maint" value="${esc((a.maintainer_emails || []).join(", "))}" ${owner ? "" : "disabled"} placeholder="邮箱，逗号分隔">
      <p class="hint">${owner ? "维护人和你一样能改它、在私聊里维护它；不能删除它。" : "只有所有者能改维护人。"}</p></div>
    <div class="field"><label for="af-pnote">负责什么（写给管理员和用的人）</label>
      <textarea id="af-pnote" rows="2" maxlength="1000">${esc(a.public_note || "")}</textarea></div>
    <div class="field"><label for="af-pconn">服务时要用的连接器</label>
      <input id="af-pconn" value="${esc((a.public_connectors || []).join(", "))}" placeholder="部署方目录里的 id，逗号分隔">
      <p class="hint">用的是找它的那个人自己的授权，从不用你们的。</p></div>
    <p class="error" role="alert" id="af-perr"></p>
    <div class="actions">
      ${owner ? '<button type="button" class="ghost" id="af-psave-m">保存维护人</button>' : ""}
      <button type="button" id="af-preq">${st === "approved" ? "按现在的权限申请重新批准" : st === "pending" ? "更新申请" : "申请设成公共"}</button>
      ${st ? `<button type="button" class="danger" id="af-pdrop">${st === "approved" ? "不再公共" : "撤回申请"}</button>` : ""}</div>
    ${st === "approved" ? '<div id="af-pusage" class="hint">正在取用量…</div>' : ""}
  </section>`;
}

function bindPublicSection(a) {
  const err = (e) => { $("#af-perr").textContent = e.message; };
  const list = (v) => v.split(/[\s,，;；]+/).map((x) => x.trim()).filter(Boolean);
  $("#af-psave-m")?.addEventListener("click", async () => {
    try { await api(`/api/agents/${a.id}/maintainers`, { method: "PUT", body: { emails: list($("#af-maint").value) } }); await reload(); }
    catch (e) { err(e); }
  });
  $("#af-preq")?.addEventListener("click", async () => {
    try {
      await api(`/api/agents/${a.id}/public`, { method: "POST", body: { note: $("#af-pnote").value.trim(), connectors: list($("#af-pconn").value) } });
      await reload();
    } catch (e) { err(e); }
  });
  $("#af-pdrop")?.addEventListener("click", async () => {
    if (!confirm(`${a.name} 不再公共？别人和它的私聊会归档，没有维护人在的项目里会移出它。`)) return;
    try { await api(`/api/agents/${a.id}/public`, { method: "DELETE" }); await reload(); } catch (e) { err(e); }
  });
  const box = $("#af-pusage");
  if (box) api(`/api/agents/${a.id}/public/usage`).then((u) => {
    box.innerHTML = `近 ${u.days} 天服务了 ${u.runs} 轮` + (u.users.length ? "：" + u.users.map((x) =>
      `${esc(x.user)} ${x.runs} 轮${x.failed ? `（失败 ${x.failed}）` : ""}`).join("，") : "") + "。只有用量，没有内容。";
  }).catch(() => { box.textContent = ""; });
}

// 编辑器里正在填的表单不能被重绘冲掉：后台事件（Agent 忙闲、任务、消息、断线重连）随时会让整页 render()。
// 同一个对象的表单已经改过、或光标在输入框里，就只换表单以外的部分（标题、表单下面的各节），
// 表单节点原样留着：值、焦点、光标位置都还在。force（用户自己点了新建 / 换选中 / 关闭）时照常重画。
// 返回 { form, kept }：kept 为真时表单上的监听都还在，调用方不要再绑一遍。
function fillEditor(box, html, formId, key, force = false) {
  const old = box.querySelector(`#${formId}`);
  const active = document.activeElement;
  const busy = old && (old.dataset.dirty === "1" || (old.contains(active) && active.matches("input, textarea, select")));
  if (!force && busy && old.dataset.key === key) {
    const tpl = document.createElement("template");
    tpl.innerHTML = html;
    const fresh = tpl.content.querySelector(`#${formId}`);
    if (fresh?.parentNode === tpl.content) {
      const nodes = [...tpl.content.childNodes], i = nodes.indexOf(fresh);
      [...box.childNodes].forEach((n) => { if (n !== old && !n.classList?.contains("modal-x")) n.remove(); });
      old.before(...nodes.slice(0, i));
      old.after(...nodes.slice(i + 1));
      return { form: old, kept: true };
    }
  }
  box.innerHTML = html;
  const f = box.querySelector(`#${formId}`);
  f.dataset.key = key;
  const mark = () => { f.dataset.dirty = "1"; };
  f.addEventListener("input", mark);
  f.addEventListener("change", mark);
  return { form: f, kept: false };
}

// 编辑哪个由状态决定：S.agentSel（已有的）或 S.agentNew（"agent" 新建 / "remote" 接入外部平台），
// 不靠参数——render() 重绘时不知道用户刚才点的是“新建”。
function renderAgentEditor(force = false) {
  if (S.devices === undefined) {  // 第一次打开时先取设备列表（用于“运行位置”）
    api("/api/devices").then((d) => { S.devices = d; if (S.view === "agents") renderAgentEditor(); })
      .catch(() => { S.devices = []; });
  }
  const box = $("#agent-editor"), a = agent(S.agentSel);
  if (!a && S.agentNew === "remote") { renderRemoteNew(force); return; }
  const isNew = !a && S.agentNew === "agent";
  if (!a && !isNew) { box.innerHTML = placeholder("选择一个 Agent 编辑，或新建。"); return; }
  if (a && !a.mine) { renderAgentReadonly(box, a); return; }
  const x = a || { name: "", description: "", capabilities: [], authority: ["web.research", "connector.use"], chat_enabled: true };
  const { form: f, kept } = fillEditor(box, `<h2 class="panel-title">${a ? esc(a.name) : "新建 Agent"}</h2>
    <p class="muted">${a ? "修改后点击保存生效。" : "介绍它的职责，并设置它能使用的权限。"}</p>
    <form class="editor" id="agent-form">
      ${isNew || a.owner_id === S.me?.id ? `<section class="af-package">
        <div class="af-tools"><strong>Agent 文件包</strong>
          ${!a?.remote && !a?.device_runtime ? `<button type="button" class="ghost" id="af-zip">导入 ZIP</button>
          <button type="button" class="ghost" id="af-folder">导入文件夹</button>` : ""}
          ${a ? `<a class="af-export" href="/api/agents/${encodeURIComponent(a.id)}/export" download>导出 ZIP</a>` : ""}</div>
        <p class="hint">${a?.remote || a?.device_runtime ? "仅云端 Agent 支持导入。" : "最多 1000 个文件、20 MB。上传前请移除密钥和隐私资料。"}
          ${a ? "导出当前定义和导入路径的最新内容，可能含运行写回的记忆。分享前请检查。" : ""}</p>
        <div id="af-import-error" class="error" role="alert" tabindex="-1"></div>
        <div id="af-manifest" hidden></div>
        <div role="status" id="af-status"></div>
      </section>` : '<p class="hint">仅所有者可导入或导出文件包。</p>'}
      <h3>基本信息</h3>
      <div class="field"><label for="af-name">名称</label><input id="af-name" name="name" required minlength="2" value="${esc(x.name)}"></div>
      <div class="field"><label for="af-desc">描述</label>
        <textarea id="af-desc" name="description" rows="3" required minlength="2" maxlength="2000">${esc(x.description)}</textarea>
        <p class="hint">介绍它负责的工作，帮助同一项目的其他 Agent 判断何时请它协作。</p></div>
      <div class="field"><label for="af-caps">能力</label><input id="af-caps" name="capabilities" value="${esc(x.capabilities.join(", "))}">
        <p class="hint">列出它擅长的事，多项用逗号分隔。</p></div>
      <h3>工作文件 ${a && a.owner_id === S.me?.id ? '<button type="button" class="link" id="af-view-files">查看文件</button>' : ""}</h3>
      <div class="af-tools">${["SOUL.md", "AGENTS.md", ...(isNew ? ["MEMORY.md"] : [])].map((file, i) =>
        `<button type="button" class="ghost" aria-pressed="${!i}" data-file="${i}">${file}</button>`).join("")}</div>
      ${[["soul", "角色与工作原则"], ["instructions", "工作规范"], ...(isNew ? [["memory", "初始记忆 · 仅云端，创建后由 Agent 维护"]] : [])].map(([key, title], i) =>
        `<div class="field af-file" ${i ? "hidden" : ""}><label for="af-${key}">${title}</label>
        <textarea id="af-${key}" name="${key}" rows="8" ${key === "memory" ? "" : 'maxlength="16000"'}>${esc(x.profile?.[key] || "")}</textarea></div>`).join("")}
      <p class="hint">工作规则会发送给模型，导入的记忆会按最新内容导出。请勿填写密钥。</p>
      <details class="af-behavior"><summary>行为说明 · 关注、行动与汇报</summary>
      ${[["watches", "关注哪些信息"], ["does", "采取哪些行动"], ["reports", "如何汇报"]].map(([key, title]) =>
        `<div class="field"><label for="af-${key}">${title}</label>
        <textarea id="af-${key}" name="${key}" rows="2" maxlength="2000">${esc(x.profile?.[key] || "")}</textarea></div>`).join("")}
      <p class="hint">不会自动开启监控或定时任务。</p></details>
      <details class="af-runtime"><summary>运行与权限 · 模型、设备和授权</summary><div>
      <fieldset class="checks"><legend>自身权限 · 委托只能在此之内再收窄</legend>${authorityBoxes(x.authority)}</fieldset>
      ${a && a.runtime_capabilities ? `<div class="field"><label>它跑的地方实际能做到的</label>
        <div class="card-meta">${Object.entries(a.runtime_capabilities.enforcement).map(([k, v]) =>
          `<span class="tag ${v === "enforced" ? "ok" : ""}" title="${esc(v)}">${esc(k)}${v === "enforced" ? "" : ` · ${esc(v === "advisory" ? "仅约定" : "不可用")}`}</span>`).join("")}</div>
        <p class="hint">只有“可强制”的权限会进入有效权限；其余会在委托时自动收窄，并写明原因。</p>
        ${a.runtime_capabilities.placement !== "device" && a.runtime_capabilities.isolation_note
          ? `<p class="hint${a.runtime_capabilities.isolation === "none" ? " warn" : ""}">${a.runtime_capabilities.isolation === "none"
            ? "云侧没有读隔离" : "云侧有读隔离"}：${esc(a.runtime_capabilities.isolation_note)}。工作目录以外一律写不进，也不审批。</p>` : ""}</div>` : ""}
      ${a ? abilityBoxes(a) : ""}
      <fieldset class="model"><legend>运行位置</legend>
        <div class="field"><label for="af-device">运行在</label>
          <select id="af-device" name="device_runtime">
            <option value="">云端</option>
            ${placementOptions(x)}
          </select>
          <p class="hint">${S.devices?.length ? "选了你的电脑，它就在那台电脑上用选定的 AI 工具跑，用你本机的登录与文件；它读不到服务器上的数据。" : "还没有设备。先到「设备」页连接一台，才可以让它在你的电脑上跑。"}</p>
        </div>
        <div class="field" id="af-ws-box" hidden><label for="af-ws">dsh 工作区</label>
          <select id="af-ws" name="workspace"></select>
          <p class="hint warn" id="af-ws-why"></p>
          <p class="hint">关联一个你在 dsh 里添加的工作区，它就在那个工作区的目录里跑，改的就是你在 dsh 里打开它看到的文件；Matrix 发给它的资料放在目录里的 <code>.matrix/</code> 下。同一个工作区里一次只跑一轮，其余排队。不关联时每个对话各用一个 Matrix 的工作目录。</p>
        </div>
      </fieldset>
      <fieldset class="model"><legend>模型</legend>
        ${catalogOn() ? `<div class="field" id="af-preset-box"><label for="af-preset">预置模型</label>
          <select id="af-preset" name="model_preset">${presetOptions(x.model_info?.source === "preset" ? x.model_info.preset : "")}</select>
          <p class="hint">${x.model_info?.unavailable ? '<span class="warn">原来选的模型已下架，现在用默认模型；重新选一个后保存。</span> ' : ""}云端的 Agent 只能用部署方预置的模型。</p></div>` : ""}
        <div class="model-fields" id="af-free">
          <div class="field"><label for="af-provider">模型服务</label><input id="af-provider" name="provider" value="${esc(x.model?.provider || "")}" placeholder="${esc(S.defaultModel?.provider || "")}"></div>
          <div class="field"><label for="af-model">模型</label><input id="af-model" name="model" value="${esc(x.model?.model || "")}" placeholder="${esc(S.defaultModel?.model || "")}"></div>
          <div class="field"><label for="af-effort">推理强度</label><input id="af-effort" name="effort" value="${esc(x.model?.reasoning_effort || "")}" placeholder="默认"></div>
        </div>
        <p class="hint" id="af-free-hint">留空则使用${catalogOn() ? " AI 工具自己的默认模型。在你电脑上跑时用的是你本机 AI 工具里的模型" : `默认模型${S.defaultModel ? `（${esc(modelLabel(S.defaultModel))}）` : ""}。模型服务必须是已经配置好的`}。</p>
      </fieldset>
      <fieldset class="model"><legend>运行上限</legend>
        <div class="model-fields">
          <div class="field"><label for="af-timeout">每轮超时（秒）</label><input id="af-timeout" name="timeout_s" type="number" min="1" step="1" value="${x.timeout_s ?? ""}" placeholder="不限制"></div>
          <div class="field"><label for="af-maxdel">委托次数上限</label><input id="af-maxdel" name="max_delegations" type="number" min="1" step="1" value="${x.max_delegations ?? ""}" placeholder="不限制"></div>
        </div>
        <p class="hint">留空不限制。超时到了这一轮会被终止（任务可续接）；委托次数按每次被 @ 引出的工作、每个任务分别计。</p>
      </fieldset>
      <label class="switch"><input type="checkbox" name="chat_enabled" ${x.chat_enabled ? "checked" : ""}> 允许你和它私聊（群聊里随时可以 @ 它）</label>
      ${a ? (S.me?.assistant_id === a.id
        ? '<p class="hint"><span class="tag ok">你的助理</span> 它在项目里时，项目会话里没 @ 任何人的消息由它回答。它不会自己进项目：要它在，就把它加进项目。</p>'
        : a.public_status ? "" : '<p class="hint"><button type="button" class="link" id="af-assistant">设为我的助理</button> · 它在项目里时，项目会话里没 @ 任何人的消息由它回答。</p>') : ""}

      <p class="hint">它只为你工作。要和别人协作，把它带进共享项目：别人可以在那里 @ 它，但它仍然以你的名义、用你的资源运行，工作区外的操作由你审批。</p>
      </div></details>
      <p class="error" role="alert"></p>
      <div class="actions"><button type="submit">${a ? "保存" : "创建"}</button>
        ${a ? `${a.chat_enabled ? '<button type="button" class="ghost" id="af-chat">私聊</button>' : ""}<button type="button" class="danger" id="af-del">删除</button>` : ""}</div>
    </form>
    ${a?.remote ? remoteSection(a) : ""}
    ${a && !a.device_runtime && S.me?.assistant_id !== a.id ? publicSection(a) : ""}
    ${a && !a.public_status ? '<section class="pub-box" id="af-guest-rounds" hidden></section>' : ""}`,
    "agent-form", a ? a.id : "new", force);
  if (a && !a.public_status) renderGuestRounds(a);
  if (a?.remote) bindRemoteSection(a);
  if (a && $("#af-public")) bindPublicSection(a);
  if (kept) return;  // 表单留着没动，上面的监听都还在
  $("#af-view-files", f)?.addEventListener("click", () => openAgentFiles(a));
  const fileButtons = [...f.querySelectorAll("[data-file]")];
  fileButtons.forEach((btn, i) => btn.onclick = () => {
    fileButtons.forEach((b, j) => b.setAttribute("aria-pressed", String(i === j)));
    f.querySelectorAll(".af-file").forEach((field, j) => { field.hidden = i !== j; });
  });
  const runtime = $(".af-runtime", f), panel = $("#af-manifest", f);
  const submit = $('button[type="submit"]', f), status = $("#af-status", f);
  const labels = { name: "名称", description: "描述", capabilities: "能力", soul: "角色原则 · SOUL.md",
    instructions: "工作规范 · AGENTS.md", watches: "关注事项", does: "行动方式", reports: "汇报方式", memory: "初始记忆 · MEMORY.md" };
  const values = () => Object.fromEntries(Object.keys(labels).filter(k => f.elements.namedItem(k))
    .map(k => [k, f.elements.namedItem(k).value]));
  const initial = values();
  f.addEventListener("rule-saved", e => { initial[e.detail.key] = e.detail.value; });
  f.addEventListener("invalid", e => {
    const details = e.target.closest("details");
    if (details) details.open = true;
  }, true);
  f.addEventListener("input", () => { if (status) status.textContent = ""; });
  let packageData = null, runtimeEdited = false, wasDirty = "";
  runtime.addEventListener("input", () => { runtimeEdited = true; });
  $(".af-export", f)?.addEventListener("click", e => {
    if (f.dataset.dirty && !confirm("当前有未保存内容，仅导出上次保存的版本？")) e.preventDefault();
  });
  const importError = message => {
    const error = $("#af-import-error", f);
    error.textContent = message;
    error.focus();
  };
  const base = a ? `/api/agents/${a.id}` : "/api/agents";
  const pickers = [...f.querySelectorAll("#af-zip, #af-folder")];
  const resetPreview = () => {
    f.classList.remove("af-preview");
    panel.hidden = true;
    panel.replaceChildren();
    submit.disabled = false;
    runtime.inert = false;
    $("#af-import-error", f).textContent = "";
    packageData = null;
    if (!runtimeEdited && JSON.stringify(values()) === JSON.stringify(initial)) f.dataset.dirty = wasDirty;
    status.textContent = "";
    pickers.forEach(b => { b.disabled = false; });
    pickers[0].focus();
  };
  for (const btn of pickers) btn.onclick = async () => {
    if (a && runtimeEdited) return importError("请先保存运行与权限的修改，再导入文件包。");
    $("#af-import-error", f).textContent = "";
    pickers.forEach(b => { b.disabled = true; });
    submit.disabled = true;
    wasDirty = f.dataset.dirty || "";
    f.dataset.dirty = "1";
    status.textContent = "等待选择或正在检查文件…";
    try {
      const draft = await pickDefinitionPackage(base, btn.id === "af-folder");
      if (!draft || !f.isConnected) return resetPreview();
      const { files, recognized, excluded, conflicts = [] } = draft.manifest;
      const formFiles = new Set(["agent.json", "soul.md", "agents.md"]);
      if (isNew) formFiles.add("memory.md");
      const attachments = files.filter(k => !formFiles.has(k.toLowerCase()));
      runtime.inert = !!a;
      const old = values();
      const incoming = { name: draft.name, description: draft.description, capabilities: draft.capabilities.join(", "),
        ...draft.profile, ...(isNew ? { memory: draft.memory } : {}) };
      const keys = Object.keys(incoming).filter(k => incoming[k] && incoming[k] !== old[k]
        && !(k === "name" && old.name && !files.some(path => path.toLowerCase() === "agent.json")));
      status.textContent = "";
      f.classList.add("af-preview");
      panel.hidden = false;
      panel.innerHTML = `<strong tabindex="-1">预览 · ${esc(draft.source)} → ${esc(old.name || "新建 Agent")}</strong>
        <p class="hint">仅导入勾选项。应用后点击“${a ? "保存" : "创建"}”生效。</p>
        <div class="af-selection">
          <label><input type="checkbox" id="af-all">全选</label>
          <span id="af-count" role="status"></span>
          <button type="button" class="link" id="af-clear">取消全选</button>
        </div>
        <div class="af-list">${keys.map(k => `<label><input type="checkbox" data-key="${k}" ${old[k] ? "" : "checked"}>
          <span>${labels[k]}</span><small>${old[k] ? "替换" : "新增"}</small></label>`).join("")}</div>
        ${attachments.length || excluded.length ? `<details><summary>附带文件 ${attachments.length} · 同名 ${conflicts.length} · 排除 ${excluded.length}</summary>
          <div class="af-list">${attachments.map((path,i) => `<label><input type="checkbox" data-index="${i}" ${conflicts.includes(path) ? "" : "checked"}>
            <span>${esc(path)}${Object.hasOwn(recognized, path) ? " · " + esc(recognized[path]) : ""}</span>
            <small>${conflicts.includes(path) ? "替换" : "新增"}</small></label>`).join("")}
          ${excluded.map(path => `<div>已排除 · ${esc(path)}</div>`).join("")}</div></details>` : ""}
        ${conflicts.length ? `<p class="hint warn">同名文件默认保留。勾选或全选后，保存将替换私有目录中的同名文件${conflicts.some(k => k.toLowerCase() === "memory.md") ? "，包括当前运行记忆" : ""}。</p>` : ""}
        ${attachments.length ? '<p class="hint">技能可能用于共享场合，脚本和依赖不会自动执行。</p>' : ""}
        <div class="af-tools"><button type="button" id="af-apply">应用到表单</button>
          <button type="button" class="ghost" id="af-cancel">取消导入</button></div>`;
      const choices = [...panel.querySelectorAll(".af-list input")];
      const all = $("#af-all", panel), clear = $("#af-clear", panel);
      const updateSelection = () => {
        const count = choices.filter(el => el.checked).length;
        all.checked = count > 0 && count === choices.length;
        all.indeterminate = count > 0 && count < choices.length;
        all.disabled = !choices.length;
        clear.disabled = !count;
        $("#af-count", panel).textContent = choices.length ? `已选 ${count} / ${choices.length} 项` : "没有可导入的变更";
        $("#af-apply", panel).disabled = !choices.length;
        $("#af-import-error", f).textContent = "";
      };
      const selectAll = checked => {
        for (const el of choices) el.checked = checked;
        updateSelection();
      };
      all.onchange = () => selectAll(all.checked);
      clear.onclick = () => selectAll(false);
      for (const el of choices) el.onchange = updateSelection;
      updateSelection();
      $("strong", panel).focus();
      $("#af-cancel", f).onclick = resetPreview;
      $("#af-apply", f).onclick = () => {
        const selected = [...panel.querySelectorAll("[data-index]:checked")].map(el => attachments[el.dataset.index]);
        const overwrite = selected.filter(k => conflicts.includes(k));
        const chosen = [...panel.querySelectorAll("[data-key]:checked")].map(el => el.dataset.key);
        if (!selected.length && !chosen.length) return importError("没有选中变更。请勾选要导入的内容，或取消导入。");
        $("#af-import-error", f).textContent = "";
        f.classList.remove("af-preview");
        const before = values();
        for (const k of chosen) f.elements.namedItem(k).value = incoming[k];
        packageData = { ...draft.packageData, selected, ...(a ? { overwrite } : {}) };
        runtime.inert = !!a;
        submit.disabled = false;
        panel.innerHTML = `<p>待保存 · ${esc(draft.source)} · ${chosen.length} 项设置，${selected.length} 个附件</p>
          <button type="button" class="ghost" id="af-cancel">撤销导入</button>`;
        const applied = values();
        $("#af-cancel", f).onclick = () => {
          for (const k of chosen) if (f.elements.namedItem(k).value === applied[k]) f.elements.namedItem(k).value = before[k];
          resetPreview();
        };
        if (chosen.includes("instructions")) fileButtons[1].click();
        $("#af-cancel", f).focus();
      };
    } catch (err) { resetPreview(); importError(err.message); }
  };
  f.addEventListener("keydown", e => {
    if (e.key === "Escape" && f.classList.contains("af-preview")) {
      e.stopPropagation(); e.preventDefault(); resetPreview();
    }
  });
  // 启用预置模型时：云侧只能选预置模型，端侧（用户自己的 harness）仍然自由填写
  const usePreset = () => !!f.model_preset && !f.device_runtime.value;
  const syncModelFields = () => {
    if (!f.model_preset) return;
    $("#af-preset-box").hidden = !usePreset();
    $("#af-free").hidden = $("#af-free-hint").hidden = usePreset();
  };
  f.device_runtime.addEventListener("change", syncModelFields);
  syncModelFields();
  // dsh 工作区：只有在设备上跑 dsh 时可选；选项来自设备最近一次报告的工作区
  const syncWorkspace = () => {
    const { device_runtime: dev, harness } = placementOf(f.device_runtime.value);
    const d = (S.devices || []).find((x) => x.id === dev);
    const h = harness || d?.harnesses?.[0];
    const box = $("#af-ws-box");
    if (!d || h !== "dsh") { box.hidden = true; f.workspace.innerHTML = ""; return; }
    const reported = d.workspaces?.dsh;  // undefined：连接器没报（旧版本或还没连上）；[]：本机 dsh 里没有工作区
    const list = reported || [];
    const picked = f.workspace.dataset.device === dev ? f.workspace.value : undefined;  // 设备列表刷新时保留已选的
    const cur = picked !== undefined ? picked || null : dev === x.device_runtime ? x.workspace : null;
    const known = list.some((w) => w.id === cur);
    f.workspace.innerHTML = `<option value="">不关联（Matrix 自己的工作目录）</option>`
      + list.map((w) => `<option value="${esc(w.id)}" ${w.id === cur ? "selected" : ""} title="${esc(w.path)}">${esc(w.title)} · ${esc(w.path)}</option>`).join("")
      + (cur && !known ? `<option value="${esc(cur)}" selected>${esc(cur)}（设备上没报告这个工作区）</option>` : "");
    f.workspace.dataset.device = dev;
    $("#af-ws-why").textContent = reported === undefined
      ? (d.online ? "这台设备没有报告 dsh 工作区：它的 matrix-connect 版本太旧，升级后重启连接器。"
        : "这台设备还没连上（或离线）：连接器连上后会报告本机 dsh 的工作区，这里随之更新。")
      : !list.length ? "本机 dsh 里还没有工作区：先在 dsh 里添加一个，再重启连接器。" : "";
    box.hidden = false;
  };
  S.syncWorkspace = () => {  // 设备列表刷新后：重画“运行在”的选项（保留所选），再更新工作区
    const sel = f.device_runtime, v = sel.value;
    sel.innerHTML = `<option value="">云端</option>${placementOptions(x)}`;
    if ([...sel.options].some((o) => o.value === v)) sel.value = v;
    else if (v) sel.value = [...sel.options].find((o) => o.value.split("|")[0] === v.split("|")[0])?.value ?? v;
    syncModelFields();
    syncWorkspace();
  };
  f.device_runtime.addEventListener("change", syncWorkspace);
  syncWorkspace();
  // 外部平台的 Agent 在自己的平台上跑：运行位置、模型由平台决定，不在这里改
  if (a?.remote) [...f.querySelectorAll("fieldset.model")].slice(0, 2).forEach((x) => { x.hidden = true; });
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (submit.disabled) return;
    const body = {
      name: f.name.value.trim(), description: f.description.value.trim(),
      profile: Object.fromEntries(["soul", "instructions", "watches", "does", "reports"].map((k) => [k, f.elements.namedItem(k).value])),
      capabilities: f.capabilities.value.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
      authority: [...f.querySelectorAll('[name="authority"]:checked')].map((c) => c.value),
      chat_enabled: f.chat_enabled.checked,
      timeout_s: f.timeout_s.value ? Number(f.timeout_s.value) : null,
      max_delegations: f.max_delegations.value ? Number(f.max_delegations.value) : null,
      ...placementOf(f.device_runtime.value),
    };
    if (!$("#af-ws-box").hidden) body.workspace = f.workspace.value || null;
    if (a && f.querySelector("#af-skills")) body.skills = [...f.querySelectorAll('[name="skill"]:checked')].map((c) => c.value);
    if (a && f.querySelector("#af-conns")) body.connections = [...f.querySelectorAll('[name="conn"]:checked')].map((c) => c.value);
    if (usePreset()) {
      Object.assign(body, { model: null, model_preset: f.model_preset.value || null });
    } else if (f.device_runtime.value || S.models) {
      // 端侧总是自由填写；云侧要等目录取回来才知道该怎么填（没取到时不改模型，免得把选好的预置模型冲掉）
      if ((f.provider.value.trim() !== "") !== (f.model.value.trim() !== "")) {
        $(".error", f).textContent = "模型服务与模型要么都填，要么都留空。"; return;
      }
      Object.assign(body, { model: readModel(f), model_preset: null });
    }
    try {
      const memory = isNew ? f.memory.value : "";
      const withFiles = packageData || memory;
      if (withFiles && body.device_runtime) throw new Error("导入文件需要选择云端运行");
      if (a && !packageData) {
        for (const k of Object.keys(body.profile)) {
          if (body.profile[k] === initial[k]) delete body.profile[k];
        }
        if (!Object.keys(body.profile).length) delete body.profile;
        else body.profile_base = Object.fromEntries(Object.keys(body.profile).map(k => [k, initial[k]]));
      }
      const payload = a ? { ...packageData } : { ...packageData, agent: body, memory };
      if (a && packageData) {
        if (!confirm(`保存到「${a.name}」？将保存表单中的修改，覆盖 ${packageData.overwrite.length} 个同名文件，其余文件保留。`)) return;
        const patch = payload.patch = {};
        for (const [key, value] of Object.entries(values())) {
          if (value === initial[key]) continue;
          if (Object.hasOwn(body.profile, key)) (patch.profile ??= {})[key] = body.profile[key];
          else patch[key] = body[key];
        }
      }
      submit.disabled = true;
      f.inert = true;
      const r = withFiles
        ? await api(base + "/import", { method: "POST", body: payload, timeoutMs: 300000 })
        : await api(base, { method: a ? "PATCH" : "POST", body });
      S.agentSel = r.id; S.agentNew = false;
      f.dataset.key = "";
      try {
        await reload();
      } catch {
        f.inert = false;
        $(".error", f).textContent = "已保存，但刷新失败。请重新加载页面查看最新内容。";
        $(".error", f).scrollIntoView({block: "center"});
        return;
      }
      const saved = $("#af-status");
      if (saved && S.agentSel === r.id) { saved.textContent = packageData ? "文件包已保存" : "已保存"; box.scrollTop = 0; }
    } catch (err) {
      f.inert = false;
      submit.disabled = false;
      if (packageData) importError(err.message);
      else { $(".error", f).textContent = err.message; $(".error", f).scrollIntoView({block: "center"}); }
    }
  });
  $("#af-del")?.addEventListener("click", async () => {
    if (!confirm(`删除 ${a.name}？它会从所有项目中移除。`)) return;
    try { await api(`/api/agents/${a.id}`, { method: "DELETE" }); S.agentSel = null; await reload(); }
    catch (err) { $(".error", f).textContent = err.message; }
  });
  $("#af-chat")?.addEventListener("click", () => { location.hash = `dm-${a.id}`; });
  $("#af-assistant")?.addEventListener("click", async () => {
    try { S.me = { ...S.me, ...await api("/api/me/assistant", { method: "PUT", body: { agent_id: a.id } }) }; await reload(); }
    catch (err) { $(".error", f).textContent = err.message; }
  });
}

// 我的 Agent 在别人的会话里的那几轮：别人的项目会话里 @ 它（不变量 18）。
// 交给它的消息、它的回复与过程；只有经过它的部分，会话本身只属于开它的人
async function renderGuestRounds(a) {
  const list = await api(`/api/agents/${a.id}/guest-rounds`).catch(() => []);
  const box = $("#af-guest-rounds");
  if (!box || !list.length) return;
  box.hidden = false;
  box.innerHTML = `<h3>在别人的会话里</h3><p class="hint">别人在项目会话里 @ 它时，经过它的那几轮你照常看得到；会话本身只属于开它的人。</p>
    ${list.map((r) => `<details><summary><b>${esc(r.project_name)}</b> <span class="muted">· 项目会话 · ${esc(r.caller)} · ${time(r.updated_at)}${r.archived ? " · 只读" : ""}</span></summary>
      <ul class="thread mini">${r.messages.map((m) => m.role === "user"
        ? `<li class="msg user"><div class="content"><div class="who"><b>${esc(r.caller)}</b>${time(m.ts)}</div><div class="body md">${renderMarkdown(m.text)}</div></div></li>`
        : `<li class="msg agent"><div class="content"><div class="who"><b>${esc(a.name)}</b>${time(m.ts)}</div>${stepsHtml(m.steps || [], false)}<div class="body md">${renderMarkdown(m.text)}</div></div></li>`).join("")}</ul>
    </details>`).join("")}`;
}

// ================= 项目管理 =================
function renderProjectsView() {
  if (S.newProject) { S.projectSel = null; S.projectNew = true; }
  renderProjects();
  renderProjectEditor();
  renderProjectPage();
  if (chatShown()) renderThread();
  if (S.newProject) { S.newProject = false; $("#gf-name")?.focus(); }
}

// 项目没有类型：有别人（参与者或待接受的邀请）就是共享的
const kindTag = (g) => g.shared
  ? `<span class="vis-tag shared">与 ${g.participants.length + (g.invited || []).length} 人共享</span>`
  : '<span class="vis-tag private">仅你</span>';
const isHost = (g) => !!g && (g.is_host ?? (!g.owner_id || g.owner_id === S.me?.id));  // 服务端给的

function renderProjects() {
  $("#project-list").innerHTML = S.snap.projects.map((g) => `
    <li><div class="card">
      <button type="button" class="card-main" data-id="${esc(g.id)}" aria-label="打开 ${esc(g.name)}">
        <div class="card-head"><span class="avatar group" aria-hidden="true" style="background:${gcolor(g.id)}">#</span><span class="name">${esc(g.name)}</span>${kindTag(g)}</div>
        <p class="card-desc">${esc(g.description || "没有描述")}</p>
        <div class="card-meta">${tags(g.member_ids.map(aname))}</div>
      </button>
      <div class="card-foot"><span class="muted">${g.member_ids.length} 名成员${g.participants.length ? ` · ${g.participants.length + 1} 人参与` : ""}</span></div>
    </div></li>`).join("") || '<li class="empty">还没有项目。</li>';
  $("#project-list").querySelectorAll(".card-main").forEach((b) =>
    b.addEventListener("click", () => { location.hash = `project-${b.dataset.id}`; }));
  renderPagesForMe();
}

// 和 Agent 编辑器一样：新建 / 编辑由状态（S.projectNew、S.projectEdit）决定，正在填的表单不被重绘冲掉（见 fillEditor）
function renderProjectEditor(force = false) {
  const box = $("#project-editor"), g = proj(S.projectSel);
  const isNew = !g && S.projectNew;
  if (!isNew && !(g && S.projectEdit)) { box.innerHTML = placeholder("选择一个项目编辑成员，或新建。"); return; }
  if (g && !isHost(g)) { renderProjectGuest(box, g); return; }
  const x = g || { name: "", description: "", member_ids: [] };
  // 只能加入自己的 Agent；有别人的项目里别人的成员由他们自己加减（主持人可以移出）
  const mine = S.snap.agents.filter((a) => a.mine);
  const theirs = (x.member_ids || []).filter((id) => !agent(id)?.mine && !agent(id)?.public);
  const { form: f, kept } = fillEditor(box, `<h2 class="panel-title">${g ? `项目配置 ${kindTag(g)}` : "新建项目"}</h2>
    <p class="muted">委托只能在项目成员之间进行。</p>
    <form class="editor" id="project-form">
      ${g ? "" : '<p class="hint">建好以后随时可以邀请别人：各自带上自己的 Agent，群聊和档案对所有参与者可见，委托只给两端的所有者看。</p>'}
      <div class="field"><label for="gf-name">名称</label><input id="gf-name" name="name" required value="${esc(x.name)}"></div>
      <div class="field"><label for="gf-desc">描述</label><textarea id="gf-desc" name="description" rows="2">${esc(x.description)}</textarea></div>
      <fieldset class="checks"><legend>你的 Agent</legend>
        ${mine.map((a) => `<label><input type="checkbox" name="member" value="${esc(a.id)}" ${x.member_ids.includes(a.id) || (!g && a.id === S.me?.assistant_id) ? "checked" : ""}>
          <span class="opt">${esc(a.name)}${a.id === S.me?.assistant_id ? ' <span class="muted">（助理）</span>' : ""}<small>${esc(a.authority.join(" · ") || "无权限")}</small></span></label>`).join("") || '<p class="hint">你还没有 Agent。</p>'}
      </fieldset>
      ${publicBoxes(x.member_ids || [])}
      ${theirs.length ? `<p class="hint">另有 ${theirs.length} 个别人的 Agent：${theirs.map((id) => esc(aname(id))).join("、")}（在群聊侧栏里移出）。</p>` : ""}
      <p class="error" role="alert"></p>
      <div class="actions"><button type="submit">${g ? "保存" : "创建"}</button>
        ${g ? '<button type="button" class="danger" id="gf-del">删除项目</button>' : ""}</div>
    </form>
    ${g ? '<div id="gf-people"></div>' : ""}`, "project-form", g ? g.id : "new", force);
  if (g) renderPeople($("#gf-people"), g);
  if (kept) return;  // 表单留着没动，监听都还在
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = { name: f.name.value.trim(), description: f.description.value.trim(),
      member_ids: [...theirs, ...[...f.querySelectorAll('[name="member"]:checked')].map((c) => c.value)] };
    try {
      const r = await api(g ? `/api/projects/${g.id}` : "/api/projects", { method: g ? "PATCH" : "POST", body });
      S.projectNew = false;
      f.dataset.key = "";  // 保存成功：下一次重绘用服务端的新值重画
      await reload();
      if (!g) location.hash = `project-${r.id}`;  // 新建后直接进它的项目页
    } catch (err) { $(".error", f).textContent = err.message; }
  });
  $("#gf-del")?.addEventListener("click", async () => {
    if (!confirm(`删除项目 ${g.name}？群聊归档为只读（只有你看得到），不再能委托。`)) return;
    try { await api(`/api/projects/${g.id}`, { method: "DELETE" }); location.hash = "projects"; await reload(); }
    catch (err) { $(".error", f).textContent = err.message; }
  });
}

// ---- 项目页（主区域，#project-<项目>）：面包屑 + 四块（说明 / 资料 / 技能 / 连接器）+ 插件；右侧是“项目配置”（renderProjectEditor）
// 说明 = 纲要 + 已定的事（每轮推送给成员）；资料 = 文件（存在这里）+ 链接（指向别处）；技能 = 项目技能；
// 连接器 = 这个项目用到的外部服务，从资料、插件、实际调用、手动添加汇总，项目从不持有谁的授权。
// 文件：所有成员可预览、下载，主持人可上传（也可以拖进来）、删除；“更新人”取日志里最近一次发布它的人 / Agent。
// 预览只在页面里转义后渲染（Markdown 走 renderMarkdown），不让浏览器直接打开文件：文件可能来自其他参与方或 Agent。
const ASSET_LIMIT = 100_000_000;  // 与 models.FILE_LIMIT 一致；任何类型都收
const PREVIEW_LIMIT = 5_000_000;  // 文本预览最多拉这么大，再大就只给下载（整份读进页面会卡住）
const TEXT_EXT = ["MD", "TXT", "CSV", "TSV", "JSON", "YAML", "YML", "LOG", "XML", "HTML", "PY", "JS", "TS", "SH"];
const IMAGE_EXT = ["PNG", "JPG", "JPEG", "GIF", "WEBP"];
const fmtSize = (n) => n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
const fileExt = (name) => (name.includes(".") ? name.split(".").pop().toUpperCase() : "文件");
// 复用一个格式化器：toLocaleTimeString 每次都新建一个，几百条消息时刷新一次就要上百毫秒
const HM = new Intl.DateTimeFormat([], { hour: "2-digit", minute: "2-digit" });
const dateTime = (ts) => {
  const d = new Date(ts * 1000), now = new Date(), day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()) / 864e5;
  const hm = HM.format(d);
  return day(now) - day(d) === 0 ? `今天 ${hm}` : day(now) - day(d) === 1 ? `昨天 ${hm}` : `${d.getMonth() + 1}/${d.getDate()} ${hm}`;
};
const FILE_KIND = { MD: "doc", TXT: "doc", LOG: "doc", CSV: "sheet", TSV: "sheet", JSON: "code", YAML: "code", YML: "code", XML: "code",
  HTML: "code", PY: "code", JS: "code", TS: "code", SH: "code", PNG: "image", JPG: "image", JPEG: "image", GIF: "image", WEBP: "image" };
const svgIcon = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const ICON = {
  file: svgIcon('<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/>'),
  down: svgIcon('<path d="M12 4v11"/><path d="m7 10 5 5 5-5"/><path d="M5 20h14"/>'),
  trash: svgIcon('<path d="M4 7h16"/><path d="M10 11v6M14 11v6"/><path d="M6 7l1 13h10l1-13"/><path d="M9 7V4h6v3"/>'),
  link: svgIcon('<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>'),
  copy: svgIcon('<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h8"/>'),
  upload: svgIcon('<path d="M12 20V9"/><path d="m7 13 5-5 5 5"/><path d="M5 4h14"/>'),
  skill: svgIcon('<path d="M5 3h10l4 4v14H5z"/><path d="M8.5 10h7M8.5 13.5h7M8.5 17h4"/>'),
  folder: svgIcon('<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>'),
  lock: svgIcon('<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>'),
  move: svgIcon('<path d="M5 12h14"/><path d="m13 6 6 6-6 6"/>'),
  plug: svgIcon('<path d="M9 2.5v4M15 2.5v4"/><path d="M6 6.5h12v4a6 6 0 0 1-12 0z"/><path d="M12 16.5v5"/>'),
  edit: svgIcon('<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="m13.5 6.5 4 4"/>'),
};
const fileIcon = (ext) => `<span class="file-ico ${FILE_KIND[ext] || "other"}">${ICON.file}</span>`;
const pathUrl = (p) => String(p).split("/").map(encodeURIComponent).join("/");  // 资料可以在目录里：每一段分别编码
const fileUrl = (pid, name) => `/api/projects/${encodeURIComponent(pid)}/files/${pathUrl(name)}`;
const baseName = (p) => String(p).split("/").pop();
const parentDir = (p) => (String(p).includes("/") ? String(p).slice(0, String(p).lastIndexOf("/")) : "");
const joinPath = (dir, name) => (dir ? `${dir}/${name}` : name);
const assetWho = (d) => (f) => f.by_agent ? aname(f.by_agent) : !f.by_user ? "—" : f.by_user === S.me?.id ? "你"
  : f.by_user === d.owner_id ? d.host : d.participant_emails?.[f.by_user] || "—";
const ASSET_SORT = { name: (a, b) => a.name.localeCompare(b.name), updated_at: (a, b) => a.updated_at - b.updated_at, size: (a, b) => a.size - b.size };

async function renderProjectPage(force = false) {
  const index = $("#project-index"), page = $("#project-page"), g = proj(S.projectSel);
  index.hidden = !!g;
  page.hidden = !g;
  if (!g) { page.dataset.sig = ""; return; }
  // 正在填写时不让事件驱动的刷新重绘（会清掉输入和焦点）；切标签、排序这类人点的操作照常重绘
  if (!force && page.contains(document.activeElement) && document.activeElement.matches("input, textarea")) return;
  const d = await api(`/api/projects/${g.id}`).catch(() => null);
  if (!d || S.projectSel !== g.id) return;
  const st = S.assets = S.assets?.pid === g.id ? S.assets
    : { pid: g.id, tab: "chat", q: "", type: "", by: "updated_at", asc: false, note: "", bad: false, fresh: [], dir: "" };
  if (S.pendingTab) { st.tab = S.pendingTab; S.pendingTab = null; }
  st.tab = { refs: "files", needs: "connectors" }[st.tab] || st.tab;  // 旧的标签名（资源引用并进资料，需要的连接器换成连接器面板）
  // 网络里每来一个事件都会走到这里：数据和视图状态都没变就不动 DOM，不打断悬停、焦点与滚动
  const plugins = (d.plugin_list || []).filter((p) => p.enabled !== false && !p.broken);  // 停用的插件不出标签页
  const ptab = st.tab.startsWith("plugin:") ? st.tab.split(":") : null;  // plugin:<插件>:<标签>
  if (ptab && !plugins.some((p) => p.name === ptab[1] && (p.tabs || []).some((t) => t.key === ptab[2]))) st.tab = "plugins";
  const embeds = d.embed_tabs || [];  // 外部页面标签：资料里主持人设成标签、部署方允许嵌入的链接
  if (st.tab.startsWith("embed:") && !embeds.some((x) => `embed:${x.ref_id}` === st.tab)) st.tab = "files";
  // 插件标签里是沙箱 iframe：记录变化不重绘（会重新加载插件页面），由事件转给页面自己刷新；只有插件结构变了才重绘
  const asks = d.suggestions.filter((x) => x.status === "pending" && x.kind !== "skill").length;
  const n = { brief: asks || null, files: d.files.length + d.refs.length, skills: (d.skill_list || []).length,
    connectors: d.connector_panel.services.length, plugins: plugins.length,
    releases: (d.release_list || []).filter((r) => r.status === "active").length, routines: g.routine_count || 0 };
  const sig = JSON.stringify(st.tab === "chat" ? [g.name, g.description, g.shared, st.tab, n, plugins.map((p) => [p.name, p.tabs]), embeds]
    : st.tab.startsWith("plugin:") || st.tab.startsWith("embed:")
    ? [g.name, st.tab, plugins.map((p) => [p.name, p.version, p.tabs, p.page_permissions]), embeds]
    : [d, g.name, g.description, st.tab, st.by, st.asc, st.note, st.dir, st.skill, st.skillNew, S.catalog, S.pluginCatalog, S.pluginSubs, st.hook, st.secret, st.rolesEdit, st.bpDraft, g.roles, g.setup_steps, g.blueprint, st.needKind, st.editNeed,
       st.relForm, st.relEdit, st.tab === "routines" ? st.routines : null, n.routines]);
  if (page.dataset.sig === sig) {  // 页头没变：对话标签照样要确认对话栏挂着、开的是对的对话（可能刚从别的视图回来）
    if (st.tab === "chat") showProjectChat(g, $("#pp-panel", page));
    return;
  }
  page.dataset.sig = sig;
  // 地址记下当前标签（对话标签的地址是对话本身，由 openConv 写）
  const here = `#project-${g.id}/${encodeURIComponent(st.tab)}`;
  if (st.tab !== "chat" && S.view === "projects" && location.hash !== here) history.replaceState(null, "", here);
  const tab = (key, label, n) => `<button type="button" role="tab" id="pt-${key}" data-tab="${key}" aria-selected="${st.tab === key}"
    aria-controls="pp-panel">${label}${n == null ? "" : `<span class="count">${n}</span>`}</button>`;
  parkChat();  // 重绘会清掉面板：对话栏先放回原处，下面再挂回来
  page.innerHTML = `<nav class="crumbs" aria-label="位置"><a href="#projects">项目</a><span aria-hidden="true">/</span>
      <span class="here">${esc(g.name)}</span>${kindTag(g)}<span class="grow"></span>
      <button type="button" class="ghost sm" id="pp-config">项目配置</button></nav>
    ${g.description ? `<p class="page-desc">${esc(g.description)}</p>` : ""}
    <div class="page-tabs" role="tablist" aria-label="项目内容">${tab("chat", "对话")}${tab("brief", "说明", n.brief)}${tab("files", "资料", n.files)}${tab("skills", "技能", n.skills)}${tab("connectors", "连接器", n.connectors)}${tab("plugins", "插件", n.plugins)}${tab("releases", "对外", n.releases)}${tab("routines", "定时任务", n.routines)}${
      plugins.flatMap((p) => (p.tabs || []).map((t) => `<button type="button" role="tab" class="plugin-tab" id="pt-plugin-${esc(p.name)}-${esc(t.key)}"
        data-tab="plugin:${esc(p.name)}:${esc(t.key)}" aria-selected="${st.tab === `plugin:${p.name}:${t.key}`}" aria-controls="pp-panel"
        title="插件「${esc(p.title)}」的页面"><span class="plugin-dot" aria-hidden="true"></span>${esc(t.label)}<span class="count" data-badge="${esc(p.name)}:${esc(t.key)}">${esc(S.pluginBadges?.[`${d.id}:${p.name}:${t.key}`] || "")}</span></button>`)).join("")}${
      embeds.map((x) => `<button type="button" role="tab" class="embed-tab" id="pt-embed-${esc(x.ref_id)}" data-tab="embed:${esc(x.ref_id)}"
        aria-selected="${st.tab === `embed:${x.ref_id}`}" aria-controls="pp-panel" title="外部页面：${esc(x.service)}">${ICON.link}${esc(x.label)}</button>`).join("")}</div>
    <div id="pp-panel" role="tabpanel" aria-labelledby="pt-${st.tab}"></div>`;
  $("#pp-config", page).addEventListener("click", () => { S.projectEdit = true; renderProjectEditor(true); });
  page.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => {
    if (st.tab === "chat" && b.dataset.tab !== "chat") {  // 离开对话：地址回到项目页，收起成员面板
      S.convId = null; $(".chat-side").classList.remove("open");
    }
    st.tab = b.dataset.tab; st.note = "";
    if (st.tab === "routines") st.routines = undefined;  // 每次点进来重新取
    renderProjectPage(true).then(() => page.querySelector(`[data-tab="${CSS.escape(st.tab)}"]`)?.focus());
  }));
  page.classList.toggle("chat-on", st.tab === "chat");
  if (st.tab === "chat") { S.pluginFrame = null; showProjectChat(g, $("#pp-panel", page)); return; }
  if (st.tab.startsWith("plugin:")) { renderPluginFrame($("#pp-panel", page), d, st); return; }
  if (st.tab.startsWith("embed:")) { S.pluginFrame = null; renderEmbedTab($("#pp-panel", page), embeds.find((x) => `embed:${x.ref_id}` === st.tab)); return; }
  S.pluginFrame = null;
  ({ brief: renderBriefTab, files: renderFilesTab, skills: renderSkillsTab, connectors: renderConnectorsTab, plugins: renderPluginsTab,
     releases: renderReleasesTab, routines: renderProjectRoutinesTab }[st.tab]
    || renderBriefTab)($("#pp-panel", page), d, st);
}

// 项目页的“对话”标签：就是对话视图里那一栏（消息、输入框、成员面板）挪过来，对话的代码不用分两份。
// 显示哪个对话：地址上的那个，否则这个项目上次看的，否则群聊；还没有群聊就建一个。
function hostChat(where) {
  const col = $(".thread-col"), side = $(".chat-side"), th = $("#thread"), top = th.scrollTop;
  if (col.parentElement === where) return;
  where.append(col, side);
  th.scrollTop = top;  // 挪动节点会丢滚动位置
}
function parkChat(close = false) {
  // 只在从项目页挪回来时收起；对话视图里每次重画（比如新建定时后刷新）不该把开着的面板关掉
  if (close && $(".thread-col").parentElement !== $("#view-chats")) $(".chat-side").classList.remove("open");
  hostChat($("#view-chats"));
}
function projectConvId(g) {
  const ok = (id) => { const c = convOf(id); return inProject(c) && c.project_id === g.id ? id : null; };
  return ok(S.convId) || ok(S.lastConv?.[g.id])
    || S.snap.conversations.find((x) => x.kind === "project" && x.project_id === g.id && !x.archived)?.id || null;
}
function showProjectChat(g, panel) {
  hostChat(panel);
  const id = projectConvId(g);
  if (id) {
    if (S.convId !== id || S.conv?.id !== id) openConv(id);
    // 已经开着：一般由 renderProjectsView 重绘。但切项目时对话数据可能比项目数据先到——那时 chatShown() 还是假，
    // 那次重绘被跳过；项目数据到了走到这里，线程里画的还是上一个项目的对话，就在这里补画
    else if ($("#thread").dataset.conv !== id) renderThread();
    return;
  }
  if (S.creatingConv === g.id) return;
  S.creatingConv = g.id;  // 第一次打开这个项目：建群聊（服务端是幂等的，这里只防止事件刷新连发）
  api("/api/conversations", { method: "POST", body: { project_id: g.id } })
    .then((c) => {
      if (!S.snap.conversations.some((x) => x.id === c.id)) S.snap.conversations.push(c);
      if (S.view === "projects" && S.projectSel === g.id && S.assets?.tab === "chat") openConv(c.id);
    })
    .catch((err) => { panel.innerHTML = `<p class="error">${esc(err.message)}</p>`; })
    .finally(() => { S.creatingConv = null; });
}

// 说明：纲要（主持人写，别人建议修改）+ 已定的事（谁都能记、能撤销）。每一轮都推送给所有成员（不变量 17）
const BRIEF_STALE_DAYS = 14;
function renderBriefTab(box, d, st) {
  const host = d.is_host;
  const who = (x) => x.by_agent ? aname(x.by_agent) : x.by_user === S.me?.id ? "你" : (d.participant_emails?.[x.by_user] || "");
  const stale = d.brief && d.brief_updated_at && (Date.now() / 1000 - d.brief_updated_at) > BRIEF_STALE_DAYS * 86400;
  const active = d.decisions.filter((x) => x.status === "active").reverse();
  const inactive = d.decisions.filter((x) => x.status !== "active").reverse();
  const pend = d.suggestions.filter((x) => x.status === "pending" && x.kind !== "skill");
  const decision = (x) => `<li class="${x.status}"><div>${esc(x.text)}${x.reason ? `<span class="muted"> —— ${esc(x.reason)}</span>` : ""}</div>
    <div class="meta">${esc(who(x))} · ${time(x.created_at)}${x.supersedes ? " · 取代了一条旧的" : ""}
      ${x.status === "active" ? `<button type="button" class="link" data-revoke="${esc(x.id)}">撤销</button>` : ` · ${x.status === "revoked" ? "已撤销" : "已被取代"}`}</div></li>`;
  box.innerHTML = `${blueprintBanner(d, host)}<p class="muted tab-intro">这件事是什么、已经定了什么。每一轮都会推送给所有成员${d.shared ? "；共享项目里所有参与者都看得到" : ""}。</p>
    ${assetNote(st)}
    <div class="brief-grid">
    <section class="archive-sec" aria-labelledby="pb-brief"><h3 id="pb-brief">纲要</h3>
      ${stale ? `<p class="hint warn">超过 ${BRIEF_STALE_DAYS} 天没确认，还准确吗？${host ? '<button type="button" class="link" id="brief-ok">还准确</button>' : ""}</p>` : ""}
      ${host ? `<form id="brief-form"><label for="brief-text" class="sr-only">纲要</label>
        <textarea id="brief-text" rows="10" maxlength="4000" placeholder="目标、范围、成功标准、当前阶段。">${esc(d.brief)}</textarea>
        <div class="bar"><span class="hint">${d.brief.length} / 4000</span><button type="submit">保存</button></div></form>`
        : `<div class="md brief">${d.brief ? renderMarkdown(d.brief) : '<span class="muted">主持人还没写纲要。</span>'}</div>
        <details><summary>建议修改</summary><form id="suggest-form" class="stack">
          <label for="sug-text" class="sr-only">新的纲要</label><textarea id="sug-text" rows="6" maxlength="4000" required>${esc(d.brief)}</textarea>
          <label for="sug-reason" class="sr-only">理由</label><input id="sug-reason" placeholder="为什么要改">
          <button type="submit">提交给主持人</button></form></details>`}
      ${pend.length && host ? `<ul class="suggestions">${pend.map((x) => `<li><div class="who"><b>${esc(who(x))}</b> 建议修改纲要</div>
        ${x.reason ? `<p class="muted">${esc(x.reason)}</p>` : ""}<div class="md">${renderMarkdown(x.text)}</div>
        <div class="actions"><button type="button" data-sug="${esc(x.id)}" data-ok="1">采纳</button><button type="button" class="ghost" data-sug="${esc(x.id)}" data-ok="0">不采纳</button></div></li>`).join("")}</ul>`
        : pend.length ? `<p class="hint">${pend.length} 条修改建议等主持人决定。</p>` : ""}
    </section>
    <section class="archive-sec" aria-labelledby="pb-dec"><h3 id="pb-dec">已定的事 · ${active.length}</h3>
      <ul class="decisions">${active.map(decision).join("") || '<li class="empty">还没有。群聊里定下来的事，Agent 会记在这里，你也可以自己记。</li>'}</ul>
      <form id="decision-form" class="stack"><label for="dec-text" class="sr-only">新决定</label>
        <input id="dec-text" required maxlength="2000" placeholder="记下一件定了的事">
        <label for="dec-reason" class="sr-only">理由</label><input id="dec-reason" maxlength="2000" placeholder="理由（可选）">
        <label for="dec-sup" class="sr-only">取代哪一条</label>
        <select id="dec-sup"><option value="">不取代旧的</option>${active.map((x) => `<option value="${esc(x.id)}">取代：${esc(x.text.slice(0, 40))}</option>`).join("")}</select>
        <button type="submit">记下</button></form>
      ${inactive.length ? `<details><summary>已取代 / 撤销 · ${inactive.length}</summary><ul class="decisions">${inactive.map(decision).join("")}</ul></details>` : ""}
    </section></div>${rolesSection(d, host, st)}`;
  bindBlueprintBits(box, d, st);
  const call = async (path, opts, msg = "") => {
    try { await api(path, opts); st.note = msg; st.bad = false; } catch (e) { st.note = e.message; st.bad = true; }
    document.activeElement?.blur();
    await reload(); renderProjectPage(true);
  };
  const gid = d.id;
  $("#brief-form", box)?.addEventListener("submit", (e) => { e.preventDefault(); call(`/api/projects/${gid}/brief`, { method: "PUT", body: { text: $("#brief-text").value } }, "纲要已保存"); });
  $("#brief-ok", box)?.addEventListener("click", () => call(`/api/projects/${gid}/brief/confirm`, { method: "POST", body: {} }));
  $("#suggest-form", box)?.addEventListener("submit", (e) => { e.preventDefault();
    call(`/api/projects/${gid}/suggestions`, { method: "POST", body: { text: $("#sug-text").value, reason: $("#sug-reason").value } }, "已提交给主持人"); });
  box.querySelectorAll("[data-sug]").forEach((b) => b.addEventListener("click", () =>
    call(`/api/projects/${gid}/suggestions/${b.dataset.sug}`, { method: "POST", body: { accept: b.dataset.ok === "1" } })));
  $("#decision-form", box).addEventListener("submit", (e) => { e.preventDefault();
    call(`/api/projects/${gid}/decisions`, { method: "POST", body: { text: $("#dec-text").value, reason: $("#dec-reason").value, supersedes: $("#dec-sup").value || null } }, "已记下"); });
  box.querySelectorAll("[data-revoke]").forEach((b) => b.addEventListener("click", () => {
    if (confirm("撤销这一条？之后不再推送给成员。")) call(`/api/projects/${gid}/decisions/${b.dataset.revoke}`, { method: "DELETE" });
  }));
}

const assetNote = (st) => st.note ? `<p class="asset-note ${st.bad ? "bad" : ""}" role="status">${esc(st.note)}</p>` : "";

// 可见范围（不变量 26）：资料（文件、目录）与项目技能默认所有成员 Agent 都看得到，主持人可以收窄到某些角色、某些成员。
// 管的是 Agent 拿到什么；项目里的人照常都看得到。目录的范围管到里面的每个文件，层层只收窄
function accessText(g, rule) {
  if (!rule || !((rule.roles || []).length || (rule.agents || []).length)) return "所有成员可见";
  const who = [...(rule.roles || []).map((r) => `角色「${g?.roles?.[r]?.name || r}」`), ...(rule.agents || []).map((a) => aname(a))];
  return `仅 ${who.join("、")} 可见`;
}
function accessTag(g, rule, inherited = "") {
  if (rule) return `<span class="tag lock" title="${esc(accessText(g, rule))}（只管 Agent，项目里的人都看得到）">${ICON.lock}${esc(accessText(g, rule).replace(/ 可见$/, ""))}</span>`;
  return inherited ? `<span class="tag lock inherited" title="${esc(`跟着上级目录 ${inherited}/：${accessText(g, null)}`)}">${ICON.lock}跟随 ${esc(baseName(inherited))}/</span>` : "";
}

function editAccess(g, title, rule) {
  return new Promise((resolve) => {
    let dlg = $("#access-edit");
    if (!dlg) { dlg = Object.assign(document.createElement("dialog"), { id: "access-edit", className: "preview confirm-card access-dlg" }); document.body.append(dlg); }
    const roles = Object.entries(g?.roles || {}), members = g?.member_ids || [];
    const on = (list, v) => (list || []).includes(v) ? "checked" : "";
    dlg.innerHTML = `<form method="dialog" class="preview-card access-form" aria-labelledby="ae-title">
      <h2 id="ae-title">${esc(title)}</h2>
      <p class="muted small">都不勾 = 所有成员 Agent 可见。勾了就只有勾到的角色、成员能在工作目录和提示词里拿到它；项目里的人照常都看得到。</p>
      <fieldset class="checks"><legend>角色</legend>${roles.map(([k, r]) => `<label class="check"><input type="checkbox" name="roles" value="${esc(k)}" ${on(rule?.roles, k)}>
        ${esc(r.name)} <span class="muted small">${esc(r.members.map(aname).join("、") || "没人")}</span></label>`).join("")
        || '<span class="muted small">项目还没有角色：在“说明”里加。</span>'}</fieldset>
      <fieldset class="checks"><legend>成员</legend>${members.map((a) => `<label class="check"><input type="checkbox" name="agents" value="${esc(a)}" ${on(rule?.agents, a)}>${esc(aname(a))}</label>`).join("")
        || '<span class="muted small">项目里还没有成员。</span>'}</fieldset>
      <div class="actions"><button type="submit" class="ghost" value="no">取消</button><button type="button" class="ghost" data-public>设为所有成员可见</button><button type="submit" value="ok">保存</button></div></form>`;
    dlg.returnValue = "";
    $("[data-public]", dlg).addEventListener("click", () => { dlg.querySelectorAll("input[type=checkbox]").forEach((x) => { x.checked = false; }); dlg.close("ok"); });
    dlg.addEventListener("close", () => {
      if (dlg.returnValue !== "ok") return resolve(null);
      const all = (n) => [...dlg.querySelectorAll(`input[name="${n}"]:checked`)].map((x) => x.value);
      resolve({ roles: all("roles"), agents: all("agents") });
    }, { once: true });
    dlg.showModal();
  });
}

function renderFilesTab(box, d, st) {
  const host = d.is_host, who = assetWho(d), g = proj(d.id);
  const folders = d.folders || [];
  if (st.dir && !folders.some((f) => f.name === st.dir)) st.dir = "";  // 所在目录被删了、移走了：回到顶层
  const rules = Object.fromEntries([...d.files, ...folders].filter((x) => x.access).map((x) => [x.name, x.access]));
  const inheritedFrom = (p) => { let x = parentDir(p); while (x) { if (rules[x]) return x; x = parentDir(x); } return ""; };
  const searching = !!(st.q || st.type);
  const types = [...new Set(d.files.map((f) => fileExt(f.name)))].sort();
  const total = d.files.reduce((n, f) => n + f.size, 0);
  const under = (dir) => d.files.filter((f) => f.name.startsWith(`${dir}/`));
  const rows = () => d.files.filter((f) => (searching ? (!st.type || fileExt(f.name) === st.type) && f.name.toLowerCase().includes(st.q.toLowerCase())
    : parentDir(f.name) === st.dir)).sort((a, b) => (st.asc ? 1 : -1) * ASSET_SORT[st.by](a, b));
  const dirs = () => searching ? [] : folders.filter((f) => parentDir(f.name) === st.dir).sort((a, b) => a.name.localeCompare(b.name));
  const where = st.dir ? `「${baseName(st.dir)}」` : `「${d.name}」`;
  const upBtn = (cls = "") => `<label class="button ${cls} file-up" title="任何类型的文件，单个不超过 ${ASSET_LIMIT / 1_000_000} MB；也可以把文件拖进列表">
    ${ICON.upload}上传${st.dir ? "到这里" : "文件"}<input type="file" multiple hidden data-up></label>`;
  const acts = (name, isDir) => host ? `<button type="button" class="icon-btn" data-access="${esc(name)}" data-dir="${isDir ? 1 : 0}" title="可见范围" aria-label="设置 ${esc(name)} 的可见范围">${ICON.lock}</button>
    <button type="button" class="icon-btn" data-mv="${esc(name)}" title="移动 / 改名" aria-label="移动或改名 ${esc(name)}">${ICON.move}</button>
    <button type="button" class="icon-btn bad" data-rmasset="${esc(name)}" data-dir="${isDir ? 1 : 0}" title="删除" aria-label="删除 ${esc(name)}">${ICON.trash}</button>` : "";
  const body = () => {
    const list = rows(), sub = dirs();
    const dirRows = sub.map((f) => { const inside = under(f.name); return `<tr class="folder">
      <td class="name"><div class="cell"><span class="file-ico folder">${ICON.folder}</span><button type="button" class="file-open" data-cd="${esc(f.name)}" title="打开目录 ${esc(f.name)}">${esc(baseName(f.name))}/</button>${accessTag(g, f.access, inheritedFrom(f.name))}</div></td>
      <td>目录</td><td class="muted">—</td><td class="muted">—</td><td>${inside.length} 个文件</td>
      <td class="row-act">${acts(f.name, true)}</td></tr>`; }).join("");
    const fileRows = list.map((f) => `<tr class="${st.fresh.includes(f.name) ? "fresh" : ""}">
      <td class="name"><div class="cell">${fileIcon(fileExt(f.name))}<button type="button" class="file-open" data-open="${esc(f.name)}" title="预览 ${esc(f.name)}">${esc(searching ? f.name : baseName(f.name))}</button>${accessTag(g, f.access, inheritedFrom(f.name))}</div></td>
      <td>${esc(fileExt(f.name))}</td><td>${esc(who(f))}</td>
      <td title="${esc(new Date(f.updated_at * 1000).toLocaleString())}">${dateTime(f.updated_at)}</td><td>${fmtSize(f.size)}</td>
      <td class="row-act"><a class="icon-btn" href="${fileUrl(d.id, f.name)}" download title="下载" aria-label="下载 ${esc(f.name)}">${ICON.down}</a>${acts(f.name, false)}</td></tr>`).join("");
    if (dirRows || fileRows) return dirRows + fileRows;
    if (searching) return `<tr><td colspan="6" class="empty">没有匹配的文件 · <button type="button" class="link" data-clear>清除筛选</button></td></tr>`;
    if (st.dir) return `<tr><td colspan="6" class="empty">这个目录是空的${host ? "：把文件拖到这里，或者上传" : ""}。</td></tr>`;
    return `<tr><td colspan="6" class="empty"><div class="empty-state">${fileIcon("")}<b>还没有文件</b>
      <span>在群聊里让 Agent 把产出发布到项目${host ? "，或者把文件拖到这里" : ""}。发布进来的文件默认所有成员都能看到。</span>${host ? upBtn() : ""}</div></td></tr>`;
  };
  const th = (key, label) => `<th aria-sort="${st.by === key ? (st.asc ? "ascending" : "descending") : "none"}"><button type="button" class="sort" data-sort="${key}">
    ${label}<span aria-hidden="true">${st.by === key ? (st.asc ? "↑" : "↓") : "↕"}</span></button></th>`;
  const segs = st.dir ? st.dir.split("/") : [];
  const crumbs = `<nav class="dir-crumbs" aria-label="所在目录"><button type="button" class="link" data-cd="">全部资料</button>${segs.map((x, i) => `<span aria-hidden="true">/</span>${
    i === segs.length - 1 ? `<span class="here" aria-current="location">${esc(x)}</span>` : `<button type="button" class="link" data-cd="${esc(segs.slice(0, i + 1).join("/"))}">${esc(x)}</button>`}`).join("")}
    ${st.dir ? accessTag(g, rules[st.dir], inheritedFrom(st.dir)) : ""}</nav>`;
  box.innerHTML = `<p class="muted tab-intro">这个项目的材料：文件存在这里（可以分目录），链接指向别处。成员 Agent 每一轮都拿得到文件的只读副本，
      链接作为背景告诉它们${d.shared ? "；共享项目里所有参与者都看得到" : ""}。主持人可以把文件或目录设成只给某些角色、成员的 Agent 看（带锁的标记）。</p>
    <h3 class="sec-h">文件 · ${d.files.length}</h3>
    <div class="asset-bar">
      ${host && (d.files.length || folders.length) ? upBtn("ghost") : ""}${host ? `<button type="button" class="ghost" id="asset-mkdir">${ICON.folder}新建目录</button>` : ""}
      <span class="muted">${d.files.length} 个文件 · ${fmtSize(total)}</span>
      <span class="grow"></span>
      ${d.files.length > 1 || st.q || st.type ? `<label class="sr-only" for="asset-type">文件类型</label>
        <select id="asset-type"><option value="">全部类型</option>${types.map((t) => `<option ${t === st.type ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>
        <label class="sr-only" for="asset-q">搜索文件</label><input id="asset-q" type="search" placeholder="搜索全部目录里的文件" value="${esc(st.q)}">` : ""}
    </div>
    ${searching ? "" : crumbs}
    ${assetNote(st)}
    <div class="table-wrap"><table class="assets"><thead><tr>${th("name", "名称")}<th>类型</th><th>更新人</th>${th("updated_at", "更新时间")}${th("size", "大小")}
      <th><span class="sr-only">操作</span></th></tr></thead><tbody>${body()}</tbody></table>
      ${host ? `<div class="drop-mask" aria-hidden="true">${ICON.upload}松开，上传到${esc(where)}</div>` : ""}</div>
    <section class="links-sec" id="pp-links" aria-labelledby="pp-links-h"></section>`;
  renderLinks($("#pp-links", box), d, st);
  st.fresh = [];  // 刚上传的行只高亮这一次
  const act = async (path, opts, msg) => {
    try { await api(path, opts); st.note = msg; st.bad = false; } catch (e) { st.note = e.message; st.bad = true; }
    await reload(); renderProjectPage(true);
  };
  const bindRows = () => {
    box.querySelectorAll("[data-open]").forEach((b) => b.addEventListener("click", () => previewAsset(d, d.files.find((f) => f.name === b.dataset.open))));
    box.querySelectorAll("[data-cd]").forEach((b) => b.addEventListener("click", () => { st.dir = b.dataset.cd; st.note = ""; renderProjectPage(true); }));
    box.querySelectorAll("[data-rmasset]").forEach((b) => b.addEventListener("click", async () => {
      const name = b.dataset.rmasset, dir = b.dataset.dir === "1";
      if (!confirm(dir ? `删除目录 ${name}/ 和里面的 ${under(name).length} 个文件？成员之后看不到它们，Agent 下一轮也拿不到。`
        : `删除 ${name}？成员之后看不到它，Agent 下一轮也拿不到。`)) return;
      act(fileUrl(d.id, name), { method: "DELETE" }, `已删除 ${name}${dir ? "/" : ""}`);
    }));
    box.querySelectorAll("[data-mv]").forEach((b) => b.addEventListener("click", () => {
      const src = b.dataset.mv, dst = prompt(`把 ${src} 移到（写完整路径，用 / 分目录；可见范围的设置跟着走）：`, src);
      if (dst && dst.trim() && dst.trim() !== src) act(`/api/projects/${d.id}/moves`, { method: "POST", body: { src, dst: dst.trim() } }, `已移到 ${dst.trim()}`);
    }));
    box.querySelectorAll("[data-access]").forEach((b) => b.addEventListener("click", async () => {
      const name = b.dataset.access, dir = b.dataset.dir === "1";
      const up = inheritedFrom(name);
      const rule = await editAccess(g, `谁的 Agent 看得到${dir ? "目录" : ""}「${baseName(name)}${dir ? "/" : ""}」`
        + (up ? `（上级目录 ${up}/ 已经${accessText(g, rules[up])}，这里只能再收窄）` : ""), rules[name]);
      if (rule) act(`/api/projects/${d.id}/file-access`, { method: "PUT", body: { path: name, ...rule } }, `${name}${dir ? "/" : ""}：${accessText(g, rule)}`);
    }));
    box.querySelectorAll("[data-up]").forEach((inp) => inp.addEventListener("change", () => { uploadAssets(d, st, [...inp.files]); inp.value = ""; }));
    $("[data-clear]", box)?.addEventListener("click", () => {
      st.q = ""; st.type = ""; renderProjectPage(true);
    });
  };
  const refresh = () => { $("tbody", box).innerHTML = body(); bindRows(); };
  // 搜索框与目录导航切换时要重绘整块（面包屑），其余只换表体
  $("#asset-q", box)?.addEventListener("input", (e) => { const was = searching; st.q = e.target.value; if (!!(st.q || st.type) !== was) renderProjectPage(true).then(() => { const q = $("#asset-q"); q?.focus(); q?.setSelectionRange(q.value.length, q.value.length); }); else refresh(); });
  $("#asset-type", box)?.addEventListener("change", (e) => { st.type = e.target.value; renderProjectPage(true); });
  $("#asset-mkdir", box)?.addEventListener("click", () => {
    const name = prompt(st.dir ? `在 ${st.dir}/ 下新建目录（可以写 a/b 建多级）：` : "新建目录（可以写 a/b 建多级）：");
    if (name && name.trim()) act(`/api/projects/${d.id}/folders`, { method: "POST", body: { path: joinPath(st.dir, name.trim()) } }, `已新建目录 ${joinPath(st.dir, name.trim())}/`);
  });
  box.querySelectorAll("[data-sort]").forEach((b) => b.addEventListener("click", () => {
    st.asc = st.by === b.dataset.sort ? !st.asc : b.dataset.sort === "name"; st.by = b.dataset.sort;
    renderProjectPage(true).then(() => $(`[data-sort="${st.by}"]`)?.focus());
  }));
  if (host) {
    // 拖文件进列表上传：dragleave 在子元素之间也会触发，按计数判断是否真的离开
    const wrap = $(".table-wrap", box);
    let depth = 0;
    const has = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
    wrap.addEventListener("dragenter", (e) => { if (!has(e)) return; e.preventDefault(); depth++; wrap.classList.add("dropping"); });
    wrap.addEventListener("dragover", (e) => { if (has(e)) e.preventDefault(); });
    wrap.addEventListener("dragleave", () => { if (--depth <= 0) { depth = 0; wrap.classList.remove("dropping"); } });
    wrap.addEventListener("drop", (e) => {
      e.preventDefault(); depth = 0; wrap.classList.remove("dropping");
      if (e.dataTransfer.files.length) uploadAssets(d, st, [...e.dataTransfer.files]);
    });
  }
  bindRows();
}

async function uploadAssets(d, st, files) {
  if (!files.length) return;
  const dir = st.q || st.type ? "" : st.dir || "";  // 传到当前目录；搜索时在顶层
  const dup = files.filter((f) => d.files.some((x) => x.name === joinPath(dir, f.name))).map((f) => joinPath(dir, f.name));
  if (dup.length && !confirm(`已经有同名文件：${dup.join("、")}。覆盖它们？`)) return;
  const ok = [], bad = [];
  const bar = $("#project-page .asset-bar");
  bar?.insertAdjacentHTML("afterend", `<p class="asset-note" role="status">正在上传 ${files.length} 个文件…</p>`);
  for (const file of files) {
    if (file.size > ASSET_LIMIT) { bad.push(`${file.name}（超过 ${ASSET_LIMIT / 1_000_000} MB）`); continue; }
    const name = joinPath(dir, file.name);
    try {  // 文件原样发送（请求体就是内容），不按文本读：docx、pdf、图片都不能经 file.text()
      await api(`/api/projects/${d.id}/files?name=${encodeURIComponent(name)}`, { method: "POST", body: file,
        headers: { "Content-Type": file.type || "application/octet-stream" }, timeoutMs: 600000 });
      ok.push(name);
    }
    catch (e) { bad.push(`${file.name}（${e.message}）`); }
  }
  st.note = [ok.length ? `已上传 ${ok.join("、")}` : "", bad.length ? `没有上传：${bad.join("、")}` : ""].filter(Boolean).join("；");
  st.bad = !ok.length; st.fresh = ok;
  $("#project-page").dataset.sig = "";  // 结果文字可能和上次一样：强制重绘，换掉“正在上传”
  await reload();
}

// 资料里的链接：仓库、路径、文档。只是指针，不授予访问权限；认得出服务的标上用哪个连接器打开（在连接器面板里看谁能打开）
function renderLinks(box, d, st) {
  const host = d.is_host;
  const service = {};
  d.connector_panel.services.forEach((x) => x.sources.forEach((src) => { if (src.kind === "ref") service[src.ref_id] = x.name; }));
  const loc = (x) => /^https?:\/\//i.test(x.location)
    ? `<a href="${esc(x.location)}" target="_blank" rel="noopener noreferrer">${esc(x.location)}</a>` : `<code>${esc(x.location)}</code>`;
  const via = (x) => service[x.id] ? ` <a class="tag" href="#project-${esc(d.id)}" data-pagetab="connectors" title="在连接器面板里看谁能打开">${esc(service[x.id])}</a>` : "";
  box.innerHTML = `<h3 class="sec-h" id="pp-links-h">链接 · ${d.refs.length}</h3>
    <div class="table-wrap"><table class="assets"><thead><tr><th>名称</th><th>位置</th><th>说明</th><th><span class="sr-only">操作</span></th></tr></thead><tbody>
      ${d.refs.map((x) => `<tr><td class="name"><div class="cell"><span class="file-ico ref">${ICON.link}</span><span>${esc(x.name)}</span></div></td><td class="loc">${loc(x)}${via(x)}</td>
        <td class="ref-note">${esc(x.note) || '<span class="muted">—</span>'}</td>
        <td class="row-act">${host && d.embeddable?.[x.id] ? `<button type="button" class="ghost sm" data-tabref="${esc(x.id)}" data-on="${x.tab ? 0 : 1}"
          title="${x.tab ? "从项目页上拿掉这个标签" : `把这个${esc(d.embeddable[x.id])}页面嵌进项目页`}">${x.tab ? "取消标签" : "设为标签"}</button>` : ""}<button type="button" class="icon-btn" data-copy="${esc(x.location)}" title="复制位置" aria-label="复制 ${esc(x.name)} 的位置">${ICON.copy}</button>${host
          ? `<button type="button" class="icon-btn bad" data-rmref="${esc(x.id)}" title="移除" aria-label="移除 ${esc(x.name)}">${ICON.trash}</button>` : ""}</td></tr>`).join("")
      || `<tr><td colspan="4" class="empty">还没有链接${host ? "，在下面添加" : "，由主持人添加"}。</td></tr>`}
    </tbody></table></div>
    ${host ? `<form class="ref-add" id="pp-ref-form" aria-label="添加链接">
      <label class="sr-only" for="pr-name">名称</label><input id="pr-name" required maxlength="200" placeholder="名称，如：前端仓库">
      <label class="sr-only" for="pr-loc">位置</label><input id="pr-loc" required maxlength="1000" placeholder="路径或 URL">
      <label class="sr-only" for="pr-note">说明</label><input id="pr-note" maxlength="500" placeholder="说明（可选）">
      <button type="submit">添加</button></form>` : ""}`;
  const done = async (path, opts, msg) => {
    try { await api(path, opts); st.note = msg; st.bad = false; } catch (e) { st.note = e.message; st.bad = true; }
    document.activeElement?.blur();
    await reload();
  };
  $("#pp-ref-form", box)?.addEventListener("submit", (e) => {
    e.preventDefault();
    done(`/api/projects/${d.id}/refs`, { method: "POST", body: { name: $("#pr-name").value, location: $("#pr-loc").value, note: $("#pr-note").value } },
      `已添加 ${$("#pr-name").value}`);
  });
  box.querySelectorAll("[data-tabref]").forEach((b) => b.addEventListener("click", () => {
    const x = d.refs.find((r) => r.id === b.dataset.tabref), on = b.dataset.on === "1";
    done(`/api/projects/${d.id}/refs/${b.dataset.tabref}/tab`, { method: "PUT", body: { enabled: on } },
      on ? `「${x?.name}」已设为项目页标签` : `已取消标签「${x?.name}」`);
  }));
  box.querySelectorAll("[data-rmref]").forEach((b) => b.addEventListener("click", () => {
    const x = d.refs.find((r) => r.id === b.dataset.rmref);
    if (confirm(`移除链接「${x?.name}」？`)) done(`/api/projects/${d.id}/refs/${b.dataset.rmref}`, { method: "DELETE" }, `已移除 ${x?.name}`);
  }));
  box.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(b.dataset.copy); b.title = "已复制"; b.classList.add("ok"); setTimeout(() => { b.title = "复制位置"; b.classList.remove("ok"); }, 1200); }
    catch { prompt("复制这个位置：", b.dataset.copy); }
  }));
  box.querySelectorAll("[data-pagetab]").forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault(); e.stopPropagation(); st.tab = a.dataset.pagetab; st.note = ""; renderProjectPage(true);
  }));
}

// 项目技能：档案的一部分（不变量 17）。主持人写或批准提议，所有参与者能读全文；Agent 每轮在工作目录的 skills/ 里拿到只读副本
function renderSkillsTab(box, d, st) {
  const host = d.is_host, list = d.skill_list || [];
  const pend = d.suggestions.filter((x) => x.kind === "skill" && x.status === "pending");
  box.innerHTML = `<p class="muted tab-intro">这个项目里大家约定的做法。成员 Agent 每一轮都会拿到（带锁标记的只有可见范围里的拿得到），和它们自己技能库里的重名时用项目的。${host ? "" : "由主持人维护；Agent 可以提议，主持人批准后才生效。"}</p>
    ${assetNote(st)}
    ${pend.length ? `<section class="pending-skills" aria-label="等主持人决定的技能提议"><h3>提议 · ${pend.length}</h3><ul class="suggestions">${pend.map((x) => `<li>
      <div class="who"><b>${esc(x.by_agent ? aname(x.by_agent) : d.participant_emails?.[x.by_user] || "")}</b> 提议新增技能 <code>${esc(x.skill_name)}</code></div>
      <p>${esc(x.skill_description)}</p>${x.reason ? `<p class="muted">${esc(x.reason)}</p>` : ""}
      <details><summary>做法</summary><div class="md">${renderMarkdown(x.text)}</div></details>
      ${host ? `<div class="actions"><button type="button" data-sug="${esc(x.id)}" data-ok="1">批准</button><button type="button" class="ghost" data-sug="${esc(x.id)}" data-ok="0">不批准</button></div>` : ""}
      </li>`).join("")}</ul></section>` : ""}
    <div class="table-wrap"><table class="assets"><thead><tr><th>名字</th><th>什么时候用</th><th>作者</th><th>更新</th>${host ? '<th><span class="sr-only">操作</span></th>' : ""}</tr></thead><tbody>
      ${list.map((k) => `<tr class="${st.skill === k.name ? "selected" : ""}"><td class="name"><div class="cell"><span class="file-ico ref">${ICON.skill}</span>
        <button type="button" class="link" data-skill="${esc(k.name)}">${esc(k.name)}</button>${accessTag(proj(d.id), k.access)}</div></td>
        <td>${esc(k.description)}</td><td>${esc(k.author || "—")}</td><td class="muted">${dateTime(k.updated_at)}</td>${host
          ? `<td class="row-act"><button type="button" class="icon-btn" data-skaccess="${esc(k.name)}" title="可见范围" aria-label="设置技能 ${esc(k.name)} 的可见范围">${ICON.lock}</button></td>` : ""}</tr>`).join("")
      || `<tr><td colspan="${host ? 5 : 4}" class="empty">还没有项目技能${host ? "，上传一个技能（zip 或文件夹）" : ""}。</td></tr>`}
    </tbody></table></div>
    ${host ? '<div class="actions"><button type="button" class="ghost" id="ps-new">上传技能（zip）</button><button type="button" class="ghost" id="ps-new-dir">上传文件夹</button></div>' : ""}
    <div id="ps-detail"></div>`;
  const base = `/api/projects/${d.id}/skills`;
  const done = async (what, name) => {
    st.note = what === "deleted" ? `已删除 ${name}` : what === "file" ? `已添加文件` : `已保存 ${name}`; st.bad = false;
    st.skillNew = false; st.skill = what === "deleted" ? null : name;
    await reload(); renderProjectPage(true);
  };
  box.querySelectorAll("[data-skill]").forEach((b) => b.addEventListener("click", () => {
    st.skill = st.skill === b.dataset.skill ? null : b.dataset.skill; st.skillNew = false; st.note = ""; renderProjectPage(true);
  }));
  box.querySelectorAll("[data-skaccess]").forEach((b) => b.addEventListener("click", async () => {
    const k = list.find((x) => x.name === b.dataset.skaccess), g = proj(d.id);
    const rule = await editAccess(g, `谁的 Agent 用得到技能「${k.name}」`, k.access);
    if (!rule) return;
    try { await api(`${base}/${encodeURIComponent(k.name)}/access`, { method: "PUT", body: rule }); st.note = `${k.name}：${accessText(g, rule)}`; st.bad = false; }
    catch (e) { st.note = e.message; st.bad = true; }
    await reload(); renderProjectPage(true);
  }));
  const up = (folder) => pickDefinitionPackage(base, folder).then((x) => x && done("saved", x.name))
    .catch((e) => { st.note = e.message; st.bad = true; renderProjectPage(true); });
  $("#ps-new", box)?.addEventListener("click", () => up(false));
  $("#ps-new-dir", box)?.addEventListener("click", () => up(true));
  box.querySelectorAll("[data-sug]").forEach((b) => b.addEventListener("click", async () => {
    try { await api(`/api/projects/${d.id}/suggestions/${b.dataset.sug}`, { method: "POST", body: { accept: b.dataset.ok === "1" } }); st.note = ""; }
    catch (e) { st.note = e.message; st.bad = true; }
    await reload(); renderProjectPage(true);
  }));
  const detail = $("#ps-detail", box);
  const x = st.skill && list.find((k) => k.name === st.skill);
  if (x) {
    const by = x.by_agent ? `${aname(x.by_agent)} 提议，${d.participant_emails?.[x.approved_by] || "主持人"} 批准` : x.author || "";
    detail.innerHTML = skillCardHtml(x, esc(by), host);
    $("#sk-del", detail)?.addEventListener("click", async () => {
      if (!confirm(`删除项目技能「${x.name}」？`)) return;
      try { await api(`${base}/${encodeURIComponent(x.name)}`, { method: "DELETE" }); } catch (e) { $(".error", detail).textContent = e.message; return; }
      await done("deleted", x.name);
    });
  }
}

// 定时触发给人看的说法：常见写法换成“每天 / 每周几 / 每月几号 几点”，其余原样显示
// 连接器面板：这个项目用到的外部服务，从四处汇总——资料里的链接（按域名认，或主持人指定）、插件声明的、实际调用过的、
// 主持人手动添加的。项目不持有任何人的授权：就绪状态按成员给，不给是谁的账号；“你的授权”只有你自己看得到（不变量 19）
const READY_CN = { ready: ["ok", "能用"], ask: ["warn", "用到时问所有者"], not_enabled: ["", "没开放"], unauthorized: ["bad", "还没连"] };
const GRANT_CN = { ask: "用到时问我", always: "这个项目里都可以", deny: "不行" };
// 手工写 MCP 配置时的起始模板：项目里请求头的值只能是 ${变量}，个人的自定义连接器直接填真实的值
const MCP_TEMPLATE = JSON.stringify({ mcpServers: { "服务名": { type: "http", url: "https://example.com/mcp",
  headers: { Authorization: "Bearer ${TOKEN}" } } } }, null, 2);
const MCP_TEMPLATE_MINE = JSON.stringify({ mcpServers: { "服务名": { type: "http", url: "https://example.com/mcp",
  headers: { Authorization: "Bearer 你的令牌" } } } }, null, 2);
function connSources(x, d) {
  return x.sources.map((src) => src.kind === "ref" ? `<span class="tag">资料「${esc(src.name)}」${src.assigned ? "（指定）" : ""}</span>`
    : src.kind === "plugin" ? `<span class="tag">插件「${esc(src.title)}」</span>`
    : src.kind === "manual" ? `<span class="tag">手动添加${x.custom ? "（自定义）" : ""}${src.purpose ? `：${esc(src.purpose)}` : ""}${d.is_host
      ? `<button type="button" class="x" data-rmneed="${esc(src.need_id)}" title="去掉" aria-label="去掉手动添加的 ${esc(x.name)}">×</button>` : ""}</span>`
    : `<span class="tag">用过 ${src.count} 次${src.last_at ? ` · 最近 ${dateTime(src.last_at)}` : ""}${src.last_agent ? `（${esc(src.last_agent)}）` : ""}${d.is_host
      ? `<button type="button" class="x" data-rmusage="${esc(x.connector_id)}" title="收起这条记录" aria-label="收起 ${esc(x.name)} 的使用记录">×</button>` : ""}</span>`).join("");
}

function renderConnectorsTab(box, d, st) {
  const host = d.is_host, { services, unrecognized } = d.connector_panel;
  const catalogOpts = (sel = "") => (S.catalog || []).map((k) => `<option value="${esc(k.id)}" ${k.id === sel ? "selected" : ""}>${esc(k.name)}</option>`).join("");
  const memberRow = (x) => (m) => {
    const [cls, t] = READY_CN[m.status] || ["", m.status], mine = agent(m.agent_id)?.mine;
    const text = m.status === "not_enabled" ? (d.shared ? "没勾给它，或所有者在这里选了不行" : "授权了，没勾给它")
      : m.status === "ask" && mine ? "用到时问你" : t;
    return `<li><span class="r-dot ${cls}" aria-hidden="true"></span>${esc(m.agent)}<span class="muted">${mine ? "你的" : `${esc(m.owner || "")} 的`} · ${text}</span>
      ${mine && m.status === "unauthorized" && !x.custom ? '<a href="#connectors">去连接</a>' : ""}${mine && m.status === "not_enabled" ? '<a href="#connectors">勾给它</a>' : ""}</li>`;
  };
  // 自定义连接器：接入方式 MCP，配置主持人手工写、所有成员都看得到；请求头里的 ${变量} 由每个成员连接时填自己的（不变量 19）
  const mcpJson = (x) => JSON.stringify({ mcpServers: { [x.name]: x.custom.config } }, null, 2);
  const mcpBox = (x) => {
    const n = x.custom.need_id, editing = host && st.editNeed === n;
    return `<div class="mcp-box"><div class="need-head"><span class="tag">接入方式 · MCP</span><span class="grow"></span>
        ${host && !editing ? `<button type="button" class="ghost sm" data-editneed="${esc(n)}">编辑配置</button>` : ""}</div>
      ${editing ? `<form class="mcp-edit" data-needform="${esc(n)}">
          <label class="sr-only" for="pn-edit-${esc(n)}">${esc(x.name)} 的 MCP 配置</label>
          <textarea id="pn-edit-${esc(n)}" class="mcp-config" rows="9" spellcheck="false">${esc(st.editDraft ?? mcpJson(x))}</textarea>
          <div class="actions"><button type="submit">保存配置</button><button type="button" class="ghost" data-canceledit>取消</button></div></form>`
        : `<pre class="mcp-config">${esc(mcpJson(x))}</pre>`}
      ${x.custom.vars.length ? `<p class="hint">${x.custom.vars.map((v) => `<code>\${${esc(v)}}</code>`).join("、")} 由每个成员连接时填自己的，项目里不保存任何人的凭证。</p>` : ""}
    </div>`;
  };
  // 我自己在这个项目里的云端 Agent 用这个自定义连接器：按配置连接，变量填自己的
  const mcpConnect = (x) => {
    const n = x.custom.need_id;
    const mineCloud = x.members.filter((m) => agent(m.agent_id)?.mine && !agent(m.agent_id)?.device_runtime);
    const missing = mineCloud.some((m) => m.status === "unauthorized");
    return mineCloud.length ? `<details class="mcp-connect" ${missing ? "open" : ""}><summary>${missing ? "用我的凭证连接" : "换我的凭证"}</summary>
        <form class="editor" data-connectneed="${esc(n)}">
          ${x.custom.vars.map((v) => `<div class="field"><label for="cn-${esc(n)}-${esc(v)}">${esc(v)}</label>
            <input id="cn-${esc(n)}-${esc(v)}" name="${esc(v)}" type="password" autocomplete="off" required spellcheck="false"></div>`).join("")}
          <fieldset class="checks"><legend>给哪些 Agent 用</legend>${mineCloud.map((m) => `<label><input type="checkbox" name="agent" value="${esc(m.agent_id)}" checked>
            <span class="opt">${esc(m.agent)}</span></label>`).join("")}</fieldset>
          <p class="hint">连上的是你自己的连接器（在“我的连接器”里也能看到）。填的值加密保存，只在调用时由网络带上发给 ${esc(x.custom.config.url)}，Agent 和别的成员都拿不到。</p>
          <div class="actions"><button type="submit">连接</button></div></form></details>` : "";
  };
  const kind = st.needKind || (S.catalog?.length ? "catalog" : "custom");
  const addForm = () => `<form class="need-add" id="pp-need-form" aria-label="手动添加连接器">
      <div class="ref-add">
        <label class="sr-only" for="pn-kind">添加什么</label>
        <select id="pn-kind">${[["catalog", "目录里的连接器"], ["device", "电脑上配好的服务"], ["custom", "自定义连接器（写 MCP 配置）"]]
          .filter(([k]) => k !== "catalog" || S.catalog?.length).map(([k, t]) => `<option value="${k}" ${k === kind ? "selected" : ""}>${t}</option>`).join("")}</select>
        ${kind === "catalog" ? `<label class="sr-only" for="pn-conn">连接器</label><select id="pn-conn">${catalogOpts()}</select>` : ""}
        ${kind === "device" ? '<label class="sr-only" for="pn-other">服务名</label><input id="pn-other" maxlength="80" required placeholder="服务名，如 notion">' : ""}
        <label class="sr-only" for="pn-purpose">用来做什么</label><input id="pn-purpose" maxlength="300" placeholder="用来做什么（可选）" value="${esc(st.needPurpose || "")}">
        <button type="submit">手动添加</button>
      </div>
      ${kind === "device" ? '<p class="hint">成员电脑上的 AI 工具（Claude Code、Codex、dsh）里配了同名的服务，Matrix 客户端会自动认出来。</p>' : ""}
      ${kind === "custom" ? `<div class="field mcp-field"><label for="pn-config">MCP 配置<span class="muted"> · 接入方式：MCP，远程（Streamable HTTP），由网络代连</span></label>
        <textarea id="pn-config" class="mcp-config" rows="10" spellcheck="false">${esc(st.needDraft ?? MCP_TEMPLATE)}</textarea>
        <p class="hint">写法同常见 MCP 客户端里的 mcpServers，一次写一个服务，服务名就是连接器的名字。项目里所有成员都看得到这份配置：
          请求头的值写成 <code>\${TOKEN}</code> 这样的变量，每个成员连接时填自己的，项目不保存任何人的凭证。</p></div>` : ""}
    </form>`;
  // 电脑上的服务网络拦不到调用：没有“用到时问”，没设就是不给
  const grantRow = (g) => `<li><label for="gr-${esc(g.agent_id)}-${esc(g.connection_id)}">${esc(g.agent)} 用你的「${esc(g.connection)}」</label>
    <select id="gr-${esc(g.agent_id)}-${esc(g.connection_id)}" data-grant="${esc(g.agent_id)}" data-conn="${esc(g.connection_id)}">${
      (g.cloud ? ["ask", "always", "deny"] : ["always", "deny"]).map((k) => `<option value="${k}" ${(g.grant === k || (!g.cloud && g.grant === "ask" && k === "deny")) ? "selected" : ""}>${GRANT_CN[k]}</option>`).join("")}</select>
    ${g.cloud ? "" : '<span class="muted">电脑上的服务，不能用到时再问</span>'}</li>`;
  box.innerHTML = `<p class="muted tab-intro">这个项目用到的外部服务：从资料里的链接、插件、实际调用和手动添加汇总到这里。项目不持有任何人的授权，
      每个成员的 Agent 用的是它所有者自己连接的${d.shared ? "；别人让你的 Agent 用你的服务时，第一次会先问你" : ""}。要用别人的服务，就委托他的 Agent。</p>
    ${assetNote(st)}
    <ul class="needs">${services.map((x) => `<li><div class="need-head"><span class="ability-ico">${ICON.plug}</span><b>${esc(x.name)}</b></div>
      <div class="conn-src"><span class="muted">用在</span>${connSources(x, d)}</div>
      ${x.custom ? mcpBox(x) : ""}
      <ul class="ready">${x.members.map(memberRow(x)).join("") || '<li class="muted">项目里还没有成员</li>'}</ul>
      ${x.custom ? mcpConnect(x) : ""}
      ${x.mine.length ? `<div class="grants"><h4>你的授权<span class="muted"> · 只有你看得到</span></h4><ul>${x.mine.map(grantRow).join("")}</ul></div>` : ""}
      </li>`).join("")
      || `<li class="empty">还没有用到外部服务。贴进资料的链接认得出服务时会自动出现在这里${host ? "，也可以在下面手动添加" : ""}。</li>`}</ul>
    ${unrecognized.length ? `<section class="unrecognized" aria-labelledby="pc-unk"><h3 id="pc-unk">认不出服务的链接 · ${unrecognized.length}</h3>
      <ul>${unrecognized.map((u) => `<li><span class="file-ico ref">${ICON.link}</span><b>${esc(u.name)}</b><code>${esc(u.location)}</code>${host
        ? `<label class="sr-only" for="pc-map-${esc(u.ref_id)}">用哪个服务打开</label><select id="pc-map-${esc(u.ref_id)}"><option value="">用哪个服务打开…</option>${catalogOpts()}</select>
           <button type="button" class="ghost sm" data-map="${esc(u.ref_id)}">指定</button>` : ""}</li>`).join("")}</ul>
      <p class="hint">多数网页不需要连接器，不用管；要登录才能看的（公司文档、内部系统）指定一下，大家就知道谁打得开。</p></section>` : ""}
    ${host ? addForm() : ""}`;
  // msg 可以是函数：按返回结果给出 [提示, 是否算失败]；ok 在成功时、重绘之前调用（清掉草稿）
  const done = async (path, opts, msg, ok) => {
    try {
      const r = await api(path, opts);
      [st.note, st.bad] = typeof msg === "function" ? msg(r) : [msg, false];
      ok?.();
    } catch (e) { st.note = e.message; st.bad = true; }
    document.activeElement?.blur();
    await reload(); renderProjectPage(true);
  };
  $("#pn-kind", box)?.addEventListener("change", (e) => { st.needKind = e.target.value; st.needPurpose = $("#pn-purpose", box).value; renderProjectPage(true); });
  $("#pn-config", box)?.addEventListener("input", (e) => { st.needDraft = e.target.value; });
  $("#pp-need-form", box)?.addEventListener("submit", (e) => {
    e.preventDefault();
    const purpose = st.needPurpose = $("#pn-purpose", box).value;
    const body = kind === "custom" ? { config: $("#pn-config", box).value, purpose }
      : { connector_id: kind === "catalog" ? $("#pn-conn", box).value : $("#pn-other", box).value.trim(), purpose };
    done(`/api/projects/${d.id}/needs`, { method: "POST", body }, "已添加", () => { st.needDraft = null; st.needPurpose = ""; });
  });
  box.querySelectorAll("[data-editneed]").forEach((b) => b.addEventListener("click", () => {
    st.editNeed = b.dataset.editneed; st.editDraft = null; renderProjectPage(true);
  }));
  box.querySelectorAll("[data-canceledit]").forEach((b) => b.addEventListener("click", () => {
    st.editNeed = null; st.editDraft = null; renderProjectPage(true);
  }));
  box.querySelectorAll("[data-needform]").forEach((f) => {
    const ta = f.querySelector("textarea");
    ta.addEventListener("input", () => { st.editDraft = ta.value; });
    f.addEventListener("submit", (e) => {
      e.preventDefault();
      done(`/api/projects/${d.id}/needs/${f.dataset.needform}`, { method: "PUT", body: { config: ta.value } }, "已保存配置",
        () => { st.editNeed = null; st.editDraft = null; });
    });
  });
  box.querySelectorAll("[data-connectneed]").forEach((f) => f.addEventListener("submit", (e) => {
    e.preventDefault();
    const btn = f.querySelector("button[type=submit]");
    btn.disabled = true; btn.textContent = "正在试连…";
    const values = Object.fromEntries([...f.querySelectorAll("input:not([type=checkbox])")].map((x) => [x.name, x.value]));
    const agent_ids = [...f.querySelectorAll('[name="agent"]:checked')].map((x) => x.value);
    done(`/api/projects/${d.id}/needs/${f.dataset.connectneed}/connect`, { method: "POST", body: { values, agent_ids } },
      (c) => c.status === "ok" ? ["已连接", false] : [`连接已保存，但试连没通过：${c.error}`, true]);
  }));
  box.querySelectorAll("[data-rmneed]").forEach((b) => b.addEventListener("click", () => {
    if (confirm("去掉手动添加的这一项？资料、插件或调用记录里还用到它的话，这一行会留着。"))
      done(`/api/projects/${d.id}/needs/${b.dataset.rmneed}`, { method: "DELETE" }, "已去掉");
  }));
  box.querySelectorAll("[data-rmusage]").forEach((b) => b.addEventListener("click", () =>
    done(`/api/projects/${d.id}/connector-usage/${encodeURIComponent(b.dataset.rmusage)}`, { method: "DELETE" }, "已收起使用记录")));
  box.querySelectorAll("[data-map]").forEach((b) => b.addEventListener("click", () => {
    const v = $(`#pc-map-${CSS.escape(b.dataset.map)}`, box).value;
    if (v) done(`/api/projects/${d.id}/refs/${b.dataset.map}/connector`, { method: "PUT", body: { connector_id: v } }, "已指定");
  }));
  box.querySelectorAll("[data-grant]").forEach((x) => x.addEventListener("change", () => {
    if (x.value === "always" && !confirm("选“这个项目里都可以”：别的参与者 @ 它时，它会直接用你连接的这个服务、读你账号里的数据，回复别人也看得到。确定？")) {
      $("#project-page").dataset.sig = ""; renderProjectPage(true); return;
    }
    done(`/api/projects/${d.id}/grants`, { method: "PUT", body: { agent_id: x.dataset.grant, connection_id: x.dataset.conn, grant: x.value } },
      `已改成“${GRANT_CN[x.value]}”`);
  }));
}

// ---- 项目插件（docs/project-plugins.md）：插件页面跑在沙箱 iframe 里（不透明来源、没有登录 cookie、不能联网），
// 读写只经这里的桥转给 /bridge，由网络按插件申请的能力与看的人的可见性执行；以人名义发群聊要在确认卡上点“发送”（不变量 20）。
const TRIGGER_CN = { webhook: "外部回调", schedule: "定时", record: "记录变化" };
const triggerWhen = (t, p) => {
  const tb = (p.tables || []).find((x) => x.key === t.table);
  const table = tb?.title || t.table, field = tb?.fields.find((f) => f.key === t.when?.field)?.label || t.when?.field;
  return t.type === "webhook" ? `外部系统调用回调地址${t.table ? `，新增一条「${table}」` : ""}`
    : t.type === "schedule" ? t.cron_text
    : t.when?.event === "create" ? `「${table}」新增记录` : `「${table}」的${field}变成「${t.when?.equals}」`;
};

function renderPluginsTab(box, d, st) {
  const host = d.is_host, list = d.plugin_list || [];
  if (S.pluginCatalog === undefined) {
    S.pluginCatalog = null;
    api("/api/plugins").then((c) => { S.pluginCatalog = c; renderProjectPage(true); }).catch(() => { S.pluginCatalog = []; });
  }
  if (S.pluginSubs === undefined) {
    S.pluginSubs = null;
    api("/api/plugin-submissions").then((x) => { S.pluginSubs = x; renderProjectPage(true); }).catch(() => { S.pluginSubs = []; });
  }
  const installed = new Set(list.map((p) => p.name));
  const catalog = (S.pluginCatalog || []).filter((p) => !installed.has(p.name));
  const caps = (p) => (p.page_permissions || []).map((c) => `<span class="pill plugin" title="${esc(c.key)}">${esc(c.label)}</span>`).join("")
    || '<span class="muted">不读写任何数据</span>';
  const trig = (p, t) => {
    const s = p.trigger_state?.[t.key] || {};
    const state = s.paused ? `<span class="pill bad" title="${esc(s.error || "")}">已暂停：连续失败</span>`
      : s.enabled ? `<span class="pill ok">${esc(s.by || "")} 启用</span>` : '<span class="pill">未启用</span>';
    const hook = t.type === "webhook" ? (st.hook?.key === `${p.name}:${t.key}`
      ? `<div class="hook-url"><code>${esc(location.origin + st.hook.path)}</code><button type="button" class="icon-btn" data-copy-hook="${esc(location.origin + st.hook.path)}" title="复制">${ICON.copy}</button>
         <span class="muted">只显示这一次：现在复制，配到外部系统里。</span></div>`
      : `<div class="muted">${s.has_hook ? "回调地址已生成（不再显示）" : "还没有回调地址"}${host ? ` · <button type="button" class="link" data-hook="${esc(p.name)}:${esc(t.key)}">${s.has_hook ? "重置地址" : "生成地址"}</button>` : ""}</div>`) : "";
    return `<li class="trig"><span class="pill">${TRIGGER_CN[t.type]}</span>
      <div class="trig-main">${esc(triggerWhen(t, p))} → <b>${esc(triggerWho(t, p, d))}</b>“${esc(t.text)}”${hook}
        ${s.error && !s.paused ? `<div class="error">上次失败：${esc(s.error)}</div>` : ""}</div>
      ${state}${host ? `<button type="button" class="ghost sm" data-trig="${esc(p.name)}:${esc(t.key)}" data-on="${s.enabled && !s.paused ? 0 : 1}">${s.enabled && !s.paused ? "停用" : s.paused ? "重新启用" : "启用"}</button>` : ""}</li>`;
  };
  box.innerHTML = `<p class="muted tab-intro">插件给项目加上一个业务场景：自己的页面、记录、技能和触发。页面代码只在每个人的浏览器沙箱里跑，读写都经网络、按看的人的权限；
      触发只往群聊发一条 @ 成员的消息，代表启用它的人，之后照常由 Agent 自己做或委托。${d.shared ? "共享项目里插件的记录对所有参与方可见。" : ""}${host ? "" : "插件由主持人安装。"}</p>
    ${assetNote(st)}
    <ul class="plugins">${list.map((p) => p.broken ? `<li class="plugin-card${p.enabled === false ? " off" : ""}"><b>${esc(p.title)}</b><p class="error">${esc(p.broken)}</p></li>` : `<li class="plugin-card${p.enabled ? "" : " off"}">
      <div class="plugin-head"><span class="plugin-ico" aria-hidden="true">${esc((p.title || p.name).slice(0, 1))}</span>
        <div><b>${esc(p.title)}</b> <span class="muted">${esc(p.version)} · <code>${esc(p.name)}</code></span>${p.enabled ? "" : ' <span class="pill warn">已停用</span>'}
          <div class="muted">${esc(p.description)}</div>
          <div class="muted small">${p.source === "catalog" ? "来自部署方目录" : p.source === "url" ? `按地址安装 · <span title="${esc(p.url)}">${esc(hostOf(p.url))}</span>` : "上传的插件包"} · ${esc(p.installed_by || "")} 安装${p.installed_at ? ` · ${dateTime(p.installed_at)}` : ""}</div></div>
        <span class="grow"></span>
        ${p.update && host ? `<button type="button" class="sm" data-upgrade="${esc(p.name)}">升级到 ${esc(p.update)}</button>` : p.update ? `<span class="pill warn">有新版本 ${esc(p.update)}</span>` : ""}
        ${host && p.source === "url" ? `<button type="button" class="ghost sm" data-refresh="${esc(p.name)}">检查更新</button>` : ""}
        ${p.enabled ? (p.tabs || []).map((t) => `<button type="button" class="ghost sm" data-goto-tab="plugin:${esc(p.name)}:${esc(t.key)}">打开「${esc(t.label)}」</button>`).join("") : ""}
        ${host ? `<label class="switch plugin-switch" title="${p.enabled ? "停用后页面、记录工具、技能和触发都暂停；记录与设置保留" : "重新启用，恢复页面、记录工具、技能和触发"}">
          <input type="checkbox" role="switch" data-enable="${esc(p.name)}" ${p.enabled ? "checked" : ""} aria-label="启用插件「${esc(p.title)}」">${p.enabled ? "已启用" : "已停用"}</label>` : ""}
        ${host ? `<button type="button" class="icon-btn bad" data-uninstall="${esc(p.name)}" title="卸载" aria-label="卸载 ${esc(p.title)}">${ICON.trash}</button>` : ""}</div>
      <dl class="plugin-facts">
        ${p.service ? `<dt>插件服务</dt><dd>${runsText(p)}</dd>` : ""}
        ${p.runs === "remote" && p.source !== "catalog" ? `<dt>签名密钥</dt><dd>${secretBox(p, d, st, host)}</dd>` : ""}
        <dt>页面能做什么</dt><dd>${caps(p)}</dd>
        <dt>Agent 能做什么</dt><dd>${(p.agent_tools || []).length ? [p.agent_tools.includes("records.read") && "查记录", p.agent_tools.includes("records.write") && "建 / 改记录（Agent 改的不引发“记录变化”触发）"].filter(Boolean).join("、") : '<span class="muted">不开放记录工具</span>'}</dd>
        ${(p.tables || []).length ? `<dt>记录</dt><dd>${p.tables.map((t) => `${esc(t.title)} <span class="muted">${p.counts?.[t.key] ?? 0} 条</span>`).join(" · ")}</dd>` : ""}
      </dl>
      ${p.enabled ? "" : '<p class="muted small">插件停用中：页面、Agent 的记录工具、技能与触发都不可用，记录和下面的设置保留，重新启用即恢复。</p>'}
      ${(p.settings || []).length ? pluginSettingsForm(p, d, host) : ""}
      ${(p.triggers || []).length ? `<h3>触发</h3><ul class="trigs">${p.triggers.map((t) => trig(p, t)).join("")}</ul>` : ""}
    </li>`).join("") || `<li class="empty">还没有装插件${host ? "：从下面的目录安装，或上传插件包" : ""}。</li>`}</ul>
    ${host ? `<h3>部署方目录</h3><ul class="plugins catalog">${S.pluginCatalog === null ? '<li class="muted">正在读取…</li>' : catalog.map((p) => `<li class="plugin-card">
        <div class="plugin-head"><span class="plugin-ico" aria-hidden="true">${esc((p.title || p.name).slice(0, 1))}</span>
          <div><b>${esc(p.title)}</b> <span class="muted">${esc(p.version)}</span><div class="muted">${esc(p.description)}</div>
          <div class="small">${caps(p)}</div></div><span class="grow"></span>
          <button type="button" class="sm" data-install="${esc(p.name)}">安装</button></div></li>`).join("")
        || '<li class="muted">目录里没有别的插件了。</li>'}</ul>
      <h3>自己装</h3>
      <form class="plugin-url" id="pl-url-form"><label for="pl-url" class="sr-only">插件地址</label>
        <input id="pl-url" type="url" required maxlength="2048" placeholder="插件作者给的地址：https://…/matrix-plugin.zip 或 plugin.json">
        <button type="submit" class="ghost">从地址安装</button></form>
      <div class="actions"><button type="button" class="ghost" id="pl-up">上传插件包（zip）</button><button type="button" class="ghost" id="pl-up-dir">上传文件夹</button>
        <button type="button" class="ghost" id="pl-submit" title="交给管理员审核，批准后进部署方目录，所有项目都能装">提交上架…</button>
        <span class="muted small">装进项目的是这一版的拷贝。页面代码在每个人的浏览器沙箱里跑；带服务的插件，安装前会列出它在哪里运行、拿到项目里的什么。</span></div>
      ${(S.pluginSubs || []).length ? `<h3>我的上架申请</h3><ul class="plugin-subs">${S.pluginSubs.map((x) => `<li><b>${esc(x.title)}</b> <span class="muted">${esc(x.version)}</span>
        <span class="pill ${x.status === "approved" ? "ok" : x.status === "rejected" ? "bad" : "warn"}">${{ pending: "待审核", approved: "已上架", rejected: "未通过" }[x.status]}</span>
        ${x.review_note ? `<span class="muted">· ${esc(x.review_note)}</span>` : ""}<span class="muted small"> · ${dateTime(x.created_at)}</span></li>`).join("")}</ul>` : ""}` : ""}`;
  const base = `/api/projects/${d.id}/plugins`;
  const done = async (fn, msg) => {
    try { await fn(); st.note = msg; st.bad = false; } catch (e) { st.note = e.message; st.bad = true; }
    await reload(); renderProjectPage(true);
  };
  const installed_ = (r) => { if (r?.secret) st.secret = { name: r.name, value: r.secret }; return r; };
  box.querySelectorAll("[data-install], [data-upgrade]").forEach((b) => b.addEventListener("click", () => {
    const name = b.dataset.install || b.dataset.upgrade;
    done(() => withPluginConfirm((c, digest) => api(base, { method: "POST", body: { name, confirm: c, digest } })).then(installed_),
      b.dataset.install ? "已安装：触发默认不开，看过后逐个启用" : "已升级");
  }));
  box.querySelectorAll("[data-refresh]").forEach((b) => b.addEventListener("click", async () => {
    const name = b.dataset.refresh;
    try {
      const r = await withPluginConfirm((c, digest) => api(`${base}/${encodeURIComponent(name)}/refresh`, { method: "POST", body: { confirm: c, digest } }));
      st.note = !r ? "" : r.unchanged ? "已是最新：地址上的包没有变" : `已更新到 ${r.version}`; st.bad = false;
    } catch (e) { st.note = e.message; st.bad = true; }
    await reload(); renderProjectPage(true);
  }));
  box.querySelectorAll("[data-secret]").forEach((b) => b.addEventListener("click", async () => {
    if (b.textContent === "重置密钥" && !confirm("重置后旧密钥立即失效，插件服务要换上新的才能用。确定？")) return;
    try { st.secret = { name: b.dataset.secret, value: (await api(`${base}/${encodeURIComponent(b.dataset.secret)}/secret`, { method: "POST" })).secret }; st.note = ""; }
    catch (e) { st.note = e.message; st.bad = true; }
    await reload(); renderProjectPage(true);
  }));
  box.querySelectorAll("form[data-settings]").forEach((f) => f.addEventListener("submit", (e) => {
    e.preventDefault();
    const values = Object.fromEntries([...f.querySelectorAll("[name]")].map((x) => [x.name, x.value]));
    done(() => api(`${base}/${encodeURIComponent(f.dataset.settings)}/settings`, { method: "PUT", body: { values } }), "设置已保存");
  }));
  box.querySelectorAll("[data-copy-secret]").forEach((b) => b.addEventListener("click", () => navigator.clipboard.writeText(b.dataset.copySecret).catch(() => prompt("复制：", b.dataset.copySecret))));
  $("#pl-url-form", box)?.addEventListener("submit", (e) => {
    e.preventDefault();
    const url = $("#pl-url", box).value.trim();
    done(() => withPluginConfirm((c, digest) => api(`${base}/url`, { method: "POST", body: { url, confirm: c, digest }, timeoutMs: 90000 })).then(installed_),
      "已安装：触发默认不开，看过后逐个启用");
  });
  $("#pl-submit", box)?.addEventListener("click", async () => {
    const note = prompt("给管理员的说明（这个插件做什么、服务要不要联网、为什么值得上架）：", "");
    if (note === null) return;
    try {
      const x = await pickPluginPackage(`/api/plugin-submissions?note=${encodeURIComponent(note)}`, false, true);
      if (x) { st.note = `已提交「${x.title}」${x.version}，等管理员审核`; st.bad = false; S.pluginSubs = undefined; }
    } catch (err) { st.note = err.message; st.bad = true; }
    renderProjectPage(true);
  });
  box.querySelectorAll("[data-enable]").forEach((b) => b.addEventListener("change", () => {
    if (!b.checked && !confirm("停用这个插件？页面、Agent 的记录工具、技能和触发都会暂停，记录与设置保留。")) { b.checked = true; return; }
    done(() => api(`${base}/${encodeURIComponent(b.dataset.enable)}`, { method: "PUT", body: { enabled: b.checked } }),
      b.checked ? "已启用" : "已停用：记录与设置保留");
  }));
  box.querySelectorAll("[data-uninstall]").forEach((b) => b.addEventListener("click", () => {
    if (confirm("卸载这个插件？记录会保留，重新安装后恢复。")) done(() => api(`${base}/${encodeURIComponent(b.dataset.uninstall)}`, { method: "DELETE" }), "已卸载");
  }));
  box.querySelectorAll("[data-trig]").forEach((b) => b.addEventListener("click", () => {
    const [name, key] = b.dataset.trig.split(":");
    done(() => api(`${base}/${encodeURIComponent(name)}/triggers/${encodeURIComponent(key)}`, { method: "PUT", body: { enabled: b.dataset.on === "1" } }),
      b.dataset.on === "1" ? "已启用：之后它代表你发消息" : "已停用");
  }));
  box.querySelectorAll("[data-hook]").forEach((b) => b.addEventListener("click", async () => {
    const [name, key] = b.dataset.hook.split(":");
    if (b.textContent === "重置地址" && !confirm("重置后旧地址立即失效，确定？")) return;
    try { const r = await api(`${base}/${encodeURIComponent(name)}/triggers/${encodeURIComponent(key)}/hook`, { method: "POST" }); st.hook = { key: b.dataset.hook, path: r.path }; st.note = ""; }
    catch (e) { st.note = e.message; st.bad = true; }
    await reload(); renderProjectPage(true);
  }));
  box.querySelectorAll("[data-copy-hook]").forEach((b) => b.addEventListener("click", () => navigator.clipboard.writeText(b.dataset.copyHook).catch(() => prompt("复制回调地址：", b.dataset.copyHook))));
  box.querySelectorAll("[data-goto-tab]").forEach((b) => b.addEventListener("click", () => { st.tab = b.dataset.gotoTab; renderProjectPage(true); }));
  const up = (folder) => pickPluginPackage(base, folder).then((x) => x && done(async () => installed_(x), `已安装「${x.title}」${x.version}：触发默认不开，看过后逐个启用`))
    .catch((e) => { st.note = e.message; st.bad = true; renderProjectPage(true); });
  $("#pl-up", box)?.addEventListener("click", () => up(false));
  $("#pl-up-dir", box)?.addEventListener("click", () => up(true));
}

// 插件设置（docs/blueprints.md 第 9 节）：role 类选项目里的角色，member 类选成员
function triggerWho(t, p, d) {
  const m = /^\{setting:([a-z][a-z0-9_]*)\}$/.exec(t.to || "");
  if (!m) return `@${t.to}`;
  const st = (p.settings || []).find((x) => x.key === m[1]), v = p.setting_values?.[m[1]];
  const g = proj(d.id);
  if (typeof v === "string" && v.startsWith("role:")) return `@角色「${g?.roles?.[v.slice(5)]?.name || v.slice(5)}」`;
  if (v) return `@${aname(v)}`;
  return `@「${st?.label || m[1]}」（还没设置）`;
}
function pluginSettingsForm(p, d, host) {
  const g = proj(d.id), roles = Object.entries(g?.roles || {}), vals = p.setting_values || {};
  const field = (st) => {
    const v = vals[st.key] || "", id = `ps-${esc(p.name)}-${esc(st.key)}`;
    const opts = st.type === "role" ? [["", "（不选）"], ...roles.map(([k, r]) => [`role:${k}`, r.name])]
      : st.type === "member" ? [["", "（不选）"], ...(g?.member_ids || []).map((x) => [x, aname(x)])]
      : st.type === "select" ? [["", "（不选）"], ...st.options.map((o) => [o, o])] : null;
    const input = opts ? `<select id="${id}" name="${esc(st.key)}" ${host ? "" : "disabled"}>${opts.map(([k, l]) => `<option value="${esc(k)}" ${k === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`
      : `<input id="${id}" name="${esc(st.key)}" value="${esc(v)}" maxlength="200" ${host ? "" : "disabled"}>`;
    return `<div class="field"><label for="${id}">${esc(st.label)}${st.type === "role" && !roles.length ? '<span class="muted small">（项目还没有角色：在“说明”里加）</span>' : ""}</label>${input}</div>`;
  };
  return `<h3>设置</h3><form class="plugin-settings" data-settings="${esc(p.name)}">${p.settings.map(field).join("")}
    ${host ? '<div class="actions"><button type="submit" class="ghost sm">保存设置</button></div>' : ""}</form>`;
}

const hostOf = (u) => { try { return new URL(u).host; } catch { return u || ""; } };
const RUNS = { remote: "远程服务", sandbox: "本部署的沙箱", host: "本部署（部署方目录，审核过）" };
function runsText(p) {
  if (p.runs === "remote") return `<span class="pill plugin">${RUNS.remote}</span><code>${esc(p.service?.host || "")}</code>
    <span class="muted small">${p.source === "catalog" ? "部署方运行" : "插件作者运行：按挂点收到项目内容"}</span>`;
  if (p.runs === "sandbox") return `<span class="pill plugin">${RUNS.sandbox}</span><span class="muted small">不能联网，只能读写自己的数据</span>`;
  return `<span class="pill">${RUNS.host}</span>`;
}
function secretBox(p, d, st, host) {
  if (st.secret?.name === p.name) return `<div class="hook-url"><code>${esc(st.secret.value)}</code><button type="button" class="icon-btn" data-copy-secret="${esc(st.secret.value)}" title="复制">${ICON.copy}</button>
    <span class="muted">只显示这一次：连同项目 id <code>${esc(d.id)}</code> 配到插件服务上，它据此确认请求来自这个项目。</span></div>`;
  return `<span class="muted">${p.has_secret ? "已生成（不再显示）" : "还没有：生成后配到插件服务上才能用"}</span>${host ? `<button type="button" class="link" data-secret="${esc(p.name)}">${p.has_secret ? "重置密钥" : "生成密钥"}</button>` : ""}`;
}

// 安装 / 升级前要主持人确认的事（数据结构的变化、插件服务在哪里跑、会拿到项目里的什么）：一条条列出来，
// 确认后带回包的指纹再发一次；包在这期间变了会再问一次（docs/plugin-install.md）
async function withPluginConfirm(send, ok = "确认安装") {
  try { return await send(false, null); } catch (e) {
    if (e.status !== 409 || !e.confirm) throw e;
    if (!(await confirmItems(e.message.split("：")[0], e.confirm, ok))) return null;
    return send(true, e.digest);
  }
}

function confirmItems(title, items, ok = "确认安装") {
  return new Promise((resolve) => {
    let dlg = $("#install-confirm");
    if (!dlg) { dlg = Object.assign(document.createElement("dialog"), { id: "install-confirm", className: "preview confirm-card" }); document.body.append(dlg); }
    dlg.innerHTML = `<form method="dialog" class="preview-card" aria-labelledby="ic-title">
      <h2 id="ic-title">${esc(title)}</h2>
      <ul class="confirm-items">${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
      <p class="muted small">会记进项目群聊，项目里的人都看得到。</p>
      <div class="actions"><button type="submit" class="ghost" value="no">取消</button><button type="submit" value="ok">${esc(ok)}</button></div></form>`;
    dlg.returnValue = "";
    dlg.addEventListener("close", () => resolve(dlg.returnValue === "ok"), { once: true });
    dlg.showModal();
  });
}

function pickPluginPackage(base, folder, raw = false) {
  return new Promise((resolve, reject) => {
    const inp = document.createElement("input");
    inp.type = "file";
    if (folder) inp.webkitdirectory = true; else inp.accept = ".zip,application/zip";
    inp.addEventListener("change", async () => {
      const files = [...inp.files];
      if (!files.length) return resolve(null);
      try {
        let body, headers;
        if (folder) {
          const enc = async (f) => { const b = new Uint8Array(await f.arrayBuffer()); let t = ""; for (let i = 0; i < b.length; i += 0x8000) t += String.fromCharCode(...b.subarray(i, i + 0x8000)); return btoa(t); };
          body = { files: await Promise.all(files.map(async (f) => ({ path: f.webkitRelativePath || f.name, data: await enc(f) }))) };
        } else { body = files[0]; headers = { "Content-Type": "application/zip" }; }
        if (raw) return resolve(await api(base, { method: "POST", body, headers }));
        resolve(await withPluginConfirm((c, digest) => api(`${base}/upload${c ? `?confirm=true&digest=${encodeURIComponent(digest || "")}` : ""}`,
          { method: "POST", body, headers })));
      } catch (e) { reject(e); }
    });
    inp.click();
  });
}

// 插件标签：框上写明这是谁装的、哪一版、申请了什么，框里是插件自己的代码
// 外部页面标签：直接嵌入部署方允许的系统页面。用看的人自己在那个系统的登录；Matrix 不给它任何东西（没有桥），
// 它也不能把项目页跳走（不给 allow-top-navigation）。那个系统不允许被嵌入时浏览器会显示空白，留了“新窗口打开”
function renderEmbedTab(box, x) {
  if (!x) return;
  box.innerHTML = `<div class="sandbox embed"><div class="sandbox-bar"><span class="lock">外部页面</span>
      <span>${esc(x.service)} · <code>${esc(new URL(x.url).host)}</code> · 用你自己在那个系统的登录，Matrix 不读里面的内容</span>
      <span class="grow"></span><a class="button ghost sm" href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">新窗口打开</a></div></div>`;
  const frame = Object.assign(document.createElement("iframe"), { title: `${x.service}：${x.label}`, src: x.url, className: "plugin-frame" });
  frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads");
  frame.setAttribute("referrerpolicy", "no-referrer");
  frame.setAttribute("allow", "");
  $(".sandbox", box).append(frame);
}

async function renderPluginFrame(box, d, st) {
  const [, name, key] = st.tab.split(":");
  const p = (d.plugin_list || []).find((x) => x.name === name), t = p?.tabs.find((x) => x.key === key);
  if (!p || !t) return;
  box.innerHTML = `<div class="sandbox"><div class="sandbox-bar"><span class="lock">插件页面</span>
      <span>${esc(p.title)} <code>${esc(p.name)} ${esc(p.version)}</code> · ${esc(p.installed_by || "")} 安装 · 代码在沙箱里运行，读写按你的权限</span>
      <span class="grow"></span>${(p.page_permissions || []).map((c) => `<span class="pill plugin">${esc(c.label)}</span>`).join("")}</div>
    <p class="muted plugin-loading">正在加载…</p></div>`;
  let src;
  try { src = (await api(`/api/projects/${d.id}/plugins/${encodeURIComponent(name)}/frame`, { method: "POST", body: { tab: key } })).src; }
  catch (e) { $(".plugin-loading", box).textContent = e.message; return; }
  if (S.assets?.tab !== st.tab || !box.isConnected) return;
  const frame = Object.assign(document.createElement("iframe"), { title: `插件「${p.title}」：${t.label}`, src, className: "plugin-frame" });
  frame.setAttribute("sandbox", "allow-scripts allow-forms");   // 不给 allow-same-origin：不透明来源，读不到父页面与登录 cookie；
  // allow-forms 只为让表单的 submit 事件照常触发，真正的提交被 CSP 的 form-action 'none' 挡下
  frame.setAttribute("referrerpolicy", "no-referrer");
  $(".plugin-loading", box).replaceWith(frame);
  S.pluginFrame = { el: frame, pid: d.id, name, key, title: p.title };
}

const pluginReply = (f, id, ok, value) => f.el.contentWindow?.postMessage({ matrix: 1, id, ok, ...(ok ? { result: value } : { error: value }) }, "*");

window.addEventListener("message", async (e) => {
  const f = S.pluginFrame;
  if (!f || !f.el.isConnected || e.source !== f.el.contentWindow) return;  // 只认当前这个插件 iframe 发来的
  const m = e.data || {};
  if (m.matrix !== 1 || typeof m.op !== "string" || typeof m.id !== "string") return;
  const args = m.args && typeof m.args === "object" ? m.args : {};
  try {
    if (m.op === "ui.badge") {  // 只影响这个插件自己的标签
      const text = String(args.text ?? "").slice(0, 12);
      (S.pluginBadges ||= {})[`${f.pid}:${f.name}:${f.key}`] = text;
      const el = document.querySelector(`[data-badge="${CSS.escape(`${f.name}:${f.key}`)}"]`);
      if (el) el.textContent = text;
      return pluginReply(f, m.id, true, { ok: true });
    }
    if (m.op === "ui.file") {
      const d = await api(`/api/projects/${f.pid}`);
      previewAsset(d, d.files.find((x) => x.name === String(args.name || "")));
      return pluginReply(f, m.id, true, { ok: true });
    }
    const bridge = (op, a) => api(`/api/projects/${f.pid}/plugins/${encodeURIComponent(f.name)}/bridge`, { method: "POST", body: { op, args: a } }).then((r) => r.result);
    if (m.op === "chat.post") {
      const draft = await bridge("chat.post", args);
      const sent = await confirmPluginPost(f, draft);
      return pluginReply(f, m.id, true, { sent });
    }
    const result = await bridge(m.op, args);
    if (m.op === "context") result.theme = document.documentElement.dataset.theme;
    pluginReply(f, m.id, true, result);
  } catch (err) { pluginReply(f, m.id, false, err.message || String(err)); }
});

// 确认卡由宿主页面画，插件改不了它的内容；只对这一条生效
function confirmPluginPost(f, draft) {
  return new Promise((resolve) => {
    let dlg = $("#plugin-confirm");
    if (!dlg) { dlg = Object.assign(document.createElement("dialog"), { id: "plugin-confirm", className: "preview confirm-card" }); document.body.append(dlg); }
    dlg.innerHTML = `<form method="dialog" class="preview-card" aria-labelledby="pc-title">
      <p class="muted"><span class="pill plugin">${esc(draft.title)}</span> 想以<b>你</b>的名义在群聊里发一条消息</p>
      <h2 id="pc-title">发到项目群聊</h2>
      <blockquote class="draft">${esc(draft.text)}</blockquote>
      <p class="muted small">${draft.mentions.length ? `会 @ ${draft.mentions.map(esc).join("、")}，被 @ 的 Agent 会被唤醒处理。` : "不 @ 任何成员，不会唤醒 Agent。"}
        ${draft.joint ? "共享项目里所有参与方都看得到。" : ""}只对这一条生效。</p>
      <p class="error" role="alert"></p>
      <div class="actions"><button type="button" class="ghost" value="cancel" data-no>取消</button><button type="button" data-yes>发送</button></div></form>`;
    let settled = false;
    const finish = (v) => { if (!settled) { settled = true; resolve(v); } if (dlg.open) dlg.close(); };
    $("[data-no]", dlg).addEventListener("click", () => finish(false));
    $("[data-yes]", dlg).addEventListener("click", async () => {
      try { await api(`/api/plugin-drafts/${draft.id}/send`, { method: "POST" }); finish(true); }
      catch (err) { $(".error", dlg).textContent = err.message; }
    });
    dlg.addEventListener("close", () => finish(false), { once: true });
    dlg.showModal();
    $("[data-yes]", dlg).focus();
  });
}

// 资产预览：弹层里转义后渲染；图片用 blob URL；其他二进制只给下载
function parseCsv(text, sep) {
  const rows = []; let row = [], cell = "", q = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (q) { if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; } else if (c === '"') q = false; else cell += c; }
    else if (c === '"') q = true;
    else if (c === sep) { row.push(cell); cell = ""; }
    else if (c === "\n" || c === "\r") { if (c === "\r" && text[i + 1] === "\n") i++; row.push(cell); rows.push(row); row = []; cell = ""; }
    else cell += c;
  }
  if (cell || row.length) { row.push(cell); rows.push(row); }
  return rows;
}

function previewHtml(ext, text) {
  if (text.includes("\u0000")) return '<p class="muted">这是二进制文件，不能在这里预览，下载后用本地应用打开。</p>';
  if (ext === "MD") return `<div class="md">${renderMarkdown(text)}</div>`;
  if (ext === "CSV" || ext === "TSV") {
    const rows = parseCsv(text, ext === "TSV" ? "\t" : ","), MAX = 500;
    if (rows.length) return `<div class="csv-wrap"><table class="csv"><thead><tr>${rows[0].map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
      <tbody>${rows.slice(1, MAX + 1).map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
      ${rows.length > MAX + 1 ? `<p class="hint">只显示前 ${MAX} 行，共 ${rows.length - 1} 行。下载查看全部。</p>` : ""}`;
  }
  if (ext === "JSON") { try { text = JSON.stringify(JSON.parse(text), null, 2); } catch { /* 不是合法 JSON：按原文显示 */ } }
  return text.trim() ? `<pre class="code">${esc(text)}</pre>` : '<p class="muted">空文件。</p>';
}

async function previewAsset(d, f) {
  if (!f) return;
  let dlg = $("#asset-preview");
  if (!dlg) {
    dlg = Object.assign(document.createElement("dialog"), { id: "asset-preview", className: "preview" });
    document.body.append(dlg);
    // 点遮罩或“关闭”收起；Esc 由 <dialog> 自己处理
    dlg.addEventListener("click", (e) => { if (e.target === dlg || e.target.closest("[data-close]")) dlg.close(); });
    dlg.addEventListener("close", () => { if (dlg.dataset.blob) URL.revokeObjectURL(dlg.dataset.blob); dlg.dataset.blob = ""; dlg.dataset.name = ""; });
  }
  const ext = fileExt(f.name), url = f.url || fileUrl(d.id, f.name);  // 发布物里的文件自带地址与说明
  dlg.dataset.name = f.name;
  dlg.innerHTML = `<div class="preview-card" aria-labelledby="pv-title"><header>${fileIcon(ext)}<div class="pv-title"><h2 id="pv-title">${esc(f.name)}</h2>
      <span class="muted">${f.meta ? esc(f.meta) : `${fmtSize(f.size)} · ${esc(assetWho(d)(f))} · ${dateTime(f.updated_at)}`}</span></div>
      <a class="button ghost sm" href="${url}" download>${ICON.down}下载</a><button type="button" class="ghost sm" data-close>关闭</button></header>
    <div class="preview-body"><p class="muted">加载中…</p></div></div>`;
  if (!dlg.open) dlg.showModal();
  $("[data-close]", dlg).focus();
  const body = $(".preview-body", dlg), still = () => dlg.open && dlg.dataset.name === f.name;
  try {
    const r = await fetch(url);
    if (!r.ok) throw new Error(r.status === 404 ? "文件已经不在了，可能刚被删除" : `加载失败（${r.status}）`);
    if (IMAGE_EXT.includes(ext)) {
      const u = URL.createObjectURL(await r.blob());
      if (!still()) { URL.revokeObjectURL(u); return; }
      dlg.dataset.blob = u;
      body.innerHTML = `<img src="${u}" alt="${esc(f.name)}">`;
      return;
    }
    if (f.size > PREVIEW_LIMIT) {  // 大文件不整份拉进页面，直接给下载；小的照常读，二进制由 previewHtml 认出
      r.body?.cancel();
      if (still()) body.innerHTML = `<p class="muted">文件较大（${fmtSize(f.size)}），不在这里预览，下载后用本地应用打开。</p>`;
      return;
    }
    const text = await r.text();
    if (still()) body.innerHTML = previewHtml(ext, text);
  } catch (e) { if (still()) body.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}

// ---------- 发布与订阅（docs/project-publishing.md，不变量 23） ----------
// 项目的内容离开项目只经发布物（界面上叫“对外页面”）：主持人选文件、定读者、固定成版本。读者在“项目”的“给你看的页面”里看、让自己的 Agent 订阅、写反馈。做法给别人用走模板。
const REL_KIND = { method: "技能包（旧）", fact: "对外页面" };
const relKindPill = (r) => `<span class="pill rel-${esc(r.kind)}" title="${r.kind === "method" ? "旧的技能包，已经并进模板" : "一组档案文件的快照：订阅后只读挂给 Agent"}">${REL_KIND[r.kind] || esc(r.kind)}</span>`;
const relWhen = (r) => r.snapshot_at ? `快照于 ${dateTime(r.snapshot_at)}` : r.published_at ? `发布于 ${dateTime(r.published_at)}` : "";
const relFileUrl = (rid, name) => `/api/releases/${encodeURIComponent(rid)}/files/${pathUrl(name)}`;
const splitEmails = (text) => String(text || "").split(/[\s,，;；]+/).map((x) => x.trim()).filter(Boolean);

// ---------- 模板（docs/blueprints.md）：别人跑通的项目的配方；用它建项目，建出来是一份拷贝 ----------
const CHECK_KIND = { accept: "人验收", approve: "人审批", human_step: "只有人能做的一步", notify: "代表人发消息" };
const ACCESS_CN = { read: "读", write: "读写", use: "使用" };

function renderBlueprintsView() {
  const index = $("#blueprint-index"), page = $("#blueprint-page");
  index.hidden = !!S.blueprintSel; page.hidden = !S.blueprintSel;
  if (S.blueprintSel) { renderBlueprintPage(); return; }
  api("/api/blueprints").then((list) => {
    $("#blueprint-list").innerHTML = list.map((b) => `<li><div class="card">
      <button type="button" class="card-main" data-bp="${esc(b.id)}" aria-label="打开 ${esc(b.title)}">
        <div class="card-head"><span class="pill plugin">模板</span><span class="name">${esc(b.title)}</span><span class="pill">${esc(b.version)}</span>
          ${b.source === "catalog" ? '<span class="vis-tag">部署方目录</span>' : b.public ? '<span class="vis-tag shared">公开</span>' : ""}${b.status === "active" ? "" : '<span class="pill bad">已撤回</span>'}</div>
        <p class="card-desc">${esc(b.description || "没有说明")}</p>
        <div class="card-meta"><span class="muted">角色：${esc(b.roles.join("、") || "无")}${b.plugins.length ? ` · 插件 ${b.plugins.length} 个` : ""}</span></div>
      </button>
      <div class="card-foot"><span class="muted">${b.project ? `来自你的项目「${esc(b.project.name)}」` : esc(b.published_by || "")} · 用过 ${b.uses || 0} 次</span></div>
    </div></li>`).join("") || '<li class="empty">还没有模板。项目主持人在项目的“发布”里把跑通的项目发布成模板，或者部署方在管理后台放进目录。</li>';
    $("#blueprint-list").querySelectorAll("[data-bp]").forEach((x) => x.addEventListener("click", () => { location.hash = `blueprint-${x.dataset.bp}`; }));
  }).catch(() => {});
}

async function renderBlueprintPage(force = false) {
  const page = $("#blueprint-page"), bid = S.blueprintSel;
  if (!force && page.contains(document.activeElement) && document.activeElement.matches("input, textarea, select")) return;
  let b;
  try { b = await api(`/api/blueprints/${encodeURIComponent(bid)}`); }
  catch (e) { page.innerHTML = `<nav class="crumbs"><a href="#blueprints">模板</a></nav><p class="empty">${esc(e.status === 404 ? "这个模板不存在，或者你看不到它。" : e.message)}</p>`; return; }
  if (S.blueprintSel !== bid) return;
  const sig = JSON.stringify([b, S.bpNote]);
  if (page.dataset.sig === sig && !force) return;
  page.dataset.sig = sig;
  const m = b.manifest, mine = (S.snap?.agents || []).filter((a) => a.mine);
  const target = proj(S.bpTarget?.[bid] || "");
  const pool = [...mine, ...(target ? target.member_ids.filter((x) => !mine.some((a) => a.id === x)).map((x) => ({ id: x, name: aname(x) })) : [])];
  // 一个角色一行：勾选 + 名字、说明、建议权限，下面是谁来（选已有的 Agent，或新建并起名）。原来是三列表格，挤在右栏里会错位
  const roleRow = (r) => `<div class="bp-role">
      <input type="checkbox" id="pr-${esc(r.key)}" name="part-roles" value="${esc(r.key)}" checked>
      <div class="bp-role-body">
        <label for="pr-${esc(r.key)}" class="bp-role-name">${esc(r.name)}</label>
        ${r.description ? `<p class="muted small">${esc(r.description)}</p>` : ""}
        <p class="bp-role-auth"><span class="muted small">建议权限</span>${(r.authority || []).map((x) => `<span class="tag">${esc(x)}</span>`).join("") || '<span class="muted small">无</span>'}</p>
        <div class="bp-role-who"><label class="sr-only" for="role-${esc(r.key)}">谁来担任${esc(r.name)}</label>
          <select id="role-${esc(r.key)}" name="role-${esc(r.key)}" data-role="${esc(r.key)}">${target?.roles?.[r.key] ? '<option value="keep">沿用项目里已有的</option>' : ""}<option value="">新建 Agent</option>${pool.map((a) => `<option value="${esc(a.id)}">用「${esc(a.name)}」</option>`).join("")}</select>
          <input name="rname-${esc(r.key)}" value="${esc(r.name)}" maxlength="40" aria-label="新 Agent 的名字"></div>
      </div></div>`;
  const active = b.status === "active";
  page.innerHTML = `<nav class="crumbs" aria-label="位置"><a href="#blueprints">模板</a><span aria-hidden="true">/</span><span class="here">${esc(b.title)}</span>
      <span class="pill">${esc(b.version)}</span>${active ? "" : '<span class="pill bad">已撤回</span>'}<span class="grow"></span>
      ${b.project ? `<a class="button ghost sm" href="#project-${esc(b.project.id)}">来源项目</a>` : ""}
      ${b.can_manage && active ? '<button type="button" class="ghost sm" id="bp-withdraw">撤回</button>' : ""}</nav>
    <p class="page-desc">${esc(b.description)}</p>
    <div class="bp-grid">
      <div>
        ${b.readme ? `<div class="md bp-readme">${renderMarkdown(b.readme)}</div>` : ""}
        <h3>人在哪里介入</h3>
        <ul class="bp-checks">${(m.checkpoints || []).map((c) => `<li><span class="pill">${esc(CHECK_KIND[c.kind] || c.kind)}</span><b>${esc(c.at)}</b> <span class="muted">${esc(c.note || "")}</span></li>`).join("") || '<li class="muted">没有写。</li>'}</ul>
        <h3>部件</h3>
        <dl class="plugin-facts bp-facts">
          <dt>插件</dt><dd>${b.plugin_rows.map((p) => `<span class="pill plugin">${esc(p.title || p.name)}</span><span class="muted small">${p.source === "catalog" ? "部署方目录" : "打包在模板里"}${p.problem ? ` · <span class="error">${esc(p.problem)}</span>` : ""}</span>`).join(" ") || '<span class="muted">无</span>'}</dd>
          <dt>技能</dt><dd>${b.skills.map((x) => `<code title="${esc(x.description)}">${esc(x.name)}</code>`).join(" ") || '<span class="muted">无</span>'}</dd>
          <dt>连接器</dt><dd>${(m.connectors || []).map((c) => `<span><code>${esc(c.connector)}</code> ${ACCESS_CN[c.access] || ""}${c.purpose ? `：${esc(c.purpose)}` : ""}</span>`).join("；") || '<span class="muted">无</span>'}</dd>
          <dt>模板文件</dt><dd>${(m.files || []).map((x) => `<code>${esc(x.replace(/^files\//, ""))}</code>`).join(" ") || '<span class="muted">无</span>'}</dd>
          ${b.brief ? `<dt>纲要</dt><dd><details><summary>看纲要</summary><div class="md">${renderMarkdown(b.brief)}</div></details></dd>` : ""}
        </dl>
      </div>
      <form id="bp-use" class="bp-use" ${active ? "" : "hidden"}>
        <h3>用这个模板</h3>
        <div class="field"><label for="bp-target">装到</label><select id="bp-target" name="target"><option value="">新建一个项目</option>
          ${(S.snap?.projects || []).filter(isHost).map((g) => `<option value="${esc(g.id)}" ${target?.id === g.id ? "selected" : ""}>已有项目「${esc(g.name)}」</option>`).join("")}</select></div>
        <div class="field" ${target ? "hidden" : ""}><label for="bp-name">项目名</label><input id="bp-name" name="name" maxlength="60" value="${esc(b.title)}"></div>
        ${(m.params || []).map((p) => `<div class="field"><label for="bpp-${esc(p.key)}">${esc(p.label)}${p.required ? " *" : ""}</label>
          <input id="bpp-${esc(p.key)}" name="param-${esc(p.key)}" maxlength="500" placeholder="${esc(p.example || "")}" ${p.required ? "required" : ""}></div>`).join("")}
        <fieldset class="checks bp-parts"><legend>要哪些（默认全要）</legend>
          ${b.brief ? `<label class="check"><input type="checkbox" name="part-brief" ${target?.brief ? "" : "checked"}>纲要${target?.brief ? "（会替换现有的）" : ""}</label>` : ""}
          ${b.skills.map((x) => `<label class="check"><input type="checkbox" name="part-skills" value="${esc(x.name)}" checked>技能 ${esc(x.name)}</label>`).join("")}
          ${b.plugin_rows.map((p) => `<label class="check"><input type="checkbox" name="part-plugins" value="${esc(p.name)}" checked>插件 ${esc(p.title || p.name)}</label>`).join("")}
          ${(m.files || []).map((x) => `<label class="check"><input type="checkbox" name="part-files" value="${esc(x)}" checked>文件 ${esc(x.replace(/^files\//, ""))}</label>`).join("")}
          ${(m.connectors || []).map((c) => `<label class="check"><input type="checkbox" name="part-connectors" value="${esc(c.slot)}" checked>连接器 ${esc(c.connector)}</label>`).join("")}
        </fieldset>
        ${m.roles.length ? `<fieldset class="bp-roles"><legend>角色由谁担任</legend>${m.roles.map(roleRow).join("")}</fieldset>` : ""}
        <p class="muted small">新建的 Agent 归你、用你的模型；下一步会列出要装的插件、要连的系统和人在哪里介入，确认后一次建好。</p>
        <p class="error" role="alert">${esc(b.problems.join("；"))}</p>
        <div class="actions"><button type="submit" ${b.problems.length ? "disabled" : ""}>下一步</button></div>
      </form>
    </div>`;
  $("#bp-withdraw", page)?.addEventListener("click", async () => {
    if (!confirm("撤回后不能再用它建项目；已经建的项目不受影响。确定？")) return;
    try { await api(`/api/blueprints/${encodeURIComponent(bid)}/withdraw`, { method: "POST" }); renderBlueprintPage(true); } catch (e) { alert(e.message); }
  });
  const f = $("#bp-use", page);
  f.querySelectorAll("select[data-role]").forEach((sel) => {
    const sync = () => { f[`rname-${sel.dataset.role}`].hidden = !!sel.value; };
    sel.addEventListener("change", sync); sync();
  });
  f.target.addEventListener("change", () => { (S.bpTarget ||= {})[bid] = f.target.value; renderBlueprintPage(true); });
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    const params = Object.fromEntries((m.params || []).map((p) => [p.key, f[`param-${p.key}`].value.trim()]).filter(([, v]) => v));
    const roles = Object.fromEntries(m.roles.map((r) => {
      const v = f[`role-${r.key}`].value;
      return [r.key, v === "keep" ? {} : v ? { agent: v } : { name: f[`rname-${r.key}`].value.trim() || r.name }];
    }));
    const all = (n) => [...f.querySelectorAll(`[name="part-${n}"]:checked`)].map((x) => x.value);
    const parts = { brief: !!f["part-brief"]?.checked, roles: all("roles"), skills: all("skills"), plugins: all("plugins"),
      files: all("files"), connectors: all("connectors") };
    try {
      const out = await withPluginConfirm((c, digest) => api(`/api/blueprints/${encodeURIComponent(bid)}/projects`,
        { method: "POST", body: { name: f.name.value.trim(), params, roles, parts, project_id: f.target.value || null, confirm: c, digest },
          timeoutMs: 120000 }), f.target.value ? "确认装进项目" : "确认建项目");
      if (!out) return;
      for (const x of out.secrets || []) prompt(`插件「${x.plugin}」的签名密钥（只显示这一次）：连同项目 id ${out.project.id} 配到插件服务上`, x.secret);
      await reload();
      location.hash = `project-${out.project.id}`;
    } catch (err) { $(".error", f).textContent = err.message; }
  });
}

// 项目页“说明”顶部：由模板建的项目的来源、剩下的手工步骤、人在哪里介入；角色
function blueprintBanner(d, host) {
  const g = proj(d.id);
  if (!g?.blueprint) return "";
  const b = g.blueprint, steps = g.setup_steps || [], left = steps.filter((x) => !x.done).length;
  return `<section class="bp-banner" aria-label="模板">
    <div><span class="pill plugin">模板</span> 由模板 <a href="#blueprint-${esc(b.id)}">「${esc(b.title)}」</a> ${esc(b.version)} 建立
      ${steps.length ? `<span class="muted"> · 还剩 ${left} 步手工设置</span>` : ""}</div>
    ${steps.length ? `<ul class="bp-steps">${steps.map((x) => `<li><label class="check"><input type="checkbox" data-step="${esc(x.id)}" ${x.done ? "checked" : ""} ${host ? "" : "disabled"}>
      <span class="${x.done ? "done" : ""}">${esc(x.text)}</span></label></li>`).join("")}</ul>` : ""}
    ${(b.checkpoints || []).length ? `<div class="muted small">人在这里介入：${b.checkpoints.map((c) => `${esc(c.at)}（${esc(c.label)}）`).join("、")}</div>` : ""}
  </section>`;
}

function rolesSection(d, host, st) {
  const g = proj(d.id), roles = Object.entries(g?.roles || {}), members = (g?.member_ids || []);
  const editing = host && st.rolesEdit;
  if (!editing) {
    return `<section class="archive-sec" aria-labelledby="pb-roles"><h3 id="pb-roles">角色</h3>
      <p class="muted small">插件和触发按角色找人，成员改名、换人都不用改插件；发布成模板时角色就是别人要分配的位置。</p>
      <ul class="bp-role-list">${roles.map(([k, r]) => `<li><b>${esc(r.name)}</b> <code>${esc(k)}</code> → ${r.members.map((x) => esc(aname(x))).join("、") || '<span class="muted">没人</span>'}
        ${r.description ? `<div class="muted small">${esc(r.description)}</div>` : ""}</li>`).join("") || '<li class="muted">还没有角色。</li>'}</ul>
      ${host ? '<button type="button" class="ghost sm" id="roles-edit">编辑角色</button>' : ""}</section>`;
  }
  const rows = [...roles, ["", { name: "", description: "", members: [] }]];
  return `<section class="archive-sec"><h3>角色</h3><form id="roles-form" class="roles-form">
    ${rows.map(([k, r], i) => `<fieldset class="role-row"><legend class="sr-only">角色 ${i + 1}</legend>
      <input name="key" value="${esc(k)}" placeholder="标识，如 dev" pattern="[a-z][a-z0-9_]{0,39}" aria-label="标识">
      <input name="name" value="${esc(r.name)}" placeholder="名称，如 开发" maxlength="40" aria-label="名称">
      <input name="description" value="${esc(r.description || "")}" placeholder="职责" maxlength="500" aria-label="职责">
      <span class="role-members">${members.map((x) => `<label class="check"><input type="checkbox" name="m" value="${esc(x)}" ${r.members.includes(x) ? "checked" : ""}>${esc(aname(x))}</label>`).join("")}</span>
    </fieldset>`).join("")}
    <p class="muted small">标识留空的行不保存。插件设置还在用的角色不能删。</p>
    <div class="actions"><button type="submit">保存</button><button type="button" class="ghost" id="roles-cancel">取消</button></div></form></section>`;
}

function bindBlueprintBits(box, d, st) {
  box.querySelectorAll("[data-step]").forEach((c) => c.addEventListener("change", async () => {
    try { await api(`/api/projects/${d.id}/setup-steps/${c.dataset.step}`, { method: "PUT", body: { done: c.checked } }); await reload(); renderProjectPage(true); }
    catch (e) { alert(e.message); }
  }));
  $("#roles-edit", box)?.addEventListener("click", () => { st.rolesEdit = true; renderProjectPage(true); });
  $("#roles-cancel", box)?.addEventListener("click", () => { st.rolesEdit = false; renderProjectPage(true); });
  $("#roles-form", box)?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const roles = {};
    for (const fs of e.target.querySelectorAll(".role-row")) {
      const key = fs.querySelector('[name="key"]').value.trim();
      if (!key) continue;
      roles[key] = { name: fs.querySelector('[name="name"]').value.trim() || key, description: fs.querySelector('[name="description"]').value.trim(),
        members: [...fs.querySelectorAll('[name="m"]:checked')].map((x) => x.value) };
    }
    try { await api(`/api/projects/${d.id}/roles`, { method: "PUT", body: { roles } }); st.rolesEdit = false; st.note = "角色已保存"; st.bad = false; }
    catch (err) { st.note = err.message; st.bad = true; }
    await reload(); renderProjectPage(true);
  });
}

// 项目页“发布”里的“发布为模板”：从项目推出初稿，主持人勾选、改角色与参数，过可移植检查后发布
function blueprintPublishSection(d, st) {
  const dr = st.bpDraft;
  const pub = (dr?.published || []);
  if (!dr) return `<section class="bp-publish"><h3>模板</h3><p class="muted small">把跑通的项目发布成模板：别人用它建出同样能干活的项目，补上自己的 Agent 和账号。不带群聊、记录与凭证。</p>
    <button type="button" class="ghost" id="bp-draft">发布为模板…</button></section>`;
  const chk = (name, xs, picked) => xs.map((x) => { const v = typeof x === "string" ? x : x.name, l = typeof x === "string" ? x : `${x.title}`;
    return `<label class="check"><input type="checkbox" name="${name}" value="${esc(v)}" ${picked.includes(v) ? "checked" : ""}>${esc(l)}</label>`; }).join("") || '<span class="muted">无</span>';
  return `<section class="bp-publish"><h3>发布为模板</h3><form id="bp-pub" class="rel-form">
    ${pub.length ? `<div class="field"><label for="bpp-target">发布到</label><select id="bpp-target" name="blueprint_id"><option value="">新的模板</option>${pub.map((x) => `<option value="${esc(x.id)}">「${esc(x.title)}」的新版本（现在第 ${x.rev} 版）</option>`).join("")}</select></div>` : ""}
    <div class="m-grid-2"><div class="field"><label for="bpp-name">标识（英文小写、数字、连字符）</label><input id="bpp-name" name="name" required pattern="[a-z0-9][a-z0-9-]{0,62}" value="${esc(dr.name)}"></div>
      <div class="field"><label for="bpp-title">名称</label><input id="bpp-title" name="title" maxlength="40" value="${esc(dr.title)}"></div></div>
    <div class="field"><label for="bpp-desc">一句话说明</label><input id="bpp-desc" name="description" maxlength="500" value="${esc(dr.description)}"></div>
    <div class="field"><label for="bpp-readme">说明页（Markdown：能做什么、建好以后怎么用）</label><textarea id="bpp-readme" name="readme" rows="4">${esc(dr.readme)}</textarea></div>
    <fieldset class="checks"><legend>带上</legend><label class="check"><input type="checkbox" name="brief" ${dr.brief ? "checked" : "disabled"}>纲要</label></fieldset>
    <fieldset class="checks"><legend>技能</legend>${chk("skills", dr.options.skills, dr.skills)}</fieldset>
    <fieldset class="checks"><legend>插件（连同设置）</legend>${chk("plugins", dr.options.plugins, dr.plugins)}</fieldset>
    <fieldset class="checks"><legend>模板文件（档案里的文件多半是项目事实：只勾别人建项目时就该有的）</legend>${chk("files", dr.options.files, dr.files)}</fieldset>
    <fieldset class="checks"><legend>角色（从成员推出；接收方按角色新建 Agent 或用自己的）</legend>
      ${dr.roles.map((r, i) => `<div class="role-row"><label class="check"><input type="checkbox" name="role" value="${i}" checked></label>
        <input name="role-key-${i}" value="${esc(r.key)}" pattern="[a-z][a-z0-9_]{0,39}" aria-label="角色标识">
        <input name="role-name-${i}" value="${esc(r.name)}" maxlength="40" aria-label="角色名称">
        <span class="muted small">${r.member ? `现在是 ${esc(aname(r.member))}` : ""}</span></div>`).join("") || '<span class="muted">没有成员 Agent</span>'}</fieldset>
    <fieldset class="checks"><legend>参数：把项目里具体的值换成别人建项目时填的空（一行一个：标识 | 名称 | 现在的值）</legend>
      <textarea name="params" rows="2" placeholder="product | 产品名 | 协同白板"></textarea></fieldset>
    <div class="field"><label for="bpp-readers">给谁用（邮箱，逗号或换行分隔；项目参与者本来就能用）</label><textarea id="bpp-readers" name="readers" rows="1"></textarea></div>
    <label class="check"><input type="checkbox" name="public">所有登录用户都能用</label>
    <div class="actions"><button type="submit">检查并发布</button><button type="button" class="ghost" id="bp-cancel">取消</button></div></form></section>`;
}

function bindBlueprintPublish(box, d, st) {
  $("#bp-draft", box)?.addEventListener("click", async () => {
    try { st.bpDraft = await api(`/api/projects/${d.id}/blueprint-draft`); } catch (e) { st.note = e.message; st.bad = true; }
    renderProjectPage(true);
  });
  $("#bp-cancel", box)?.addEventListener("click", () => { st.bpDraft = null; renderProjectPage(true); });
  $("#bp-pub", box)?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target, dr = st.bpDraft, all = (n) => [...f.querySelectorAll(`[name="${n}"]:checked`)].map((x) => x.value);
    const roles = all("role").map((i) => ({ ...dr.roles[i], key: f[`role-key-${i}`].value.trim(), name: f[`role-name-${i}`].value.trim() }));
    const params = f.params.value.split("\n").map((l) => l.split("|").map((x) => x.trim())).filter((x) => x[0])
      .map(([key, label, value]) => ({ key, label: label || key, value: value || "", example: value || "" }));
    const spec = { blueprint_id: f.blueprint_id?.value || null, name: f.name.value.trim(), title: f.title.value.trim(), description: f.description.value.trim(),
      readme: f.readme.value, brief: f.brief.checked, skills: all("skills"), plugins: all("plugins"), files: all("files"), roles, params,
      connectors: dr.connectors, checkpoints: dr.checkpoints, readers: f.readers.value.split(/[,，\s]+/).filter(Boolean), public: f.public.checked };
    try {
      const b = await withPluginConfirm((c, digest) => api(`/api/projects/${d.id}/blueprints`, { method: "POST", body: { spec, confirm: c, digest } }), "照样发布");
      if (!b) return;
      st.bpDraft = null; st.note = `已发布模板「${b.title}」第 ${b.rev} 版`; st.bad = false;
      location.hash = `blueprint-${b.id}`;
    } catch (err) { st.note = err.message; st.bad = true; renderProjectPage(true); }
  });
}

// “项目”里的“给你看的页面”：别的项目发给你的对外页面（原来的“发布物”入口并进这里）
function renderPagesForMe() {
  api("/api/releases").then((list) => {
    const mine = new Set((S.snap?.agents || []).filter((a) => a.mine).map((a) => a.id));
    const pages = list.filter((r) => !r.inside && r.kind === "fact");
    $("#pages-for-me").hidden = !pages.length;
    $("#page-list").innerHTML = pages.map((r) => `<li><div class="card">
      <button type="button" class="card-main" data-rel="${esc(r.id)}" aria-label="打开 ${esc(r.title)}">
        <div class="card-head">${relKindPill(r)}<span class="name">${esc(r.title)}</span><span class="pill">v${r.version}</span></div>
        <p class="card-desc">${esc(r.description || "没有说明")}</p>
        <div class="card-meta"><span class="muted">来自「${esc(r.project_name)}」· ${esc(r.host)} · ${esc(relWhen(r))}</span></div>
      </button>
      <div class="card-foot"><span class="muted">${r.mine.filter((x) => mine.has(x)).length ? `${r.mine.map(aname).map(esc).join("、")} 已订阅` : "还没订阅"}</span></div>
    </div></li>`).join("");
    $("#page-list").querySelectorAll("[data-rel]").forEach((b) => b.addEventListener("click", () => { location.hash = `release-${b.dataset.rel}`; }));
  }).catch(() => {});
}

function renderReleasesView() {
  const index = $("#release-index"), page = $("#release-page");
  index.hidden = !!S.releaseSel; page.hidden = !S.releaseSel;
  if (S.releaseSel) { renderReleasePage(); return; }
  api("/api/releases").then((list) => {
    S.releases = list;
    const mineAgents = new Set((S.snap?.agents || []).filter((a) => a.mine).map((a) => a.id));
    $("#release-list").innerHTML = list.map((r) => `<li><div class="card">
      <button type="button" class="card-main" data-rel="${esc(r.id)}" aria-label="打开 ${esc(r.title)}">
        <div class="card-head">${relKindPill(r)}<span class="name">${esc(r.title)}</span><span class="pill">v${r.version}</span>${r.public ? '<span class="vis-tag shared">公开</span>' : ""}</div>
        <p class="card-desc">${esc(r.description || "没有说明")}</p>
        <div class="card-meta"><span class="muted">来自「${esc(r.project_name)}」· ${esc(r.host)} · ${esc(relWhen(r))}</span></div>
      </button>
      <div class="card-foot"><span class="muted">${r.mine.filter((x) => mineAgents.has(x)).length ? `${r.mine.map(aname).map(esc).join("、")} 已订阅` : r.inside ? "你的项目发出的" : "还没订阅"}</span></div>
    </div></li>`).join("") || '<li class="empty">还没有给你的发布物。项目主持人把技能包或交付件发布给你之后会出现在这里。</li>';
    $("#release-list").querySelectorAll("[data-rel]").forEach((b) => b.addEventListener("click", () => { location.hash = `release-${b.dataset.rel}`; }));
  }).catch(() => {});
}

async function renderReleasePage(force = false) {
  const page = $("#release-page"), rid = S.releaseSel;
  if (!force && page.contains(document.activeElement) && document.activeElement.matches("input, textarea")) return;
  let r;
  try { r = await api(`/api/releases/${encodeURIComponent(rid)}`); }
  catch (e) { page.innerHTML = `<nav class="crumbs"><a href="#projects">项目</a></nav><p class="empty">${esc(e.status === 404 ? "这个页面不存在，或者已经撤回、你不在读者名单里了。" : e.message)}</p>`; return; }
  if (S.releaseSel !== rid) return;
  const sig = JSON.stringify([r, S.relNote]);
  if (page.dataset.sig === sig && !force) return;
  page.dataset.sig = sig;
  const myAgents = (S.snap?.agents || []).filter((a) => a.mine);
  const active = r.status === "active";
  page.innerHTML = `<nav class="crumbs" aria-label="位置"><a href="#projects">项目</a><span aria-hidden="true">/</span><span class="here">${esc(r.title)}</span>
      ${relKindPill(r)}<span class="pill">v${r.version}</span><span class="grow"></span>
      ${r.inside && r.project_id ? `<a class="button ghost sm" href="#project-${esc(r.project_id)}">回到项目</a>` : ""}</nav>
    <p class="page-desc">${esc(r.description || "")}</p>
    <dl class="rel-facts">
      <dt>来自</dt><dd>项目「${esc(r.project_name)}」· 主持人 ${esc(r.host)}</dd>
      <dt>版本</dt><dd>v${r.version}${r.snapshot_at ? ` · ${esc(relWhen(r))}` : ""}${r.follow ? ' · <span class="pill ok">跟随档案自动更新</span>' : ""}${active ? "" : ' · <span class="pill bad">已撤回</span>'}</dd>
      <dt>谁看得到</dt><dd>${esc(r.who)}</dd>
    </dl>
    ${S.relNote ? `<p class="asset-note ${S.relNote.bad ? "bad" : ""}" role="status">${esc(S.relNote.text)}</p>` : ""}
    ${active ? `<section class="rel-sub" aria-labelledby="rel-sub-title"><h3 id="rel-sub-title">订阅</h3>
      <p class="muted small">${r.kind === "method" ? "订阅后，这些技能进你的 Agent 的技能层（项目技能、插件自带的技能之后）。" : "订阅后，这些文件只读挂到你的 Agent 的工作目录 releases/ 下。"}
        只在这一轮能看到 Agent 输出的人都看得到这份发布物时生效；运行用你自己的 Agent 和授权，发布方看不到你问了什么。</p>
      <div class="rel-agents">${myAgents.map((a) => `<label class="check"><input type="checkbox" data-sub="${esc(a.id)}" ${r.mine.includes(a.id) ? "checked" : ""}>${esc(a.name)}${a.id === S.me?.assistant_id ? ' <span class="muted">（助理）</span>' : ""}</label>`).join("") || '<span class="muted">你还没有 Agent。</span>'}</div>
    </section>` : ""}
    ${r.view && active ? `<section class="rel-view" aria-label="插件页面"><div class="sandbox"><div class="sandbox-bar"><span class="lock">插件页面</span>
      <span>${esc(r.view.title === r.view.label ? r.view.title : `${r.view.title} · ${r.view.label}`)} · 发布时的代码在沙箱里运行，只读这个版本的快照</span></div><p class="muted plugin-loading">正在加载…</p></div></section>` : ""}
    ${r.kind === "method" ? `<h3>技能 · ${r.skills.length}</h3><ul class="rel-skills">${r.skills.map((k) => `<li><span class="file-ico ref">${ICON.skill}</span><div><code>${esc(k.name)}</code><div class="muted">${esc(k.description)}</div></div></li>`).join("") || '<li class="muted">—</li>'}</ul>`
      : `<h3>文件 · ${r.files.length}</h3><div class="table-wrap"><table class="assets"><thead><tr><th>名字</th><th>大小</th><th></th></tr></thead><tbody>
        ${r.files.map((f) => `<tr><td class="name"><div class="cell">${fileIcon(fileExt(f.name))}<button type="button" class="link" data-rfile="${esc(f.name)}">${esc(f.name)}</button></div></td>
          <td class="muted">${fmtSize(f.size)}</td><td><a class="icon-btn" href="${relFileUrl(r.id, f.name)}" download title="下载">${ICON.down}</a></td></tr>`).join("") || '<tr><td colspan="3" class="empty">—</td></tr>'}
        </tbody></table></div>`}
    <h3>反馈</h3>
    <p class="muted small">${r.inside ? "读者写的反馈会作为一条事件出现在项目群聊里，由你们决定要不要 @ 成员去做。" : "你写的反馈会以你的名义出现在发布方的项目群聊里；只有你自己写的文字会送过去。"}</p>
    <ul class="rel-feedback">${r.feedback.map((x) => `<li><b>${esc(x.user_id === S.me?.id ? "你" : x.email)}</b> <span class="muted">${dateTime(x.at)}</span><div>${esc(x.text)}</div></li>`).join("") || '<li class="muted">还没有反馈。</li>'}</ul>
    ${active ? `<form id="rel-fb" class="rel-fb"><label for="rel-fb-text" class="sr-only">反馈</label><textarea id="rel-fb-text" rows="2" maxlength="2000" placeholder="哪里不对、还缺什么…"></textarea><button type="submit">送出反馈</button></form>` : ""}`;
  page.querySelectorAll("[data-sub]").forEach((c) => c.addEventListener("change", async () => {
    try { await api(`/api/releases/${encodeURIComponent(r.id)}/subscribe`, { method: "POST", body: { agent_id: c.dataset.sub, on: c.checked } }); S.relNote = { text: c.checked ? `${aname(c.dataset.sub)} 已订阅` : `${aname(c.dataset.sub)} 已退订` }; }
    catch (e) { S.relNote = { text: e.message, bad: true }; }
    await reload(); renderReleasePage(true);
  }));
  page.querySelectorAll("[data-rfile]").forEach((b) => b.addEventListener("click", () => {
    const f = r.files.find((x) => x.name === b.dataset.rfile);
    previewAsset(null, { ...f, url: relFileUrl(r.id, f.name), meta: `${fmtSize(f.size)} · 「${r.title}」v${r.version}` });
  }));
  $("#rel-fb", page)?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = $("#rel-fb-text", page).value.trim();
    if (!text) return;
    try { await api(`/api/releases/${encodeURIComponent(r.id)}/feedback`, { method: "POST", body: { text } }); S.relNote = { text: "反馈已送出" }; }
    catch (err) { S.relNote = { text: err.message, bad: true }; }
    renderReleasePage(true);
  });
  if (r.view && active) {
    const box = $(".rel-view .sandbox", page);
    let src;
    try { src = (await api(`/api/releases/${encodeURIComponent(r.id)}/frame`, { method: "POST" })).src; }
    catch (e) { $(".plugin-loading", box).textContent = e.message; return; }
    if (S.releaseSel !== r.id || !box.isConnected) return;
    const frame = Object.assign(document.createElement("iframe"), { title: `「${r.title}」的插件页面`, src, className: "plugin-frame" });
    frame.setAttribute("sandbox", "allow-scripts allow-forms");  // 同插件页面：不透明来源，读不到父页面与登录 cookie
    frame.setAttribute("referrerpolicy", "no-referrer");
    $(".plugin-loading", box).replaceWith(frame);
    S.releaseFrame = { el: frame, rid: r.id, title: r.title, version: r.version, files: r.files };
  }
}

// 发布物里的插件页面：只转发只读的桥（服务器再按发布物收窄），ui.file 打开快照里的文件
window.addEventListener("message", async (e) => {
  const f = S.releaseFrame;
  if (!f || !f.el.isConnected || e.source !== f.el.contentWindow) return;
  const m = e.data || {};
  if (m.matrix !== 1 || typeof m.op !== "string" || typeof m.id !== "string") return;
  const args = m.args && typeof m.args === "object" ? m.args : {};
  const reply = (ok, value) => f.el.contentWindow?.postMessage({ matrix: 1, id: m.id, ok, ...(ok ? { result: value } : { error: value }) }, "*");
  try {
    if (m.op === "ui.badge") return reply(true, { ok: true });
    if (m.op === "ui.file") {
      const x = f.files.find((y) => y.name === String(args.name || ""));
      if (x) previewAsset(null, { ...x, url: relFileUrl(f.rid, x.name), meta: `${fmtSize(x.size)} · 「${f.title}」v${f.version}` });
      return reply(true, { ok: true });
    }
    const result = (await api(`/api/releases/${encodeURIComponent(f.rid)}/bridge`, { method: "POST", body: { op: m.op, args } })).result;
    if (m.op === "context") result.theme = document.documentElement.dataset.theme;
    reply(true, result);
  } catch (err) { reply(false, err.message || String(err)); }
});

// 项目页的“发布”标签：这个项目发出去的东西。主持人发布、切版本、改读者、撤回；参与者看得到发给了谁
function renderReleasesTab(box, d, st) {
  const host = d.is_host, list = d.release_list || [];
  const views = (d.plugin_list || []).filter((p) => p.enabled !== false && !p.broken)
    .flatMap((p) => (p.release_views || []).map((k) => ({ plugin: p.name, tab: k, label: `${p.title} · ${(p.tabs || []).find((t) => t.key === k)?.label || k}` })));
  const nf = st.relForm || { kind: "fact" };
  box.innerHTML = `${host ? blueprintPublishSection(d, st) : ""}<h3>对外页面</h3><p class="muted tab-intro">这个项目给项目外的人看的东西：一组档案文件的快照（可带一个插件页面，比如看板），按版本固定，只给点名的读者。
      读者看不到项目本身；他们的 Agent 订阅后用的是自己的授权。做法（技能、插件、角色）要给别人用，就发布成上面的模板。${host ? "" : "由主持人发布。"}</p>
    ${assetNote(st)}
    <ul class="plugins">${list.map((r) => `<li class="plugin-card${r.status === "active" ? "" : " off"}">
      <div class="plugin-head">${relKindPill(r)}<div><b>${esc(r.title)}</b> <span class="muted">v${r.version} · <code>${esc(r.name)}</code></span>${r.status === "active" ? "" : ' <span class="pill bad">已撤回</span>'}
          <div class="muted">${esc(r.description || "")}</div>
          <div class="muted small">${esc(r.who)} · ${esc(relWhen(r))}${r.follow ? " · 跟随档案自动更新" : ""} · ${r.subscribers} 个 Agent 订阅</div></div>
        <span class="grow"></span>
        ${r.status === "active" ? `<a class="button ghost sm" href="#release-${esc(r.id)}">打开</a>` : ""}
        ${host && r.status === "active" ? `<button type="button" class="ghost sm" data-rel-pub="${esc(r.id)}" title="按档案现在的样子切一个新版本">发布新版本</button>
          <button type="button" class="ghost sm" data-rel-edit="${esc(r.id)}">读者</button>
          <button type="button" class="icon-btn bad" data-rel-del="${esc(r.id)}" title="撤回" aria-label="撤回 ${esc(r.title)}">${ICON.trash}</button>` : ""}</div>
      <dl class="plugin-facts"><dt>内容</dt><dd>${(r.kind === "method" ? r.skill_names : r.file_names || []).map((x) => `<code>${esc(x)}</code>`).join(" ")}${r.view ? ` · 插件页面：${esc(r.view.title === r.view.label ? r.view.title : `${r.view.title} · ${r.view.label}`)}` : ""}</dd>
        ${(r.feedback || []).length ? `<dt>反馈</dt><dd><ul class="rel-feedback">${r.feedback.slice(-3).map((x) => `<li><b>${esc(x.email)}</b>：${esc(x.text)}</li>`).join("")}</ul></dd>` : ""}</dl>
      ${host && st.relEdit === r.id ? `<form class="rel-form" data-rel-readers="${esc(r.id)}">
        <label>读者（邮箱，逗号或换行分隔；项目参与者本来就看得到）<textarea name="readers" rows="2">${esc((r.readers || []).map((x) => x.email).join("\n"))}</textarea></label>
        ${r.kind === "method" ? `<label class="check"><input type="checkbox" name="public" ${r.public ? "checked" : ""}>所有登录用户都看得到</label>` : `<label class="check"><input type="checkbox" name="follow" ${r.follow ? "checked" : ""}>跟随档案：这些文件更新时自动发布新版本</label>`}
        <div class="actions"><button type="submit">保存</button><button type="button" class="ghost" data-rel-cancel>取消</button></div></form>` : ""}
    </li>`).join("") || `<li class="empty">还没有对外页面${host ? "。下面新建一个" : ""}。</li>`}</ul>
    ${host ? `<h3>新的对外页面</h3><form id="rel-new" class="rel-form">
      <input type="hidden" name="kind" value="fact">
      <label>标题<input name="title" maxlength="80" required value="${esc(nf.title || "")}" placeholder="${nf.kind === "method" ? "交付数据查数口径" : "交付周报看板"}"></label>
      <label>名字（小写字母、数字、-；订阅者那边的目录名）<input name="name" maxlength="64" required pattern="[a-z0-9]+(-[a-z0-9]+)*" value="${esc(nf.name || "")}" placeholder="${nf.kind === "method" ? "delivery-query" : "weekly-board"}"></label>
      <label>说明<textarea name="description" rows="2" maxlength="2000">${esc(nf.description || "")}</textarea></label>
      ${nf.kind === "method" ? `<fieldset><legend>技能（发布时去掉具体项目的数据，只留做法）</legend>${(d.release_skills || []).map((k) => `<label class="check"><input type="checkbox" name="skills" value="${esc(k)}">${esc(k)}</label>`).join("") || '<span class="muted">项目里还没有技能。</span>'}</fieldset>
        <label class="check"><input type="checkbox" name="public">所有登录用户都看得到</label>`
      : `<fieldset><legend>档案文件</legend>${d.files.map((f) => `<label class="check"><input type="checkbox" name="files" value="${esc(f.name)}">${esc(f.name)}</label>`).join("") || '<span class="muted">档案里还没有文件。</span>'}</fieldset>
        ${views.length ? `<label>插件页面（可选，读者打开时用它展示这些文件）<select name="view"><option value="">不带</option>${views.map((v) => `<option value="${esc(v.plugin)}:${esc(v.tab)}">${esc(v.label)}</option>`).join("")}</select></label>` : ""}
        <label class="check"><input type="checkbox" name="follow" checked>跟随档案：这些文件更新时自动发布新版本</label>`}
      <label>读者（邮箱，逗号或换行分隔）<textarea name="readers" rows="2" placeholder="lead@example.com"></textarea></label>
      <div class="actions"><button type="submit">发布</button></div></form>` : ""}`;
  const done = async (text, bad = false) => { st.note = text; st.bad = bad; await reload(); renderProjectPage(true); };
  bindBlueprintPublish(box, d, st);
  box.querySelectorAll("input[name=kind]").forEach((x) => x.addEventListener("change", () => { st.relForm = { kind: x.value }; renderProjectPage(true); }));
  $("#rel-new", box)?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target), kind = f.get("kind"), view = String(f.get("view") || "");
    const body = { kind, name: f.get("name"), title: f.get("title"), description: f.get("description") || "",
      readers: splitEmails(f.get("readers")), public: f.get("public") === "on", follow: f.get("follow") === "on" };
    if (kind === "method") body.skills = f.getAll("skills"); else body.files = f.getAll("files");
    if (view) body.view = { plugin: view.split(":")[0], tab: view.split(":")[1] };
    try { await api(`/api/projects/${d.id}/releases`, { method: "POST", body }); st.relForm = null; await done(`已发布「${body.title}」`); }
    catch (err) { st.relForm = { kind, title: body.title, name: body.name, description: body.description }; await done(err.message, true); }
  });
  box.querySelectorAll("[data-rel-pub]").forEach((b) => b.addEventListener("click", async () => {
    try { const r = await api(`/api/projects/${d.id}/releases/${b.dataset.relPub}/publish`, { method: "POST" }); await done(`已发布 v${r.version}`); }
    catch (err) { await done(err.message, true); }
  }));
  box.querySelectorAll("[data-rel-edit]").forEach((b) => b.addEventListener("click", () => { st.relEdit = st.relEdit === b.dataset.relEdit ? null : b.dataset.relEdit; renderProjectPage(true); }));
  $("[data-rel-cancel]", box)?.addEventListener("click", () => { st.relEdit = null; renderProjectPage(true); });
  $("[data-rel-readers]", box)?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target), body = { readers: splitEmails(f.get("readers")) };
    if (e.target.elements.public) body.public = f.get("public") === "on";
    if (e.target.elements.follow) body.follow = f.get("follow") === "on";
    try { await api(`/api/projects/${d.id}/releases/${e.target.dataset.relReaders}`, { method: "PATCH", body }); st.relEdit = null; await done("已保存"); }
    catch (err) { await done(err.message, true); }
  });
  box.querySelectorAll("[data-rel-del]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("撤回这个对外页面？读者与订阅者立即看不到、用不到。")) return;
    try { await api(`/api/projects/${d.id}/releases/${b.dataset.relDel}`, { method: "DELETE" }); await done("已撤回"); }
    catch (err) { await done(err.message, true); }
  }));
}

// 共享项目的参与者：主持人邀请、撤回、移出
async function renderPeople(box, g) {
  const d = await api(`/api/projects/${g.id}`).catch(() => null);
  if (!d || !box.isConnected) return;
  const emails = d.participant_emails || {};
  box.innerHTML = `<h3>参与者</h3>
    <ul class="member-list">
      <li>${avatar(d.host, "sm")}<span class="m-body"><span class="n">${esc(d.host)}</span><span class="s">主持人</span></span></li>
      ${d.participants.map((u) => `<li>${avatar(emails[u], "sm")}<span class="m-body"><span class="n">${esc(emails[u])}</span><span class="s">参与者</span></span>
        <button type="button" class="ghost sm" data-rm="${esc(u)}">移出</button></li>`).join("")}
      ${Object.entries(d.invited_emails || {}).map(([u, e]) => `<li>${avatar(e, "sm")}<span class="m-body"><span class="n">${esc(e)}</span><span class="s">已邀请，等对方接受</span></span>
        <button type="button" class="ghost sm" data-rm="${esc(u)}">撤回</button></li>`).join("")}
    </ul>
    <form class="add-member" id="invite-form" aria-label="邀请参与者">
      <label for="invite-email" class="sr-only">对方的邮箱</label>
      <input id="invite-email" type="email" required placeholder="对方的邮箱">
      <button type="submit">邀请</button></form>
    <p class="error" role="alert"></p>
    <p class="hint">参与者退出或被移出时，他的 Agent 一并移出，之后看不到项目与群聊；已经接下的委托照常完成。</p>`;
  const err = (e) => { $(".error", box).textContent = e.message; };
  $("#invite-form", box).addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!d.shared && !confirm(`邀请以后，对方会看到这个项目已有的 ${d.chat_messages || 0} 条群聊消息、`
      + `${(d.files || []).length} 个文件、${(d.decisions || []).filter((x) => x.status === "active").length} 条决定。\n\n`
      + "你的 Agent 在这里带着技能和在这个项目里写的笔记；用到别处的资料时，会先问你。")) return;
    try { await api(`/api/projects/${g.id}/invitations`, { method: "POST", body: { email: $("#invite-email").value } }); await reload(); }
    catch (e2) { err(e2); }
  });
  box.querySelectorAll("[data-rm]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("确定？他的 Agent 会一并移出。")) return;
    try { await api(`/api/projects/${g.id}/participants/${b.dataset.rm}`, { method: "DELETE" }); await reload(); }
    catch (e2) { err(e2); }
  }));
}

// 参与者看别人主持的项目：加减自己的 Agent，退出
// 公共 Agent（不变量 27）：谁都能拉进项目、移出；它在这里只为找它的那个人做事
function publicBoxes(memberIds) {
  const pub = S.snap.agents.filter((a) => a.public && !a.mine);
  if (!pub.length) return "";
  return `<fieldset class="checks"><legend>公共 Agent</legend>
    ${pub.map((a) => `<label><input type="checkbox" name="member" value="${esc(a.id)}" ${memberIds.includes(a.id) ? "checked" : ""}>
      <span class="opt">${esc(a.name)}<small>${esc(a.description)}</small></span></label>`).join("")}</fieldset>
    <p class="hint">公共 Agent：谁 @ 它、委托它，它就为谁做事，用那个人自己的授权。</p>`;
}

function renderProjectGuest(box, g) {
  const mine = S.snap.agents.filter((a) => a.mine);
  box.innerHTML = `<h2 class="panel-title">项目配置 ${kindTag(g)}</h2>
    <p class="muted">${esc(g.description || "")}</p>
    <form class="editor" id="guest-form">
      <fieldset class="checks"><legend>你带进来的 Agent</legend>
        ${mine.map((a) => `<label><input type="checkbox" name="member" value="${esc(a.id)}" ${g.member_ids.includes(a.id) ? "checked" : ""}>
          <span class="opt">${esc(a.name)}<small>${esc(a.authority.join(" · ") || "无权限")}</small></span></label>`).join("") || '<p class="hint">你还没有 Agent。</p>'}
      </fieldset>
      ${publicBoxes(g.member_ids)}
      <p class="hint">它们只为你工作：别的参与者可以 @、委托它们，但它们以你的名义、用你的资源运行，工作区外的操作由你审批。私有目录默认不挂载，可以在群聊侧栏里按 Agent 打开。</p>
      <p class="error" role="alert"></p>
      <div class="actions"><button type="submit">保存</button>
        <button type="button" class="danger" id="gg-leave">退出项目</button></div>
    </form>`;
  const f = $("#guest-form");
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    const want = [...f.querySelectorAll('[name="member"]:checked')].map((c) => c.value);
    const others = g.member_ids.filter((id) => !agent(id)?.mine && !agent(id)?.public);
    try { await api(`/api/projects/${g.id}`, { method: "PATCH", body: { member_ids: [...others, ...want] } }); await reload(); }
    catch (err) { $(".error", f).textContent = err.message; }
  });
  $("#gg-leave").addEventListener("click", async () => {
    if (!confirm(`退出 ${g.name}？你的 Agent 会一并移出，之后看不到这个项目和群聊。`)) return;
    try { await api(`/api/projects/${g.id}/leave`, { method: "POST", body: {} }); S.projectSel = null; location.hash = "projects"; await reload(); }
    catch (err) { $(".error", f).textContent = err.message; }
  });
}

// ================= 对话 =================

// 记住本页已删除的 id，防止迟到的网络快照或浏览器后退重新打开它。
const deletedConvs = new Map(), deletingConvs = new Set();
function forgetConversation(id) {
  const c = convOf(id);
  if (!c || deletedConvs.has(id)) return;
  const parent = S.snap.conversations.find((x) => !x.archived && (c.kind === "dm"
    ? x.kind === "dm" && x.primary && x.agent_id === c.agent_id
    : x.kind === "project" && x.project_id === c.project_id && x.id !== id));
  const target = parent?.id || "network";
  deletedConvs.set(id, target);
  S.snap.conversations = S.snap.conversations.filter((x) => x.id !== id);
  if (S.lastConv?.[c.project_id] === id) delete S.lastConv[c.project_id];
  if (S.convId === id && location.hash === "#" + id) {
    history.replaceState(null, "", "#" + target);
    route();
  } else {
    renderConvList();
    if (c.kind === "session" && S.conv?.project_id === c.project_id && chatShown()) renderThread();
  }
}

async function deleteConversation(c) {
  if (!c || c.primary || deletingConvs.has(c.id) || deletedConvs.has(c.id)) return;
  if (!confirm(`删除会话「${c.title}」？聊天记录和服务器上的会话工作目录将一并删除，无法恢复。`)) return;
  deletingConvs.add(c.id);
  try {
    await api(`/api/conversations/${c.id}`, { method: "DELETE" });
    forgetConversation(c.id);
  } catch (err) {
    if (err.status === 404) forgetConversation(c.id);
    else if (!deletedConvs.has(c.id)) alert(err.message);
  } finally {
    deletingConvs.delete(c.id);
    await reload().catch((err) => alert(err.message));
  }
}

function renderConvList() {
  // 参照 Raft 的侧栏：群聊（每个项目一个）和私聊（每个可私聊的 Agent 一个），点进去就能聊。
  const convs = S.snap.conversations;
  const live = convs.filter((c) => !c.archived);
  const pending = new Set((S.snap.proposals || []).filter((p) => p.status === "pending").map((p) => p.conversation_id));
  const dot = (c) => !c ? "" : c.status === "thinking" ? '<span class="dot-live" title="运行中"></span>'
    : c.status === "waiting" ? '<span class="dot-live waiting" title="等委托回报"></span>'
    : c.blocked ? `<span class="dot-live blocked" title="${(c.resumable || []).length ? "上一轮中断，你可以继续" : "有成员上一轮中断"}"></span>`
    : unread(c) && !opened(c) ? '<span class="dot-live unread" title="定时任务有新结果"></span>' : "";
  // 每个对话只占一行：名字 + 状态点 / 待审核（不再显示最后一条消息，省出垂直空间）
  // extra：名字后面的附加信息（折叠后的会话数）；after：链接后的折叠开关或子会话列表
  const remove = (c) => c && !c.primary && (c.kind === "dm" || c.kind === "session")
    ? `<button type="button" class="conv-delete" data-delete-conv="${esc(c.id)}" aria-label="删除会话 ${esc(c.title)}" title="删除会话">×</button>` : "";
  const item = (href, sel, icon, name, c, cls = "", extra = "", after = "") => `<li class="${sel ? "selected" : ""} ${cls}"><a href="#${esc(href)}" title="${esc(name)}"${sel ? ' aria-current="page"' : ""}>
      ${icon}<span class="c-body"><span class="t"><span class="n">${esc(name)}</span>${dot(c)}
        ${c && pending.has(c.id) ? '<span class="pill pending" title="有待审核的 Agent 提议">待审核</span>' : ""}${extra}</span></span></a>${after}${remove(c)}</li>`;
  const opened = (c) => chatShown() && S.convId === c?.id;

  const home = homeConv();
  const helper = agent(S.me?.assistant_id);
  $("#nav-home").hidden = !helper;
  $("#nav-home").setAttribute("aria-pressed", String(opened(home)));
  $("#nav-home").title = helper ? `${helper.name}：汇总各项目等你处理的事、起草、定时` : "";
  $("#home-dot").innerHTML = dot(home);
  $("#project-chat-list").innerHTML = S.snap.projects.map((g) => {
    const c = live.find((x) => x.kind === "project" && x.project_id === g.id);
    // 自己在这个项目里的会话挂在项目下面（只有自己看得到）；发第一条消息之前不列出，打开着时项目这一行保持选中
    // 定时会话（推送给我的项目定时）也挂在项目下面，带 ⏰
    const sess = live.filter((x) => (x.kind === "session" || x.kind === "routine") && x.project_id === g.id);
    const mine = sess.filter((x) => x.message_count).sort((a, b) => b.updated_at - a.updated_at);
    const blank = sess.some((x) => !x.message_count && opened(x));
    // 侧栏里项目和项目会话不带头像（省出宽度）；私聊仍带 Agent 头像，认人
    // 有会话的项目可以折叠：折叠后只留项目这一行，名字后面写会话数；打开着的会话在里面时项目这一行保持选中
    const folded = mine.length > 0 && S.folded.has(g.id);
    const fold = mine.length ? `<button type="button" class="conv-fold" data-fold="${esc(g.id)}" aria-expanded="${!folded}"
      aria-label="${folded ? "展开" : "折叠"} ${esc(g.name)} 的会话" title="${folded ? "展开" : "折叠"}会话"></button>` : "";
    const sel = opened(c) || blank || (folded && mine.some(opened));
    return item(c ? c.id : `p-${g.id}`, sel, "", g.name, c, mine.length ? "foldable" + (folded ? " folded" : "") : "",
      folded ? `<span class="fold-count" aria-label="${mine.length} 个会话">${mine.length}</span>` : "", fold)
      + (folded ? "" : mine.map((x) => item(x.id, opened(x), "", (x.kind === "routine" ? "⏰ " : "") + x.title, x, "nested")).join(""));
  }).join("") || '<li class="empty">还没有项目</li>';

  // 只列出聊过的私聊（以及当前打开的那个）；要和新的 Agent 私聊，在 Agent 卡片上点“对话”。
  // 每个 Agent 一行（主会话），另开的会话挂在下面；助理已有顶部入口，仅在有可见子会话时列出它的主会话
  const shown = (c) => c.message_count || opened(c);
  const extra = (aid) => live.filter((x) => x.kind === "dm" && !x.primary && x.agent_id === aid && shown(x))
    .sort((a, b) => b.updated_at - a.updated_at);
  const mains = live.filter((c) => c.kind === "dm" && c.primary);
  const others = [...new Set(live.filter((c) => c.kind === "dm" && !c.primary && shown(c)).map((c) => c.agent_id))]
    .filter((aid) => !mains.some((m) => m.agent_id === aid));
  const groups = [...mains.filter((c) => (c !== home && shown(c)) || extra(c.agent_id).length), ...others.map((aid) => ({ agent_id: aid, orphan: true }))]
    .sort((a, b) => Math.max(b.updated_at || 0, ...extra(b.agent_id).map((x) => x.updated_at))
      - Math.max(a.updated_at || 0, ...extra(a.agent_id).map((x) => x.updated_at)));
  $("#dm-list").innerHTML = groups.map((c) => {
    const name = aname(c.agent_id);
    const children = extra(c.agent_id).map((x) => item(x.id, opened(x), "", x.title, x, "nested")).join("");
    const sessions = children ? `<ul class="conv-list" aria-label="${esc(name)} 的会话">${children}</ul>` : "";
    return item(c.orphan ? `dm-${c.agent_id}` : c.id, !c.orphan && opened(c), avatar(name, "sm"), name,
      c.orphan ? null : c, "", "", sessions);
  }).join("")
    || '<li class="empty">还没有私聊。在 Agent 卡片上点“对话”开始。</li>';

  const archived = convs.filter((c) => c.archived);
  $("#archived").hidden = !archived.length;
  const day = (ts) => new Date(ts * 1000).toLocaleDateString([], { month: "numeric", day: "numeric" });
  $("#archived-list").innerHTML = archived.sort((a, b) => b.updated_at - a.updated_at).map((c) => item(c.id, opened(c),
    "", `${c.title} · ${day(c.updated_at)}`, c)).join("");
  if (archived.some(opened)) $("#archived").open = true;
}

// 侧栏顶部的“助理”：和当前助理的私聊（换了助理就跟着换）
const homeConv = () => S.snap?.conversations.find((c) => c.kind === "dm" && c.primary && !c.archived && c.agent_id === S.me?.assistant_id);

// 侧栏里的弹出菜单（“更多”、账号）：点按钮开关，点外面、按 Esc、焦点离开就关，上下键在项之间移动
// 定时任务的结果未读：推送会话最近一次有结果（result_at）晚于我在这台设备上最后一次打开它（记在本机）
S.seenAt = (() => { try { return JSON.parse(localStorage.getItem("conv-seen") || "{}"); } catch { return {}; } })();
const unread = (c) => !!c?.result_at && c.result_at > (S.seenAt[c.id] || 0);
for (const list of ["#project-chat-list", "#dm-list", "#archived-list"]) {
  $(list).addEventListener("click", (e) => {
    const button = e.target.closest("[data-delete-conv]");
    if (button) deleteConversation(convOf(button.dataset.deleteConv));
  });
}

function markSeen(c) {
  if (!unread(c)) return;
  S.seenAt[c.id] = c.result_at;
  try { localStorage.setItem("conv-seen", JSON.stringify(S.seenAt)); } catch {}
}

// 左侧栏宽度可拖动：拖右边缘的竖条，或聚焦后用左右键；双击恢复默认。宽度记在本机（localStorage）
// 侧栏里折叠起来的项目（项目 id），记在本机
S.folded = new Set((() => { try { return JSON.parse(localStorage.getItem("rail-folded") || "[]"); } catch { return []; } })());
$("#project-chat-list").addEventListener("click", (e) => {
  const b = e.target.closest("[data-fold]");
  if (!b) return;
  e.preventDefault();
  const id = b.dataset.fold;
  S.folded.has(id) ? S.folded.delete(id) : S.folded.add(id);
  try { localStorage.setItem("rail-folded", JSON.stringify([...S.folded])); } catch {}
  renderConvList();
  $(`#project-chat-list [data-fold="${CSS.escape(id)}"]`)?.focus();  // 重画后焦点留在开关上，键盘可以接着按
});

function setupRailResize() {
  const MIN = 200, MAX = 420, DEF = 224, KEY = "rail-width";
  const rail = $(".rail"), root = document.body;
  const clamp = (w) => Math.round(Math.min(MAX, Math.max(MIN, w)));
  const apply = (w, save = true) => {
    w = clamp(w);
    root.style.setProperty("--rail-w", `${w}px`);
    bar.setAttribute("aria-valuenow", String(w));
    if (save) try { localStorage.setItem(KEY, String(w)); } catch {}
    return w;
  };
  const bar = Object.assign(document.createElement("div"), { className: "rail-resize", tabIndex: 0, title: "拖动调整侧栏宽度，双击恢复" });
  bar.setAttribute("role", "separator");
  bar.setAttribute("aria-orientation", "vertical");
  bar.setAttribute("aria-label", "侧栏宽度");
  bar.setAttribute("aria-valuemin", String(MIN));
  bar.setAttribute("aria-valuemax", String(MAX));
  rail.append(bar);
  let saved = DEF;
  try { saved = Number(localStorage.getItem(KEY)) || DEF; } catch {}
  apply(saved, false);
  bar.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    bar.setPointerCapture(e.pointerId);
    const left = rail.getBoundingClientRect().left;
    root.classList.add("resizing");
    const move = (ev) => apply(ev.clientX - left, false);
    const up = (ev) => {
      apply(ev.clientX - left);
      root.classList.remove("resizing");
      bar.removeEventListener("pointermove", move);
      bar.removeEventListener("pointerup", up);
      bar.removeEventListener("pointercancel", up);
    };
    bar.addEventListener("pointermove", move);
    bar.addEventListener("pointerup", up);
    bar.addEventListener("pointercancel", up);
  });
  bar.addEventListener("dblclick", () => apply(DEF));
  bar.addEventListener("keydown", (e) => {
    const now = rail.getBoundingClientRect().width;
    const step = e.shiftKey ? 40 : 16;
    if (e.key === "ArrowLeft") apply(now - step);
    else if (e.key === "ArrowRight") apply(now + step);
    else if (e.key === "Home") apply(MIN);
    else if (e.key === "End") apply(MAX);
    else return;
    e.preventDefault();
  });
}
setupRailResize();

function setupPopover(wrap, btn, menu, place, first = (items) => items[0]) {
  const items = () => [...menu.querySelectorAll("button, a[href]")].filter((x) => !x.hidden);
  const close = (focus) => {
    if (menu.hidden) return;
    menu.hidden = true; btn.setAttribute("aria-expanded", "false");
    if (focus) btn.focus();
  };
  const at = (left, top) => {  // 不超出窗口
    menu.style.left = `${Math.max(8, Math.min(left, innerWidth - menu.offsetWidth - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min(top, innerHeight - menu.offsetHeight - 8))}px`;
  };
  btn.addEventListener("click", () => {
    if (!menu.hidden) { close(); return; }
    menu.hidden = false; btn.setAttribute("aria-expanded", "true");
    const r = btn.getBoundingClientRect(), rail = $(".rail").getBoundingClientRect();
    at(...place(r, rail.height > rail.width, rail));
    first(items())?.focus();
  });
  menu.addEventListener("click", (e) => { if (e.target.closest("button, a")) close(); });
  document.addEventListener("click", (e) => { if (!wrap.contains(e.target)) close(); });
  wrap.addEventListener("focusout", (e) => { if (e.relatedTarget && !wrap.contains(e.relatedTarget)) close(); });
  wrap.addEventListener("keydown", (e) => {
    if (menu.hidden) return;
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(true); return; }
    const list = items(), i = list.indexOf(document.activeElement);
    const go = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: list.length - 1 }[e.key];
    if (go === undefined) return;
    e.preventDefault();
    list[(go + list.length) % list.length].focus();
  });
  window.addEventListener("resize", () => close());
}

// “更多”：少用的视图收在这里。点开是一列按钮（不是菜单语义：每一项就是切到那个视图）。
// 侧栏竖着时弹在右边，窄屏横着时弹在下面
function setupMore() {
  setupPopover($(".more-wrap"), $("#nav-more"), $("#more-menu"),
    (r, side, rail) => side ? [rail.right + 6, r.top] : [r.left, r.bottom + 6],
    (items) => items.find((b) => b.getAttribute("aria-pressed") === "true") || items[0]);
}

// 账号：管理后台、深浅色、退出。侧栏竖着时在按钮上方弹出（按钮在侧栏最底下），窄屏横着时在下面
function setupAccount() {
  const menu = $("#me-menu");
  setupPopover($(".me-wrap"), $("#me-btn"), menu,
    (r, side) => {
      menu.style.minWidth = side ? `${r.width}px` : "";  // 竖着时和账号按钮一样宽
      return side ? [r.left, r.top - menu.offsetHeight - 6] : [r.right - menu.offsetWidth, r.bottom + 6];
    });
}

function renderChats() {
  parkChat(true);
  $("#view-chats").classList.remove("start");
  renderThread();
}

async function openConv(id) {
  if (S.convId !== id) S.taskSel = null;
  if (S.conv?.id !== id) $(".chat-side").classList.remove("open");  // 换对话就收起上一个对话的成员与档案
  S.convId = id;
  history.replaceState(null, "", `#${id}`);
  // 新对话的数据到之前先显示“加载中”：否则慢网下屏幕上还是上一个对话，@ 列表也是它的成员
  if (S.conv?.id !== id) { S.conv = { id, loading: true }; render(); }
  await loadConv(id);
  if (S.convId !== id) return;
  if (inProject(S.conv)) (S.lastConv ||= {})[S.conv.project_id] = id;
  if (S.view === "chats" && inProject(S.conv)) { route(); return; }
  render();
}

async function refreshConv() {
  const id = S.convId;
  if (!id || !chatShown()) return;
  await loadConv(id);
  if (S.convId === id) renderThread();
}

// 对话详情的唯一入口（打开、事件刷新、整体重拉、重试都走这里）。
// - 慢网下响应会乱序：只认当前对话的、比已采用的更新的那次响应；
// - 只有 404 才算不存在；其它失败保留上一次成功的数据，标记“没拿到最新”，退避重试。
let convSeq = 0, convApplied = 0;
async function loadConv(id) {
  const n = ++convSeq;
  const fresh = () => S.convId === id && n > convApplied;
  try {
    const c = await api(`/api/conversations/${id}`);
    if (!fresh()) return;
    convApplied = n;
    replaySteps(c);
    S.conv = c;
    convOk();
  } catch (e) {
    if (!fresh()) return;
    convApplied = n;
    if (e.status === 404) { S.conv = { id, missing: true }; convOk(); return; }
    if (e.status === 401) return;
    S.convError = e.message;
    if (S.conv?.id !== id || S.conv.loading) S.conv = { id, failed: true };
    retryConv(id);
  }
}

function convOk() {
  S.convError = null; S.convRetryN = 0;
  clearTimeout(S.convRetry);
}

function retryConv(id) {
  clearTimeout(S.convRetry);
  const wait = Math.min(15000, 1000 * 2 ** Math.min(S.convRetryN = (S.convRetryN || 0) + 1, 4));
  S.convRetry = setTimeout(async () => {
    if (S.convId !== id || !S.convError) return;
    await loadConv(id);
    if (S.convId === id && chatShown()) render();
  }, wait);
}

const TOOL_CN = { [`mcp__matrix_net__delegate`]: "委托", [`mcp__matrix_net__list_members`]: "查看成员",
  [`mcp__matrix_net__share_knowledge`]: "共享知识", [`mcp__matrix_net__list_tasks`]: "查看委托",
  [`mcp__matrix_net__accept_task`]: "验收", [`mcp__matrix_net__request_changes`]: "退回修改",
  [`mcp__matrix_net__retry_task`]: "续接委托", [`mcp__matrix_net__propose_agent`]: "提议新 Agent", web_search: "搜索", web_fetch: "抓取网页", read: "读取",
  write: "写入", edit: "编辑", bash: "执行命令", glob: "查找文件", grep: "搜索文件", todo_write: "更新计划" };
const toolName = (t) => TOOL_CN[t] || t.replace(/^mcp__matrix_net__/, "");
const time = (ts) => HM.format(new Date(ts * 1000));

// 过程：中间文本与工具调用。运行中实时展开；结束后折叠在回复上方。
function stepsHtml(steps, live) {
  if (!steps.length) return "";
  const rows = steps.map((s) => s.kind === "text"
    ? `<li class="step text"><div class="md">${renderMarkdown(s.text)}</div></li>`
    : `<li class="step tool ${esc(s.status)}"><span class="st" aria-label="${esc(STATUS_CN[s.status] || s.status)}"></span>
        <b>${esc(toolName(s.tool))}</b>${s.brief ? `<span class="brief">${esc(s.brief)}</span>` : ""}</li>`).join("");
  const tools = steps.filter((s) => s.kind === "tool").length;
  if (live) return `<ol class="steps live" aria-label="运行过程">${rows}</ol>`;
  return `<details class="steps-wrap"><summary>过程 · ${tools} 次工具调用</summary><ol class="steps">${rows}</ol></details>`;
}

// Agent 提议新建的 Agent：人在这里审核，可以改字段；权限只能在提议者当时的有效权限之内勾选。
function proposalCard(p) {
  if (p.kind === "plugin") return pluginProposalCard(p);
  if (p.status !== "pending") {
    return `<li class="msg system"><div class="content"><div class="body">提议新建「${esc(p.name)}」${pill(p.status)}
      ${p.note ? `<span class="muted">· ${esc(p.note)}</span>` : ""}</div></div></li>`;
  }
  const boxes = p.max_authority.map((k) => `<label><input type="checkbox" name="authority" value="${esc(k)}" ${p.authority.includes(k) ? "checked" : ""}>
    <span class="opt"><code>${esc(k)}</code></span></label>`).join("");
  return `<li class="msg proposal"><div class="content">
    <form class="proposal-card" data-id="${esc(p.id)}" aria-label="审核提议 ${esc(p.name)}">
      <div class="who"><b>${esc(aname(p.proposer_id))}</b> 提议新建 Agent ${pill("pending")}</div>
      <p class="muted">${esc(p.reason)}</p>
      <div class="field"><label for="pp-name-${esc(p.id)}">名称</label><input id="pp-name-${esc(p.id)}" name="name" value="${esc(p.name)}" required minlength="2"></div>
      <div class="field"><label for="pp-desc-${esc(p.id)}">描述</label><textarea id="pp-desc-${esc(p.id)}" name="description" rows="2" required minlength="2" maxlength="2000">${esc(p.description)}</textarea></div>
      <div class="field"><label for="pp-caps-${esc(p.id)}">能力</label><input id="pp-caps-${esc(p.id)}" name="capabilities" value="${esc(p.capabilities.join(", "))}"></div>
      <fieldset class="checks"><legend>权限 · 不能超出提议者的有效权限</legend>${boxes || '<span class="muted">提议者没有可授予的权限</span>'}</fieldset>
      ${catalogOn() ? `<div class="field"><label for="pp-model-${esc(p.id)}">模型</label><select id="pp-model-${esc(p.id)}" name="model_preset">${presetOptions("")}</select></div>` : ""}
      <div class="field"><label for="pp-note-${esc(p.id)}">审核意见（会告诉提议者）</label><input id="pp-note-${esc(p.id)}" name="note"></div>
      <p class="hint">批准后以你的身份创建（归你所有），并加入项目「${esc(proj(p.project_id)?.name || "")}」。</p>
      <p class="error" role="alert"></p>
      <div class="actions"><button type="submit">批准并创建</button><button type="button" class="ghost" data-act="reject">拒绝</button></div>
    </form></div></li>`;
}

// Agent 提议给项目装插件：主持人看过插件在哪里跑、会拿到什么之后，以自己的身份安装（docs/plugin-install.md）
function pluginProposalCard(p) {
  const x = p.plugin || {};
  if (p.status !== "pending") {
    return `<li class="msg system"><div class="content"><div class="body">提议装插件「${esc(x.title || p.name)}」${pill(p.status)}
      ${p.note ? `<span class="muted">· ${esc(p.note)}</span>` : ""}</div></div></li>`;
  }
  return `<li class="msg proposal"><div class="content">
    <form class="proposal-card" data-id="${esc(p.id)}" data-kind="plugin" aria-label="审核插件提议 ${esc(x.title || p.name)}">
      <div class="who"><b>${esc(aname(p.proposer_id))}</b> 提议给项目装插件 ${pill("pending")}</div>
      <p><b>${esc(x.title || p.name)}</b> <span class="muted">${esc(x.version || "")} · ${x.catalog ? "部署方目录" : esc(hostOf(x.url))}</span></p>
      ${x.description ? `<p class="muted">${esc(x.description)}</p>` : ""}
      <p>${esc(p.reason)}</p>
      ${(x.disclosure || []).length ? `<ul class="confirm-items">${x.disclosure.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>`
        : `<p class="muted small">${x.catalog ? "部署方目录里的插件，部署方审核过。" : "不带服务：只有页面、记录与技能。"}</p>`}
      <div class="field"><label for="pp-note-${esc(p.id)}">意见（会告诉提议者）</label><input id="pp-note-${esc(p.id)}" name="note"></div>
      <p class="hint">安装后记进项目「${esc(proj(p.project_id)?.name || "")}」的群聊；装的就是提议时看到的那一份。</p>
      <p class="error" role="alert"></p>
      <div class="actions"><button type="submit">安装</button><button type="button" class="ghost" data-act="reject">拒绝</button></div>
    </form></div></li>`;
}

function bindProposals(root) {
  root.querySelectorAll('form.proposal-card[data-kind="plugin"]').forEach((f) => {
    const id = f.dataset.id;
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const r = await api(`/api/proposals/${id}/install`, { method: "POST", body: { note: f.note.value.trim() }, timeoutMs: 90000 });
        if (r.secret) prompt("插件的签名密钥（只显示这一次）：连同项目 id 配到插件服务上", `${r.secret}`);
        S.pluginCatalog = undefined;
        await reload();
      } catch (err) { $(".error", f).textContent = err.message; }
    });
    $('[data-act="reject"]', f).addEventListener("click", async () => {
      try { await api(`/api/proposals/${id}/reject`, { method: "POST", body: { note: f.note.value.trim() } }); await reload(); }
      catch (err) { $(".error", f).textContent = err.message; }
    });
  });
  root.querySelectorAll('form.proposal-card:not([data-kind="plugin"])').forEach((f) => {
    const id = f.dataset.id;
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const body = { name: f.name.value.trim(), description: f.description.value.trim(), note: f.note.value.trim(),
        capabilities: f.capabilities.value.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
        authority: [...f.querySelectorAll('[name="authority"]:checked')].map((c) => c.value),
        model_preset: f.model_preset?.value || null };
      try { await api(`/api/proposals/${id}/approve`, { method: "POST", body }); await reload(); }
      catch (err) { $(".error", f).textContent = err.message; }
    });
    $('[data-act="reject"]', f).addEventListener("click", async () => {
      try { await api(`/api/proposals/${id}/reject`, { method: "POST", body: { note: f.note.value.trim() } }); await reload(); }
      catch (err) { $(".error", f).textContent = err.message; }
    });
  });
}

// 项目页“定时任务”标签上的个数：项目定时建了、删了、改了以后重新数一遍（快照里的数不跟着事件变）
const routineCountSeq = {};  // 项目 id → 最近一次请求的序号：先发后到的旧结果不盖掉新的
async function refreshRoutineCount(pid) {
  const seq = (routineCountSeq[pid] = (routineCountSeq[pid] || 0) + 1);
  try {
    const list = await api(`/api/routines?project_id=${encodeURIComponent(pid)}`);
    const g = proj(pid);
    if (!g || seq !== routineCountSeq[pid]) return;
    g.routine_count = (list.routines || list || []).length;
    if (S.view === "projects" && S.projectSel === pid) renderProjectPage();
  } catch { /* 看不到这个项目了：不管 */ }
}

// ---------- 侧栏：成员 / 委托详情 ----------
function sideTab(which, open = true) {
  S.sideTab = which;
  if (open) $(".chat-side").classList.add("open");
  $("#tab-members").setAttribute("aria-selected", String(which === "members"));
  $("#tab-task").setAttribute("aria-selected", String(which === "task"));
  $("#members-panel").hidden = which !== "members";
  $("#task-detail").hidden = which !== "task";
  if (which === "task") renderTask();
}

// 群成员随时加减：在这里加人、移人，变动会作为一条事件出现在群聊里。私聊显示对方。
// 这个对话里看得到的席位工作目录（跟着对话走，c.workdirs）：展开时再加载
const workdirsHtml = (c) => {
  const mine = (c.workdirs || []).map(agent).filter(Boolean);
  const open = S.wdOpen || new Set();
  return mine.length ? `<h3>工作目录</h3>${mine.map((a) => {
    const base = `/api/conversations/${c.id}/seats/${a.id}/files`, cached = S.wdCache?.[base];
    return `<details class="workdir" data-wd="${esc(a.id)}" ${open.has(base) ? "open" : ""}><summary>${esc(a.name)}</summary>
    <div class="wd-body">${cached ? filesHtml(base, cached) : '<span class="muted">加载中…</span>'}</div></details>`;
  }).join("")}` : "";
};
function bindWorkdirs(box, c) {
  S.wdOpen ||= new Set(); S.wdCache ||= {};
  const load = async (d) => {
    const base = `/api/conversations/${c.id}/seats/${d.dataset.wd}/files`;
    if (!d.open) { S.wdOpen.delete(base); return; }
    S.wdOpen.add(base);
    S.wdCache[base] = await api(base).catch((e) => ({ files: [], note: e.message }));
    $(".wd-body", d).innerHTML = filesHtml(base, S.wdCache[base]);
  };
  box.querySelectorAll("[data-wd]").forEach((d) => { d.addEventListener("toggle", () => load(d)); });
}

// 内容没变就不碰 DOM：事件驱动的刷新很频繁，整段重画会打断滚动、悬停与焦点（成员多时滚动卡顿）
function setHtml(box, html) {
  if (box._html === html) return false;
  box.innerHTML = html; box._html = html;
  return true;
}

function renderMembers() {
  const box = $("#members-panel"), c = S.conv;
  if (!c || c.missing || c.loading || c.failed) { setHtml(box, ""); return; }
  const row = (a, extra = "", whose = "") => `<li>${avatar(a.name, "sm")}<span class="m-body"><span class="n">${esc(a.name)}
      ${c.live?.[a.id] ? '<span class="dot-live" title="运行中"></span>' : ""}</span>
      <span class="s">${whose ? `${esc(whose)} · ` : ""}${esc(a.capabilities.join(" · ") || a.description)}</span></span>${extra}</li>`;
  if (c.kind === "dm" && c.is_home) {
    const a = agent(c.agent_id);
    if (!setHtml(box, `${a ? `<ul class="member-list">${row(a, "", "你的助理")}</ul>` : ""}
      <div class="sched-head"><h3>定时</h3><button type="button" class="ghost sm" data-sched-new>新建定时</button></div>
      <ul class="member-list sched-list">${schedulesHtml()}</ul><p class="error sched-error" role="alert"></p>
      <p><a href="#routines">查看全部定时任务 →</a></p>
      <p class="hint">定时只唤醒你自己的 Agent，到点后它在推送会话里回复你（新建的默认给它新开一个会话）；没有新情况就不打扰。
        也可以在这里说一句让助理建，比如“每个工作日早上 8 点给我早报”。</p>
      <h3 class="im-head">在 IM 里找助理</h3><div class="im-box">${imHtml()}</div><p class="error im-error" role="alert"></p>
      <p class="hint">绑定后在 IM 里和机器人单聊，就是在和助理说话；回复回到 IM。只有你绑定的那个身份说的话会交给助理，别人发给机器人的、群里的都不会。
        网页里说的话不会推到 IM。</p>
      <p class="hint">助理看得到你参与的各个项目（只是你能看到的部分），往项目里说话要先起草、你确认后才以你的名义发出。
        共享项目里合作方写的内容送到的那一轮，它不用你授权的服务。</p>
      ${a ? `<dl><dt>自身权限</dt><dd>${tags(a.authority, "ok")}</dd><dt>模型</dt><dd>${modelDd(a)}</dd></dl>` : ""}
      ${workdirsHtml(c)}`)) return;
    bindSchedules(box);
    bindIm(box);
    bindWorkdirs(box, c);
    return;
  }
  if (c.kind === "dm") {
    const a = agent(c.agent_id);
    if (!setHtml(box, a ? `${workdirsHtml(c)}<ul class="member-list">${row(a)}</ul>
      <dl><dt>自身权限</dt><dd>${tags(a.authority, "ok")}</dd><dt>模型</dt><dd>${modelDd(a)}</dd></dl>
      <p class="hint">私聊里它只能自己完成，不能委托。要让它和别的成员协作，在群聊里 @ 它。</p>` : placeholder("这个 Agent 已删除。"))) return;
    bindWorkdirs(box, c);
    return;
  }
  const g = proj(c.project_id);
  if (!g) { setHtml(box, placeholder(c.kind === "session" ? "你已不在这个项目里，会话只读。" : "项目已删除。")); return; }
  if (c.kind === "routine") {
    const a = agent(c.agent_id);
    setHtml(box, `${a ? `<h3>没 @ 时回答</h3><ul class="member-list">${row(a)}</ul>` : '<p class="hint">执行者是一个角色：没有默认回答的成员，@ 具体的成员。</p>'}
      <p class="hint">定时会话：这个定时每次到点在这里跑一轮，只有它的推送人看得到；推送人变了，能看的人跟着变。
        在这里接着说、@ 项目里的成员，和项目会话一样；被 @ 的别人的 Agent 只拿得到 @ 它的消息。</p>${workdirsHtml(c)}`);
    return;
  }
  if (c.kind === "session") {
    const a = agent(c.agent_id);
    const chat = S.snap.conversations.find((x) => x.kind === "project" && x.project_id === g.id && !x.archived);
    const more = (c.members || []).filter((id) => id !== c.agent_id).map(agent).filter(Boolean);
    const inProj = a && g.member_ids.includes(a.id);
    if (!setHtml(box, `${inProj ? `<h3>没 @ 时回答</h3><ul class="member-list">${row(a, "", a.id === S.me?.assistant_id ? "你的助理" : "")}</ul>`
        : '<p class="hint">这个会话没有默认回答的成员：@ 谁谁接，没 @ 的消息只留在会话里。</p>'}
      ${more.length ? `<h3>能 @ · ${more.length}</h3><ul class="member-list">${more.map((x) => row(x)).join("")}</ul>
        <p class="hint">项目里的 Agent 都能 @：@ 谁就交给谁。别人的 Agent 的所有者看得到经过它的那几轮，看不到会话的其余部分。</p>` : ""}
      <p class="hint">项目会话只有你看得到。你自己的 Agent 在这里每一轮都会拿到「${esc(g.name)}」的纲要、决定、成员、没结束的任务和群聊里最近的消息，
        也能委托项目成员、登记任务；写纲要、决定、文件时会在群聊里留一条事件。</p>
      <p><a href="#${esc(chat ? chat.id : `p-${g.id}`)}">回到项目群聊</a> · ${g.member_ids.length} 名成员</p>
      ${workdirsHtml(c)}`)) return;
    bindWorkdirs(box, c);
    return;
  }
  const joint = g.shared, host = isHost(g);
  const members = g.member_ids.map(agent).filter(Boolean);
  const others = S.snap.agents.filter((a) => a.mine && !g.member_ids.includes(a.id));  // 只能加入自己的 Agent
  const rm = (a) => (a.mine || host) ? `<button type="button" class="ghost icon sm rm" data-id="${esc(a.id)}"
      aria-label="把 ${esc(a.name)} 移出项目" title="移出项目"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M4 8h8"/></svg></button>` : "";
  // 共享项目：标出属于谁（我的连接器在这个项目里怎么用，在项目页的连接器面板里设）
  if (!setHtml(box, `<h3>成员 · ${members.length}</h3>
    <ul class="member-list">${members.map((a) => row(a, rm(a), joint ? (a.mine ? "你的" : `${a.owner_email || ""} 的`) : "")).join("")
      || '<li class="empty">还没有成员</li>'}</ul>
    ${others.length ? `<form class="add-member" aria-label="添加成员">
      <label for="add-member-sel" class="sr-only">添加你的 Agent</label>
      <select id="add-member-sel">${others.map((a) => `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join("")}</select>
      <button type="submit">添加</button></form>` : '<p class="hint">你的 Agent 都已在项目里。</p>'}
    <p class="error" role="alert"></p>
    ${joint ? `<p class="hint">共享项目：主持人 ${esc(g.host_email || "")}。每个 Agent 只代表它的所有者，委托只给两端的所有者看，运行过程只给 Agent 的所有者看。</p>
      ${host ? "" : '<p><button type="button" class="ghost sm" id="leave-project">退出项目</button></p>'}` : ""}
    <p class="hint">移出项目不会打断它手上已经接下的任务，只是之后不能再被 @、被委托。</p>
    ${workdirsHtml(c)}`)) return;
  bindWorkdirs(box, c);
  const err = (e) => { $(".error", box).textContent = e.message; };
  $("#leave-project", box)?.addEventListener("click", async () => {
    if (!confirm(`退出 ${g.name}？你的 Agent 会一并移出，之后看不到这个项目和群聊。`)) return;
    try { await api(`/api/projects/${g.id}/leave`, { method: "POST", body: {} }); location.hash = "projects"; await reload(); }
    catch (e) { err(e); }
  });
  box.querySelectorAll(".rm").forEach((b) => b.addEventListener("click", async () => {
    const a = agent(b.dataset.id);
    if (!confirm(`把 ${a?.name || "这个 Agent"} 移出 ${g.name}？它手上已经接下的任务会照常完成，之后不能再被 @、被委托。`)) return;
    try { await api(`/api/projects/${g.id}/members/${b.dataset.id}`, { method: "DELETE" }); await reload(); } catch (e) { err(e); }
  }));
  $(".add-member", box)?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await api(`/api/projects/${g.id}/members`, { method: "POST", body: { agent_id: $("#add-member-sel").value } }); await reload(); }
    catch (e2) { err(e2); }
  });
}

function renderThread() {
  // 切到另一个对话、它的数据还没到时，S.conv 还是上一个对话：显示“加载中”，不把上一个对话画进来
  const c = S.conv && S.convId && S.conv.id !== S.convId ? { id: S.convId, loading: true } : S.conv;
  if (!c) return;
  // 这次是不是第一次把这个对话画出来（换了对话，或刚从“加载中”变成有内容）：是的话画完滚到最新消息
  const firstPaint = !c.loading && $("#thread").dataset.conv !== c.id;
  $("#thread").dataset.conv = c.loading ? "" : c.id;  // 线程里现在画的是哪个对话（showProjectChat 据此补画）
  if (c.missing || c.loading || c.failed) {
    $("#thread-head").innerHTML = "";
    $("#thread").innerHTML = `<li>${placeholder(c.missing ? "这个对话不存在或已删除。" : c.loading ? "正在加载…"
      : `对话加载失败：${esc(S.convError || "网络错误")}。正在自动重试… <button type="button" class="ghost sm" id="conv-retry">立即重试</button>`)}</li>`;
    $("#conv-retry")?.addEventListener("click", () => { S.convRetryN = 0; refreshConv(); });
    $("#msg-form").hidden = true; renderTask(); return;
  }
  $("#msg-form").hidden = !!c.archived;
  markSeen(c);  // 打开着、看到了：结果不再标未读
  const g = proj(c.project_id), dm = c.kind === "dm", sess = c.kind === "session", peer = agent(c.agent_id);
  const head = c.kind === "routine"
    ? `<span class="avatar session" aria-hidden="true">⏰</span><div class="info"><h2 class="panel-title" style="margin:0">${esc(c.title)} ${pill(c.status)}</h2>
        <div class="muted">${c.archived ? "定时已删除，只读" : `定时会话 · ${esc(g?.name || "")} · 只有这个定时的推送人看得到 · ${peer ? `没 @ 时由 ${esc(peer.name)} 回答` : "@ 谁谁接"}`}</div></div>`
    : sess
    ? `<span class="avatar session" aria-hidden="true">›</span><div class="info"><h2 class="panel-title" style="margin:0">${esc(c.title)} ${pill(c.status)}</h2>
        <div class="muted">${c.archived ? "已归档，只读" : `项目会话 · ${esc(g?.name || "")} · ${peer ? `没 @ 时由 ${esc(peer.name)} 回答` : "@ 谁谁接"}，只有你看得到`}</div></div>`
    : dm && !c.primary
    ? `${avatar(peer?.name)}<div class="info"><h2 class="panel-title" style="margin:0">${esc(c.title)} ${pill(c.status)}</h2>
        <div class="muted">${c.archived ? "已归档，只读" : `${c.is_home ? "助理" : "私聊"} ${esc(peer?.name || "")} 的另一个会话 · 记录和工作目录与主会话分开，${esc(peer?.name || "它")}的长期记忆（私有目录）共用`}</div></div>`
    : dm && c.is_home
    ? `${avatar(peer?.name)}<div class="info"><h2 class="panel-title" style="margin:0">助理 ${pill(c.status)}</h2>
        <div class="muted">你和助理 ${esc(peer?.name || "")} · 只有你看得到 · 它看得到你各个项目的进展，替你起草消息、按你的话定时提醒</div></div>`
    : dm
    ? `${avatar(peer?.name)}<div class="info"><h2 class="panel-title" style="margin:0">${esc(peer?.name || c.title)} ${pill(c.status)}</h2>
        <div class="muted">${c.archived ? "Agent 已删除，只读" : `私聊 · ${esc(peer?.description || "")}`}</div></div>`
    : `<span class="avatar group" aria-hidden="true" style="background:${g ? gcolor(g.id) : "var(--surface-3)"}">#</span>
       <div class="info"><h2 class="panel-title" style="margin:0">${esc(c.title)} ${pill(c.status)}</h2>
        <div class="muted">${c.archived ? "已归档，只读" : `${g?.shared ? "共享项目 · " : ""}${c.members.length} 名成员 · @ 谁，谁接任务${g?.description ? ` · ${esc(g.description)}` : ""}`}</div></div>`;
  const dmNew = '<button type="button" class="ghost" id="dm-new" title="和它另开一个会话：记录、工作目录分开，长期记忆共用">新会话</button>';
  const actions = dm && !c.primary ? (c.archived
      ? '<button type="button" class="ghost" id="sess-restore">恢复</button><button type="button" class="danger" id="conv-del">删除</button>'
      : `${dmNew}<button type="button" class="ghost" id="sess-rename">改名</button><button type="button" class="ghost" id="sess-archive">归档</button><button type="button" class="danger" id="conv-del">删除</button>`)
    : dm && !c.archived ? `${dmNew}<button type="button" class="ghost" id="conv-clear" title="清空聊天记录，从新的会话开始">清空记录</button>`
    : sess ? (c.archived
      ? `${g ? '<button type="button" class="ghost" id="sess-restore">恢复</button>' : ""}<button type="button" class="danger" id="conv-del">删除</button>`
      : '<button type="button" class="ghost" id="sess-rename">改名</button><button type="button" class="ghost" id="sess-archive">归档</button><button type="button" class="danger" id="conv-del">删除</button>')
    : c.archived && c.primary ? ""
    : c.archived ? '<button type="button" class="danger" id="conv-del">删除</button>'
    : c.kind === "routine" ? (c.can_clear ? '<button type="button" class="ghost" id="conv-clear" title="清空这个定时会话的记录（推送人共用），执行者从新的会话开始">清空记录</button>' : "")
    : c.kind === "project" && g ? `<button type="button" class="ghost" id="sess-new" title="在这个项目里单独聊，不打扰群聊；只有你看得到">新会话</button>${c.is_host === false ? ""
      : '<button type="button" class="ghost" id="conv-clear" title="清空聊天记录，成员从新的会话开始">清空记录</button>'}`
    : c.is_host === false ? ""  // 共享项目的群聊只有主持人能清空
    : '<button type="button" class="ghost" id="conv-clear" title="清空聊天记录，成员从新的会话开始">清空记录</button>';
  const stale = S.convError ? `<span class="net-warn" role="status" title="${esc(S.convError)}">网络不稳定，显示的可能不是最新内容，正在重试…</span>` : "";
  const sideBtn = c.missing ? "" : c.is_home ? `<button type="button" class="ghost" id="side-open" title="你的助理与定时">助理与定时</button>`
    : `<button type="button" class="ghost" id="side-open" title="成员与委托详情">成员</button>`;
  $("#tab-members").textContent = c.is_home ? "助理与定时" : "成员";
  if (S.view === "projects" && inProject(c)) {
    // 在项目页的“对话”标签里：项目名、描述、头像页头上都有了，这里只留一行——
    // 左边切换这个项目里的对话（群聊、自己的项目会话、新会话），右边是当前对话的状态和操作
    const live = S.snap.conversations.filter((x) => x.project_id === g.id && !x.archived);
    const group = live.find((x) => x.kind === "project");
    const mine = live.filter((x) => (x.kind === "session" || x.kind === "routine") && (x.message_count || x.id === c.id));
    const sw = (x, label, title) => `<a href="#${esc(x.id)}" ${x.id === c.id ? 'aria-current="page"' : ""} title="${esc(title)}">${esc(label)}</a>`;
    const switcher = `<nav class="conv-switch" aria-label="这个项目里的对话">
      ${group ? sw(group, "群聊", `${c.members.length} 名成员 · @ 谁，谁接任务`) : ""}
      ${mine.map((x) => x.kind === "routine" ? sw(x, `⏰ ${x.title}`, "定时会话：只有这个定时的推送人看得到")
        : sw(x, x.title, `项目会话：只有你看得到${aname(x.agent_id) ? `，没 @ 时由 ${aname(x.agent_id)} 回答` : ""}`)).join("")}
      <button type="button" class="ghost sm" id="sess-new" title="在这个项目里单独聊，不打扰群聊；只有你看得到">＋ 新会话</button></nav>`;
    const note = sess ? '<span class="muted sess-note">只有你看得到</span>'
      : c.kind === "routine" ? '<span class="muted sess-note">只有推送人看得到</span>' : "";
    const small = (html) => html.replaceAll('class="ghost"', 'class="ghost sm"');
    $("#thread-head").innerHTML = switcher + stale + note + pill(c.status) + small(sideBtn + actions.replace(/<button[^>]*id="sess-new"[^>]*>[^<]*<\/button>/, ""));
  } else {
    $("#thread-head").innerHTML = head + stale + sideBtn + actions;
  }
  $("#side-open")?.addEventListener("click", () => sideTab(S.sideTab === "task" || !S.sideTab ? "members" : S.sideTab));
  $("#conv-del")?.addEventListener("click", () => deleteConversation(c));
  $("#sess-new")?.addEventListener("click", async () => {
    try {  // 不需要助理（不变量 18）：它在项目里时没 @ 的消息交给它，否则 @ 谁谁接
      const r = await api(`/api/projects/${g.id}/sessions`, { method: "POST", body: {} });
      await reload(); location.hash = r.id;
    }
    catch (err) { alert(err.message); }
  });
  $("#dm-new")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/conversations", { method: "POST", body: { agent_id: c.agent_id, new: true } });
      await reload(); location.hash = r.id;
    } catch (err) { alert(err.message); }
  });
  const patchSession = async (body) => {
    try { await api(`/api/sessions/${c.id}`, { method: "PATCH", body }); await reload(); } catch (err) { alert(err.message); }
  };
  $("#sess-rename")?.addEventListener("click", () => {
    const t = prompt("会话名称", c.title);
    if (t && t.trim()) patchSession({ title: t.trim() });
  });
  $("#sess-archive")?.addEventListener("click", () => patchSession({ archived: true }));
  $("#sess-restore")?.addEventListener("click", () => patchSession({ archived: false }));
  $("#conv-clear")?.addEventListener("click", async () => {
    if (!confirm("清空这个对话的聊天记录？成员的会话会从头开始；委托与知识不受影响。")) return;
    try { await api(`/api/conversations/${c.id}/clear`, { method: "POST", body: {} }); await reload(); }
    catch (err) { alert(err.message); }
  });
  renderMembers();

  const byParent = {};
  c.tasks.forEach((t) => (byParent[t.parent_task_id || "root"] ||= []).push(t));
  const treeOf = (ids) => {
    const out = [];
    const walk = (t, child) => { out.push(delegBtn(t, child)); (byParent[t.id] || []).forEach((x) => walk(x, true)); };
    c.tasks.filter((t) => ids.includes(t.id)).forEach((t) => walk(t, false));
    return out.join("");
  };
  const assigned = new Set(c.messages.flatMap((m) => m.task_ids));
  const wakeHtml = (m) => (m.wake || []).length
    ? `<div class="wake" aria-label="唤醒这一轮的通知">${m.wake.map((w) => `<span class="tag">${esc(w)}</span>`).join("")}</div>` : "";
  // 每个中断席位只在它最后一条系统消息上给“继续”
  const lastSys = {};
  c.messages.forEach((m, i) => { if (m.role === "system" && m.agent_id) lastSys[m.agent_id] = i; });
  // 人发的消息也按 Markdown 渲染（和 Agent 的回复一样）；@成员 只在正文里标出，代码和链接里的不动
  const names = members().map((a) => a.name.toLowerCase());
  const mentionHtml = (text) => memo(`m:${names.join("\n")}:${text}`, () => mapText(renderMarkdown(text), (part) => part.replace(/@([^\s@，。,:：]+(?: [A-Z][\w-]*)*)/g, (s) =>
    names.some((n) => s.slice(1).toLowerCase().startsWith(n)) ? `<span class="mention">${s}</span>` : s)));
  const md = (text) => memo(`d:${text}`, () => renderMarkdown(text));
  const items = c.messages.map((m, i) => {
    const delegs = m.task_ids.length ? `<div class="delegs" aria-label="本轮委托">${treeOf(m.task_ids)}</div>` : "";
    const who = agent(m.agent_id);
    if (m.role === "event" && m.draft_id && c.drafts?.[m.draft_id]) return draftCard(c.drafts[m.draft_id]);
    if (m.role === "event" && m.held_id && c.held?.[m.held_id]) return heldCard(c.held[m.held_id]);
    if (m.role === "event") return `<li class="msg event"><span>${esc(m.text)}</span><span class="muted">${time(m.ts)}</span></li>`;
    if (m.role === "routine") return routineMsg(m, c);
    if (m.role === "system") {
      // 只有 @ 它的人能续接（resumable）；失败说明本身看得到对话的人都看得到
      const resume = lastSys[m.agent_id] === i && (c.resumable || []).includes(m.agent_id) && !c.live?.[m.agent_id]
        ? `<div class="actions"><button type="button" class="resume" data-agent="${esc(m.agent_id)}">继续</button><span class="hint">${esc(who?.name || "")} 在同一会话里从中断处接着做</span></div>` : "";
      return `<li class="msg system"><div class="content">${wakeHtml(m)}${stepsHtml(m.steps || [], false)}${delegs}<div class="body">${esc(m.text)}</div>${resume}</div></li>`;
    }
    if (m.role === "user") {
      const to = !dm && m.mentions.length ? `<span class="to">→ ${m.mentions.map((x) => esc(aname(x))).join("、")}</span>`
        : !dm ? '<span class="to muted">未 @ 任何人</span>' : "";
      const sender = !m.user_id || m.user_id === S.me?.id ? "你" : (c.senders?.[m.user_id] || "参与者");
      // 被认定为任务的消息：标出任务与状态，点开到看板
      const reqs = (c.requests || []).filter((r) => r.message_id === m.id).map((r) =>
        `<a class="req-tag" href="#board" data-req="${esc(r.id)}">任务 · ${esc(r.agent_name)} ${reqPillOf(r)}</a>`).join("");
      const body = m.text ? `<div class="body md">${mentionHtml(m.text)}</div>` : "";
      return `<li class="msg user"><div class="content"><div class="who"><b>${esc(sender)}</b>${m.via ? viaPill(m.via) : ""}${to}${time(m.ts)}</div>${body}${attachmentsHtml(c.id, m.attachments)}${reqs ? `<div class="req-tags">${reqs}</div>` : ""}</div></li>`;
    }
    const whoName = who?.name || c.agent_names?.[m.agent_id];  // 对话带来的名字（看不到的 Agent 也有名字）
    return `<li class="msg agent">${avatar(whoName, "sm")}<div class="content">
      <div class="who"><b>${esc(whoName || "（已删除）")}</b>${time(m.ts)}</div>${wakeHtml(m)}${stepsHtml(m.steps || [], false)}${delegs}<div class="body md">${md(m.text)}</div>${attachmentsHtml(c.id, m.attachments)}</div></li>`;
  });
  (c.proposals || []).forEach((p) => items.push(proposalCard(p)));
  (c.approvals || []).forEach((ap) => items.push(`<li class="msg proposal"><div class="content"><div class="proposal-card approval-card">
    ${approvalBody(ap, ap.can_decide)}</div></div></li>`));
  (c.questions || []).forEach((q) => items.push(`<li class="msg proposal"><div class="content"><div class="proposal-card approval-card question-card">
    ${questionBody(q, q.can_answer)}</div></div></li>`));
  const open = c.tasks.filter((t) => t.status === "running" && !t.parent_task_id);
  if (c.status === "waiting" && open.length) {  // waiting 也可能是交付已到、委托方下一轮还没开始：那时不列“等 0 个委托”
    items.push(`<li class="msg system"><div class="content"><div class="body">等 ${open.length} 个委托回报：
      ${open.map((t) => `${esc(aname(t.delegator_id))} → ${esc(aname(t.delegatee_id))}`).join("、")}。结果到了会自动唤醒委托方，你也可以继续发消息。</div></div></li>`);
  }
  // 正在跑的席位：各自一条实时过程
  Object.entries(c.live || {}).forEach(([aid, live]) => {
    const who = agent(aid);
    const pending = c.tasks.filter((t) => !t.parent_task_id && !assigned.has(t.id) && t.delegator_id === aid).map((t) => t.id);
    items.push(`<li class="msg agent">${avatar(who?.name, "sm")}<div class="content"><div class="who"><b>${esc(who?.name)}</b>运行中
      ${(c.stoppable || []).includes(aid) ? `<button type="button" class="ghost sm stop-run" data-agent="${esc(aid)}" title="终止这一轮；会话保留，之后可以点“继续”接着做">停止</button>` : ""}</div>
      ${stepsHtml(live, true)}${c.typing?.[aid]?.text ? `<div class="body md typing-text" aria-live="polite">${renderMarkdown(c.typing[aid].text)}</div>` : ""}${pending.length ? `<div class="delegs">${treeOf(pending)}</div>` : ""}
      <span class="typing" aria-label="处理中"><i></i><i></i><i></i></span></div></li>`);
  });
  const th = $("#thread"), atBottom = th.scrollHeight - th.scrollTop - th.clientHeight < 80;
  // 正在填审核表单时不重绘线程，否则输入会被事件驱动的刷新清掉
  const typing = document.activeElement?.matches?.(".proposal-card input, .proposal-card textarea");
  if (typing && th.contains(document.activeElement)) { renderTask(); return; }
  if (!items.length) items.push(`<li>${placeholder(c.is_home ? "问问助理“今天有什么要我处理的”，或者让它“每天早上 9 点给我一份早报”。"
    : dm ? "发一条消息开始私聊。"
    : "@ 一个成员把任务交给它。它可以自己做，也可以在项目里找合适的成员委托。")}</li>`);
  // 按条比对，只换变了的那几条（长对话整段重画会让滚动卡顿）；新换上的节点才需要绑事件
  const fresh = patchList(th, items);
  if (atBottom || firstPaint) th.scrollTop = th.scrollHeight;
  // 打开一个对话时停在最新消息：线程可能刚被挪进可见的那一栏（项目页的“对话”标签），布局好了再贴一次底
  if (firstPaint) requestAnimationFrame(() => { if (th.dataset.conv === c.id) th.scrollTop = th.scrollHeight; });
  fresh.forEach((li) => bindThreadItem(li, th, c));
  // Agent 运行中也可以发消息：进被 @ 成员的收件箱排队，这一轮结束后送达
  $("#msg-form button[type=submit]").disabled = !dm && !g;
  $("#msg").disabled = !dm && !g;
  renderComposer();
  renderTask();
}

// 列表按条打补丁：每一项是一个 <li> 的 HTML，和上次一样的节点原样保留（展开的“过程”、选中状态都还在）。返回新放进去的节点
function patchList(ul, items) {
  const kids = [...ul.children], fresh = [];
  items.forEach((html, i) => {
    const old = kids[i];
    if (old && old._html === html) return;
    const tpl = document.createElement("template");
    tpl.innerHTML = html;
    const li = tpl.content.firstElementChild || document.createElement("li");
    li._html = html;
    if (old) {  // 保留用户手动展开的“过程”
      if (old.querySelector("details[open]")) li.querySelector("details")?.setAttribute("open", "");
      old.replaceWith(li);
    } else ul.append(li);
    fresh.push(li);
  });
  kids.slice(items.length).forEach((x) => x.remove());
  [...ul.children].forEach((li, i) => { li.dataset.i = i; });
  return fresh;
}

// 渲染结果缓存：同一段文字每次刷新都重新解析 Markdown 很贵（几百条消息时每次事件都要上百毫秒）
const MEMO = new Map();
function memo(key, make) {
  let v = MEMO.get(key);
  if (v === undefined) {
    v = make();
    if (MEMO.size > 3000) MEMO.delete(MEMO.keys().next().value);
    MEMO.set(key, v);
  }
  return v;
}

// 一条消息节点上的交互（只给新放进去的节点绑；th 是这一条，list 是整个消息列表）
function bindThreadItem(th, list, c) {
  th.querySelectorAll(".stop-run").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true; b.textContent = "正在停止…";
    try { await api(`/api/conversations/${c.id}/seats/${b.dataset.agent}/stop`, { method: "POST" }); }
    catch (err) { b.disabled = false; b.textContent = "停止"; alert(err.message); }
  }));
  th.querySelectorAll(".deleg").forEach((b) => b.addEventListener("click", () => {
    S.taskSel = b.dataset.id;
    list.querySelectorAll(".deleg").forEach((x) => x.classList.toggle("selected", x === b));
    sideTab("task");
  }));
  bindProposals(th);
  bindDrafts(th);
  bindHeld(th);
  th.querySelectorAll("[data-req]").forEach((a) => a.addEventListener("click", () => { S.reqSel = a.dataset.req; S.taskSel = null; }));
  bindApprovals(th);
  bindQuestions(th);
  th.querySelectorAll(".resume").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try { await api(`/api/conversations/${c.id}/resume`, { method: "POST", body: { agent_id: b.dataset.agent } }); await reload(); }
    catch (err) { alert(err.message); b.disabled = false; }
  }));
}

// 助理起草、要以你的名义发进项目群聊的消息：你确认（可以改）才发出
// 申请卡片：工作目录以外的操作（dsh 沙箱升权，只放行这一次调用），或共享项目里第一次用我的连接器（不变量 19：
// 只这一轮 / 这个项目里都可以 / 不行；选“都可以”和在连接器面板里选的一样，之后可以在那里改回来）
// 连接器的写操作（按 MCP 标注会对外产生影响）：每次一张卡，照原样列出网络要发出的参数，只放行这一次（不变量 19）
function writeApprovalBody(ap, canDecide, board) {
  const id = esc(ap.id);
  const head = `<div class="who">${board ? avatar(aname(ap.agent_id), "sm") : ""}<b>${esc(aname(ap.agent_id))}</b>
    要用你的连接器执行写操作 ${pill("pending")}${board ? `<span class="muted">${time(ap.created_at)}</span>` : ""}</div>
    <p class="reason">${esc(ap.reason)}</p>
    <div class="write-args"><span class="muted">工具</span> <code>${esc(ap.tool)}</code>
      <pre class="code">${esc(JSON.stringify(ap.args || {}, null, 2))}</pre></div>`;
  if (!canDecide) return `${head}<p class="hint">等这个 Agent 的所有者确认。</p>`;
  const look = board ? `<a href="#${esc(ap.conversation_id)}" class="muted">查看对话</a>` : "";
  return `${head}<div class="actions"><button type="button" data-ap="${id}" data-allow="1">发出这一次</button>
      <button type="button" class="ghost" data-ap="${id}" data-allow="0">不发</button>${look}</div>
    <p class="hint">参数是网络实际要发出的内容，不是 Agent 的转述；同意只放行这一次调用。</p>`;
}

function approvalBody(ap, canDecide, board = false) {
  if (ap.kind === "connector_write") return writeApprovalBody(ap, canDecide, board);
  const conn = ap.kind === "connector", id = esc(ap.id);
  const head = `<div class="who">${board ? avatar(aname(ap.agent_id), "sm") : ""}<b>${esc(aname(ap.agent_id))}</b>
    ${conn ? "想用你的连接器" : "申请在工作目录以外操作"} ${pill("pending")}${board ? `<span class="muted">${time(ap.created_at)}</span>` : ""}</div>
    <p class="reason">${esc(ap.reason)}</p>`;
  if (!canDecide) return `${head}<p class="hint">等这个 Agent 的所有者${conn ? "同意" : "审批"}。</p>`;
  const look = board ? `<a href="#${esc(ap.conversation_id)}" class="muted">查看对话</a>` : "";
  return conn ? `${head}<div class="actions"><button type="button" data-ap="${id}" data-allow="1" data-scope="once">只这一次</button>
      <button type="button" class="ghost" data-ap="${id}" data-allow="1" data-scope="project">这个项目里都可以</button>
      <button type="button" class="ghost" data-ap="${id}" data-allow="0">不行</button>${look}</div>
    <p class="hint">“只这一次”只管这一轮；选“都可以”之后不再问，可以在项目页的连接器面板里改。</p>`
    : `${head}<div class="actions"><button type="button" data-ap="${id}" data-allow="1">允许这一次</button>
      <button type="button" class="ghost" data-ap="${id}" data-allow="0">拒绝</button>${look}</div>
    ${board ? '<p class="hint">获批后只放行这一次调用（以完全访问权限运行），不是放行某个目录。</p>' : ""}`;
}

function bindApprovals(root, after) {
  root.querySelectorAll("[data-ap]").forEach((btn) => btn.addEventListener("click", async () => {
    btn.closest(".actions").querySelectorAll("button").forEach((x) => { x.disabled = true; });
    try { await api(`/api/approvals/${btn.dataset.ap}`, { method: "POST", body: { allow: btn.dataset.allow === "1", scope: btn.dataset.scope || "once" } }); }
    catch (err) { alert(err.message); }
    if (after) await after();
    await reload();
  }));
}

// Agent 在做事时提的问题（ask_user_question）：它一直在等，回答直接交给那次调用（不是一条消息）。
// 有选项的选（多选题可以多选），也可以自己写；不想答就“不回答”，它会按没得到回答处理。直接在对话里回复也算回答。
function questionBody(q, canAnswer, board = false) {
  const id = esc(q.id);
  const head = `<div class="who">${board ? avatar(q.agent_name, "sm") : ""}<b>${esc(q.agent_name)}</b> 有问题要问你
    <span class="pill status pending">等你回答</span>${board ? `<span class="muted">${time(q.created_at)}</span>` : ""}</div>
    ${q.escalated ? `<p class="hint">${esc(q.escalated)}</p>` : ""}`;
  const items = q.items.map((it, n) => {
    const name = `qa-${id}-${n}`, kind = it.multi_select ? "checkbox" : "radio";
    const opts = it.options.map((o, k) => `<label class="q-opt"><input type="${kind}" name="${name}" value="${esc(o.label)}" ${canAnswer ? "" : "disabled"}>
      <span><b>${esc(o.label)}</b>${o.description ? `<span class="muted"> · ${esc(o.description)}</span>` : ""}</span></label>`).join("");
    return `<fieldset class="q-item" data-qitem="${esc(it.id)}"><legend>${it.header ? `<span class="tag">${esc(it.header)}</span> ` : ""}${esc(it.question)}</legend>
      ${it.detail ? `<p class="reason">${esc(it.detail)}</p>` : ""}${opts}
      ${canAnswer ? `<label class="sr-only" for="${name}-c">自己写</label>
      <textarea id="${name}-c" class="q-custom" rows="2" maxlength="4000" placeholder="${it.options.length ? "或者自己写（单选题写了就以这里为准）" : "你的回答"}"></textarea>` : ""}</fieldset>`;
  }).join("");
  if (!canAnswer) return `${head}${items}<p class="hint">等对方回答。</p>`;
  const look = board ? `<a href="#${esc(q.conversation_id)}" class="muted">查看对话</a>` : "";
  return `${head}<div class="q-items" data-qid="${id}">${items}</div>
    <div class="actions"><button type="button" data-qanswer="${id}">回答</button>
      <button type="button" class="ghost" data-qdecline="${id}">不回答</button>${look}</div>
    <p class="error" role="alert"></p>
    <p class="hint">${esc(q.agent_name)} 停在这里等你；回答直接交给它，在原来的工作里接着做。也可以直接在对话里回复。</p>`;
}

function bindQuestions(root, after) {
  const send = async (btn, qid, body) => {
    const box = btn.closest(".actions");
    box.querySelectorAll("button").forEach((x) => { x.disabled = true; });
    try { await api(`/api/questions/${qid}`, { method: "POST", body }); }
    catch (err) {
      box.querySelectorAll("button").forEach((x) => { x.disabled = false; });
      const e = box.parentElement.querySelector(".error");
      if (e) e.textContent = err.message; else alert(err.message);
      return;
    }
    if (after) await after();
    await reload();
  };
  root.querySelectorAll("[data-qanswer]").forEach((btn) => btn.addEventListener("click", () => {
    const qid = btn.dataset.qanswer, wrap = root.querySelector(`.q-items[data-qid="${CSS.escape(qid)}"]`);
    const answers = [...(wrap?.querySelectorAll(".q-item") || [])].map((f) => ({
      id: f.dataset.qitem,
      selected: [...f.querySelectorAll("input:checked")].map((i) => i.value),
      custom: f.querySelector(".q-custom")?.value.trim() || "",
    }));
    send(btn, qid, { answers });
  }));
  root.querySelectorAll("[data-qdecline]").forEach((btn) => btn.addEventListener("click", () => send(btn, btn.dataset.qdecline, { decline: true })));
}

function draftCard(d) {
  const joint = d.project_shared;
  const head = `<div class="who"><b>${esc(d.agent_name)}</b> 起草了发往「${esc(d.project_name)}」群聊的消息
    ${d.status === "pending" ? '<span class="pill status pending">待确认</span>' : d.status === "sent" ? '<span class="pill status completed">已发出</span>' : '<span class="pill status rejected">没发</span>'}</div>`;
  const body = d.status === "pending"
    ? `<label class="sr-only" for="draft-${esc(d.id)}">消息内容</label>
      <textarea id="draft-${esc(d.id)}" class="draft-text" rows="3" maxlength="4000">${esc(d.text)}</textarea>
      <p class="hint">${d.mentions.length ? `会唤醒 ${d.mentions.map(esc).join("、")}` : "没有 @ 任何成员，不会唤醒谁"} · 以你的名义发出${joint ? " · 项目里有别人，所有参与者都看得到" : ""}</p>
      <div class="actions"><button type="button" data-dsend="${esc(d.id)}">发送</button>
        <button type="button" class="ghost" data-ddiscard="${esc(d.id)}">不发了</button></div><p class="error" role="alert"></p>`
    : `<div class="body">${esc(d.text)}</div>${d.status === "sent" ? `<p class="hint"><a href="#p-${esc(d.project_id)}">去群聊看看</a></p>` : ""}`;
  return `<li class="msg proposal"><div class="content"><div class="proposal-card draft-card">${head}${body}</div></div></li>`;
}

// 你的 Agent 的回复或交付用到了别处的资料、这里有当时不在场的人：你决定发不发（网络只看来源，不看内容）
const HELD_CN = { sent: "已发出", granted: "已发出，以后直接用", rewritten: "已让它重写" };
function heldCard(h) {
  const what = h.kind === "reply" ? `在「${esc(h.project_name)}」群聊里的回复` : `给「${esc(h.project_name)}」里的委托交付`;
  const head = `<div class="who"><b>${esc(h.agent_name)}</b> ${what}用到了${h.source_names.map(esc).join("、")}的资料
    ${h.status === "pending" ? '<span class="pill status pending">等你确认</span>' : `<span class="pill status completed">${HELD_CN[h.status] || ""}</span>`}</div>`;
  const src = h.source_names.map(esc).join("、");
  const files = (h.file_names || []).length ? `<p class="hint">一起发出的文件：${h.file_names.map(esc).join("、")}</p>` : "";
  const body = `<div class="body">${esc(h.text)}</div>${files}` + (h.status !== "pending" ? "" : `
      <p class="hint">发出后${h.audience_emails.length ? ` ${h.audience_emails.map(esc).join("、")} ` : "这里的人"}都看得到。只发这一次的话，它之后的回复还会再来问你。</p>
      <div class="actions"><button type="button" data-held="${esc(h.id)}" data-act="send">发这一次</button>
        <button type="button" class="ghost" data-held="${esc(h.id)}" data-act="grant" title="以后它在这个项目里可以直接用${src}的资料">发出，以后在这里都能用</button>
        <button type="button" class="ghost" data-held="${esc(h.id)}" data-act="rewrite">不用那些资料重写</button></div><p class="error" role="alert"></p>`);
  return `<li class="msg proposal"><div class="content"><div class="proposal-card held-card">${head}${body}</div></div></li>`;
}

function bindHeld(root, after) {
  root.querySelectorAll("[data-held]").forEach((b) => b.addEventListener("click", async () => {
    const card = b.closest(".held-card");
    card.querySelectorAll("button").forEach((x) => { x.disabled = true; });
    try { await api(`/api/held/${b.dataset.held}`, { method: "POST", body: { action: b.dataset.act } }); await (after || reload)(); }
    catch (err) { $(".error", card).textContent = err.message; card.querySelectorAll("button").forEach((x) => { x.disabled = false; }); }
  }));
}

function bindDrafts(root) {
  const act = (sel, path, body) => root.querySelectorAll(`[${sel}]`).forEach((b) => b.addEventListener("click", async () => {
    const card = b.closest(".draft-card");
    card.querySelectorAll("button").forEach((x) => { x.disabled = true; });
    try { await api(path(b.getAttribute(sel)), { method: "POST", body: body(card) }); await reload(); }
    catch (err) { $(".error", card).textContent = err.message; card.querySelectorAll("button").forEach((x) => { x.disabled = false; }); }
  }));
  act("data-dsend", (id) => `/api/drafts/${id}/send`, (card) => ({ text: $(".draft-text", card).value }));
  act("data-ddiscard", (id) => `/api/drafts/${id}/discard`, () => ({}));
}

// 消息从哪来：助理起草的（“X 起草”）、在 IM 里发的（“来自 企业微信”）、插件代发的（插件名）
function viaPill(via) {
  if (via.endsWith(" 起草")) return `<span class="pill plugin" title="助理起草、确认后以本人的名义发出">${esc(via)}</span>`;
  if (via.startsWith("来自")) return `<span class="pill plugin" title="本人在 ${esc(via.slice(2))} 里和助理说的">${esc(via)}</span>`;
  return `<span class="pill plugin" title="经插件「${esc(via)}」发出：触发或插件页面里确认后发送">经 ${esc(via)}</span>`;
}

// ---------- IM：在 IM 里和自己的助理单聊。只认你绑定的那个身份（不变量 25） ----------
const IM_STATUS = { online: "在线", connecting: "连接中", auth_failed: "凭证不对", kicked: "在别处连上了，这里已断开",
  error: "出错了", stopped: "已停用" };

async function loadIm() {
  try { S.im = await api("/api/me/im"); } catch { return; }
  if (S.view === "chats" && S.conv?.is_home) renderMembers();
}

function imFieldsHtml(d) {
  return (d?.fields || []).map((f) => `<label>${esc(f.label)}<input name="${esc(f.key)}" maxlength="2000"
      ${f.secret ? 'type="password" autocomplete="new-password"' : 'autocomplete="off"'} ${f.required ? "required" : ""}></label>
      ${f.help ? `<span class="hint">${esc(f.help)}</span>` : ""}`).join("");
}

function imHtml() {
  if (!S.im) { loadIm(); return '<p class="hint">加载中…</p>'; }
  const code = S.imCode ? `<div class="im-code" role="status">在「${esc(S.imCode.title)}」里给机器人发这串字：<code>${esc(S.imCode.code)}</code>
      <span class="s">10 分钟内有效，只显示这一次；发过去就绑定好了。</span></div>` : "";
  const li = (c) => {
    const b = c.binding, stuck = ["kicked", "auth_failed", "error", "stopped"].includes(c.status);
    return `<li><span class="m-body"><span class="n">${esc(c.title)}${c.shared ? ' <span class="tag">大家共用</span>' : ""}</span>
      <span class="s">${esc(IM_STATUS[c.status] || c.status)}${c.error ? ` · ${esc(c.error)}` : ""} · ${b ? "已绑定" : "还没绑定"}${b?.error ? ` · 推送没成功：${esc(b.error)}` : ""}</span></span>
      <span class="im-actions">${b
        ? `<label class="switch" title="定时、早报、等你处理的事也推到这里"><input type="checkbox" data-im-push="${esc(b.id)}" ${b.push ? "checked" : ""}> 主动推送</label>
           <button type="button" class="ghost sm" data-im-unbind="${esc(b.id)}">解除绑定</button>`
        : `<button type="button" class="sm" data-im-code="${esc(c.id)}" data-im-title="${esc(c.driver_title)}">拿绑定码</button>`}
        ${!c.shared && stuck ? `<button type="button" class="ghost sm" data-im-reconnect="${esc(c.id)}">重新连接</button>` : ""}
        ${!c.shared ? `<button type="button" class="ghost sm" data-im-del="${esc(c.id)}">删除</button>` : ""}</span></li>`;
  };
  const rows = [...S.im.personal, ...S.im.shared];
  const kinds = S.im.drivers.filter((d) => !S.im.personal.some((c) => c.kind === d.kind));
  const form = kinds.length ? `<details class="im-add"><summary>接上我自己的机器人</summary>
      <form class="im-form"><label>IM<select name="kind">${kinds.map((d) => `<option value="${esc(d.kind)}">${esc(d.title)}</option>`).join("")}</select></label>
      <div class="im-fields">${imFieldsHtml(kinds[0])}</div><button type="submit">接上</button></form></details>` : "";
  return `${code}<ul class="member-list im-list">${rows.map(li).join("") || '<li class="empty">还没有可以用的机器人</li>'}</ul>${form}`;
}

function bindIm(box) {
  const err = (e) => { $(".im-error", box).textContent = e.message; };
  const run = async (fn) => { try { await fn(); await loadIm(); } catch (e) { err(e); } };
  const showCode = (r, title) => { S.imCode = { code: r.code, title }; };
  box.querySelectorAll("[data-im-code]").forEach((b) => b.addEventListener("click", () => run(async () => {
    showCode(await api(`/api/me/im/${b.dataset.imCode}/code`, { method: "POST" }), b.dataset.imTitle);
  })));
  box.querySelectorAll("[data-im-push]").forEach((cb) => cb.addEventListener("change", () => run(() =>
    api(`/api/me/im-bindings/${cb.dataset.imPush}`, { method: "PATCH", body: { push: cb.checked } }))));
  box.querySelectorAll("[data-im-unbind]").forEach((b) => b.addEventListener("click", () => {
    if (confirm("解除绑定？之后在 IM 里说的话不再交给助理。")) run(() => api(`/api/me/im-bindings/${b.dataset.imUnbind}`, { method: "DELETE" }));
  }));
  box.querySelectorAll("[data-im-reconnect]").forEach((b) => b.addEventListener("click", () => run(() =>
    api(`/api/me/im/${b.dataset.imReconnect}/reconnect`, { method: "POST" }))));
  box.querySelectorAll("[data-im-del]").forEach((b) => b.addEventListener("click", () => {
    if (confirm("删除这个机器人？保存的密钥和绑定一起删掉。")) run(() => api(`/api/me/im/${b.dataset.imDel}`, { method: "DELETE" }));
  }));
  const form = $(".im-form", box);
  if (!form) return;
  const kind = form.elements.kind;
  kind.addEventListener("change", () => { $(".im-fields", form).innerHTML = imFieldsHtml(S.im.drivers.find((d) => d.kind === kind.value)); });
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const d = S.im.drivers.find((x) => x.kind === kind.value);
    const values = Object.fromEntries(d.fields.map((f) => [f.key, form.elements[f.key].value]));
    run(async () => { showCode(await api("/api/me/im", { method: "POST", body: { kind: d.kind, values } }), d.title); });
  });
}

// ---------- 定时：只属于你，唤醒你自己的助理；在助理对话里说一句就能建 ----------
async function loadSchedules() {
  try { S.schedules = await api("/api/schedules"); } catch { return; }
  if (S.view === "chats" && S.conv?.is_home) renderMembers();
}

const SCHED_STATUS = { done: "已完成", nothing_new: "没有新情况", error: "出错", failed: "没送达", skipped: "跳过（上一次还在跑）",
  missed: "错过", delivered: "进行中", pending: "等待", stopped: "被终止" };
const SCHED_PAUSED = { user: "已停用", failures: "连续失败，已停用", conversation_gone: "推送会话不在了", ended: "已结束" };
const schedTime = (ts, tz) => {
  try { return new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", weekday: "short", hour: "2-digit", minute: "2-digit",
    ...(tz ? { timeZone: tz } : {}) }).format(new Date(ts * 1000)); } catch { return new Date(ts * 1000).toLocaleString(); }
};

function schedulesHtml() {
  if (!S.schedules) { loadSchedules(); return '<li class="empty">加载中…</li>'; }
  return S.schedules.map((x) => {
    const state = x.enabled ? (x.next_run_at ? `下次 ${schedTime(x.next_run_at, x.tz)}` : "") : (SCHED_PAUSED[x.paused_reason] || "已停用");
    const last = x.last_run ? ` · 上次${SCHED_STATUS[x.last_run.status] ? `：${SCHED_STATUS[x.last_run.status]}` : ""}` : "";
    const where = x.conversation?.missing ? " · 推送会话不在了" : x.conversation?.primary || !x.conversation_id ? "" : ` · 在「${esc(x.conversation.title)}」`;
    return `<li><span class="m-body"><span class="n">${esc(x.title)}</span>
      <span class="s">${esc(x.when)} · ${esc(x.by)}${x.agent_id !== S.me?.assistant_id ? ` · 唤醒 ${esc(x.agent_name)}` : ""}${where}</span>
      <span class="s">${esc(state)}${last}${x.error ? ` · ${esc(x.error)}` : ""}</span></span>
      <label class="switch"><input type="checkbox" data-sched="${esc(x.id)}" ${x.enabled ? "checked" : ""}> 启用</label>
      ${x.wake ? "" : `<button type="button" class="ghost icon sm" data-sched-edit="${esc(x.id)}" aria-label="修改定时 ${esc(x.title)}" title="修改">${ICON.edit}</button>`}
      <button type="button" class="ghost icon sm del" data-sched-del="${esc(x.id)}" aria-label="删除定时 ${esc(x.title)}" title="删除">${ICON.trash}</button></li>`;
  }).join("") || '<li class="empty">还没有定时</li>';
}

function bindSchedules(box) {
  const err = (e) => { $(".sched-error", box).textContent = e.message; };
  box.querySelectorAll("[data-sched]").forEach((cb) => cb.addEventListener("change", async () => {
    try { await api(`/api/schedules/${cb.dataset.sched}`, { method: "PATCH", body: { enabled: cb.checked } }); await loadSchedules(); }
    catch (e) { cb.checked = !cb.checked; err(e); }
  }));
  box.querySelectorAll("[data-sched-del]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("删除这个定时？删了就不会再到点。")) return;
    try { await api(`/api/schedules/${b.dataset.schedDel}`, { method: "DELETE" }); await loadSchedules(); } catch (e) { err(e); }
  }));
  $("[data-sched-new]", box)?.addEventListener("click", () => editSchedule(null));
  box.querySelectorAll("[data-sched-edit]").forEach((b) => b.addEventListener("click", () =>
    editSchedule(S.schedules?.find((x) => x.id === b.dataset.schedEdit) || null)));
}

// 定时的时间：表单里的几种常见写法 ↔ 五段 cron
const SCHED_KINDS = [["daily", "每天"], ["weekdays", "工作日"], ["weekly", "每周"], ["monthly", "每月"], ["hourly", "每小时"],
  ["minutes", "每隔几分钟"], ["once", "一次"], ["cron", "自己组合"]];
function cronFromForm(f) {
  const [h, m] = (f.sched_time.value || "09:00").split(":").map((x) => Number(x));
  switch (f.sched_kind.value) {
    case "daily": return `${m} ${h} * * *`;
    case "weekdays": return `${m} ${h} * * 1-5`;
    case "weekly": return `${m} ${h} * * ${f.sched_dow.value}`;
    case "monthly": return `${m} ${h} ${f.sched_dom.value || 1} * *`;
    case "hourly": return `${f.sched_minute.value || 0} * * * *`;
    case "minutes": { const n = Math.max(1, Number(f.sched_every.value) || 1); return n === 1 ? "* * * * *" : `*/${n} * * * *`; }
    case "cron": return cronFromBuilder(f);
    default: return "";
  }
}
function formFromCron(cron) {
  const p = (cron || "").split(" "), num = (x) => /^\d+$/.test(x);
  const time = num(p[0]) && num(p[1]) ? `${p[1].padStart(2, "0")}:${p[0].padStart(2, "0")}` : "09:00";
  if (p.length !== 5) return { kind: "daily", time };
  if (num(p[0]) && num(p[1]) && p[3] === "*") {
    if (p[2] === "*" && p[4] === "*") return { kind: "daily", time };
    if (p[2] === "*" && p[4] === "1-5") return { kind: "weekdays", time };
    if (p[2] === "*" && /^[0-7]$/.test(p[4])) return { kind: "weekly", time, dow: p[4] === "7" ? "0" : p[4] };
    if (num(p[2]) && p[4] === "*") return { kind: "monthly", time, dom: p[2] };
  }
  if (p[1] === "*" && p[2] === "*" && p[3] === "*" && p[4] === "*") {
    if (num(p[0])) return { kind: "hourly", time, minute: p[0] };
    if (p[0] === "*") return { kind: "minutes", time, every: "1" };
    if (/^\*\/\d+$/.test(p[0])) return { kind: "minutes", time, every: p[0].slice(2) };
  }
  return { kind: "cron", time, cron };
}
// “自己组合”：cron 的五段各一行，每行先选怎么写（文字），再填数字；不让人直接写 * , - / 这些符号
const WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
// modes：每种写法在这一段里怎么说（下拉里的文字）
const CRON_FIELDS = [
  { key: "min", lo: 0, hi: 59, label: "分钟", at: ["第", "分"], unit: "分", stepUnit: "分钟",
    modes: { every: "每分钟", at: "只在某一分", range: "从…分到…分", step: "每隔几分钟", rstep: "从…分到…分，每隔几分钟", list: "只在这几分" } },
  { key: "hour", lo: 0, hi: 23, label: "小时", at: ["", "点"], unit: "点", stepUnit: "小时",
    modes: { every: "每小时", at: "只在某个点", range: "从…点到…点", step: "每隔几小时", rstep: "从…点到…点，每隔几小时", list: "只在这几个点" } },
  { key: "dom", lo: 1, hi: 31, label: "日期", at: ["", "号"], unit: "号", stepUnit: "天",
    modes: { every: "每天", at: "只在某一号", range: "从…号到…号", step: "每隔几天", rstep: "从…号到…号，每隔几天", list: "只在这几号" } },
  { key: "mon", lo: 1, hi: 12, label: "月份", at: ["", "月"], unit: "月", stepUnit: "个月",
    modes: { every: "每个月", at: "只在某个月", range: "从…月到…月", step: "每隔几个月", rstep: "从…月到…月，每隔几个月", list: "只在这几个月" } },
  { key: "dow", lo: 0, hi: 6, label: "星期", names: WEEKDAYS,
    modes: { every: "不限星期", at: "只在某一天", range: "从周…到周…", list: "只在这几天" } },
];
const CRON_MODES = ["every", "at", "range", "step", "rstep", "list"];
function cronPart(tok, fd) {  // 一段 → {mode, a, b, n, list}
  const v = (x) => { const k = Number(x); return fd.key === "dow" && k === 7 ? 0 : k; };
  let m;
  if (tok === "*") return { mode: "every" };
  if ((m = /^\*\/(\d+)$/.exec(tok))) return { mode: "step", n: +m[1] };
  if ((m = /^(\d+)-(\d+)\/(\d+)$/.exec(tok))) return { mode: "rstep", a: v(m[1]), b: v(m[2]), n: +m[3] };
  if ((m = /^(\d+)-(\d+)$/.exec(tok))) return { mode: "range", a: v(m[1]), b: v(m[2]) };
  if (/^\d+$/.test(tok)) return { mode: "at", a: v(tok) };
  if (/^\d+(,\d+)+$/.test(tok)) return { mode: "list", list: tok.split(",").map(v) };
  return null;
}
function cronBuilderHtml(cron) {
  const toks = (cron || "").trim().split(/\s+/);
  let parts = toks.length === 5 ? CRON_FIELDS.map((fd, i) => cronPart(toks[i], fd)) : null;
  if (cron && (!parts || parts.some((p) => !p)))  // 组合不出来的旧写法：原样留着，不悄悄改掉
    return `<div class="cron-builder" data-for="cron"><div class="cron-row"><span class="cron-label">原写法</span>
      <input name="cron_raw" value="${esc(cron)}" aria-label="原来的时间写法" class="cron-list"></div></div>`;
  if (!parts || parts.some((p) => !p)) parts = [{ mode: "at", a: 0 }, { mode: "at", a: 9 }, { mode: "every" }, { mode: "every" }, { mode: "range", a: 1, b: 5 }];
  const sel = (fd, name, val, aria) => fd.names
    ? `<select name="${name}" aria-label="${aria}">${fd.names.map((t, i) => `<option value="${i}" ${i === val ? "selected" : ""}>${t}</option>`).join("")}</select>`
    : `<input name="${name}" type="number" min="${fd.lo}" max="${fd.hi}" value="${esc(String(val ?? fd.lo))}" aria-label="${aria}">`;
  const rows = CRON_FIELDS.map((fd, i) => {
    const p = parts[i], k = `cron_${fd.key}`, u = fd.unit || "";
    const modes = CRON_MODES.filter((m) => fd.modes[m])
      .map((m) => `<option value="${m}" ${m === p.mode ? "selected" : ""}>${fd.modes[m]}</option>`).join("");
    const n = `<input name="${k}_n" type="number" min="1" max="${fd.hi}" value="${esc(String(p.n || 2))}" aria-label="每隔几个">`;
    const list = fd.names
      ? fd.names.map((t, j) => `<label class="cron-day"><input type="checkbox" name="${k}_list" value="${j}" ${(p.list || []).includes(j) ? "checked" : ""}> ${t}</label>`).join("")
      : `<input name="${k}_list" value="${esc((p.list || []).join("、"))}" placeholder="比如 1、15" aria-label="哪几个，用顿号或逗号隔开" class="cron-list">`;
    return `<div class="cron-row" data-field="${fd.key}"><span class="cron-label">${fd.label}</span>
      <select name="${k}_mode" aria-label="${fd.label}怎么定">${modes}</select>
      <span data-m="at">${fd.at ? fd.at[0] : ""} ${sel(fd, `${k}_a`, p.a, "哪一个")} ${fd.at ? fd.at[1] : ""}</span>
      <span data-m="range rstep">从 ${sel(fd, `${k}_from`, p.mode === "range" || p.mode === "rstep" ? p.a : fd.lo, "从")} ${u} 到 ${sel(fd, `${k}_to`, p.mode === "range" || p.mode === "rstep" ? p.b : fd.hi, "到")} ${u}</span>
      <span data-m="step rstep">每隔 ${n} ${fd.stepUnit || ""}</span>
      <span data-m="list">${list}</span></div>`;
  }).join("");
  return `<div class="cron-builder" data-for="cron">${rows}
    <p class="muted small">日期和星期都限定了时，满足其中一个就执行。</p></div>`;
}
function syncCronBuilder(f) {
  f.querySelectorAll(".cron-row").forEach((row) => {
    const mode = row.querySelector("select[name$=_mode]")?.value;
    if (!mode) return;
    row.querySelectorAll("[data-m]").forEach((el) => { el.hidden = !el.dataset.m.split(" ").includes(mode); });
  });
}
// 星期的范围到周日为止（周五到周日）：周日写 7，写成 0 就成了“5-0”，cron 不认
const cronTo = (fd, g) => (fd.key === "dow" && g("to") === "0" && g("from") !== "0" ? "7" : g("to"));
function cronFromBuilder(f) {
  if (f.elements.cron_raw) return f.elements.cron_raw.value.trim();
  return CRON_FIELDS.map((fd) => {
    const k = `cron_${fd.key}`, g = (x) => f.elements[`${k}_${x}`]?.value ?? "";
    switch (g("mode")) {
      case "at": return g("a");
      case "range": return `${g("from")}-${cronTo(fd, g)}`;
      case "step": return `*/${g("n")}`;
      case "rstep": return `${g("from")}-${cronTo(fd, g)}/${g("n")}`;
      case "list": {
        const vals = fd.names ? [...f.querySelectorAll(`[name=${k}_list]:checked`)].map((c) => c.value)
          : g("list").split(/[\s,，、]+/).filter(Boolean);
        // 没填或填了不是数字：不悄悄当成“每…”，让预览与保存报出来
        if (!vals.length || vals.some((v) => !/^\d+$/.test(v))) throw new Error(`${fd.label}选了“${fd.modes.list}”，要填几个数字（比如 1、15）`);
        return [...new Set(vals.map(Number))].sort((a, b) => a - b).join(",");
      }
      default: return "*";
    }
  }).join(" ");
}
// 一次性的到点时间、结束时间按表单里选的时区填（空 = 浏览器本地）：墙上时间 ↔ 时间戳
const tzShift = (ms, tz) => {  // 那个时区比 UTC 快多少毫秒；时区不认识就按浏览器本地
  try {
    const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23", year: "numeric", month: "2-digit",
      day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }).formatToParts(new Date(ms)).map((x) => [x.type, x.value]));
    return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - Math.floor(ms / 1000) * 1000;
  } catch { return -new Date(ms).getTimezoneOffset() * 60000; }
};
const localInput = (ts, tz) => {
  const ms = ts * 1000, shift = tz ? tzShift(ms, tz) : -new Date(ms).getTimezoneOffset() * 60000;
  return new Date(ms + shift).toISOString().slice(0, 16);
};
const inputTs = (v, tz) => {
  if (!v) return null;
  if (!tz) return new Date(v).getTime() / 1000;
  const [d, t] = v.split("T"), [Y, M, D] = d.split("-").map(Number), [h, m] = t.split(":").map(Number);
  const wall = Date.UTC(Y, M - 1, D, h, m);
  const first = wall - tzShift(wall, tz);
  return (wall - tzShift(first, tz)) / 1000;  // 再算一次：跨夏令时切换的那天偏移会变
};
const sameMinute = (a, b) => a != null && b != null && Math.floor(a / 60) === Math.floor(b / 60);

// 时区的候选：这个定时现在的、你的、这台电脑的放最前（同一个只列一次，标出是谁的），其余是浏览器认得的全部 IANA 时区。
// 输入框可以自由填，服务器认得的 IANA 名都行（后端带 tzdata）。
const tzOptions = (current, browserTz) => {
  const tags = new Map();
  const tag = (z, t) => { if (z) tags.set(z, [...(tags.get(z) || []), t]); };
  tag(current, "现在用的"); tag(S.me?.tz, "你的时区"); tag(browserTz, "这台电脑的时区");
  let all = [];
  try { all = Intl.supportedValuesOf("timeZone"); } catch { /* 老浏览器：只给常用的 */ }
  const zones = [...new Set([...tags.keys(), "Asia/Shanghai", "UTC", ...all])];
  return zones.map((z) => `<option value="${esc(z)}"${tags.has(z) ? ` label="${esc(tags.get(z).join("、"))}"` : ""}>`).join("");
};

// 新建 / 修改定时任务的表单（docs/scheduled-tasks.md 9.1）：“定时任务”页、助理与定时、项目页都用这一个。
// preset：新建时预先填好的（scope、project_id、agent_id、title、instruction、cron）
const editSchedule = (x) => editRoutine(x, { scope: "personal" });
async function editRoutine(x, preset = {}) {
  let dlg = $("#sched-edit");
  if (!dlg) { dlg = Object.assign(document.createElement("dialog"), { id: "sched-edit", className: "preview confirm-card sched-dlg" }); document.body.append(dlg); }
  const browserTz = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  const mine = (S.snap?.agents || []).filter((a) => a.owner_id === S.me?.id);
  const cron0 = x ? x.cron : preset.cron || "";
  const init = x ? (x.cron ? formFromCron(x.cron) : { kind: "once", time: "09:00" }) : cron0 ? formFromCron(cron0) : { kind: "weekdays", time: "09:00" };
  const opt = (v, t, on) => `<option value="${esc(v)}" ${on ? "selected" : ""}>${esc(t)}</option>`;
  const projects = S.snap?.projects || [];
  const scope0 = x ? x.scope : preset.scope || (preset.project_id ? "project" : "personal");
  const pid0 = x?.project_id || preset.project_id || projects[0]?.id || "";
  const people = {};  // 项目 id → {用户 id: 邮箱}：推送人的选项（项目详情里有）
  const loadPeople = async (pid) => {
    if (!pid || people[pid]) return;
    try { people[pid] = (await api(`/api/projects/${pid}`)).participant_emails || {}; } catch { people[pid] = {}; }
  };
  await loadPeople(scope0 === "project" ? pid0 : "");
  dlg.innerHTML = `<form method="dialog" class="preview-card sched-form" aria-labelledby="se-title">
    <h2 id="se-title">${x ? `修改定时「${esc(x.title)}」` : "新建定时任务"}</h2>
    ${x ? `<p class="muted small">${x.scope === "project" ? `项目「${esc(x.project_name || "")}」的定时` : "个人定时"}</p>` : `<div class="field"><span class="field-label">范围</span>
      <div class="seg" role="radiogroup" aria-label="范围">
        <label><input type="radio" name="sched_scope" value="personal" ${scope0 !== "project" ? "checked" : ""}> 个人</label>
        <label><input type="radio" name="sched_scope" value="project" ${scope0 === "project" ? "checked" : ""} ${projects.length ? "" : "disabled"}> 项目</label></div>
      <select name="sched_project" aria-label="哪个项目" data-scope="project">${projects.map((g) => opt(g.id, g.name, g.id === pid0)).join("")}</select></div>`}
    <div class="field"><label for="se-title-in">名字</label><input id="se-title-in" name="sched_title" maxlength="60" required value="${esc(x?.title || preset.title || "")}" placeholder="周报"></div>
    <div class="field"><label for="se-instr">到点时让它做什么</label><textarea id="se-instr" name="sched_instruction" rows="3" maxlength="2000" required
      placeholder="整理这周的进展，按项目列出">${esc(x?.instruction || preset.instruction || "")}</textarea></div>
    <div class="field"><label for="se-kind">什么时候</label><div class="sched-when">
      <select id="se-kind" name="sched_kind">${SCHED_KINDS.map(([v, t]) => opt(v, t, v === init.kind)).join("")}</select>
      <select name="sched_dow" aria-label="周几" data-for="weekly">${[1, 2, 3, 4, 5, 6, 0].map((d) => opt(d, `周${"日一二三四五六"[d]}`, String(d) === (init.dow || "1"))).join("")}</select>
      <span class="sched-unit" data-for="monthly"><input name="sched_dom" type="number" min="1" max="31" value="${esc(init.dom || "1")}" aria-label="几号"> 号</span>
      <input name="sched_time" type="time" value="${esc(init.time)}" aria-label="几点" data-for="daily weekdays weekly monthly">
      <span class="sched-unit" data-for="hourly"><input name="sched_minute" type="number" min="0" max="59" value="${esc(init.minute || "0")}" aria-label="第几分"> 分</span>
      <span class="sched-unit" data-for="minutes"><input name="sched_every" type="number" min="1" max="1440" value="${esc(init.every || "30")}" aria-label="每隔几分钟"> 分钟</span>
      <input name="sched_at" type="datetime-local" value="${x?.at ? localInput(x.at, x.tz) : ""}" aria-label="到点时间（按下面的时区）" data-for="once">
    </div>${cronBuilderHtml(init.cron || "")}</div>
    <div class="field"><label for="se-tz">时区</label><input id="se-tz" name="sched_tz" list="se-tzs" value="${esc(x ? x.tz : S.me?.tz || browserTz)}" placeholder="空 = 服务器时间">
      <datalist id="se-tzs">${tzOptions(x?.tz, browserTz)}</datalist></div>
    <p class="muted small sched-preview" aria-live="polite"></p>
    <div class="field"><label for="se-end">结束时间（可空，按上面的时区）</label><input id="se-end" name="sched_end" type="datetime-local" value="${x?.end_at ? localInput(x.end_at, x.tz) : ""}"></div>
    <div class="field" data-scope="personal"><label for="se-agent">叫谁做</label><select id="se-agent" name="sched_agent">${mine.map((a) => opt(a.id, a.id === S.me?.assistant_id ? `${a.name}（你的助理）` : a.name,
      a.id === (x?.scope !== "project" && x?.agent_id || preset.agent_id || S.me?.assistant_id))).join("")}</select></div>
    <div class="field" data-scope="project"><label for="se-exec">叫谁做</label><select id="se-exec" name="sched_exec"></select>
      <p class="muted small se-exec-hint"></p></div>
    <div class="field" data-scope="project"><span class="field-label">推送给谁</span>
      <div class="seg" role="radiogroup" aria-label="推送给谁">
        <label><input type="radio" name="sched_to" value="all" ${!x || x.recipients == null ? "checked" : ""}> 全体参与者</label>
        <label><input type="radio" name="sched_to" value="some" ${x && x.recipients != null ? "checked" : ""}> 指定的人</label></div>
      <div class="se-people checks"></div>
      <p class="muted small">只有推送人看得到结果所在的会话、收到提醒；推送人和主持人能改、停、删这个定时。</p></div>
    <div class="field"><label for="se-conv">结果放在哪</label><select id="se-conv" name="sched_conv"></select></div>
    <p class="error" role="alert"></p>
    <div class="actions"><button type="button" class="ghost" data-cancel>取消</button><button type="submit" value="ok">${x ? "保存" : "新建"}</button></div></form>`;
  const f = $("form", dlg);
  $("[data-cancel]", f).addEventListener("click", () => dlg.close());
  const scope = () => x ? x.scope : (f.querySelector("[name=sched_scope]:checked")?.value || "personal");
  const pid = () => x ? x.project_id : f.sched_project?.value || "";
  const fillProject = () => {  // 执行者、推送人、推送会话的选项跟着项目走
    const g = proj(pid()), ppl = people[pid()] || {};
    const execNow = x?.scope === "project" ? (x.agent_id ? `a:${x.agent_id}` : `r:${x.role}`) : preset.agent_id ? `a:${preset.agent_id}` : "";
    const members = (g?.member_ids || []).map(agent).filter(Boolean);
    const roles = Object.entries(g?.roles || {});
    const first = execNow || (members.some((a) => a.id === S.me?.assistant_id) ? `a:${S.me.assistant_id}` : members[0] ? `a:${members[0].id}` : "");
    f.sched_exec.innerHTML = `<optgroup label="成员">${members.map((a) => opt(`a:${a.id}`, a.mine ? a.name : `${a.name}（${a.owner_email || "别人"} 的）`, `a:${a.id}` === first)).join("")}</optgroup>
      ${roles.length ? `<optgroup label="角色（到点叫角色当时的成员）">${roles.map(([k, r]) => opt(`r:${k}`, `${r.name || k} · ${(r.members || []).filter((m) => g.member_ids.includes(m)).length} 个`, `r:${k}` === first)).join("")}</optgroup>` : ""}`;
    const chosen = new Set(x?.scope === "project" && x.recipients ? x.recipients : [S.me?.id]);
    $(".se-people", f).innerHTML = Object.entries(ppl).map(([u, e]) => `<label class="check"><input type="checkbox" name="sched_people" value="${esc(u)}" ${chosen.has(u) ? "checked" : ""}>${esc(u === S.me?.id ? `${e}（你）` : e)}</label>`).join("")
      || '<span class="muted small">加载中…</span>';
    const sessions = (S.snap?.conversations || []).filter((c) => c.kind === "session" && c.project_id === pid() && !c.archived && c.owner_id === S.me?.id);
    const keep = x?.scope === "project" ? opt("keep", x.conversation?.missing ? "照旧（推送会话不在了，要换一个）" : `照旧：${x.conversation?.kind === "project" ? "项目群聊" : `「${x.conversation?.title || ""}」`}`, true) : "";
    f.sched_conv.innerHTML = `${keep}${opt("new", "新开一个定时会话（只有推送人看得到）", !x)}${opt("chat", "项目群聊（项目里的人都看得到）", false)}
      ${sessions.map((c) => opt(c.id, `我的项目会话「${c.title}」（只推给我时能选）`, false)).join("")}`;
    syncExec();
  };
  const syncExec = () => {
    const v = f.sched_exec?.value || "", g = proj(pid());
    const hint = $(".se-exec-hint", f);
    if (v.startsWith("r:")) {
      const r = g?.roles?.[v.slice(2)] || {}, ms = (r.members || []).filter((m) => g.member_ids.includes(m));
      hint.textContent = ms.length ? `现在是 ${ms.map(aname).join("、")}：每次叫 ${ms.length} 个 Agent，各跑各的` : "这个角色现在没有成员：到点会记为失败";
    } else {
      const a = agent(v.slice(2));
      hint.textContent = a && !a.mine ? `${a.owner_email || "别人"} 的 Agent：以它的所有者的名义、用所有者的资源运行，所有者看得到、停得了` : "";
    }
  };
  const fillPersonal = () => {
    const keepText = x?.scope !== "project" && x ? (x.conversation?.primary || !x.conversation_id ? "照旧：和它的私聊主会话" : `照旧：「${x.conversation?.title || "原来的会话"}」`) : "";
    f.sched_conv.innerHTML = `${keepText ? opt("keep", keepText, true) : ""}${opt("new", "新开一个会话", !x)}${opt("main", "和它的私聊主会话", false)}`;
  };
  const sync = async () => {
    f.querySelectorAll("[data-for]").forEach((el) => { el.hidden = !el.dataset.for.split(" ").includes(f.sched_kind.value); });
    syncCronBuilder(f);
    const sc = scope();
    f.querySelectorAll("[data-scope]").forEach((el) => { el.hidden = el.dataset.scope !== sc; });
    if (sc === "project") {
      $(".se-people", f).hidden = f.querySelector("[name=sched_to]:checked")?.value !== "some";
      if (f._pid !== pid()) { f._pid = pid(); await loadPeople(pid()); fillProject(); }
    } else if (f._pid !== "") { f._pid = ""; fillPersonal(); }
  };
  let seq = 0;
  const preview = async () => {
    const box = $(".sched-preview", f), tz = f.sched_tz.value.trim(), my = ++seq;
    let cron;
    try { cron = cronFromForm(f); } catch (e) { box.textContent = e.message; return; }
    if (f.sched_kind.value === "once" || !cron) { box.textContent = ""; return; }
    try {
      const next = await api(`/api/routines/preview?cron=${encodeURIComponent(cron)}&tz=${encodeURIComponent(tz)}`);
      if (my === seq) box.textContent = next.length ? `接下来 3 次：${next.map((t) => schedTime(t, tz)).join("；")}` : "这个时间永远不会到点";
    } catch (e) { if (my === seq) box.textContent = e.message; }
  };
  f._pid = null;
  await sync(); preview();
  f.addEventListener("change", async (e) => {
    if (e.target.name === "sched_exec") { syncExec(); return; }
    await sync(); preview();
  });
  f.addEventListener("input", (e) => { if (e.target.closest(".cron-builder") || e.target.name === "sched_tz") preview(); });
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    const once = f.sched_kind.value === "once", tz = f.sched_tz.value.trim(), sc = scope();
    const at = once ? inputTs(f.sched_at.value, tz) : null;
    let endAt = inputTs(f.sched_end.value, tz);
    if (x && tz === x.tz && sameMinute(endAt, x.end_at)) endAt = x.end_at;  // 表单只到分钟：没动就原样留着
    let cron;
    try { cron = once ? "" : cronFromForm(f); } catch (e2) { $(".error", f).textContent = e2.message; return; }
    const body = { title: f.sched_title.value.trim(), instruction: f.sched_instruction.value.trim(), tz, end_at: endAt,
      conversation: f.sched_conv.value, ...(once ? { at } : { cron }) };
    if (once && !at) { $(".error", f).textContent = "选一个到点时间"; return; }
    if (sc === "project") {
      const v = f.sched_exec.value;
      if (!v) { $(".error", f).textContent = "选一个执行的成员或角色"; return; }
      if (!x || v !== (x.agent_id ? `a:${x.agent_id}` : `r:${x.role}`)) Object.assign(body, v.startsWith("r:") ? { role: v.slice(2), agent_id: "" } : { agent_id: v.slice(2), role: "" });
      const some = f.querySelector("[name=sched_to]:checked")?.value === "some";
      const picked = [...f.querySelectorAll("[name=sched_people]:checked")].map((el) => el.value);
      if (some && !picked.length) { $(".error", f).textContent = "至少选一个推送人"; return; }
      body.recipients = some ? picked : "all";
      if (!x) body.project_id = pid();
    } else body.agent_id = f.sched_agent.value || null;
    if (x && body.conversation === "keep") delete body.conversation;
    if (x && x.cron && body.cron === x.cron) delete body.cron;
    if (x && !x.cron && once && tz === x.tz && sameMinute(at, x.at)) delete body.at;
    try {
      const v = await api(x ? `/api/routines/${x.id}` : "/api/routines", { method: x ? "PATCH" : "POST", body });
      dlg.close("ok");
      if (!x && S.view === "routines") S.routineSel = v.id;
      await Promise.all([loadSchedules(), loadRoutines()]);
    } catch (err) { $(".error", f).textContent = err.message; }
  });
  dlg.showModal();
  f.sched_title.focus();
}

// ---------- 侧栏的“定时任务”（docs/scheduled-tasks.md 9.1）：我的个人定时与我参与的项目的定时 ----------
const ROUTINE_FILTERS = [["", "全部"], ["mine", "我的（个人）"], ["inbox", "推送给我的"], ["my_agents", "唤醒我的 Agent 的"], ["paused", "已暂停"]];
const ROUTINE_PAUSED = { ...SCHED_PAUSED, agent_gone: "执行的 Agent 不在项目里了", role_gone: "执行的角色被删了",
  no_recipients: "推送人都不在项目里了", agent_paused: "执行 Agent 的所有者暂停了它" };
const ROUTINE_FIX = { agent_gone: "换执行者", role_gone: "换执行者", agent_paused: "换执行者", no_recipients: "选推送人", conversation_gone: "选会话" };
const ROUTINE_EXAMPLES = [
  { title: "各项目进展", instruction: "汇总我参与的各项目里进行中的任务、等我处理的事和新动态，按项目列出。没有新情况就只回一句“没有新情况”。", cron: "0 9 * * 1-5", scope: "personal" },
  { title: "周报", instruction: "整理这个项目上周的进展：完成了什么、卡在哪里、这周要做什么，写成一份周报。", cron: "0 9 * * 1", scope: "project" },
];
const viewerTz = () => S.me?.tz || Intl.DateTimeFormat().resolvedOptions().timeZone || "";

async function loadRoutines() {
  const f = S.routineFilter ||= { filter: "", project: "" };
  const q = new URLSearchParams({ filter: f.filter, project_id: f.project });
  try { S.routines = await api(`/api/routines?${q}`); } catch (e) { S.routines = { error: e.message }; }
  if (S.view === "routines") renderRoutinesView();
}

function routineWho(x) {
  if (x.scope !== "project") return esc(x.agent_name || "");
  if (x.agent_id) return esc(x.agent_name || aname(x.agent_id));
  const n = (x.executors || []).filter((e) => e.participating).length;
  return `「${esc(x.role_name || x.role)}」（${n} 个 Agent）`;
}
// 执行的是一个 Agent 还是一个角色（项目定时可以交给角色，每次叫这个角色的几个成员）
const routineWhoLabel = (x) => (x.scope === "project" && !x.agent_id ? "执行角色" : "执行 Agent");
function routineTo(x) {
  if (x.scope !== "project") return "你";
  return x.recipients_view === "all" ? "全体参与者" : (x.recipients_view || []).map((e) => esc(e === S.me?.email ? "你" : e)).join("、");
}
function routineWhere(x, row = false) {  // row：列表行里写成“运行在 … 会话”
  const c = x.conversation || {};
  if (c.missing) return '<span class="warn">推送会话不在了</span>';
  const s = row ? " 会话" : "";
  if (x.scope !== "project") {
    const t = c.primary || !x.conversation_id ? (row ? "私聊" : "私聊主会话") : `「${esc(c.title)}」`;
    return c.primary || !x.conversation_id ? `<a href="#dm-${esc(x.agent_id)}">${t}</a>${s}` : `<a href="#${esc(c.id)}">${t}</a>${s}`;
  }
  const t = c.kind === "project" ? "项目群聊" : `「${esc(c.title)}」`;
  return c.can_open ? `<a href="#${esc(c.id)}">${t}</a>${s}` : `${t}${s}（只有推送人看得到）`;
}
function routineState(x) {
  if (x.enabled) return x.next_run_at ? `下次 ${schedTime(x.next_run_at, viewerTz())}` : "启用";
  return ROUTINE_PAUSED[x.paused_reason] || "已暂停";
}

function renderRoutinesView() {
  const f = S.routineFilter ||= { filter: "", project: "" };
  if (!S.routines) loadRoutines();
  const projects = S.snap?.projects || [];
  setHtml($("#routine-filter"), `${ROUTINE_FILTERS.map(([v, t]) => `<button type="button" class="chip" data-rf="${v}" aria-pressed="${f.filter === v}">${t}</button>`).join("")}
    <label for="routine-project" class="sr-only">按项目筛选</label>
    <select id="routine-project"><option value="">所有项目</option>${projects.map((g) => `<option value="${esc(g.id)}" ${g.id === f.project ? "selected" : ""}>${esc(g.name)}</option>`).join("")}</select>`);
  const list = Array.isArray(S.routines) ? S.routines : [];
  const filtered = !!(f.filter || f.project);
  const box = $("#routine-list");
  if (!S.routines) setHtml(box, '<li class="empty">加载中…</li>');
  else if (S.routines.error) setHtml(box, `<li class="empty">${esc(S.routines.error)}</li>`);
  else if (!list.length) setHtml(box, filtered ? '<li class="empty">没有符合筛选的定时任务</li>'
    : `<li class="routine-empty"><p>还没有定时任务</p><div class="actions">${ROUTINE_EXAMPLES.map((e, i) => `<button type="button" class="ghost" data-rex="${i}">${i ? "每周一在项目里出周报" : "每个工作日早上给我一份各项目进展"}</button>`).join("")}</div></li>`);
  else setHtml(box, list.map((x) => routineRowHtml(x)).join(""));
  renderRoutineDetail();
}

// 一个定时任务的一行（“定时任务”页与项目页的“定时任务”标签共用）
function routineRowHtml(x, inProject = false) {  // inProject：在项目页里，不再标是哪个项目的
  return `<li class="routine-row${x.id === S.routineSel ? " sel" : ""}" data-rid="${esc(x.id)}">
      <button type="button" class="routine-main" data-ropen="${esc(x.id)}" aria-label="查看定时 ${esc(x.title)}">
        <span class="n">${x.scope === "project" ? "" : "⏰ "}${esc(x.title)}${inProject ? "" : ` <span class="vis-tag ${x.scope === "project" ? "shared" : ""}">${x.scope === "project" ? esc(x.project_name || "项目") : "个人"}</span>`}${x.wake ? ' <span class="vis-tag">叫醒</span>' : ""}</span>
        <span class="s routine-meta"><span class="v">${esc(x.when)}</span><span>${routineState(x)}</span></span>
        <span class="s routine-meta"><span><span class="k">${routineWhoLabel(x)}：</span><span class="v">${routineWho(x)}</span></span><span><span class="k">推送给：</span><span class="v">${routineTo(x)}</span></span></span></button>
      <span class="s routine-where">${x.conversation?.missing ? "" : "运行在 "}${routineWhere(x, true)}</span>
      <span class="routine-ops">
        ${!x.enabled && !x.wake && ROUTINE_FIX[x.paused_reason] && x.can_manage ? `<button type="button" class="ghost sm" data-redit="${esc(x.id)}">${ROUTINE_FIX[x.paused_reason]}</button>` : ""}
        ${x.can_manage ? `<label class="switch"><input type="checkbox" data-rtoggle="${esc(x.id)}" ${x.enabled ? "checked" : ""}> 启用</label>
        ${x.wake ? "" : `<button type="button" class="ghost sm" data-rrun="${esc(x.id)}">现在跑一次</button>
        <button type="button" class="ghost icon sm" data-redit="${esc(x.id)}" aria-label="修改定时 ${esc(x.title)}" title="修改">${ICON.edit}</button>`}
        <button type="button" class="ghost icon sm del" data-rdel="${esc(x.id)}" aria-label="删除定时 ${esc(x.title)}" title="删除">${ICON.trash}</button>` : ""}
      </span></li>`;
}

async function renderRoutineDetail() {
  const box = $("#routine-detail"), id = S.routineSel;
  const x = Array.isArray(S.routines) ? S.routines.find((r) => r.id === id) : null;
  if (!x) { setHtml(box, placeholder("点一个定时任务，看完整指令和最近的执行记录。")); return; }
  if (S.routineRuns?.id !== id) {
    S.routineRuns = { id, list: null };
    api(`/api/routines/${id}/runs?limit=20`).then((r) => { if (S.routineRuns?.id === id) { S.routineRuns.list = r; renderRoutineDetail(); } })
      .catch((e) => { if (S.routineRuns?.id === id) { S.routineRuns.list = { error: e.message }; renderRoutineDetail(); } });
  }
  const runs = S.routineRuns.list;
  const dur = (r) => r.fired_at && r.finished_at ? `${Math.max(1, Math.round(r.finished_at - r.fired_at))} 秒` : "";
  const runLink = (r) => {
    const c = r.conversation_id && S.snap?.conversations.find((v) => v.id === r.conversation_id);
    return c ? `<a href="#${esc(c.id)}">看那一轮</a>` : "";
  };
  const runsHtml = !runs ? '<li class="empty">加载中…</li>' : runs.error ? `<li class="empty">${esc(runs.error)}</li>`
    : runs.map((r) => `<li><span class="m-body"><span class="n">${schedTime(r.scheduled_for, viewerTz())}${r.catch_up ? "（补跑）" : ""} · ${esc(SCHED_STATUS[r.status] || r.status)}</span>
        <span class="s">${[dur(r), (r.targets || []).length > 1 ? r.targets.map((t) => `${esc(aname(t.agent_id))}：${esc(SCHED_STATUS[t.status] || t.status)}`).join("，") : "",
          r.reason ? esc(r.reason) : ""].filter(Boolean).join(" · ")}</span></span>${runLink(r)}</li>`).join("") || '<li class="empty">还没跑过</li>';
  const exec = x.scope === "project" && (x.executors || []).length ? `<dt>执行者</dt><dd><ul class="member-list">${x.executors.map((e) => `<li><span class="m-body"><span class="n">${esc(e.name)}</span>
      <span class="s">${esc(e.owner || "")} 的${e.participating ? "" : " · 已拿掉"}</span></span>
      ${(x.my_agents || []).includes(e.id) ? `<button type="button" class="ghost sm" data-rpart="${esc(e.id)}" data-on="${e.participating ? "0" : "1"}">${e.participating ? (x.agent_id ? "暂停它" : "拿掉") : "放回"}</button>` : ""}</li>`).join("")}</ul></dd>` : "";
  setHtml(box, `<h2>${esc(x.title)} <span class="vis-tag ${x.scope === "project" ? "shared" : ""}">${x.scope === "project" ? esc(x.project_name || "项目") : "个人"}</span>${x.wake ? ' <span class="vis-tag">叫醒</span>' : ""}</h2>
    <p class="muted">${esc(x.by || "")}</p>
    <dl><dt>指令</dt><dd class="pre">${esc(x.instruction)}</dd>
      <dt>时间</dt><dd>${esc(x.when)}${x.end_at ? ` · 到 ${schedTime(x.end_at, viewerTz())} 结束` : ""}${x.next_run_at ? ` · 下次 ${schedTime(x.next_run_at, viewerTz())}` : ""}</dd>
      <dt>状态</dt><dd>${x.enabled ? "启用" : routineState(x)}${x.error ? ` · ${esc(x.error)}` : ""}${x.failures ? ` · 连续失败 ${x.failures} 次` : ""}</dd>
      <dt>${routineWhoLabel(x)}</dt><dd>${routineWho(x)}</dd>${exec}
      <dt>推送给</dt><dd>${routineTo(x)}</dd>
      <dt>运行在</dt><dd>${routineWhere(x)}</dd>
      <dt>改动</dt><dd>第 ${x.revision} 版</dd></dl>
    <p class="error" role="alert"></p>
    ${x.can_manage ? `<div class="actions">${x.wake ? "" : `<button type="button" data-redit="${esc(x.id)}">修改</button>
      <button type="button" class="ghost" data-rrun="${esc(x.id)}">现在跑一次</button>`}
      <button type="button" class="ghost danger" data-rdel="${esc(x.id)}">删除</button></div>` : ""}
    <h3>最近的执行记录</h3><ul class="member-list routine-runs">${runsHtml}</ul>`);
}

function bindRoutines() {
  const view = $("#view-routines");
  const err = (e) => alert(e.message);
  const find = (id) => (Array.isArray(S.routines) ? S.routines : []).find((x) => x.id === id);
  view.addEventListener("click", async (e) => {
    const t = e.target.closest("button");
    if (!t) return;
    if (t.id === "routine-new") { editRoutine(null, S.routineFilter?.project ? { scope: "project", project_id: S.routineFilter.project } : {}); return; }
    if (t.dataset.rf !== undefined) { S.routineFilter.filter = t.dataset.rf; S.routines = null; renderRoutinesView(); return; }
    if (t.dataset.rex !== undefined) {
      const ex = ROUTINE_EXAMPLES[+t.dataset.rex];
      editRoutine(null, { ...ex, ...(ex.scope === "project" && S.routineFilter?.project ? { project_id: S.routineFilter.project } : {}) });
      return;
    }
    if (t.dataset.ropen) { S.routineSel = t.dataset.ropen; S.routineRuns = null; renderRoutinesView(); return; }
    if (t.dataset.rpart) {
      try { await api(`/api/routines/${S.routineSel}/agents/${t.dataset.rpart}`, { method: "PUT", body: { participate: t.dataset.on === "1" } }); await loadRoutines(); }
      catch (ex) { err(ex); }
      return;
    }
    await routineAction(t, find, () => { S.routineRuns = null; return Promise.all([loadRoutines(), loadSchedules()]); });
  });
  view.addEventListener("change", async (e) => {
    const t = e.target;
    if (t.id === "routine-project") { S.routineFilter.project = t.value; S.routines = null; renderRoutinesView(); return; }
    await routineToggle(t, () => Promise.all([loadRoutines(), loadSchedules()]));
  });
}

// 一行上的按钮：修改、现在跑一次、删除（“定时任务”页与项目页共用）；reload 之后重新取列表
async function routineAction(t, find, reload) {
  if (t.dataset.redit) { editRoutine(find(t.dataset.redit)); return; }
  try {
    if (t.dataset.rrun) {
      t.disabled = true;
      const r = await api(`/api/routines/${t.dataset.rrun}/run`, { method: "POST" });
      if (r?.status === "failed" || r?.status === "skipped") alert(`没跑起来：${r.reason || SCHED_STATUS[r.status]}`);
      await reload();
    } else if (t.dataset.rdel) {
      const x = find(t.dataset.rdel);
      if (!confirm(`删除定时「${x?.title || ""}」？删了就不会再到点${x?.scope === "project" ? "；它的定时会话会归档为只读" : ""}。`)) return;
      await api(`/api/routines/${t.dataset.rdel}`, { method: "DELETE" });
      if (S.routineSel === t.dataset.rdel) S.routineSel = null;
      await reload();
    }
  } catch (ex) { alert(ex.message); } finally { t.disabled = false; }
}
async function routineToggle(t, reload) {
  if (!t.dataset.rtoggle) return;
  try { await api(`/api/routines/${t.dataset.rtoggle}`, { method: "PATCH", body: { enabled: t.checked } }); await reload(); }
  catch (ex) { t.checked = !t.checked; alert(ex.message); }
}

// 项目页的“定时任务”标签：这个项目的定时，在这里建、开关、现在跑、改、删；点一行到“定时任务”页看详情与执行记录
async function loadProjectRoutines(st) {
  const pid = st.pid, my = (st.routinesSeq = (st.routinesSeq || 0) + 1);  // 先发后到的旧结果不盖掉新的
  let got;
  try { got = await api(`/api/routines?project_id=${encodeURIComponent(pid)}`); } catch (e) { got = { error: e.message }; }
  if (my !== st.routinesSeq) return;
  st.routines = got;
  // 这个标签里没有要打字的输入框：刚点过的开关还带着焦点也照样重绘
  if (S.assets === st && st.tab === "routines") renderProjectPage(true);
}
function renderProjectRoutinesTab(box, d, st) {
  if (st.routines === undefined) { st.routines = null; loadProjectRoutines(st); }
  const list = Array.isArray(st.routines) ? st.routines : [];
  const body = !st.routines ? '<li class="empty">加载中…</li>' : st.routines.error ? `<li class="empty">${esc(st.routines.error)}</li>`
    : list.length ? list.map((x) => routineRowHtml(x, true)).join("")
    : `<li class="routine-empty"><p>这个项目还没有定时任务</p><div class="actions"><button type="button" class="ghost" data-rex="1">每周一出周报</button></div></li>`;
  setHtml(box, `<div class="view-head routine-head"><div></div><div class="actions"><a class="button ghost" href="#routines" data-rall>查看我的所有定时任务</a>
      <button type="button" data-rnew>新建定时任务</button></div></div>
    <ul class="routine-list">${body}</ul>`);
  if (box.dataset.bound) return;
  box.dataset.bound = "1";  // 面板节点每次重绘都是新的（renderProjectPage 换了整页），按节点只绑一次
  const find = (id) => (Array.isArray(st.routines) ? st.routines : []).find((x) => x.id === id);
  const reload = () => loadProjectRoutines(st);
  box.addEventListener("click", async (e) => {
    if (e.target.closest("a[data-rall]")) { S.routineFilter = { filter: "", project: "" }; S.routines = null; return; }  // 全部：之前选的筛选也清掉
    const t = e.target.closest("button");
    if (!t) return;
    if (t.dataset.rnew !== undefined) { editRoutine(null, { scope: "project", project_id: d.id }); return; }
    if (t.dataset.rex !== undefined) { editRoutine(null, { ...ROUTINE_EXAMPLES[1], project_id: d.id }); return; }
    if (t.dataset.ropen) {  // 详情与执行记录在“定时任务”页里
      S.routineFilter = { filter: "", project: d.id }; S.routineSel = t.dataset.ropen; S.routineRuns = null; S.routines = null;
      location.hash = `#routines-${d.id}`;
      return;
    }
    await routineAction(t, find, reload);
  });
  box.addEventListener("change", (e) => routineToggle(e.target, reload));
}

// 定时任务到点的那一条（role=routine，docs/scheduled-tasks.md 4.3）：不是哪个人说的。群聊里默认折叠成一行，
// 点开看完整指令；推送会话里不折叠，作为这一轮的开头。推送会话的链接只有看得到它的人（推送人）点得开
const ROUTINE_RESULT = { done: "已完成", nothing_new: "没有新情况", error: "出错", skipped: "跳过（上一次还在跑）",
  failed: "没送达", stopped: "已终止" };
function routineMsg(m, c) {
  const r = m.routine || {};
  const who = r.role ? `@角色「${esc(r.role_name || r.role)}」（${m.mentions.map((x) => esc(aname(x) || "?")).join("、")}）`
    : m.mentions.map((x) => `@${esc(aname(x) || "?")}`).join(" ");
  const to = r.recipients === "all" ? "全体" : (r.recipients || []).map((u) => esc(proj(c.project_id)?.participant_emails?.[u] || "参与者")).join("、");
  const target = S.snap.conversations.find((x) => x.id === r.conversation_id);
  const where = r.conversation_id === c.id ? "" : target ? ` · 运行在<a href="#${esc(target.id)}">「${esc(target.title)}」</a>会话`
    : " · 运行在推送会话（只有推送人看得到）";
  const results = Object.entries(r.results || {}).map(([aid, st]) =>
    `<span class="tag">${esc(m.mentions.length > 1 ? `${aname(aid) || "?"}：` : "")}${esc(ROUTINE_RESULT[st] || st)}</span>`).join("");
  // 指令原文存在 routine.instruction 里；旧数据去掉开头的 @名字（整段去掉：名字里可以有空格）
  let text = r.instruction;
  if (typeof text !== "string") {
    text = m.text;
    for (const x of m.mentions) { const tag = `@${aname(x)}`; if (text.startsWith(tag)) text = text.slice(tag.length).trimStart(); }
  }
  const body = esc(text);
  const line = `⏰ 定时任务「${esc(r.title || "")}」${who} · 推送给：${to}${where} ${results}`;
  return c.kind === "project"
    ? `<li class="msg event routine"><details><summary>${line}</summary><div class="body">${body}</div></details><span class="muted">${time(m.ts)}</span></li>`
    : `<li class="msg event routine"><div class="content"><div>${line}</div><div class="body">${body}</div></div><span class="muted">${time(m.ts)}</span></li>`;
}

function delegBtn(t, child) {
  return `<button type="button" class="deleg${child ? " child" : ""}${S.taskSel === t.id ? " selected" : ""}" data-id="${esc(t.id)}">
    <span class="route"><span class="name">${esc(aname(t.delegator_id))}</span><span class="arrow">→</span><span class="name">${esc(t.delegatee_id ? aname(t.delegatee_id) : "（项目外）")}</span>${pill(t.status)}</span>
    <span class="mission">${esc(t.delegation.mission)}</span></button>`;
}

// 工作目录（只读）：Agent 的所有者看它写出来的文件；运行时文件、缓存、只读副本不列
const filesHtml = (base, d) => d.note ? `<p class="hint">${esc(d.note)}</p>`
  : `<ul class="files">${d.files.map((f) => `<li><a href="${esc(base)}/${f.path.split("/").map(encodeURIComponent).join("/")}" download>${esc(f.path)}</a>
      <span class="muted">${(f.size / 1024).toFixed(1)} KB</span></li>`).join("") || '<li class="empty">还没有文件</li>'}</ul>`;

async function renderTask(target) {
  // 对话侧栏或看板侧栏：看板里点卡片时传入看板的详情框
  // 看板里委托详情嵌在用户任务详情里（#req-task），不再占用整个看板侧栏
  const box = target || (S.view === "board" ? $("#req-task") : $("#task-detail")), id = S.taskSel;
  if (!box) return;
  if (!id) { box.innerHTML = placeholder("点击对话里的委托，查看授权、约束、实时过程与结果。"); return; }
  const [t, wd] = await Promise.all([api(`/api/tasks/${id}`).catch(() => null), api(`/api/tasks/${id}/files`).catch(() => null)]);
  if (!t || S.taskSel !== id) return;
  const keep = box.scrollTop;
  const d = t.delegation;
  box.innerHTML = `<h2 class="panel-title">${esc(aname(t.delegator_id))} <span class="muted">→</span> ${esc(t.delegatee_id ? aname(t.delegatee_id) : "（项目外）")} ${pill(t.status)}</h2>
    <p class="muted"><code>${esc(t.id)}</code> · 深度 ${t.depth}</p>
    <dl>
    <dt>目标</dt><dd>${esc(d.mission)}</dd><dt>输出要求</dt><dd>${esc(d.expected_outcome)}</dd>
    <dt>请求权限</dt><dd>${tags(d.authority)}</dd>
    <dt>实际权限</dt><dd>${tags(t.granted_authority, "ok")} ${tags(t.denied_authority, "no")}</dd>
    <dt>约束</dt><dd>${(t.effective_constraints.map(esc).join("<br>")) || "—"}</dd>
    <dt>共享知识</dt><dd>${tags(d.share)}</dd>
    ${(t.attachments || []).length ? `<dt>转交的附件</dt><dd>${attachmentsHtml(t.conversation_id, t.attachments)}</dd>` : ""}
    <dt>DSH 会话</dt><dd>${esc(t.dsh_session_id || "—")}</dd>
    ${t.revisions || t.retries ? `<dt>返工</dt><dd>退回 ${t.revisions} 次 · 续接 ${t.retries} 次</dd>` : ""}
    ${t.auto_accepted ? `<dt>验收</dt><dd class="muted">委托方没有显式验收，视为接受</dd>` : ""}
    ${t.violations.length ? `<dt>越权</dt><dd class="bad">${t.violations.map(esc).join("<br>")}</dd>` : ""}
    ${t.error ? `<dt>原因</dt><dd class="bad">${esc(t.error)}</dd>` : ""}</dl>
    ${t.retryable ? `<div class="actions"><button type="button" id="task-retry">续接这个任务</button>
      <span class="hint">执行者在原会话里接着做</span></div><p class="error" role="alert"></p>` : ""}
    ${t.notes.length ? `<h3>进展说明</h3>${t.notes.map((n) => `<div class="md note">${renderMarkdown(n)}</div>`).join("")}` : ""}
    ${t.status === "running" ? `<h3>实时过程</h3>${stepsHtml(t.live || [], true) || '<span class="typing" aria-label="处理中"><i></i><i></i><i></i></span>'}` : ""}
    ${t.stoppable ? `<div class="actions"><button type="button" class="ghost" id="task-stop">停止这一轮</button>
      <span class="hint">任务记为失败，会话保留，之后可以续接</span></div><p class="error" role="alert"></p>` : ""}
    ${t.result ? `<h3>交付结果</h3><div class="md report">${renderMarkdown(t.result.report)}</div>` : ""}
    ${wd ? `<h3>执行者工作目录 · ${wd.files.length}</h3>${filesHtml(`/api/tasks/${t.id}/files`, wd)}
      ${t.result?.files?.length ? `<p class="hint">交付时已拷给委托方：<code>${esc(t.result.files_dir)}/</code></p>` : ""}` : ""}
    ${t.evidence.length ? `<h3>工具调用证据（${t.evidence.length}）</h3><pre>${esc(t.evidence.map((e) => `${e.status} ${e.tool} ${e.input}`).join("\n"))}</pre>` : ""}
    <details><summary>执行者收到的提示词</summary><pre>${esc(t.prompt)}</pre></details>`;
  box.scrollTop = keep;
  $("#task-stop", box)?.addEventListener("click", async (e) => {
    e.target.disabled = true; e.target.textContent = "正在停止…";
    try { await api(`/api/tasks/${t.id}/stop`, { method: "POST" }); }
    catch (err) { $(".error", box).textContent = err.message; e.target.disabled = false; e.target.textContent = "停止这一轮"; }
  });
  $("#task-retry", box)?.addEventListener("click", async (e) => {
    e.target.disabled = true;
    try { await api(`/api/tasks/${t.id}/retry`, { method: "POST", body: {} }); await reload(); }
    catch (err) { $(".error", box).textContent = err.message; e.target.disabled = false; }
  });
}

async function sendMsg(e) {
  e.preventDefault();
  const text = $("#msg").value.trim(), drafts = convDrafts();
  if ((!text && !drafts.length) || !S.convId) return;
  if (drafts.some((d) => d.status === "uploading")) return alert("附件还在上传，传完再发送");
  if (drafts.some((d) => d.status === "failed")) return alert("有附件没传上去：重试或移除后再发送");
  $("#msg-form button[type=submit]").disabled = true;
  try {
    await api(`/api/conversations/${S.convId}/messages`, { method: "POST",  // @名称 由服务端识别
      body: { text, attachments: drafts.map((d) => d.meta) } });
    $("#msg").value = ""; S.drafts = S.drafts.filter((d) => !drafts.includes(d));
    renderDrafts(); composerHint(); await reload();
  } catch (err) { alert(err.message); }
  $("#msg-form button[type=submit]").disabled = false;
}

// ---------- 输入框：附件 ----------
// 参照 dsh 的附件栏（research: deepseek-harness#attachments）：选中、拖进来或粘贴就上传到当前对话，传完的随下一条消息发出。
// 不按类型区分（图片也是普通文件）；消息上的附件一律点了下载，不在页面里打开。
S.drafts = [];  // { key, conv, file, name, size, status: uploading | done | failed, meta, error }
const extOf = (name) => (/\.([^.]{1,8})$/.exec(name)?.[1] || "file").toUpperCase();
const attachLimit = () => S.info?.attachment_limit || 20_000_000;
const convDrafts = () => S.drafts.filter((d) => d.conv === S.convId);
const fileGlyph = '<svg class="glyph" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/></svg>';

function attachmentsHtml(convId, list) {
  if (!(list || []).length) return "";
  return `<div class="atts">${list.map((a) => `<a class="att" href="/api/conversations/${esc(convId)}/attachments/${esc(a.sha)}"
    download="${esc(a.name)}" title="下载 ${esc(a.name)}">${fileGlyph}<span class="n">${esc(a.name)}</span>
    <span class="s">${esc(extOf(a.name))} · ${fmtSize(a.size)}</span></a>`).join("")}</div>`;
}

function addFiles(files) {
  const c = S.conv;
  if (!c || c.archived || $("#msg-form").hidden) return;
  for (const file of files) {
    const d = { key: Math.random().toString(36).slice(2), conv: c.id, file, name: file.name, size: file.size, status: "uploading" };
    S.drafts.push(d);
    if (file.size > attachLimit()) { d.status = "failed"; d.error = `超过 ${attachLimit() / 1e6} MB 上限`; d.file = null; }
    else uploadDraft(d);
  }
  renderDrafts();
  const rail = $("#msg-files");
  rail.scrollLeft = rail.scrollWidth;  // 新加的露在最右边
}

async function uploadDraft(d) {
  d.status = "uploading"; d.error = ""; renderDrafts();
  try {
    d.meta = await api(`/api/conversations/${d.conv}/attachments?name=${encodeURIComponent(d.name)}`, { method: "POST",
      body: d.file, headers: { "Content-Type": d.file.type || "application/octet-stream" }, timeoutMs: 300000 });
    d.status = "done";
  } catch (e) { d.status = "failed"; d.error = e.message; }
  renderDrafts();
}

function renderDrafts() {
  const ul = $("#msg-files"), list = convDrafts();
  ul.hidden = !list.length;
  ul.innerHTML = list.map((d) => `<li class="att draft ${d.status}" data-key="${d.key}">
    ${d.status === "uploading" ? '<span class="spin" aria-hidden="true"></span>' : fileGlyph}
    <span class="n" title="${esc(d.name)}">${esc(d.name)}</span>
    <span class="s">${d.status === "uploading" ? "上传中…" : d.status === "failed" ? esc(d.error || "上传失败") : `${esc(extOf(d.name))} · ${fmtSize(d.size)}`}</span>
    ${d.status === "failed" && d.file ? `<button type="button" class="ghost sm" data-retry aria-label="重新上传 ${esc(d.name)}">重试</button>` : ""}
    <button type="button" class="ghost icon sm rm" data-rm aria-label="移除 ${esc(d.name)}">×</button></li>`).join("");
  ul.querySelectorAll("li").forEach((li) => {
    const d = S.drafts.find((x) => x.key === li.dataset.key);
    $("[data-rm]", li).addEventListener("click", () => { S.drafts = S.drafts.filter((x) => x !== d); renderDrafts(); });
    $("[data-retry]", li)?.addEventListener("click", () => uploadDraft(d));
  });
}

function bindAttachments() {
  const input = $("#msg-file"), overlay = $("#drop-overlay");
  $("#msg-attach").addEventListener("click", () => input.click());
  input.addEventListener("change", () => { addFiles([...input.files]); input.value = ""; });
  $("#msg").addEventListener("paste", (e) => {
    const files = [...(e.clipboardData?.files || [])];
    if (files.length) { e.preventDefault(); addFiles(files); }
  });
  // 拖放：只在对话页、能发消息时接；目录不接（拿不到内容）
  const accepts = (e) => chatShown() && !$("#msg-form").hidden && [...(e.dataTransfer?.types || [])].includes("Files");
  let depth = 0;
  $("#drop-limit").textContent = `单个文件不超过 ${attachLimit() / 1e6} MB，一条消息最多 10 个`;
  document.addEventListener("dragenter", (e) => { if (accepts(e)) { depth++; overlay.hidden = false; } });
  document.addEventListener("dragleave", () => { if (depth && --depth === 0) overlay.hidden = true; });
  document.addEventListener("dragover", (e) => { if (accepts(e)) e.preventDefault(); });
  document.addEventListener("drop", (e) => {
    depth = 0; overlay.hidden = true;
    if (!accepts(e)) return;
    e.preventDefault();
    const items = [...(e.dataTransfer.items || [])];
    const dirs = items.filter((it) => it.webkitGetAsEntry?.()?.isDirectory).map((it) => it.getAsFile()?.name);
    const files = [...e.dataTransfer.files].filter((f) => !dirs.includes(f.name));
    if (dirs.length) alert(`文件夹不能作为附件：${dirs.join("、")}。可以先打成压缩包。`);
    addFiles(files);
  });
}

// ---------- 输入框：@ 成员 ----------
// 群聊与项目会话里 @ 谁谁接任务：输入 @ 弹出成员列表补全（成员列表由网络给）。项目会话里没 @ 时交给默认成员
// （有的话）。私聊不需要 @。
const members = () => (S.conv?.members || proj(S.conv?.project_id)?.member_ids || []).map(agent).filter(Boolean);
function mentionedIn(text, candidates) {
  // 与 Network.resolve_mentions 一致：先匹配长名字，再用空格替换已匹配的片段。
  const byLength = candidates.map((a) => ({ agent: a, length: [...a.name].length }))
    .sort((a, b) => b.length - a.length);
  return byLength.filter(({ agent: a }) => {
    const name = a.name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/[iIİı]/g, "[iIİı]");
    const pattern = new RegExp(`(?<![\\p{L}\\p{N}_.])@${name}(?![\\p{L}\\p{N}_-])`, "giu");
    const rest = text.replace(pattern, " ");
    if (rest === text) return false;
    text = rest;
    return true;
  }).map(({ agent: a }) => a);
}

function renderComposer() {
  composerHint();
  renderDrafts();
}

function composerHint() {
  const c = S.conv;
  if (!c) return;
  const m = $("#msg");
  if (c.kind === "dm") {
    m.placeholder = "和它说点什么";
    $("#msg-hint").innerHTML = SEND_HINT;
    return;
  }
  const candidates = members(), who = mentionedIn(m.value, candidates);
  if (c.kind === "session" || c.kind === "routine") {
    const peer = candidates.find((a) => a.id === c.agent_id);
    m.placeholder = c.kind === "session" ? "输入消息，或 @ 项目成员"
      : peer ? `接着交代 ${peer.name}，或者 @ 项目里的成员` : "@ 项目里的成员把事交给它";
    $("#msg-hint").innerHTML = (who.length ? `交给 ${who.map((a) => esc(a.name)).join("、")}`
      : peer ? `交给 ${esc(peer.name)}` : '<span class="warn">仅保存，无人接收</span>') + ` · ${SEND_HINT}`;
    return;
  }
  m.placeholder = "@ 一个成员把任务交给它，例如：@Product Strategy Agent 研究一个新的 AI 产品机会";
  $("#msg-hint").innerHTML = (who.length ? `交给 ${who.map((a) => esc(a.name)).join("、")}`
    : m.value.trim() ? '<span class="warn">没有 @ 任何人：消息会留在群聊里，但不会有 Agent 处理</span>' : "@ 谁，谁接任务")
    + ` · ${SEND_HINT}`;
}

function insertMention(a) {
  if (!a) return;
  const m = $("#msg"), at = m.selectionStart ?? m.value.length;
  // 如果光标前是正在输入的 @片段，替换它；否则在光标处插入
  const before = m.value.slice(0, at).replace(/@[^\s@]*$/, ""), after = m.value.slice(at);
  const ins = `@${a.name} `;
  m.value = before + ins + after;
  const pos = before.length + ins.length;
  m.focus(); m.setSelectionRange(pos, pos);
  closeMentionPop(); composerHint();
}

function mentionQuery() {
  const m = $("#msg"), at = m.selectionStart ?? 0;
  const hit = m.value.slice(0, at).match(/(?:^|\s)@([^\s@]*)$/);
  return hit ? hit[1].toLowerCase() : null;
}

function openMentionPop() {
  const q = mentionQuery(), pop = $("#mention-pop");
  if (!["project", "session"].includes(S.conv?.kind) || q === null) return closeMentionPop();
  const opts = members().filter((a) => a.name.toLowerCase().includes(q));
  if (!opts.length) return closeMentionPop();
  S.popIndex = Math.min(S.popIndex || 0, opts.length - 1);
  pop.innerHTML = opts.map((a, i) => `<li role="option" id="mp-${i}" data-id="${esc(a.id)}" aria-selected="${i === S.popIndex}">
    ${avatar(a.name, "xs")}<span class="n">${esc(a.name)}</span><span class="muted">${esc(a.capabilities.join(" · "))}</span></li>`).join("");
  pop.hidden = false;
  $("#msg").setAttribute("aria-activedescendant", `mp-${S.popIndex}`);
  pop.querySelectorAll("li").forEach((li) => li.addEventListener("mousedown", (e) => { e.preventDefault(); insertMention(agent(li.dataset.id)); }));
}

function closeMentionPop() {
  $("#mention-pop").hidden = true; S.popIndex = 0;
  $("#msg").removeAttribute("aria-activedescendant");
}

function bindComposer() {
  const m = $("#msg");
  m.setAttribute("role", "combobox");
  m.setAttribute("aria-autocomplete", "list");
  m.setAttribute("aria-controls", "mention-pop");
  m.addEventListener("input", () => { openMentionPop(); composerHint(); });
  m.addEventListener("blur", () => setTimeout(closeMentionPop, 100));
  m.addEventListener("keydown", (e) => {
    const pop = $("#mention-pop");
    if (!pop.hidden) {
      const n = pop.children.length;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault(); S.popIndex = (S.popIndex + (e.key === "ArrowDown" ? 1 : n - 1)) % n; openMentionPop(); return;
      }
      if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); insertMention(agent(pop.children[S.popIndex].dataset.id)); return; }
      if (e.key === "Escape") { e.preventDefault(); closeMentionPop(); return; }
    }
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) $("#msg-form").requestSubmit();
  });
}

init().catch((e) => { document.body.insertAdjacentHTML("afterbegin", `<p class="error" role="alert">加载失败：${esc(e.message)}</p>`); });

// ================= 设备（端侧运行时） =================
// 一台设备 = 一台电脑上的一个连接器，可以同时提供多个 harness（claude-code / codex / dsh）。
// 接入走设备码配对：电脑上跑 setup，浏览器里批准（#pair=<码>）；手动签发令牌留作没有浏览器时的备用。
const harnessLabel = (h) => S.info?.harnesses?.[h] || h;
const harnessTags = (d) => (d.harnesses || []).map((h, i) =>
  `<span class="tag model" title="${i === 0 ? "默认的 AI 工具" : "AI 工具"}">${esc(harnessLabel(h))}</span>`).join("");

async function renderDevicesView() {
  let devices = [];
  try { devices = await api("/api/devices"); } catch { devices = []; }
  S.devices = devices;
  $("#device-list").innerHTML = devices.map((d) => {
    const online = d.online;
    const agents = S.snap.agents.filter((a) => a.device_runtime === d.id);
    return `<li class="${S.deviceSel === d.id ? "selected" : ""}"><div class="card">
      <button type="button" class="card-main" data-id="${esc(d.id)}" aria-label="查看设备 ${esc(d.name)}">
        <div class="card-head"><span class="name">${esc(d.name)}</span>
          ${d.revoked ? '<span class="vis-tag other">已吊销</span>'
            : `<span class="pill status ${online ? "busy" : "idle"}">${online ? "在线" : "离线"}</span>`}</div>
        <p class="card-desc">${agents.length ? `运行 ${agents.map((a) => esc(a.name)).join("、")}` : "还没有 Agent 绑到这台设备"}</p>
        <div class="card-meta">${harnessTags(d)}<span class="muted">${d.last_seen_at ? `最近连接 ${time(d.last_seen_at)}` : "还没连接过"}</span></div>
      </button>
      <div class="card-foot"><span></span>${d.revoked ? "" : `<button type="button" class="danger sm" data-revoke="${esc(d.id)}">吊销</button>`}</div>
    </div></li>`;
  }).join("") || '<li class="empty">还没有设备。点“连接一台设备”，在要运行 Agent 的电脑上执行一条命令。</li>';
  $("#device-list").querySelectorAll(".card-main").forEach((b) => b.addEventListener("click", () => {
    if (S.devicePanel?.token && !confirm("设备授权码还没确认复制，离开后就再也看不到了。确定离开？")) return;
    S.devicePanel = null; S.deviceSel = b.dataset.id; renderDevicesView();
  }));
  $("#device-list").querySelectorAll("[data-revoke]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("吊销后这台设备上的 Matrix 客户端会立即断开，绑在它上面的 Agent 进入等待。")) return;
    try { await api(`/api/devices/${b.dataset.revoke}`, { method: "DELETE" }); await reload(); }
    catch (e) { alert(e.message); }
  }));
  renderDeviceDetail();
}

// Agent 的“运行在”：每台设备按它报告的 harness 各一项，值是 "<设备 id>|<harness>"；
// 还没连过的设备不知道装了什么，只有一项（用设备的默认 harness）。没指定 harness 的旧 Agent 落在第一项上。
function placementOptions(x) {
  return (S.devices || []).filter((d) => !d.revoked).map((d) => {
    const hs = d.harnesses || [];
    if (!hs.length) {
      return `<option value="${esc(d.id)}" ${x.device_runtime === d.id ? "selected" : ""}>${esc(d.name)} · 还没连接过</option>`;
    }
    const mine = x.device_runtime === d.id;
    const cur = mine ? x.harness || hs[0] : null;
    // 绑定的 harness 不在最近一次报告里（卸掉了）：仍列出来，免得保存时被悄悄换掉
    const all = mine && cur && !hs.includes(cur) ? [...hs, cur] : hs;
    return all.map((h) => `<option value="${esc(`${d.id}|${h}`)}" ${cur === h ? "selected" : ""}>${esc(d.name)} · ${esc(harnessLabel(h))}${hs.includes(h) ? "" : "（设备上没有）"}</option>`).join("");
  }).join("");
}
const placementOf = (v) => {
  const [device, harness] = (v || "").split("|");
  return { device_runtime: device || null, harness: harness || null };
};

// 在电脑上执行的一条命令：下载连接器的独立程序（不需要 uv、git、Python），然后配对并装成后台服务。
// 安装脚本由这台服务器提供（/connect/install.*，docs/device-runtimes.md 第 2.7 节）。命令里没有任何密钥。
const IS_WIN = /win/i.test(navigator.userAgentData?.platform || navigator.platform || navigator.userAgent) && !IS_MAC;
const SETUP_OS = [["unix", "macOS / Linux"], ["windows", "Windows"], ["uv", "用 uv 安装"]];
const setupCmd = (os) => {
  const o = location.origin;
  if (os === "windows") return `$env:MATRIX_SERVER="${o}"; irm ${o}/connect/install.ps1 | iex`;
  if (os === "uv") return `uv tool install --force git+https://github.com/SanChiaki/Matrix.git && matrix-connect setup ${o}`;
  return `curl -fsSL ${o}/connect/install.sh | sh -s -- ${o}`;
};
const SETUP_HINT = {
  unix: "在终端里执行。只用到系统自带的 curl 和 tar。",
  windows: "在 PowerShell 里执行（不需要管理员）。",
  uv: "开发者用：需要先装好 uv 和 git，从源码安装。",
};
// 备用：手动签发的令牌（没有浏览器的机器）。令牌只显示一次。先只装程序（不配对），再用令牌前台运行
const connectCmd = (token) => {
  const o = location.origin, ws = o.replace(/^http/, "ws");
  return `curl -fsSL ${o}/connect/install.sh | MATRIX_CONNECT_NO_SETUP=1 sh -s -- ${o} && ~/.local/bin/matrix-connect --url ${ws}/api/devices/connect --token ${token} --driver claude-code`;
};

function copyButton(btnSel, preSel, statusSel, text) {
  $(btnSel).addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(typeof text === "function" ? text() : text);
      $(statusSel).textContent = "已复制到剪贴板。";
    } catch {  // 剪贴板不可用（非安全上下文等）：选中文本，让人手动复制
      const r = document.createRange(); r.selectNodeContents($(preSel));
      const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r);
      $(statusSel).textContent = `无法自动复制，已选中命令，请按 ${IS_MAC ? "⌘C" : "Ctrl+C"}。`;
    }
  });
}

// 侧边栏状态放在 S.devicePanel 里："new" = 连接说明，{ pair, info?, error? } = 批准配对，
// { token, name, cmd } = 手动签发的结果。reload() 与 SSE 事件都会重渲染设备页；按状态还原，令牌一直保留到点“完成”。
function renderDeviceDetail() {
  const box = $("#device-detail"), panel = S.devicePanel;
  if (panel === "new") {
    if (box.querySelector("#device-setup")) return;  // 已在：不重绘，免得冲掉正在输入的内容
    let os = IS_WIN ? "windows" : "unix";
    box.innerHTML = `<h2 class="panel-title">连接一台设备</h2>
      <p class="muted">在要运行 Agent 的电脑上执行，电脑上不需要预先装任何东西：</p>
      <div class="seg" role="radiogroup" aria-label="电脑的系统">${SETUP_OS.map(([k, label]) =>
        `<label><input type="radio" name="dv-os" value="${k}" ${k === os ? "checked" : ""}>${label}</label>`).join("")}</div>
      <pre class="cmd" id="device-setup" tabindex="0">${esc(setupCmd(os))}</pre>
      <p class="hint" id="dv-os-hint">${esc(SETUP_HINT[os])}</p>
      <div class="actions"><button type="button" id="dv-copy-setup">复制命令</button></div>
      <p class="hint" id="dv-copied-setup" role="status"></p>
      <p class="hint">它会装好 Matrix 客户端，检测本机装了的 Claude Code、Codex、dsh，打开浏览器让你批准这台电脑，再设成开机后自动运行。命令里没有密钥；授权只保存在那台电脑上。</p>
      <form class="editor" id="pair-form">
        <div class="field"><label for="pair-code">浏览器没有自动打开？输入终端里显示的配对码</label>
          <input id="pair-code" name="code" placeholder="ABCD-EFGH" maxlength="16" autocomplete="off" spellcheck="false"></div>
        <p class="error" role="alert"></p>
        <div class="actions"><button type="submit">下一步</button><button type="button" class="ghost" id="dv-cancel">取消</button></div>
      </form>
      <details class="manual"><summary>高级：没有浏览器的机器，手动添加</summary>
        <form class="editor" id="device-form">
          <div class="field"><label for="dv-name">设备名称</label><input id="dv-name" name="name" placeholder="我的服务器" maxlength="80"></div>
          <p class="error" role="alert"></p>
          <div class="actions"><button type="submit" class="ghost">生成设备授权码</button></div>
        </form>
      </details>`;
    box.querySelectorAll("input[name=dv-os]").forEach((r) => r.addEventListener("change", () => {
      os = r.value;
      $("#device-setup").textContent = setupCmd(os);
      $("#dv-os-hint").textContent = SETUP_HINT[os];
      $("#dv-copied-setup").textContent = "";
    }));
    copyButton("#dv-copy-setup", "#device-setup", "#dv-copied-setup", () => setupCmd(os));
    $("#dv-cancel").addEventListener("click", () => { S.devicePanel = null; renderDeviceDetail(); });
    $("#pair-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const code = $("#pair-code").value.trim();
      if (!code) { $(".error", $("#pair-form")).textContent = "请输入配对码。"; return; }
      S.devicePanel = { pair: code }; renderDeviceDetail();
    });
    $("#device-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("#device-form button[type=submit]");
      btn.disabled = true;
      try {
        const d = await api("/api/devices", { method: "POST", body: { name: $("#dv-name").value.trim() } });
        S.devicePanel = { token: d.token, name: d.name, cmd: connectCmd(d.token) };
        S.deviceSel = d.id;
        renderDeviceDetail();
        await reload();
      } catch (err) { $(".error", $("#device-form")).textContent = err.message; btn.disabled = false; }
    });
    return;
  }
  if (panel && panel.pair) { renderPairing(box, panel); return; }
  if (panel && panel.token) {
    if (box.querySelector("#device-cmd")) return;  // 已经显示：不重绘（保住选中状态与“已复制”提示）
    box.innerHTML = `<h2 class="panel-title">${esc(panel.name)}</h2>
      <div class="warn-box">设备授权码只显示这一次。关掉这个面板之后就再也看不到了，请现在复制。</div>
      <p class="muted" style="margin-top:12px">在要运行 Agent 的电脑上执行：</p>
      <pre class="cmd" id="device-cmd" tabindex="0">${esc(panel.cmd)}</pre>
      <div class="actions"><button type="button" id="dv-copy">复制命令</button>
        <button type="button" class="ghost" id="dv-done">已复制，完成</button></div>
      <p class="hint" id="dv-copied" role="status"></p>
      <p class="hint">手动添加的设备一次只接一个 AI 工具：把 --driver 换成 dsh 或 codex 即可换。能开浏览器的电脑建议改用“连接一台设备”里的一条命令，自动检测全部 AI 工具。</p>`;
    copyButton("#dv-copy", "#device-cmd", "#dv-copied", panel.cmd);
    $("#dv-done").addEventListener("click", () => {
      if (!confirm("关掉后授权码不会再显示。确认已经复制好了？")) return;
      S.devicePanel = null; renderDeviceDetail();
    });
    return;
  }
  const d = (S.devices || []).find((x) => x.id === S.deviceSel);
  if (!d) { box.innerHTML = placeholder("选择一台设备查看，或连接新设备。"); return; }
  const agents = S.snap.agents.filter((a) => a.device_runtime === d.id);
  box.innerHTML = `<h2 class="panel-title">${esc(d.name)}</h2>
    <p class="muted">${d.revoked ? "已吊销" : d.online ? "在线" : "离线"}${d.hostname ? ` · ${esc(d.hostname)}` : ""} · ${d.last_seen_at ? `最近连接 ${time(d.last_seen_at)}` : "还没连接过"}</p>
    <dl><dt>AI 工具</dt><dd>${(d.harnesses || []).length ? harnessTags(d) : '<span class="muted">还没报告（Matrix 客户端连上后显示）</span>'}</dd>
      <dt>运行在这台设备上的 Agent</dt><dd>${agents.length ? tags(agents.map((a) => a.harness ? `${a.name} · ${harnessLabel(a.harness)}` : a.name)) : '<span class="muted">无</span>'}</dd></dl>
    ${devConnsHtml(d)}
    <p class="hint">在那台电脑上装了新的 AI 工具、或在工具里配了新的服务后，重启 Matrix 客户端就会出现在这里。它只发出站请求；设备离线时绑在它上面的 Agent 进入等待，不消耗重试。</p>`;
}

// 批准一台设备：看清主机名与 harness，确认是自己刚刚在那台电脑上看到的码，再批准。
function renderPairing(box, panel) {
  if (!panel.info && !panel.error) {
    if (!panel.loading) {
      panel.loading = true;
      api(`/api/devices/pair/${encodeURIComponent(panel.pair)}`)
        .then((info) => { panel.info = info; })
        .catch((err) => { panel.error = err.message; })
        .finally(() => { if (S.devicePanel === panel) { box.innerHTML = ""; renderDeviceDetail(); } });
    }
    box.innerHTML = `<h2 class="panel-title">批准设备</h2><p class="muted">正在查找配对码 ${esc(panel.pair)}…</p>`;
    return;
  }
  if (box.querySelector("#pair-approve")) return;  // 已在：不重绘，保住正在输入的名称
  const done = () => { S.devicePanel = null; if (location.hash.startsWith("#pair=")) history.replaceState(null, "", "#devices"); };
  if (panel.error) {
    box.innerHTML = `<h2 class="panel-title">批准设备</h2>
      <p class="error" role="alert">${esc(panel.error)}</p>
      <p class="hint">配对码 10 分钟内有效。过期了就在那台电脑上重新运行 matrix-connect setup。</p>
      <div class="actions"><button type="button" class="ghost" id="pair-back">返回</button></div>`;
    $("#pair-back").addEventListener("click", () => { done(); renderDeviceDetail(); });
    return;
  }
  const p = panel.info;
  box.innerHTML = `<h2 class="panel-title">批准设备</h2>
    <div class="warn-box">只批准你刚刚在自己电脑上看到的配对码。批准后，这台电脑可以替你运行绑定到它的 Agent。</div>
    <dl style="margin-top:12px"><dt>配对码</dt><dd><code>${esc(p.user_code)}</code></dd>
      <dt>主机名</dt><dd>${esc(p.hostname || "未报告")}</dd>
      <dt>检测到的 AI 工具</dt><dd>${(p.harnesses || []).length ? harnessTags(p) : '<span class="muted">没有（装好后重启 Matrix 客户端即可）</span>'}</dd>
      ${p.agent ? `<dt>同时建好的 Agent</dt><dd>${esc(p.agent.name)}<span class="muted"> · ${esc(p.agent.description || "")}${p.agent.harness ? ` · ${esc(harnessLabel(p.agent.harness))}` : ""}${p.agent.workspace ? ` · dsh 工作区 ${esc(p.agent.workspace)}` : ""}</span></dd>
      <dt>它的权限</dt><dd>${(p.agent.authority || []).length ? tags(p.agent.authority) : '<span class="muted">无（只能对话）</span>'}</dd>` : ""}</dl>
    <form class="editor" id="pair-approve">
      <div class="field"><label for="pa-name">设备名称</label><input id="pa-name" name="name" value="${esc(p.name || "")}" maxlength="80"></div>
      <p class="error" role="alert"></p>
      <div class="actions"><button type="submit">批准</button><button type="button" class="danger" id="pa-deny">拒绝</button></div>
    </form>`;
  const code = encodeURIComponent(panel.pair);
  $("#pair-approve").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("#pair-approve button[type=submit]");
    btn.disabled = true;
    try {
      const d = await api(`/api/devices/pair/${code}/approve`, { method: "POST", body: { name: $("#pa-name").value.trim() } });
      done(); S.deviceSel = d.id;
      await reload();
    } catch (err) { $(".error", $("#pair-approve")).textContent = err.message; btn.disabled = false; }
  });
  $("#pa-deny").addEventListener("click", async () => {
    try { await api(`/api/devices/pair/${code}/deny`, { method: "POST", body: {} }); } catch { /* 已过期也一样 */ }
    done(); renderDeviceDetail();
  });
}

// ================= 技能与连接器（docs/reference/connectors-skills.md） =================
// 个人层在这里：“技能”页是我的技能库，“连接器”页是我授权的外部服务与我电脑上配好的服务。勾给哪些 Agent
// 在 Agent 编辑页或连接器详情里改。项目层（项目技能、连接器面板）在项目页。界面不出现 MCP、命令行之类的实现名词。
async function loadMine(force = false) {
  if (S.mineLoading) return S.mineLoading;
  if (!force && S.mySkills && S.myConns && S.catalog) return;
  S.mineLoading = Promise.all([api("/api/me/skills"), api("/api/me/connections"), api("/api/connectors")])
    .then(([sk, cs, cat]) => {
      const changed = JSON.stringify([sk, cs, cat]) !== JSON.stringify([S.mySkills, S.myConns, S.catalog]);
      S.mySkills = sk; S.myConns = cs; S.catalog = cat; S.skillCache = null;
      if (changed && ["agents", "skills", "connectors", "devices"].includes(S.view)) render();
    })
    .catch(() => { S.mySkills ||= []; S.myConns ||= []; S.catalog ||= []; })
    .finally(() => { S.mineLoading = null; });
  return S.mineLoading;
}

const CONN_STATUS = { ok: ["idle", "可用"], error: ["failed", "出错"], missing: ["rejected", "电脑上没有了"] };
const connPill = (c) => { const [cls, text] = CONN_STATUS[c.status] || ["", c.status]; return `<span class="pill status ${cls}">${text}</span>`; };
const connWhere = (c) => c.kind === "cloud" ? "云端" : `${esc(c.device_name)} · ${esc(c.harness_name || "")}${c.online ? "" : "（离线）"}`;
// 这个连接能给哪些 Agent：云端的给云端的 Agent；电脑上的给同一台电脑、同一个 AI 工具上的（服务端会再校验）
const devDefault = (id) => (S.devices || []).find((d) => d.id === id)?.harnesses?.[0];
const placedFor = (c, a) => c.kind === "cloud" ? !a.device_runtime
  : a.device_runtime === c.where && (a.harness || devDefault(c.where) || c.harness) === c.harness;
const mineAgents = () => S.snap.agents.filter((a) => a.mine);

// Agent 编辑页里的两组勾选：只列我自己的，共享项目里别人看不到
function abilityBoxes(a) {
  if (!S.mySkills || !S.myConns) return '<p class="hint">正在读取你的技能与连接器…</p>';
  const skills = S.mySkills, conns = S.myConns.filter((c) => placedFor(c, a) || (a.connections || []).includes(c.id));
  const noUse = !a.authority.includes("connector.use");
  return `<fieldset class="checks" id="af-skills"><legend>技能 · 在「技能」页管理</legend>
      ${skills.map((k) => `<label><input type="checkbox" name="skill" value="${esc(k.name)}" ${(a.skills || []).includes(k.name) ? "checked" : ""}>
        <span class="opt">${esc(k.name)}<small>${esc(k.description)}</small></span></label>`).join("")
        || '<p class="hint">技能库里还没有技能。<a href="#skills">去写一个</a>。</p>'}
      <p class="hint">项目里约定的做法（项目技能）会自动给到，重名时项目的优先。它自己在私有目录里攒的技能也会用上。</p>
    </fieldset>
    <fieldset class="checks" id="af-conns"><legend>连接器 · 在「连接器」页授权</legend>
      ${conns.map((c) => `<label><input type="checkbox" name="conn" value="${esc(c.id)}" ${(a.connections || []).includes(c.id) ? "checked" : ""}>
        <span class="opt">${esc(c.name)} ${c.status === "ok" ? "" : connPill(c)}<small>${connWhere(c)}</small></span></label>`).join("")
        || `<p class="hint">${a.device_runtime ? "这台电脑上的这个 AI 工具里还没有配好的服务。" : "你还没有授权云端的连接器。"}<a href="#connectors">去看看</a>。</p>`}
      <p class="hint">${noUse ? '<span class="warn">它没有“使用连接器”的权限，勾了也用不上。</span> ' : ""}委托给别的 Agent 时不会转授；共享项目里默认不开，要在项目的成员栏里打开。</p>
    </fieldset>`;
}

// ---- 我的技能 ----
function renderSkillsView() {
  const list = S.mySkills;
  const users = (name) => mineAgents().filter((a) => (a.skills || []).includes(name));
  $("#skill-list").innerHTML = !list ? '<li class="empty">正在读取…</li>' : list.map((k) => `
    <li class="${S.skillSel === k.name ? "selected" : ""}"><div class="card">
      <button type="button" class="card-main" data-name="${esc(k.name)}" aria-label="查看技能 ${esc(k.name)}">
        <div class="card-head"><span class="ability-ico">${ICON.skill}</span><span class="name">${esc(k.name)}</span></div>
        <p class="card-desc">${esc(k.description)}</p>
        <div class="card-meta">${users(k.name).map((a) => `<span class="tag">${esc(a.name)}</span>`).join("") || '<span class="muted">还没有 Agent 用它</span>'}
          ${k.files.length ? `<span class="muted">${k.files.length} 个附带文件</span>` : ""}</div>
      </button></div></li>`).join("") || '<li class="empty">还没有技能。上传一个标准格式的技能（zip 或文件夹，含 SKILL.md 的 zip 或文件夹）。</li>';
  $("#skill-list").querySelectorAll(".card-main").forEach((b) => b.addEventListener("click", () => {
    S.skillSel = b.dataset.name; renderSkillsView();
  }));
  renderSkillEditor();
}

async function renderSkillEditor() {
  const box = $("#skill-editor");
  if (!S.skillSel) { box.innerHTML = placeholder("选择一个技能看详情，或点“上传技能”。"); return; }
  const x = (S.mySkills || []).find((k) => k.name === S.skillSel);
  if (!x) { S.skillSel = null; box.innerHTML = placeholder("这个技能已删除。"); return; }
  const users = mineAgents().filter((a) => (a.skills || []).includes(x.name));
  box.innerHTML = skillCardHtml(x, users.length ? `${users.map((a) => esc(a.name)).join("、")} 在用。` : "还没有 Agent 用它，在 Agent 编辑页里勾上。", true);
  $("#sk-del", box).addEventListener("click", async () => {
    if (!confirm(`删除技能「${x.name}」？用到它的 Agent 之后就没有这个做法了。`)) return;
    try { await api(`/api/me/skills/${encodeURIComponent(x.name)}`, { method: "DELETE" }); } catch (e) { $(".error", box).textContent = e.message; return; }
    S.skillSel = null; await loadMine(true); await reload(); renderSkillsView();
  });
}

// 技能只展示名字与描述；内容按 Agent Skills 标准（SKILL.md + 可选目录）在别处维护，打包上传
function skillCardHtml(x, note, canDelete) {
  return `<h2 class="panel-title">${esc(x.name)}</h2><p>${esc(x.description)}</p>
    ${note ? `<p class="muted">${note}</p>` : ""}
    ${x.files?.length ? `<p class="hint">${x.files.length} 个附带文件</p>` : ""}
    <p class="hint">更新：重新上传同名的技能。</p><p class="error" role="alert"></p>
    ${canDelete ? '<div class="actions"><button type="button" class="danger" id="sk-del">删除</button></div>' : ""}`;
}

// 选 zip 或文件夹，上传到 base（/api/me/skills 或 /api/projects/<id>/skills）
function pickDefinitionPackage(base, folder) {
  return new Promise((resolve, reject) => {
    const inp = document.createElement("input");
    inp.type = "file";
    inp.oncancel = () => resolve(null);
    if (folder) inp.webkitdirectory = true; else inp.accept = base.startsWith("/api/agents") ? ".zip,application/zip" : ".zip,.skill,application/zip";
    inp.addEventListener("change", async () => {
      const files = [...inp.files];
      if (!files.length) return resolve(null);
      try {
        const isAgent = base.startsWith("/api/agents");
        if (isAgent && (files.length > 1000 || files.reduce((sum, file) => sum + file.size, 0) > 20_000_000)) {
          throw new Error("Agent 包最多 1000 个文件、20 MB");
        }
        const encode = async (file) => {
          const bytes = new Uint8Array(await file.arrayBuffer());
          let raw = "";
          for (let i = 0; i < bytes.length; i += 0x8000) raw += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
          return btoa(raw);
        };
        let res;
        if (isAgent) {
          const packageData = folder
            ? { folderRoot: files[0].webkitRelativePath?.split("/")[0] || undefined,
                files: await Promise.all(files.map(async (f) => ({ path: f.webkitRelativePath || f.name, data: await encode(f) }))) }
            : { zip: await encode(files[0]) };
          res = await api(base + "/upload", { method: "POST", body: packageData, timeoutMs: 300000 });
          res.packageData = packageData;
          res.source = folder ? files[0].webkitRelativePath.split("/")[0] : files[0].name;
        } else if (folder) {
          const body = { files: await Promise.all(files.map(async (f) => ({ path: f.webkitRelativePath || f.name, data: await encode(f) }))) };
          res = await api(`${base}/upload`, { method: "POST", body, timeoutMs: 300000 });
        } else {
          res = await api(`${base}/upload`, { method: "POST", body: files[0], headers: { "Content-Type": "application/zip" }, timeoutMs: 300000 });
        }
        resolve(res);
      } catch (e) { reject(e); }
    });
    inp.click();
  });
}

// ---- 我的连接器 ----
function renderConnectorsView() {
  if (S.devices === undefined) api("/api/devices").then((d) => { S.devices = d; }).catch(() => { S.devices = []; });
  const conns = S.myConns, cat = S.catalog;
  const users = (c) => mineAgents().filter((a) => (a.connections || []).includes(c.id));
  $("#conn-list").innerHTML = !conns ? '<li class="empty">正在读取…</li>' : conns.map((c) => `
    <li class="${S.connSel === c.id ? "selected" : ""}"><div class="card">
      <button type="button" class="card-main" data-id="${esc(c.id)}" aria-label="查看连接器 ${esc(c.name)}">
        <div class="card-head"><span class="ability-ico">${ICON.plug}</span><span class="name">${esc(c.name)}</span>${connPill(c)}</div>
        <p class="card-desc">${c.kind === "cloud" ? esc(c.custom ? "自定义 · MCP · 云端" : c.description || "云端") : `${connWhere(c)} 里配好的服务`}</p>
        <div class="card-meta">${users(c).map((a) => `<span class="tag">${esc(a.name)}</span>`).join("") || '<span class="muted">还没给任何 Agent</span>'}</div>
      </button></div></li>`).join("")
    || '<li class="empty">还没有连接器。在下面授权一个云端服务；你电脑上 Claude Code、Codex、dsh 里配好的服务，连上设备后会自动出现在这里。</li>';
  $("#catalog-list").innerHTML = !cat ? "" : cat.map((k) => {
    const have = (conns || []).filter((c) => c.connector_id === k.id && c.kind === "cloud").length;
    return `<li class="${S.connPanel === k.id ? "selected" : ""}"><div class="card">
      <button type="button" class="card-main" data-add="${esc(k.id)}" aria-label="授权 ${esc(k.name)}">
        <div class="card-head"><span class="ability-ico">${ICON.plug}</span><span class="name">${esc(k.name)}</span>${have ? '<span class="pill">已授权</span>' : ""}</div>
        <p class="card-desc">${esc(k.description || "")}</p>
        <div class="card-meta">${k.skills.length ? `<span class="muted">自带技能</span>${k.skills.map((x) => `<span class="tag" title="${esc(x.description)}">${esc(x.name)}</span>`).join("")}` : ""}</div>
      </button>
      <div class="card-foot"><span class="muted">云端</span><span class="button sm" aria-hidden="true">${have ? "更新授权" : "授权"}</span></div>
    </div></li>`;
  }).join("") || '<li class="empty">部署方还没有提供云端连接器。可以点右上角“自定义连接器”自己接入。</li>';
  $("#conn-list").querySelectorAll(".card-main").forEach((b) => b.addEventListener("click", () => {
    S.connSel = b.dataset.id; S.connPanel = null; renderConnectorsView();
  }));
  $("#catalog-list").querySelectorAll("[data-add]").forEach((b) => b.addEventListener("click", () => {
    S.connPanel = b.dataset.add; S.connSel = null; renderConnectorsView();
  }));
  renderConnDetail();
}

function renderConnDetail() {
  const box = $("#conn-detail");
  if (box.contains(document.activeElement) && document.activeElement.matches("input, textarea")) return;
  if (S.connPanel === "__custom") {
    if (box.querySelector("#custom-form")) return;
    const cloud = mineAgents().filter((a) => !a.device_runtime);
    box.innerHTML = `<h2 class="panel-title">自定义连接器</h2>
      <form class="editor" id="custom-form">
        <div class="field"><label for="cu-name">名字</label><input id="cu-name" name="name" maxlength="60" placeholder="不填就用配置里的服务名">
          <p class="hint">连接器是一个外部服务；怎么接进来是它的接入方式。</p></div>
        <div class="field"><span class="field-label">接入方式</span><div><span class="tag">MCP · 远程（Streamable HTTP）</span></div>
          <p class="hint">自定义连接器目前只能用 MCP 接入，由网络在云端代连。本机启动的 MCP（command）配在你电脑上的 AI 工具里，Matrix 客户端会自动认出来。</p></div>
        <div class="field"><label for="cu-config">MCP 配置</label>
          <textarea id="cu-config" name="config" class="mcp-config" rows="10" required spellcheck="false">${esc(MCP_TEMPLATE_MINE)}</textarea>
          <p class="hint">写法同常见 MCP 客户端里的 mcpServers，一次写一个服务；可以直接粘贴服务文档里给的配置。地址要是 https 的公网地址；内网地址（可以用 http）要部署方先放进白名单。</p></div>
        <fieldset class="checks"><legend>给哪些 Agent 用</legend>
          ${cloud.map((a) => `<label><input type="checkbox" name="agent" value="${esc(a.id)}" ${a.id === S.me?.assistant_id ? "checked" : ""}><span class="opt">${esc(a.name)}</span></label>`).join("") || '<p class="hint">你还没有在云端跑的 Agent。</p>'}
        </fieldset>
        <p class="hint">请求头的值加密保存，Agent 拿不到，页面上之后只显示“&lt;已保存&gt;”。</p>
        <p class="error" role="alert"></p>
        <div class="actions"><button type="submit">添加</button><button type="button" class="ghost" id="cu-cancel">取消</button></div>
      </form>`;
    const f = $("#custom-form", box);
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = f.querySelector("button[type=submit]");
      btn.disabled = true; btn.textContent = "正在试连…";
      try {
        const c = await api("/api/me/connections/custom", { method: "POST", body: { name: f.elements.name.value.trim(), config: f.elements.config.value,
          agent_ids: [...f.querySelectorAll('[name="agent"]:checked')].map((x) => x.value) } });
        S.connPanel = null; S.connSel = c.id; document.activeElement?.blur();
        await loadMine(true); await reload();
      } catch (err) { $(".error", f).textContent = err.message; btn.disabled = false; btn.textContent = "添加"; }
    });
    $("#cu-cancel").addEventListener("click", () => { S.connPanel = null; renderConnectorsView(); });
    return;
  }
  const spec = (S.catalog || []).find((k) => k.id === S.connPanel);
  if (spec) {
    if (box.querySelector(`#auth-form-${CSS.escape(spec.id)}`)) return;
    const cloud = mineAgents().filter((a) => !a.device_runtime);
    box.innerHTML = `<h2 class="panel-title">授权 ${esc(spec.name)}</h2>
      <p class="muted">${esc(spec.description || "")}</p>
      <form class="editor" id="auth-form-${esc(spec.id)}">
        ${spec.fields.map((x) => `<div class="field"><label for="au-${esc(x.key)}">${esc(x.label)}</label>
          <input id="au-${esc(x.key)}" name="${esc(x.key)}" ${x.secret ? 'type="password" autocomplete="off"' : ""} required spellcheck="false"></div>`).join("")
          || '<p class="hint">这个服务不需要填写任何东西。</p>'}
        <fieldset class="checks"><legend>给哪些 Agent 用</legend>
          ${cloud.map((a) => `<label><input type="checkbox" name="agent" value="${esc(a.id)}" ${a.id === S.me?.assistant_id ? "checked" : ""}>
            <span class="opt">${esc(a.name)}<small>${a.authority.includes("connector.use") ? "" : "没有“使用连接器”的权限，勾了也用不上"}</small></span></label>`).join("")
            || '<p class="hint">你还没有在云端跑的 Agent。电脑上的 Agent 用的是那台电脑上配好的服务。</p>'}
        </fieldset>
        <p class="hint">填的内容加密保存，只在 Agent 调用这个服务时由网络带上，Agent 自己拿不到，任何页面也不会再显示。之后可以随时撤销。</p>
        <p class="error" role="alert"></p>
        <div class="actions"><button type="submit">授权</button><button type="button" class="ghost" id="au-cancel">取消</button></div>
      </form>`;
    const f = box.querySelector("form");
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = f.querySelector("button[type=submit]");
      btn.disabled = true; btn.textContent = "正在试连…";
      const values = Object.fromEntries(spec.fields.map((x) => [x.key, f.elements[x.key].value]));
      try {
        const c = await api("/api/me/connections", { method: "POST", body: { connector_id: spec.id, values,
          agent_ids: [...f.querySelectorAll('[name="agent"]:checked')].map((x) => x.value) } });
        S.connPanel = null; S.connSel = c.id;
        document.activeElement?.blur();
        await loadMine(true); await reload();
      } catch (err) { $(".error", f).textContent = err.message; btn.disabled = false; btn.textContent = "授权"; }
    });
    $("#au-cancel").addEventListener("click", () => { S.connPanel = null; renderConnectorsView(); });
    return;
  }
  const c = (S.myConns || []).find((x) => x.id === S.connSel);
  if (!c) { box.innerHTML = placeholder("选择一个连接器查看，或在“可以添加”里授权一个。"); return; }
  const fit = mineAgents().filter((a) => placedFor(c, a) || (a.connections || []).includes(c.id));
  const sig = JSON.stringify([c, fit.map((a) => [a.id, a.connections, a.authority])]);
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.innerHTML = `<h2 class="panel-title">${esc(c.name)} ${connPill(c)}</h2>
    <p class="muted">${c.custom ? "云端 · 自定义 · 接入方式 MCP" : c.kind === "cloud" ? `云端 · ${esc(c.description || "")}` : `${connWhere(c)} 里配好的服务`}</p>
    ${c.error ? `<p class="hint warn">${esc(c.error)}</p>` : ""}
    <form class="editor" id="conn-agents">
      <fieldset class="checks"><legend>给哪些 Agent 用</legend>
        ${fit.map((a) => `<label><input type="checkbox" name="agent" value="${esc(a.id)}" ${(a.connections || []).includes(c.id) ? "checked" : ""}>
          <span class="opt">${esc(a.name)}<small>${a.authority.includes("connector.use") ? "" : "没有“使用连接器”的权限，勾了也用不上"}</small></span></label>`).join("")
          || `<p class="hint">${c.kind === "cloud" ? "你还没有在云端跑的 Agent。" : "还没有 Agent 跑在这台电脑的这个 AI 工具上。"}</p>`}
      </fieldset>
      ${c.skills?.length ? `<p class="hint">自带技能：${c.skills.map((x) => `<span class="tag">${esc(x)}</span>`).join("")}，有这个连接器的那一轮会一起给到。</p>` : ""}
      <p class="hint">${c.kind === "cloud" ? "Agent 调用时由网络带上你的授权，Agent 拿不到授权本身。" : "这一轮允许的服务才会在那台电脑上打开，其余的关着。"}
        共享项目里默认不开，要在那个项目的成员栏里逐个打开。</p>
      <p class="error" role="alert"></p>
      <div class="actions"><button type="submit">保存</button>
        ${c.kind === "cloud" ? '<button type="button" class="ghost" id="conn-check">重新检查</button><button type="button" class="danger" id="conn-del">撤销授权</button>'
          : c.status === "missing" ? '<button type="button" class="danger" id="conn-del">移除</button>' : ""}</div>
    </form>
    ${c.custom ? `<h3>MCP 配置</h3><form class="editor" id="conn-mcp">
      <div class="field"><label for="cm-name">名字</label><input id="cm-name" name="name" maxlength="60" value="${esc(c.name)}"></div>
      <div class="field"><label for="cm-config">配置<span class="muted"> · 接入方式：MCP，远程（Streamable HTTP）</span></label>
        <textarea id="cm-config" name="config" class="mcp-config" rows="9" spellcheck="false">${esc(JSON.stringify({ mcpServers: { [c.name]: c.config } }, null, 2))}</textarea>
        <p class="hint">请求头的值显示为“&lt;已保存&gt;”，不改就原样留着；要换就直接写新的值。</p></div>
      <p class="error" role="alert"></p>
      <div class="actions"><button type="submit">保存配置</button></div></form>` : ""}
    ${c.kind === "cloud" ? '<h3>最近的调用</h3><div id="conn-calls"><p class="muted">正在读取…</p></div>' : ""}`;
  $("#conn-mcp")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const m = e.target, btn = m.querySelector("button[type=submit]");
    btn.disabled = true; btn.textContent = "正在试连…";
    try {
      await api(`/api/me/connections/${c.id}/custom`, { method: "PUT", body: { name: m.elements.name.value.trim(), config: m.elements.config.value } });
      box.dataset.sig = ""; await loadMine(true); await reload();
    } catch (err) { $(".error", m).textContent = err.message; btn.disabled = false; btn.textContent = "保存配置"; }
  });
  const f = $("#conn-agents"), err = (e) => { $(".error", f).textContent = e.message; };
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    const want = new Set([...f.querySelectorAll('[name="agent"]:checked')].map((x) => x.value));
    try {
      for (const a of fit) {
        const has = (a.connections || []).includes(c.id);
        if (has === want.has(a.id)) continue;
        const next = has ? a.connections.filter((x) => x !== c.id) : [...(a.connections || []), c.id];
        await api(`/api/agents/${a.id}`, { method: "PATCH", body: { connections: next } });
      }
      box.dataset.sig = ""; await reload(); await loadMine(true);
    } catch (e2) { err(e2); }
  });
  $("#conn-check")?.addEventListener("click", async (e) => {
    e.target.disabled = true; e.target.textContent = "正在检查…";
    try { await api(`/api/me/connections/${c.id}/check`, { method: "POST", body: {} }); box.dataset.sig = ""; await loadMine(true); }
    catch (e2) { err(e2); e.target.disabled = false; e.target.textContent = "重新检查"; }
  });
  $("#conn-del")?.addEventListener("click", async () => {
    if (!confirm(c.kind === "cloud" ? `撤销 ${c.name} 的授权？保存的授权会删除，所有 Agent 和项目里都不再能用。` : `移除 ${c.name}？那台电脑再报告它时会重新出现。`)) return;
    try { await api(`/api/me/connections/${c.id}`, { method: "DELETE" }); S.connSel = null; box.dataset.sig = ""; await loadMine(true); await reload(); }
    catch (e2) { err(e2); }
  });
  if (c.kind === "cloud") {
    api(`/api/me/connections/${c.id}/calls`).then((calls) => {
      const el = $("#conn-calls");
      if (!el) return;
      el.innerHTML = calls.length ? `<ul class="calls">${calls.slice(-20).reverse().map((x) => `<li><span class="${x.ok ? "ok" : "bad"}">${x.ok ? "✓" : "✗"}</span>
        <b>${esc(x.agent)}</b> <code>${esc(x.tool)}</code><span class="muted">${time(x.ts)} · ${x.ms} ms</span></li>`).join("")}</ul>
        <p class="hint">只记下谁、什么时候、调了哪个工具，不记内容。</p>` : '<p class="muted">还没有调用。</p>';
    }).catch(() => {});
  }
}

// 设备详情里：这台电脑上各 AI 工具里配好的服务
function devConnsHtml(d) {
  const list = (S.myConns || []).filter((c) => c.where === d.id);
  if (!list.length) return "";
  return `<dl><dt>配好的服务</dt><dd>${list.map((c) => `<a class="tag" href="#connectors" data-conn="${esc(c.id)}">${esc(c.name)} · ${esc(c.harness_name || "")}</a>`).join("")}</dd></dl>`;
}

// ---------- 弹出框：次级信息（详情、编辑器、成员与档案）不占常驻侧栏 ----------
// 各详情区照旧由各自的 render 函数填充；有实际内容（不是占位提示）就弹出，关闭时清掉对应的选中状态。
const MODAL_CLOSE = {
  "net-detail": () => { S.sel = null; renderGraph(); },
  "board-detail": () => { S.reqSel = null; S.taskSel = null; renderBoard(); },
  "agent-editor": () => { S.agentSel = null; S.agentNew = false; renderAgents(); renderAgentEditor(true); },
  "skill-editor": () => { S.skillSel = null; renderSkillsView(); },
  "routine-detail": () => { S.routineSel = null; S.routineRuns = null; renderRoutinesView(); },
  "conn-detail": () => { S.connSel = null; S.connPanel = null; $("#conn-detail").dataset.sig = ""; renderConnectorsView(); },
  "project-editor": () => { S.projectEdit = false; S.projectNew = false; renderProjectEditor(true); },
  "device-detail": () => {
    S.devicePanel = null; S.deviceSel = null;
    if (location.hash.startsWith("#pair=")) history.replaceState(null, "", "#devices");
    renderDevicesView();
  },
};
function closeModal(box) {
  if (box.classList.contains("chat-side")) { box.classList.remove("open"); syncBackdrop(); return; }
  MODAL_CLOSE[box.id]?.();
}
function syncBackdrop() {
  const open = [...document.querySelectorAll(".side.open")].some((b) => !b.closest(".view[hidden]"));
  $("#modal-backdrop").hidden = !open;
}
function setupModals() {
  const bd = document.createElement("div");
  bd.id = "modal-backdrop"; bd.className = "modal-backdrop"; bd.hidden = true;
  bd.addEventListener("click", () => { const b = topModal(); if (b) closeModal(b); });
  document.body.append(bd);
  document.querySelectorAll(".side").forEach((box) => {
    box.setAttribute("role", "dialog"); box.setAttribute("aria-modal", "true"); box.tabIndex = -1;
    const ensureX = () => {
      if (box.querySelector(":scope > .modal-x")) return;
      const x = document.createElement("button");
      x.type = "button"; x.className = "ghost icon modal-x"; x.setAttribute("aria-label", "关闭"); x.textContent = "×";
      x.addEventListener("click", () => closeModal(box));
      box.prepend(x);
    };
    ensureX();
    if (box.classList.contains("chat-side")) {
      new MutationObserver(syncBackdrop).observe(box, { attributes: true, attributeFilter: ["class"] });
      return;
    }
    new MutationObserver(() => {
      ensureX();
      const kids = [...box.children].filter((k) => !k.classList.contains("modal-x"));
      const has = kids.length > 0 && !(kids.length === 1 && kids[0].classList.contains("placeholder"));
      const was = box.classList.contains("open");
      box.classList.toggle("open", has);
      if (has && !was) box.focus({ preventScroll: true });
      syncBackdrop();
    }).observe(box, { childList: true });
  });
  // 切换视图时只显示当前视图里的弹出框
  document.querySelectorAll(".view").forEach((v) =>
    new MutationObserver(syncBackdrop).observe(v, { attributes: true, attributeFilter: ["hidden"] }));
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (e.target.closest?.(".mention-pop") || !$("#mention-pop").hidden) return;
    const b = topModal(); if (b) { e.preventDefault(); closeModal(b); }
  });
}
const topModal = () => [...document.querySelectorAll(".side.open")].find((b) => !b.closest(".view[hidden]"));
setupModals();
