"""Process enumeration, classification, and idle detection.

ProcessMonitor keeps state across refreshes so it can report *recent* CPU
(psutil.cpu_percent since the last scan) and an idle clock per process.
Classification groups processes the way a human thinks about them:
Claude jobs / Claude sessions, Chrome, named apps, everything else.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

from . import claude_jobs

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")

# kinds
K_CLAUDE_RUNTIME = "claude-runtime"   # versions/X.Y.Z worker
K_CLAUDE_LAUNCHER = "claude-launcher"  # ~/.local/bin/claude or ClaudeCode.app
K_CLAUDE_GUI = "claude-gui"            # /Applications/Claude.app
K_CHROME = "chrome"
K_APP = "app"
K_OTHER = "other"

GROUP_CLAUDE = "Claude"
GROUP_CHROME = "Chrome"
GROUP_OTHER = "Other"


@dataclass
class Proc:
    pid: int
    ppid: int
    name: str
    rss_mb: float
    cpu: float                 # recent %CPU since last scan
    create_time: float
    cmdline: str
    kind: str = K_OTHER
    group: str = GROUP_OTHER
    label: str = ""
    job_id: str | None = None
    job_status: str | None = None
    pinned: bool = False
    stale: bool = False
    is_self: bool = False
    protected: bool = False
    idle_seconds: float = 0.0

    @property
    def idle(self) -> bool:
        return self.idle_seconds > 0


def _app_name_from_cmd(cmd: str) -> str | None:
    m = re.search(r"/([^/]+)\.app/", cmd)
    return m.group(1) if m else None


def classify(name: str, cmd: str) -> tuple[str, str, str]:
    """Return (kind, group, label) for a process."""
    lc = cmd.lower()
    # Claude runtime: comm is a bare version, or path under claude/versions/
    if VERSION_RE.match(name) or "/share/claude/versions/" in cmd:
        ver = name if VERSION_RE.match(name) else "runtime"
        return K_CLAUDE_RUNTIME, GROUP_CLAUDE, f"claude {ver}"
    if name == "Claude" or "/Applications/Claude.app/" in cmd:
        return K_CLAUDE_GUI, GROUP_CLAUDE, "Claude.app (desktop)"
    if name == "claude" or "ClaudeCode.app/Contents/MacOS/claude" in cmd \
            or cmd.endswith("/.local/bin/claude"):
        return K_CLAUDE_LAUNCHER, GROUP_CLAUDE, "claude session"
    if "google chrome" in lc:
        tab = _app_name_from_cmd(cmd)
        return K_CHROME, GROUP_CHROME, "Chrome helper"
    if (app := _app_name_from_cmd(cmd)):
        return K_APP, app, app
    return K_OTHER, GROUP_OTHER, (name or "?")


class ProcessMonitor:
    def __init__(self, idle_cpu: float = 1.0, idle_after: float = 0.0):
        """idle_cpu: %CPU below which a process counts as inactive this tick.
        idle_after: seconds of sustained inactivity before it's flagged idle
                    (0 = flag as soon as inactive)."""
        if psutil is None:
            raise RuntimeError("psutil is required (pip install psutil)")
        self.idle_cpu = idle_cpu
        self.idle_after = idle_after
        self._inactive_since: dict[tuple[int, float], float] = {}
        self._primed = False
        self._self_pid = os.getpid()

    def prime(self) -> None:
        """First pass to seed cpu_percent baselines (returns ~0 otherwise)."""
        for p in psutil.process_iter(["pid"]):
            try:
                p.cpu_percent(None)
            except Exception:
                pass
        self._primed = True

    def scan(self, jobs: dict | None = None) -> list[Proc]:
        if not self._primed:
            self.prime()
            time.sleep(0.4)  # brief window so first scan has real CPU numbers
        if jobs is None:
            jobs = claude_jobs.list_jobs()
        newest = claude_jobs.newest_version()
        now = time.time()
        ncpu = psutil.cpu_count() or 1
        seen: set[tuple[int, float]] = set()
        out: list[Proc] = []

        for p in psutil.process_iter(["pid", "ppid", "name", "create_time", "memory_info"]):
            try:
                info = p.info
                rss = (info["memory_info"].rss if info["memory_info"] else 0) / 1048576
                # cpu_percent can exceed 100 on multicore; normalise to whole machine
                cpu = p.cpu_percent(None) / ncpu
                ct = info["create_time"] or 0.0
                cmd = " ".join(p.cmdline()) if _safe_cmdline(p) else (info["name"] or "")
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            except Exception:
                continue

            name = info["name"] or ""
            kind, group, label = classify(name, cmd)
            pr = Proc(
                pid=info["pid"], ppid=info["ppid"] or 0, name=name,
                rss_mb=round(rss, 1), cpu=round(cpu, 1), create_time=ct,
                cmdline=cmd, kind=kind, group=group, label=label,
                is_self=(info["pid"] == self._self_pid),
            )

            # Claude enrichment
            if group == GROUP_CLAUDE:
                jid = claude_jobs.job_id_for_proc(p)
                if jid:
                    pr.job_id = jid
                    ji = jobs.get(jid)
                    if ji:
                        pr.job_status = ji.status
                        pr.pinned = ji.pinned
                if kind == K_CLAUDE_RUNTIME and VERSION_RE.match(name):
                    pr.stale = bool(newest and name != newest)
                    if pr.stale:
                        pr.label += " (stale)"
                if pr.job_id:
                    pr.label = f"job {pr.job_id[:8]}" + (
                        f" · {pr.job_status}" if pr.job_status else "")

            # idle clock
            key = (pr.pid, ct)
            seen.add(key)
            if cpu < self.idle_cpu and not pr.is_self:
                start = self._inactive_since.setdefault(key, now)
                inactive = now - start
                if inactive >= self.idle_after:
                    pr.idle_seconds = inactive
            else:
                self._inactive_since.pop(key, None)

            out.append(pr)

        # drop idle-clock entries for processes that vanished
        for key in list(self._inactive_since):
            if key not in seen:
                self._inactive_since.pop(key, None)

        out.sort(key=lambda x: x.rss_mb, reverse=True)
        return out


def _safe_cmdline(p) -> bool:
    try:
        p.cmdline()
        return True
    except Exception:
        return False


def group_totals(procs: list[Proc]) -> list[tuple[str, int, float]]:
    """[(group, count, total_rss_mb)] sorted by total RSS desc."""
    agg: dict[str, list[float]] = {}
    for p in procs:
        g = agg.setdefault(p.group, [0, 0.0])
        g[0] += 1
        g[1] += p.rss_mb
    rows = [(name, int(c), round(rss, 1)) for name, (c, rss) in agg.items()]
    rows.sort(key=lambda r: r[2], reverse=True)
    return rows
