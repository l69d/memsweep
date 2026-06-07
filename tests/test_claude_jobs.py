import json

from memsweep import claude_jobs


def _setup_fake_claude(tmp_path, monkeypatch, pins, jobs):
    home = tmp_path / ".claude"
    jd = home / "jobs"
    jd.mkdir(parents=True)
    (jd / "pins.json").write_text(json.dumps(pins, indent=2))
    for jid, status in jobs.items():
        d = jd / jid
        d.mkdir()
        (d / "state.json").write_text(json.dumps({"status": status}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    return home


def test_read_pins(tmp_path, monkeypatch):
    _setup_fake_claude(tmp_path, monkeypatch, ["a", "b", "c05c"], {})
    assert claude_jobs.read_pins() == ["a", "b", "c05c"]


def test_unpin_makes_backup_and_removes(tmp_path, monkeypatch):
    _setup_fake_claude(tmp_path, monkeypatch, ["a", "b", "self"], {})
    changed, backup = claude_jobs.unpin("a")
    assert changed is True
    assert backup is not None and backup.exists()
    assert claude_jobs.read_pins() == ["b", "self"]
    # backup retains original content
    assert json.loads(backup.read_text()) == ["a", "b", "self"]


def test_unpin_absent_is_noop(tmp_path, monkeypatch):
    _setup_fake_claude(tmp_path, monkeypatch, ["b"], {})
    changed, backup = claude_jobs.unpin("nope")
    assert changed is False and backup is None
    assert claude_jobs.read_pins() == ["b"]


def test_list_jobs_status_and_pin(tmp_path, monkeypatch):
    _setup_fake_claude(tmp_path, monkeypatch, ["done1"],
                       {"done1": "done", "work1": "working"})
    jobs = claude_jobs.list_jobs()
    assert jobs["done1"].status == "done"
    assert jobs["done1"].pinned is True
    assert jobs["done1"].is_finished is True
    assert jobs["work1"].pinned is False
    assert jobs["work1"].is_finished is False


def test_pins_missing_returns_empty(tmp_path, monkeypatch):
    home = tmp_path / ".claude"
    (home / "jobs").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    assert claude_jobs.read_pins() == []
    assert claude_jobs.list_jobs() == {}


def test_job_id_regex():
    assert claude_jobs._job_id_from_text("/x/jobs/c05c1033/tmp") == "c05c1033"
    assert claude_jobs._job_id_from_text("no jobs here") is None


def test_is_stale_runtime(monkeypatch):
    monkeypatch.setattr(claude_jobs, "newest_version", lambda: "2.1.167")
    assert claude_jobs.is_stale_runtime("2.1.162") is True
    assert claude_jobs.is_stale_runtime("2.1.167") is False
    assert claude_jobs.is_stale_runtime("not-a-version") is False
