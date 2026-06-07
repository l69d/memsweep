import os

from memsweep import actions
from memsweep.procs import Proc, K_CLAUDE_LAUNCHER, K_CLAUDE_RUNTIME, GROUP_CLAUDE


def _p(pid, ppid=0, rss=100.0, **kw):
    return Proc(pid=pid, ppid=ppid, name=kw.pop("name", "x"), rss_mb=rss,
                cpu=kw.pop("cpu", 0.0), create_time=0, cmdline="", **kw)


def test_current_process_is_protected():
    me = _p(os.getpid())
    procs = [me, _p(999999)]
    prot = actions.protected_pids(procs)
    assert os.getpid() in prot


def test_terminate_skips_protected():
    res = actions.terminate_pid(os.getpid(), {os.getpid()})
    assert res.skipped is True
    assert res.ok is False
    assert res.reason == "protected"


def test_terminate_dry_run_does_nothing():
    res = actions.terminate_pid(999999, set(), dry_run=True)
    assert res.ok is True
    assert res.reason == "dry-run"


def test_find_supervisor_picks_launcher_with_most_jobs():
    launcher = _p(100, kind=K_CLAUDE_LAUNCHER, group=GROUP_CLAUDE)
    # two job runtimes whose parent is the launcher
    r1 = _p(101, ppid=100, kind=K_CLAUDE_RUNTIME, group=GROUP_CLAUDE)
    r1.job_id = "j1"
    r2 = _p(102, ppid=100, kind=K_CLAUDE_RUNTIME, group=GROUP_CLAUDE)
    r2.job_id = "j2"
    lone = _p(200, kind=K_CLAUDE_LAUNCHER, group=GROUP_CLAUDE)
    r3 = _p(201, ppid=200, kind=K_CLAUDE_RUNTIME, group=GROUP_CLAUDE)
    r3.job_id = "j3"
    procs = [launcher, r1, r2, lone, r3]
    assert actions.find_supervisor(procs) == 100


def test_idle_candidates_filters():
    protected = set()
    active = _p(1, cpu=20.0, rss=300.0)
    idle_big = _p(2, rss=150.0)
    idle_big.idle_seconds = 1200
    idle_small = _p(3, rss=5.0)  # below min_rss
    idle_small.idle_seconds = 1200
    done_job = _p(4, rss=80.0)
    done_job.job_id = "d"
    done_job.job_status = "done"  # finished -> candidate regardless of idle clock
    stale = _p(5, rss=70.0, stale=True)
    procs = [active, idle_big, idle_small, done_job, stale]
    cands = actions.idle_candidates(procs, protected, idle_min_seconds=600, min_rss_mb=20)
    pids = {p.pid for p in cands}
    assert pids == {2, 4, 5}


def test_idle_candidates_never_includes_protected_or_self():
    p = _p(10, rss=200.0)
    p.idle_seconds = 9999
    p.protected = True
    me = _p(11, rss=200.0)
    me.idle_seconds = 9999
    me.is_self = True
    cands = actions.idle_candidates([p, me], {10}, idle_min_seconds=1)
    assert cands == []


def test_close_job_dry_run_no_changes(tmp_path, monkeypatch):
    import json
    from memsweep import claude_jobs
    home = tmp_path / ".claude"
    (home / "jobs").mkdir(parents=True)
    (home / "jobs" / "pins.json").write_text(json.dumps(["jX"]))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    rt = _p(123, rss=100.0)
    rt.job_id = "jX"
    res = actions.close_job("jX", [rt], set(), dry_run=True)
    # dry-run must not modify pins.json
    assert claude_jobs.read_pins() == ["jX"]
    assert res.freed_mb == 100.0
