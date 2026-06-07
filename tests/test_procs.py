from memsweep import procs
from memsweep.procs import Proc


def test_classify_claude_runtime_by_version_name():
    kind, group, label = procs.classify("2.1.167", "/Users/x/.local/share/claude/versions/2.1.167")
    assert kind == procs.K_CLAUDE_RUNTIME
    assert group == procs.GROUP_CLAUDE


def test_classify_claude_launcher():
    kind, group, _ = procs.classify("claude", "/Users/x/.local/bin/claude")
    assert kind == procs.K_CLAUDE_LAUNCHER
    assert group == procs.GROUP_CLAUDE


def test_classify_claude_gui():
    kind, group, _ = procs.classify("Claude", "/Applications/Claude.app/Contents/MacOS/Claude")
    assert kind == procs.K_CLAUDE_GUI
    assert group == procs.GROUP_CLAUDE


def test_classify_chrome():
    kind, group, _ = procs.classify(
        "Google Chrome Helper",
        "/Applications/Google Chrome.app/Contents/Frameworks/.../Google Chrome Helper",
    )
    assert kind == procs.K_CHROME
    assert group == procs.GROUP_CHROME


def test_classify_named_app():
    kind, group, label = procs.classify("Code Helper", "/Applications/Visual Studio Code.app/Contents/MacOS/Electron")
    assert kind == procs.K_APP
    assert group == "Visual Studio Code"


def test_classify_other():
    kind, group, _ = procs.classify("syspolicyd", "/usr/libexec/syspolicyd")
    assert kind == procs.K_OTHER
    assert group == procs.GROUP_OTHER


def test_group_totals_sorted_desc():
    ps = [
        Proc(1, 0, "a", 100.0, 0, 0, "", group="Claude"),
        Proc(2, 0, "b", 50.0, 0, 0, "", group="Claude"),
        Proc(3, 0, "c", 300.0, 0, 0, "", group="Chrome"),
    ]
    totals = procs.group_totals(ps)
    assert totals[0] == ("Chrome", 1, 300.0)
    assert totals[1] == ("Claude", 2, 150.0)
