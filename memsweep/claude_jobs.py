"""Claude Code background-job awareness.

This is what makes memsweep different from htop / Activity Monitor. Claude Code
keeps *pinned* background jobs alive: a supervisor process auto-respawns any
pinned job whose process you kill, heavier than before. So the only way to
actually close an idle pinned job is to UNPIN it (remove its id from
``~/.claude/jobs/pins.json``) and then terminate it.

All path lookups honour CLAUDE_CONFIG_DIR / CLAUDE_HOME so the tool works for
non-default installs and is testable against a fake config dir.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

JOB_ID_RE = re.compile(r"jobs/([0-9a-f]{6,})")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


def claude_home() -> Path:
    for env in ("CLAUDE_CONFIG_DIR", "CLAUDE_HOME"):
        v = os.environ.get(env)
        if v:
            return Path(v).expanduser()
    return Path.home() / ".claude"


def jobs_dir() -> Path:
    return claude_home() / "jobs"


def pins_path() -> Path:
    return jobs_dir() / "pins.json"


def read_pins() -> list[str]:
    p = pins_path()
    try:
        data = json.loads(p.read_text())
        return [str(x) for x in data] if isinstance(data, list) else []
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return []


def write_pins(pins: list[str], backup: bool = True) -> Path | None:
    """Atomically write pins.json. Returns the backup path if one was made."""
    p = pins_path()
    backup_path = None
    if backup and p.exists():
        backup_path = p.with_suffix(f".json.bak.{int(time.time())}")
        backup_path.write_text(p.read_text())
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(list(pins), indent=2) + "\n")
    os.replace(tmp, p)  # atomic on POSIX
    return backup_path


def unpin(job_id: str, backup: bool = True) -> tuple[bool, Path | None]:
    """Remove a job id from pins.json. Returns (changed, backup_path)."""
    pins = read_pins()
    if job_id not in pins:
        return False, None
    pins = [j for j in pins if j != job_id]
    return True, write_pins(pins, backup=backup)


@dataclass
class JobInfo:
    job_id: str
    status: str = "?"          # done | working | blocked | ...
    pinned: bool = False
    mtime: float = 0.0         # state.json mtime (last activity)
    path: Path | None = None
    pids: list[int] = field(default_factory=list)

    @property
    def idle_seconds(self) -> float:
        return max(time.time() - self.mtime, 0.0) if self.mtime else 0.0

    @property
    def is_finished(self) -> bool:
        # A pinned 'done'/'blocked' job that still has live PIDs is the classic
        # idle resident session: completed work, still eating RAM.
        return self.status in ("done", "blocked", "failed", "error")


def list_jobs() -> dict[str, JobInfo]:
    """Enumerate job dirs and their status from state.json."""
    jd = jobs_dir()
    pins = set(read_pins())
    jobs: dict[str, JobInfo] = {}
    if not jd.is_dir():
        return jobs
    for entry in jd.iterdir():
        if not entry.is_dir():
            continue
        state = entry / "state.json"
        status, mtime = "?", 0.0
        if state.exists():
            try:
                mtime = state.stat().st_mtime
                data = json.loads(state.read_text())
                status = str(data.get("status") or data.get("state") or "?")
            except (json.JSONDecodeError, OSError):
                pass
        jobs[entry.name] = JobInfo(
            job_id=entry.name, status=status, pinned=entry.name in pins,
            mtime=mtime, path=entry,
        )
    return jobs


def _job_id_from_text(text: str) -> str | None:
    m = JOB_ID_RE.search(text or "")
    return m.group(1) if m else None


def job_id_for_proc(proc) -> str | None:
    """Best-effort: which job does this psutil.Process belong to?

    Order matters: environ (CLAUDE_JOB_DIR) is most reliable but can be denied;
    cwd and cmdline are fallbacks. (Learned the hard way: a single source is
    flaky and silently misses processes.)
    """
    # 1) environment
    try:
        env = proc.environ()
        for key in ("CLAUDE_JOB_DIR",):
            if key in env and (jid := _job_id_from_text(env[key])):
                return jid
    except Exception:
        pass
    # 2) cwd
    try:
        if (jid := _job_id_from_text(str(proc.cwd()))):
            return jid
    except Exception:
        pass
    # 3) cmdline / open files
    try:
        if (jid := _job_id_from_text(" ".join(proc.cmdline()))):
            return jid
    except Exception:
        pass
    return None


def installed_versions() -> list[str]:
    vdir = claude_home().parent / ".local/share/claude/versions"
    # claude_home() is ~/.claude; versions live under ~/.local/share/claude
    vdir = Path.home() / ".local/share/claude/versions"
    if not vdir.is_dir():
        return []
    return sorted(
        (p.name for p in vdir.iterdir() if VERSION_RE.match(p.name)),
        key=lambda s: [int(x) for x in s.split(".")],
    )


def newest_version() -> str | None:
    vs = installed_versions()
    return vs[-1] if vs else None


def is_stale_runtime(version_name: str) -> bool:
    """A claude runtime running an older-than-newest version = stale leftover."""
    newest = newest_version()
    if not newest or not VERSION_RE.match(version_name or ""):
        return False
    return version_name != newest
