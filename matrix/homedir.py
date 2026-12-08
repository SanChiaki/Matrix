"""Agent 私有目录的挂载与写回：云侧（engine）与端侧（connector）共用同一套语义。

私有目录在每次运行时拷进工作目录的 `agent-home/`（沙箱只允许写工作目录），运行后按文件三方比较写回：
这次运行改了、而私有目录里同一文件在这期间也被别的运行改过，就把这次的版本另存为冲突副本，不覆盖别人的修改。
没有 `file.write` 时只拷入、不写回（只读）。调用方负责按 Agent 加锁。

云侧可以只挂一部分（`hide`，按来源场合决定，见 flow.py）：没挂的文件这次运行看不到，写回时同名的一律另存为冲突副本，
不会覆盖；`frozen` 前缀下的改动不写回（有别人的场合里技能只读）。

改没改先看（大小，修改时间）。修改时间的精度有限（Windows、FAT 粗到毫秒甚至 2 秒）：拍快照时刚改过的文件，
同一个时刻里再改一次、大小又没变，单看这两项就漏了。所以快照时修改时间还很新（`RACY_S` 以内）的文件另记内容的 sha，
比对时大小、时间都一样就再比内容（参照 git 的 racy clean）。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path


RACY_S = 3   # 修改时间离拍快照不到这么久的文件另记内容 sha

Fp = tuple[int, int, str]   # （大小，修改时间 ns，sha：只有拍快照时刚改过的才有）


@dataclass
class HomeMount:
    base: dict[str, Fp]   # 挂载时拷进工作目录的版本
    home: dict[str, Fp]   # 挂载时 home 里的版本（写回时据此判断期间有没有别的运行改过）
    hidden: frozenset[str] = frozenset()  # 这次没挂的文件


@dataclass
class SyncResult:
    written: list[str] = field(default_factory=list)    # 写进私有目录的文件（含冲突副本）
    deleted: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)  # 其中的冲突副本


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprint(root: Path, content: bool = True) -> dict[str, Fp]:
    """root 下每个文件（不跟随符号链接）的（大小，修改时间，sha）。content=False 只要文件名时不算 sha。"""
    out = {}
    racy = time.time_ns() - RACY_S * 1_000_000_000
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink():
            st = p.stat()
            sha = _sha(p) if content and st.st_mtime_ns >= racy else ""
            out[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns, sha)
    return out


def settle(root: Path) -> None:
    """刚拷出来的文件把修改时间拨回到 RACY_S 之前：之后拍快照不用为它们算 sha，
    运行里改过的文件修改时间变成当时，和拨回去的不一样，照样认得出来。不跟随符号链接。"""
    t = time.time_ns() - (RACY_S + 1) * 1_000_000_000
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink():
            os.utime(p, ns=(t, t))


def same(a: Fp | None, b: Fp | None, path: Path) -> bool:
    """两次快照里同一个文件是不是没变；path 是 b 那一份现在的位置（要再比内容时读它）。"""
    if a is None or b is None:
        return a is b
    if a[:2] != b[:2]:
        return False
    if not a[2]:   # 那时修改时间已经不新：大小、时间都没变就是没改
        return True
    try:
        return a[2] == (b[2] or _sha(path))
    except OSError:
        return False


def safe_tag(key: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in key)[:80]


def mount(home: Path, dest: Path, hide: set[str] | frozenset[str] = frozenset()) -> HomeMount:
    """把私有目录拷到 dest（工作目录的 agent-home/）；hide 里的文件不拷。"""
    home.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(home, dest, symlinks=False)
    for rel in hide:
        (dest / rel).unlink(missing_ok=True)
    return HomeMount(base=fingerprint(dest), home=fingerprint(home), hidden=frozenset(hide))


def sync_back(home: Path, dest: Path, before: HomeMount, ctx_id: str = "",
              frozen: tuple[str, ...] = ()) -> SyncResult:
    """写回并移除 dest。"""
    out = SyncResult()
    if not dest.is_dir():
        return out
    after, now = fingerprint(dest), fingerprint(home)
    for rel, fp in after.items():
        if same(before.base.get(rel), fp, dest / rel) or rel.startswith(frozen):
            continue  # 这次运行没改，或者这里只读
        target = rel
        # 别的运行在这期间也改过（或删过 / 新建过），或者这次根本没挂这个文件：另存，不覆盖
        if not same(before.home.get(rel), now.get(rel), home / rel) or rel in before.hidden:
            p = Path(rel)
            target = p.with_name(f"{p.stem}.conflict-{safe_tag(ctx_id)[-24:]}{p.suffix}").as_posix()
            out.conflicts.append(target)
        (home / target).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dest / rel, home / target)
        out.written.append(target)
    for rel in before.base.keys() - after.keys():
        if rel.startswith(frozen):
            continue
        if same(before.home.get(rel), now.get(rel), home / rel):  # 别人没动过才删
            (home / rel).unlink(missing_ok=True)
            out.deleted.append(rel)
    shutil.rmtree(dest, ignore_errors=True)
    return out
