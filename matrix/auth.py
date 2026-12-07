"""用户与登录：邮箱 + 密码（scrypt，仅标准库），或公司账号（`sso_login`，身份由 matrix/login 的驱动认定）；
登录令牌经 HttpOnly cookie 传递，状态里只存它的 sha256（docs/control-plane.md 第 8 节，阶段 C0 的一部分）：
状态文件或备份泄露不等于会话泄露。闲置 `SESSION_IDLE_S` 或登录满 `SESSION_MAX_S` 就过期；令牌在退出登录时作废。

还没有：邮箱验证、CSRF 令牌、登录限流（见 docs/reference/security.md 第一条）。忘了密码由管理员发一条一次性的重置链接
（`issue_reset` / `reset_password`），用户自己设新密码，管理员看不到新密码。
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from typing import Any, Callable

from .models import Device, User, new_id
from .store import Store

COOKIE = "matrix_session"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}
SESSION_IDLE_S = 7 * 24 * 3600     # 闲置这么久没用就过期
SESSION_MAX_S = 30 * 24 * 3600     # 登录满这么久一律过期（和 cookie 的 max_age 一致），要重新登录
SESSION_TOUCH_S = 3600             # “最近用过”最多每小时记一次：每个请求都记会让每个请求都保存一次状态


class AuthError(ValueError):
    pass


def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, **SCRYPT).hex()


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _check_password(password: str) -> None:
    if len(password) < 8:
        raise AuthError("密码至少 8 位")


def register(store: Store, email: str, password: str) -> tuple[User, str, bool]:
    """建用户并登录；返回 (用户, 登录令牌, 是否第一个用户)。第一个用户认领所有无主的旧数据。"""
    email = normalize_email(email)
    if not EMAIL_RE.match(email):
        raise AuthError("邮箱格式不对")
    _check_password(password)
    salt = secrets.token_bytes(16)
    with store.lock:
        if any(u.email == email for u in store.users.values()):
            raise AuthError("这个邮箱已经注册过")
        first = not store.users
        user = User(id=new_id("user"), email=email, password_hash=_hash(password, salt), salt=salt.hex())
        store.users[user.id] = user
        if first:
            store.claim_orphans(user.id)
        token = _new_session(store, user.id)
        store.save()
    return user, token, first


def login(store: Store, email: str, password: str) -> tuple[User, str]:
    email = normalize_email(email)
    with store.lock:
        user = next((u for u in store.users.values() if u.email == email), None)
        # 不存在的邮箱也算一次哈希，不让响应时间暴露邮箱是否注册过
        expected = user.password_hash if user else _hash(password, b"0" * 16)
        got = _hash(password, bytes.fromhex(user.salt) if user and user.salt else b"1" * 16)
        if user is None or not user.password_hash or not hmac.compare_digest(expected, got):
            raise AuthError("邮箱或密码不对")
        token = _new_session(store, user.id)
        store.save()
    return user, token


def session_hash(token: str) -> str:
    """登录令牌 → 状态里的键。令牌本身只在 cookie 里。"""
    return hashlib.sha256(token.encode()).hexdigest()


def session_expired(s: dict[str, Any], now: float) -> bool:
    created = float(s.get("created_at") or 0)
    seen = float(s.get("last_seen") or created)
    return now - created > SESSION_MAX_S or now - seen > SESSION_IDLE_S


def logout(store: Store, token: str | None) -> None:
    with store.lock:
        if token and store.sessions.pop(session_hash(token), None) is not None:
            store.save()


def user_of(store: Store, token: str | None) -> User | None:
    """cookie 里的令牌 → 用户。过期的顺手删掉；还有效的每小时最多记一次“最近用过”。"""
    if not token:
        return None
    h, now = session_hash(token), time.time()
    s = store.sessions.get(h)
    if s is None:
        return None
    if session_expired(s, now) or now - float(s.get("last_seen") or 0) > SESSION_TOUCH_S:
        with store.lock:
            s = store.sessions.get(h)
            if s is None:
                return None
            if session_expired(s, now):
                del store.sessions[h]
                store.save()
                return None
            if now - float(s.get("last_seen") or 0) > SESSION_TOUCH_S:
                s["last_seen"] = now
                store.save()
    u = store.users.get(s["user_id"])
    return u


# ---- 公司账号登录（docs/login-driver-authoring.md）----
def sso_login(store: Store, provider: str, subject: str, email: str, *, auto_create: bool = True,
              link_by_email: bool = False, allow_domains: tuple[str, ...] = ()) -> tuple[User, str, bool]:
    """身份系统认定的人（登录入口 provider 下的 subject）→ Matrix 用户，并登录；返回 (用户, 登录令牌, 是否新建)。
    对人的规则在 sso_user。"""
    with store.lock:
        user, created = sso_user(store, provider, subject, email, auto_create=auto_create,
                                 link_by_email=link_by_email, allow_domains=allow_domains)
        token = _new_session(store, user.id)
        store.save()
    return user, token, created


def sso_user(store: Store, provider: str, subject: str, email: str, *, auto_create: bool = True,
             link_by_email: bool = False, allow_domains: tuple[str, ...] = ()) -> tuple[User, bool]:
    """身份系统认定的人 → Matrix 用户（不登录）；返回 (用户, 是否新建)。公司账号登录与外部系统带着用户凭据调接口共用。

    先按绑定找（入口 + 标识）；没绑定过的按邮箱：邮箱没人用就新建（auto_create），已有账号的只有部署方打开
    link_by_email 才绑上去，否则拒绝（不然谁能在身份系统里填上别人的邮箱，谁就能进别人的账号）。
    绑定以后只认标识：身份系统里改了邮箱，Matrix 里的邮箱不跟着变。
    """
    subject, email = str(subject).strip(), normalize_email(email)
    with store.lock:
        user = next((u for u in store.users.values() if u.sso.get(provider) == subject), None) if subject else None
        created = False
        if user is None:
            if not subject or not EMAIL_RE.match(email):
                raise AuthError("公司账号没有给出可用的邮箱")
            if allow_domains and email.rsplit("@", 1)[1] not in allow_domains:
                raise AuthError("这个邮箱域名不能登录这里")
            user = next((u for u in store.users.values() if u.email == email), None)
            if user is not None:
                if not link_by_email or user.sso.get(provider):
                    raise AuthError(f"{email} 已经有账号，但没有和这个公司账号绑定，请联系管理员")
                user.sso[provider] = subject
            elif not auto_create:
                raise AuthError("还没有你的账号，请联系管理员")
            else:
                first = not store.users
                user = User(id=new_id("user"), email=email, password_hash="", salt="", sso={provider: subject})
                store.users[user.id] = user
                if first:
                    store.claim_orphans(user.id)
                created = True
            store.save()
    return user, created


# ---- 管理员重置密码：一次性链接，用户自己设新密码 ----
# 链接里的令牌只在签发时返回一次，state.json 里只存 sha256；每人同时只有一条（再发一条，旧的作废），
# RESET_TTL_S 内有效，用过即作废。重置后这个人所有的登录都失效（端侧连接器令牌不受影响，在“设备”里另行吊销）。
RESET_TTL_S = 24 * 3600


def _reset_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_reset(store: Store, user_id: str, by: str | None = None) -> tuple[str, float]:
    """给 user_id 签发重置令牌；返回 (令牌明文, 过期时间)。调用方负责确认 by 是管理员。"""
    token = secrets.token_urlsafe(32)
    now = time.time()
    with store.lock:
        if user_id not in store.users:
            raise AuthError("用户不存在")
        for h in [h for h, r in store.resets.items() if r["user_id"] == user_id]:
            del store.resets[h]
        store.resets[_reset_hash(token)] = {"user_id": user_id, "by": by, "created_at": now,
                                            "expires_at": now + RESET_TTL_S}
        store.save()
    return token, now + RESET_TTL_S


def _reset_entry(store: Store, token: str) -> tuple[str, User]:
    """调用方持有锁。有效的令牌 → (哈希, 用户)；过期的顺手删掉。"""
    h = _reset_hash(token or "")
    r = store.resets.get(h)
    user = store.users.get(r["user_id"]) if r else None
    if r is not None and (user is None or r["expires_at"] <= time.time()):
        del store.resets[h]
        store.save()
        user = None
    if user is None:
        raise AuthError("重置链接无效或已过期，请找管理员重新发一条")
    return h, user


def reset_info(store: Store, token: str) -> str:
    """重置页显示是哪个账号：令牌有效时返回邮箱。"""
    with store.lock:
        return _reset_entry(store, token)[1].email


def reset_password(store: Store, token: str, password: str) -> tuple[User, str]:
    """用重置令牌设新密码：令牌作废、这个人原有的登录全部失效，再登录一次；返回 (用户, 新的登录令牌)。"""
    _check_password(password)
    salt = secrets.token_bytes(16)
    digest = _hash(password, salt)  # 在锁外算：scrypt 慢
    with store.lock:
        h, user = _reset_entry(store, token)
        del store.resets[h]
        user.password_hash, user.salt = digest, salt.hex()
        store.sessions = {t: s for t, s in store.sessions.items() if s["user_id"] != user.id}
        session = _new_session(store, user.id)
        store.save()
    return user, session


# ---- 端侧连接器令牌（与登录 cookie 分开：可多条、按设备吊销、不随退出登录失效） ----
def _device_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_device_token(store: Store, user_id: str, name: str = "") -> tuple[Device, str]:
    """签发一个连接器令牌；明文只在这里返回一次，之后只存哈希。"""
    token = secrets.token_urlsafe(32)
    dev = Device(id=new_id("dev"), user_id=user_id, name=(name.strip() or "未命名设备")[:80],
                 token_hash=_device_hash(token))
    with store.lock:
        store.devices[dev.id] = dev
        store.save()
    return dev, token


def device_of(store: Store, token: str | None) -> Device | None:
    """令牌 → 设备；吊销的不认。"""
    if not token:
        return None
    h = _device_hash(token)
    for d in store.devices.values():
        if d.revoked_at is None and hmac.compare_digest(d.token_hash, h):
            return d
    return None


def revoke_device(store: Store, device_id: str, actor: str | None) -> Device:
    with store.lock:
        d = store.devices.get(device_id)
        if d is None or (actor is not None and d.user_id != actor):
            raise AuthError("设备不存在")
        if not d.revoked:
            d.revoked_at = time.time()
            store.save()
    return d


# ---- 设备码配对（docs/device-runtimes.md 第 2.5 节） ----
# 连接器申请一对码：device_code 是它自己轮询用的密钥（高熵，不给人看），user_code 显示给人、在已登录的网页里批准。
# 批准即签发一条普通设备令牌，经轮询只交付一次。全在内存里：服务重启后没批准的申请作废，连接器重新 setup 即可。
PAIR_TTL_S = 600
PAIR_INTERVAL_S = 2
PAIR_MAX_PENDING = 64     # 申请不需要登录：同时等待的申请有上限
PAIR_MAX_MISSES = 10      # 每个用户在 PAIR_TTL_S 内最多输错这么多次用户码（码只有 8 位，挡住逐个试）
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 去掉易混的 0/O、1/I


class PairingLimit(AuthError):
    """申请太多 / 输错太多。"""


def normalize_user_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def display_user_code(code: str) -> str:
    return f"{code[:4]}-{code[4:]}"


class Pairings:
    def __init__(self, now: Any = time.time):
        self.now = now
        self._lock = threading.Lock()
        self._by_device: dict[str, dict[str, Any]] = {}   # device_code -> 申请
        self._misses: dict[str, list[float]] = {}         # user_id -> 输错的时间

    def _sweep(self) -> None:
        """调用方持有锁。"""
        t = self.now()
        for k in [k for k, p in self._by_device.items() if p["expires_at"] <= t]:
            del self._by_device[k]

    def start(self, name: str, hostname: str, harnesses: list[str],
              agent: dict[str, Any] | None = None) -> dict[str, Any]:
        """`agent`：批准时顺带建好、绑到这台设备上的 Agent（一键创建，docs/device-runtimes.md 第 2.8 节）。"""
        with self._lock:
            self._sweep()
            if sum(p["status"] == "pending" for p in self._by_device.values()) >= PAIR_MAX_PENDING:
                raise PairingLimit("配对申请太多，请稍后再试")
            user_code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
            device_code = secrets.token_urlsafe(32)
            self._by_device[device_code] = {
                "user_code": user_code, "status": "pending", "expires_at": self.now() + PAIR_TTL_S,
                "name": name, "hostname": hostname, "harnesses": harnesses, "agent": agent,
                "created_at": self.now()}
        return {"device_code": device_code, "user_code": display_user_code(user_code),
                "expires_in": PAIR_TTL_S, "interval": PAIR_INTERVAL_S}

    def lookup(self, user_code: str, user_id: str) -> tuple[str, dict[str, Any]]:
        """人输入的码 → 等待中的申请。输错计数；超限后一律不受理（含正确的码）。"""
        code = normalize_user_code(user_code)
        with self._lock:
            self._sweep()
            t = self.now()
            misses = [m for m in self._misses.get(user_id, []) if m > t - PAIR_TTL_S]
            self._misses[user_id] = misses
            if len(misses) >= PAIR_MAX_MISSES:
                raise PairingLimit("输错次数太多，请稍后再试")
            for device_code, p in self._by_device.items():
                if p["status"] == "pending" and hmac.compare_digest(p["user_code"], code):
                    return device_code, p
            misses.append(t)
        raise AuthError("配对码不存在或已过期")

    def view(self, p: dict[str, Any]) -> dict[str, Any]:
        """批准页看到的内容：不含 device_code。"""
        return {"user_code": display_user_code(p["user_code"]), "name": p["name"], "hostname": p["hostname"],
                "harnesses": list(p["harnesses"]), "created_at": p["created_at"], "expires_at": p["expires_at"],
                "agent": ({k: p["agent"].get(k) for k in ("name", "description", "harness", "workspace", "authority")}
                          if p.get("agent") else None)}

    def approve(self, store: Store, user_code: str, user_id: str, name: str = "",
                bind: Callable[[Device], dict[str, Any]] | None = None) -> Device:
        """`bind`：设备建好后、令牌交付前要一起做成的事（一键创建的 Agent），返回的内容并进轮询结果。
        它失败时吊销刚建的设备、申请留在等待中：连接器不会拿到一个马上作废的令牌，人可以改了再批准或拒绝。"""
        device_code, p = self.lookup(user_code, user_id)
        dev, token = issue_device_token(store, user_id, name.strip() or p["name"])
        with store.lock:
            dev.hostname, dev.harnesses = p["hostname"], list(p["harnesses"])
            store.save()
        try:
            extra = bind(dev) if bind is not None else {}
        except Exception:
            revoke_device(store, dev.id, user_id)
            raise
        with self._lock:
            p.update(status="approved", token=token, device_id=dev.id, name=dev.name, email=email_of(store, user_id),
                     extra=extra)
        return dev

    def deny(self, user_code: str, user_id: str) -> None:
        _, p = self.lookup(user_code, user_id)
        with self._lock:
            p["status"] = "denied"

    def poll(self, device_code: str) -> dict[str, Any]:
        """连接器轮询。批准后的令牌只交付一次；拒绝也只报告一次。"""
        with self._lock:
            self._sweep()
            p = self._by_device.get(device_code or "")
            if p is None:
                return {"status": "expired"}
            if p["status"] == "pending":
                return {"status": "pending"}
            del self._by_device[device_code]
            if p["status"] == "denied":
                return {"status": "denied"}
            return {"status": "approved", "token": p["token"], "device_id": p["device_id"],
                    "device_name": p["name"], "email": p["email"], **p.get("extra", {})}


# ---- 一次性配对令牌（docs/device-runtimes.md 第 2.8 节） ----
# 已登录的人（或业务系统的后端替他，login.json 的 api_keys）签一条一次性令牌，交给他自己的设备；设备凭它直接换到
# 设备令牌，不用在网页里输配对码。签令牌的人就是设备的所有者；可以顺带一份 Agent 规格，兑换时建好并绑到这台设备上。
# 和设备码配对一样只在内存里：服务重启后没用过的令牌作废，重新签一条即可。
ENROLL_TTL_S = 600
ENROLL_MAX_PER_USER = 16   # 每个用户同时没用过的令牌有上限


def _enroll_hash(code: str) -> str:
    return hashlib.sha256(("enroll:" + code).encode()).hexdigest()


class Enrollments:
    def __init__(self, now: Any = time.time):
        self.now = now
        self._lock = threading.Lock()
        self._by_hash: dict[str, dict[str, Any]] = {}   # sha256(令牌) -> {user_id, name, agent, expires_at}

    def _sweep(self) -> None:
        """调用方持有锁。"""
        t = self.now()
        for k in [k for k, e in self._by_hash.items() if e["expires_at"] <= t]:
            del self._by_hash[k]

    def issue(self, user_id: str, name: str = "", agent: dict[str, Any] | None = None) -> dict[str, Any]:
        """签一条令牌；明文只在这里返回一次。"""
        with self._lock:
            self._sweep()
            if sum(e["user_id"] == user_id for e in self._by_hash.values()) >= ENROLL_MAX_PER_USER:
                raise PairingLimit("没用过的配对令牌太多，请稍后再试")
            code = secrets.token_urlsafe(32)
            self._by_hash[_enroll_hash(code)] = {"user_id": user_id, "name": name, "agent": agent,
                                                 "expires_at": self.now() + ENROLL_TTL_S}
        return {"code": code, "expires_in": ENROLL_TTL_S}

    def take(self, code: str) -> dict[str, Any]:
        """取走令牌（只能用一次）。兑换中途失败、令牌还该能用时调用方用 put_back 放回去。"""
        with self._lock:
            self._sweep()
            e = self._by_hash.pop(_enroll_hash(code or ""), None)
        if e is None:
            raise AuthError("配对令牌不存在、已用过或已过期")
        return {**e, "_hash": _enroll_hash(code)}

    def put_back(self, e: dict[str, Any]) -> None:
        with self._lock:
            if e["expires_at"] > self.now():
                self._by_hash[e["_hash"]] = {k: v for k, v in e.items() if k != "_hash"}


def email_of(store: Store, user_id: str) -> str:
    u = store.users.get(user_id)
    return u.email if u is not None else ""




def _new_session(store: Store, user_id: str) -> str:
    """调用方持有锁。返回令牌明文（只进 cookie），状态里只记它的 sha256。顺手清掉已经过期的登录。"""
    token, now = secrets.token_urlsafe(32), time.time()
    for h in [h for h, s in store.sessions.items() if session_expired(s, now)]:
        del store.sessions[h]
    store.sessions[session_hash(token)] = {"user_id": user_id, "created_at": now, "last_seen": now}
    return token
