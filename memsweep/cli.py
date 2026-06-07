"""memsweep command-line entry point.

  memsweep                 launch the TUI
  memsweep --report        one-shot text snapshot (no TUI)
  memsweep --reap          close idle stuff non-interactively
        --dry-run          show what would be closed, change nothing
        --idle-min N       minutes of inactivity to count as idle (default 10)
        --yes              skip the confirmation prompt
  memsweep --json          machine-readable snapshot
"""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from . import actions
from .procs import ProcessMonitor, group_totals
from .sysinfo import sample_system


def _fmt_gb(mb: float) -> str:
    return f"{mb/1024:.1f}G" if mb >= 1024 else f"{mb:.0f}M"


def _fmt_idle(sec: float) -> str:
    if sec <= 0:
        return "active"
    if sec < 90:
        return f"{int(sec)}s"
    if sec < 5400:
        return f"{int(sec/60)}m"
    return f"{sec/3600:.1f}h"


def _gather(idle_min_minutes: float):
    mem = sample_system()
    mon = ProcessMonitor()
    procs = mon.scan()
    protected = actions.annotate_protected(procs)
    cands = actions.idle_candidates(procs, protected, idle_min_minutes * 60)
    return mem, procs, protected, cands


def cmd_report(args) -> int:
    mem, procs, protected, cands = _gather(args.idle_min)
    print(f"RAM {_fmt_gb(mem.used_mb)}/{_fmt_gb(mem.total_mb)} ({mem.percent:.0f}%)"
          f"  swap {_fmt_gb(mem.swap_used_mb)} ({mem.swap_percent:.0f}%)"
          f"  compressor {_fmt_gb(mem.compressor_mb)}  [{mem.level.upper()}]")
    groups = group_totals(procs)
    print("Top: " + " · ".join(f"{g} {_fmt_gb(r)}({n})" for g, n, r in groups[:5]))
    print()
    if not cands:
        print("Idle: nothing reapable right now.")
        return 0
    freed = sum(p.rss_mb for p in cands)
    print(f"Idle / reapable (frees ≈ {_fmt_gb(freed)}):")
    for p in sorted(cands, key=lambda x: x.rss_mb, reverse=True):
        tag = f" job {p.job_id[:8]}" if p.job_id else ""
        why = "stale" if p.stale else (p.job_status or _fmt_idle(p.idle_seconds))
        print(f"  {p.pid:>6}  {p.rss_mb:>5.0f}M  {p.group}{tag:<14}  {p.label[:26]:<26} [{why}]")
    print(f"\nRun `memsweep --reap` to close these.")
    return 0


def cmd_json(args) -> int:
    mem, procs, protected, cands = _gather(args.idle_min)
    out = {
        "memory": mem.as_dict(),
        "groups": [{"group": g, "count": n, "rss_mb": r} for g, n, r in group_totals(procs)],
        "reapable": [
            {"pid": p.pid, "rss_mb": p.rss_mb, "group": p.group, "label": p.label,
             "job_id": p.job_id, "job_status": p.job_status, "pinned": p.pinned,
             "stale": p.stale, "idle_seconds": round(p.idle_seconds)}
            for p in cands
        ],
    }
    print(json.dumps(out, indent=2))
    return 0


def cmd_reap(args) -> int:
    mem, procs, protected, cands = _gather(args.idle_min)
    if not cands:
        print("Nothing idle to reap.")
        return 0
    freed = sum(p.rss_mb for p in cands)
    print(f"Will close {len(cands)} idle item(s), freeing ≈ {_fmt_gb(freed)}:")
    for p in cands:
        tag = f" job {p.job_id[:8]}" if p.job_id else ""
        note = " (unpin+close)" if p.pinned else ""
        print(f"  {p.pid:>6}  {p.rss_mb:>5.0f}M  {p.group}{tag}  {p.label[:24]}{note}")
    if args.dry_run:
        print("\n--dry-run: nothing changed.")
        return 0
    if not args.yes:
        try:
            ans = input("\nProceed? [y/N] ").strip().lower()
        except EOFError:
            ans = "n"
        if ans not in ("y", "yes"):
            print("Aborted.")
            return 1
    done_jobs: set[str] = set()
    closed = 0
    for p in cands:
        if p.job_id:
            if p.job_id in done_jobs:
                continue
            res = actions.close_job(p.job_id, procs, protected)
            done_jobs.add(p.job_id)
            ok = res.ok
            if res.backup:
                print(f"  job {p.job_id[:8]}: unpinned (backup {res.backup}), "
                      f"{'closed' if ok else 'partial'}")
        else:
            res = actions.terminate_pid(p.pid, protected)
            ok = res.ok
            print(f"  pid {p.pid}: {'closed' if ok else res.reason}"
                  + (" (forced)" if getattr(res, 'forced', False) else ""))
        closed += 1 if ok else 0
    after = sample_system()
    print(f"\nDone. swap {_fmt_gb(mem.swap_used_mb)} -> {_fmt_gb(after.swap_used_mb)}, "
          f"RAM {mem.percent:.0f}% -> {after.percent:.0f}%")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="memsweep",
        description="Claude-aware memory monitor that safely reclaims idle RAM.",
    )
    parser.add_argument("--version", action="version", version=f"memsweep {__version__}")
    parser.add_argument("--report", action="store_true", help="one-shot text snapshot")
    parser.add_argument("--json", action="store_true", help="machine-readable snapshot")
    parser.add_argument("--reap", action="store_true", help="close idle processes/jobs")
    parser.add_argument("--dry-run", action="store_true", help="with --reap: change nothing")
    parser.add_argument("--yes", "-y", action="store_true", help="with --reap: no prompt")
    parser.add_argument("--idle-min", type=float, default=10.0,
                        help="minutes of inactivity to count as idle (default 10)")
    args = parser.parse_args(argv)

    if args.json:
        return cmd_json(args)
    if args.report:
        return cmd_report(args)
    if args.reap:
        return cmd_reap(args)

    # default: TUI, but fall back to a report if not attached to a terminal
    if not sys.stdout.isatty():
        print("(not a tty — printing report; run in a terminal for the TUI)\n")
        return cmd_report(args)
    from .app import run
    run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
