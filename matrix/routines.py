"""定时任务的时间计算（docs/scheduled-tasks.md 第 8 节）：纯函数，不碰网络状态。

- cron 是五段（`plugins.parse_cron`），按 IANA 时区的墙上时间算；时区为空用部署默认（服务器本地时间），与插件的定时触发一致。
- 夏令时：拨快跳过的那一分钟不存在，不触发；拨慢重复的那一小时只算第一次（`fold == 0`）。
- 错过补跑：只补最近一次，宽限 `min(周期的一半, 2 小时)`。
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import plugins as pluginfs

GRACE_MAX_S = 2 * 3600       # 错过补跑的最长宽限
SEARCH_DAYS = 366 * 8 + 2    # 找下一次到点最多往后看多少天：2 月 29 日最长要等 8 年（2096 → 2104，2100 年不闰）


class RoutineTimeError(ValueError):
    pass


def zone(tz: str) -> ZoneInfo | None:
    """时区名 → ZoneInfo；空 = 部署默认（None）。不认识的时区报错。"""
    tz = (tz or "").strip()
    if not tz:
        return None
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise RoutineTimeError(f"不认识的时区：{tz!r}（写 IANA 时区名，如 Asia/Shanghai）") from e


def parse(cron: str) -> tuple[set[int], ...]:
    """人建的定时任务：最低间隔 1 分钟。"""
    try:
        return pluginfs.parse_cron(" ".join(cron.split()), min_gap=False)
    except pluginfs.PluginError as e:
        raise RoutineTimeError(str(e)) from None


def wall(ts: float, tz: str = "") -> datetime:
    """时间戳 → 那个时区的墙上时间（不带时区的 datetime，fold 标出重复的那一小时）。"""
    z = zone(tz)
    if z is None:
        return datetime.fromtimestamp(ts)
    return datetime.fromtimestamp(ts, z).replace(tzinfo=None, fold=datetime.fromtimestamp(ts, z).fold)


def _ts(dt: datetime, tz: str) -> float | None:
    """墙上时间 → 时间戳；这个时刻在那个时区不存在（夏令时拨快跳过）时返回 None。"""
    z = zone(tz)
    if z is None:
        ts = time.mktime((*dt.timetuple()[:8], -1))
    else:
        ts = dt.replace(tzinfo=z, fold=0).timestamp()
    back = wall(ts, tz)
    return ts if back.replace(fold=0) == dt.replace(fold=0) else None


def due(parsed: tuple[set[int], ...], ts: float, tz: str = "") -> bool:
    """这一分钟到不到点；重复的那一小时的第二次不算。"""
    w = wall(ts, tz)
    return not w.fold and pluginfs.cron_match(parsed, w.timetuple())


def _day_ok(parsed: tuple[set[int], ...], d: date) -> bool:
    _, _, dom, mon, dow = parsed
    if d.month not in mon:
        return False
    wd = (d.weekday() + 1) % 7
    return (d.day in dom or wd in dow) if (len(dom) < 31 and len(dow) < 8) else (d.day in dom and wd in dow)


def next_after(cron: str, ts: float, tz: str = "") -> float | None:
    """ts 之后（不含 ts 所在的那一分钟）的下一次到点；找不到（比如 2 月 30 日）返回 None。"""
    parsed = parse(cron)
    minutes, hours = sorted(parsed[0]), sorted(parsed[1])
    start = wall(ts, tz).replace(second=0, microsecond=0, fold=0) + timedelta(minutes=1)
    for i in range(SEARCH_DAYS):
        d = start.date() + timedelta(days=i)
        if not _day_ok(parsed, d):
            continue
        for h in hours:
            if i == 0 and h < start.hour:
                continue
            for m in minutes:
                if i == 0 and h == start.hour and m < start.minute:
                    continue
                cand = _ts(datetime(d.year, d.month, d.day, h, m), tz)
                if cand is not None and cand > ts:
                    return cand
    return None


def upcoming(cron: str, ts: float, tz: str = "", n: int = 3) -> list[float]:
    out: list[float] = []
    while len(out) < n:
        nxt = next_after(cron, out[-1] if out else ts, tz)
        if nxt is None:
            break
        out.append(nxt)
    return out


def latest_before(cron: str, ts: float, tz: str = "", window_s: float = GRACE_MAX_S) -> float | None:
    """ts 那一分钟之前、window_s 以内最近的一次到点（按分钟往回找）。"""
    parsed = parse(cron)
    base = int(ts // 60) * 60
    for k in range(1, int(window_s // 60) + 1):
        cand = base - k * 60
        if due(parsed, cand, tz):
            return float(cand)
    return None


def grace(cron: str, due_ts: float, tz: str = "") -> float:
    """错过补跑的宽限：周期的一半，最多 2 小时。一次性的（cron 为空）是 2 小时。"""
    if not cron:
        return GRACE_MAX_S
    nxt = next_after(cron, due_ts, tz)
    return GRACE_MAX_S if nxt is None else min((nxt - due_ts) / 2, GRACE_MAX_S)


# ================= 给人看的说法 =================
_WEEK = "日一二三四五六日"   # cron 的周几：0 和 7 都是周日


def _items(tok: str, lo: int, hi: int) -> list[tuple[int, int, int]] | None:
    """一段 → [(起, 止, 步长)]；`*` 是 None。"""
    if tok == "*":
        return None
    out = []
    for item in tok.split(","):
        rng, _, step = item.partition("/")
        a, b = (lo, hi) if rng == "*" else ((int(x) for x in rng.split("-", 1)) if "-" in rng else (int(rng), int(rng)))
        out.append((a, b, int(step) if step else 1))
    return out


def _list(items: list[tuple[int, int, int]], name, unit: str = "", every: str = "") -> str:
    """几个值 / 范围连起来说：1、15 号；1 到 5、10 号；9 点到 18 点；周一到周五。every 是步长的单位（分钟、小时、天）。"""
    u = f" {unit}" if unit else ""
    words = []
    for a, b, st in items:
        if a == b:
            words.append(f"{name(a)}{u}")
        else:
            span = f"{name(a)}{u}到 {name(b)}{u}" if unit else f"{name(a)}到{name(b)}"
            words.append(span if st == 1 else f"{span}每 {st} {every}")
    text = "、".join(words)
    # 同一个单位只在最后写一次：1 号、15 号 → 1、15 号（没有范围时）
    if unit and all(a == b for a, b, _ in items):
        text = "、".join(name(a) for a, _, _ in items) + u
    return text


def _weekdays(vals: set[int]) -> str:
    """周几的集合，从周一排到周日，连着三天以上说成范围：周一、周三、周五；周五到周日；周日、周二、周四、周六。"""
    order = sorted(7 if v == 0 else v for v in vals)
    runs: list[list[int]] = []
    for v in order:
        if runs and v == runs[-1][-1] + 1:
            runs[-1].append(v)
        else:
            runs.append([v])
    name = lambda v: f"周{_WEEK[v]}"  # noqa: E731
    return "、".join(f"{name(r[0])}到{name(r[-1])}" if len(r) >= 3 else "、".join(map(name, r)) for r in runs)


def describe(cron: str) -> str:
    """五段 cron 说成中文：工作日 09:00、每月 1、15 号 08:00、工作日 9 点到 18 点，每 15 分钟……
    写法不对时抛 RoutineTimeError。"""
    parse(cron)  # 先校验
    m, h, dom, mon, dow = " ".join(cron.split()).split()
    mi, hi_ = _items(m, 0, 59), _items(h, 0, 23)
    di, mo, wi = _items(dom, 1, 31), _items(mon, 1, 12), _items(dow, 0, 7)
    single = lambda it: it is not None and len(it) == 1 and it[0][0] == it[0][1]  # noqa: E731
    step_only = lambda tok: tok.startswith("*/")  # noqa: E731
    # 时间：几点几分
    if single(mi) and single(hi_):
        time_ = f"{hi_[0][0]:02d}:{mi[0][0]:02d}"
    else:
        hours = "" if hi_ is None else f"每 {h[2:]} 小时" if step_only(h) else _list(hi_, str, "点", "小时")
        if mi is None:
            mins = "每分钟"
        elif step_only(m):
            mins = f"每 {m[2:]} 分钟"
        elif single(mi):
            mins = f"第 {mi[0][0]} 分"
        else:
            mins = "第 " + _list(mi, str, "分", "分钟")
        if not hours:
            time_ = f"每小时{mins}" if single(mi) else mins
        elif single(mi):
            whole = mi[0][0] == 0
            time_ = f"{hours}，{'整点' if whole else mins}" if (step_only(h) or not single(hi_)) else f"{hours}的{mins}"
        else:
            time_ = f"{hours}，{mins}"
    # 哪些天
    days = ""
    if wi is not None:
        vals = {0 if v == 7 else v for a, b, st in wi for v in range(a, b + 1, st)}
        if vals == {1, 2, 3, 4, 5}:
            days = "工作日"
        elif vals == {0, 6}:
            days = "周末"
        elif vals != set(range(7)):
            days = ("每" if len(vals) == 1 else "") + _weekdays(vals)
    if di is not None:
        d = ("每月 " if mo is None else "") + f"1 号起每 {dom[2:]} 天" if step_only(dom) else ("每月 " if mo is None else "") + _list(di, str, "号", "天")
        days = f"{d}或{days}" if days else d
    if not days and single(mi) and single(hi_):
        days = "每天"
    if mo is not None:
        months = f"每 {mon[2:]} 个月" if step_only(mon) else _list(mo, str, "月", "个月")
        days = (f"{months} {days}" if days[0].isdigit() else f"{months}的{days}") if days else months
    return f"{days} {time_}" if days else time_
