"""Safe process / job termination.

Two hard rules, learned the hard way:
  1. Never signal a protected PID (this process + its ancestry, the Claude job
     supervisor, and anything in resource-guard.exempt).
  2. To close a *pinned* Claude job you must unpin it first, or the supervisor
     respawns it heavier. ``close_job`` does that; plain kill never can.
"""
from __future__ import annotations

import os
import signal
import time
from dataclasses import dataclass

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

from . import claude_jobs
from .procs import Proc, K_CLAUDE_LAUNCHER


def _ancestry(pid: int) -> set[int]:
    out: set[int] = set()
    if psutil is None:
        return out
    try:
        p = psutil.Process(pid)
        for anc in p.parents():
            out.add(anc.pid)
    except Exception:
        pass
    return out


def exempt_pids() -> set[int]:
    """PIDs listed in the resource-guard exempt file, if present."""
    out: set[int] = set()
    f = claude_jobs.claude_home() / "resource-guard.exempt"
    try:
        for line in f.read_text().splitlines():
            line = line.strip().lstrip("pid=").strip()
            if line.isdigit():
                out.add(int(line))
    except (FileNotFoundError, OSError):
        pass
    return out


def find_supervisor(procs: list[Proc]) -> int | None:
    """The claude launcher that is an ancestor of Claude job runtimes.

    Killing it would take down the user's whole session manager and respawn
    machinery, so we protect it.
    """
    by_pid = {p.pid: p for p in procs}
    counts: dict[int, int] = {}
    for p in procs:
        if p.job_id:  # a job runtime; walk up to find its launcher ancestor
            cur = by_pid.get(p.ppid)
            hops = 0
            while cur is not None and hops < 5:
                if cur.kind == K_CLAUDE_LAUNCHER:
                    counts[cur.pid] = counts.get(cur.pid, 0) + 1
                    break
                cur = by_pid.get(cur.ppid)
                hops += 1
    if not counts:
        return None
    # the launcher parenting the most job runtimes is the supervisor
    return max(counts, key=counts.get)


def protected_pids(procs: list[Proc]) -> set[int]:
    prot = {os.getpid(), os.getppid()}
    prot |= _ancestry(os.getpid())
    prot |= exempt_pids()
    sup = find_supervisor(procs)
    if sup:
        prot.add(sup)
    # protect the whole tree of the current session's job, if known
    self_job = None
    for p in procs:
        if p.is_self and p.job_id:
            self_job = p.job_id
    if self_job:
        prot |= {p.pid for p in procs if p.job_id == self_job}
    return prot


def annotate_protected(procs: list[Proc]) -> set[int]:
    prot = protected_pids(procs)
    for p in procs:
        p.protected = p.pid in prot or p.is_self
    return prot


@dataclass
class KillResult:
    pid: int
    ok: bool
    forced: bool = False
    skipped: bool = False
    reason: str = ""


def terminate_pid(pid: int, protected: set[int], timeout: float = 6.0,
                  dry_run: bool = False) -> KillResult:
    if pid in protected:
        return KillResult(pid, ok=False, skipped=True, reason="protected")
    if dry_run:
        return KillResult(pid, ok=True, reason="dry-run")
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return KillResult(pid, ok=True, reason="already gone")
    except PermissionError:
        return KillResult(pid, ok=False, skipped=True, reason="permission denied")
    # Claude traps SIGTERM and exits gracefully over a few seconds.
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.3)
        if not _alive(pid):
            return KillResult(pid, ok=True)
    # escalate
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return KillResult(pid, ok=True)
    except PermissionError:
        return KillResult(pid, ok=False, reason="permission denied on SIGKILL")
    time.sleep(0.5)
    return KillResult(pid, ok=not _alive(pid), forced=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        # PermissionError means it exists but we can't signal -> treat as alive
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    except OSError:
        return False


@dataclass
class CloseJobResult:
    job_id: str
    unpinned: bool
    backup: str | None
    kills: list[KillResult]
    freed_mb: float

    @property
    def ok(self) -> bool:
        return all(k.ok for k in self.kills) if self.kills else self.unpinned


def close_job(job_id: str, procs: list[Proc], protected: set[int],
              dry_run: bool = False) -> CloseJobResult:
    """Unpin (so the supervisor stops respawning) then terminate the job's PIDs."""
    pids = [p.pid for p in procs if p.job_id == job_id and p.pid not in protected]
    freed = sum(p.rss_mb for p in procs if p.job_id == job_id and p.pid not in protected)
    unpinned, backup = (True, None)
    if not dry_run:
        unpinned, backup = claude_jobs.unpin(job_id)
    else:
        unpinned = job_id in claude_jobs.read_pins()
    kills = [terminate_pid(pid, protected, dry_run=dry_run) for pid in pids]
    return CloseJobResult(
        job_id=job_id, unpinned=unpinned,
        backup=str(backup) if backup else None, kills=kills,
        freed_mb=round(freed, 1),
    )


def idle_candidates(procs: list[Proc], protected: set[int],
                    idle_min_seconds: float = 600.0,
                    min_rss_mb: float = 20.0) -> list[Proc]:
    """Processes safe to reap: idle long enough, not protected, worth it.

    Claude jobs that are finished (done/blocked) count regardless of the idle
    clock, since a resident finished job is idle by definition.
    """
    out = []
    for p in procs:
        if p.pid in protected or p.is_self or p.protected:
            continue
        if p.rss_mb < min_rss_mb:
            continue
        finished_job = p.job_id and p.job_status in ("done", "blocked", "failed", "error")
        if p.idle_seconds >= idle_min_seconds or finished_job or p.stale:
            out.append(p)
    return out
