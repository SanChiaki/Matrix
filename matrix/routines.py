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
