"""memsweep TUI (Textual).

Live, Claude-aware memory monitor with safe one-keystroke reclamation.
Scanning and killing run in worker threads so the UI stays responsive.
"""
from __future__ import annotations

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Header, Static

from . import actions
from .procs import ProcessMonitor, Proc, group_totals
from .sysinfo import sample_system, SystemMemory

_LEVEL_COLOR = {"ok": "green", "warn": "yellow", "high": "dark_orange", "critical": "red"}


def _fmt_gb(mb: float) -> str:
    return f"{mb/1024:.1f}G" if mb >= 1024 else f"{mb:.0f}M"


def _fmt_idle(sec: float) -> str:
    if sec <= 0:
        return "—"
    if sec < 90:
        return f"{int(sec)}s"
    if sec < 5400:
        return f"{int(sec/60)}m"
    return f"{sec/3600:.1f}h"


def _bar(percent: float, width: int = 24) -> str:
    fill = int(round(percent / 100 * width))
    return "█" * fill + "░" * (width - fill)


class PressurePanel(Static):
    def update_mem(self, m: SystemMemory) -> None:
        color = _LEVEL_COLOR.get(m.level, "white")
        bar = _bar(m.percent)
        line1 = (
            f"[b]RAM[/b] [{color}]{bar}[/] [b {color}]{m.percent:.0f}%[/]   "
            f"{_fmt_gb(m.used_mb)} / {_fmt_gb(m.total_mb)} used"
            f"  ·  free {_fmt_gb(m.unused_mb)}"
        )
        swap_color = "red" if m.swap_percent >= 50 else "yellow" if m.swap_percent >= 20 else "green"
        line2 = (
            f"[b]SWAP[/b] [{swap_color}]{_fmt_gb(m.swap_used_mb)}[/] / {_fmt_gb(m.swap_total_mb)} "
            f"({m.swap_percent:.0f}%)   ·   compressor {_fmt_gb(m.compressor_mb)}"
            f"   ·   wired {_fmt_gb(m.wired_mb)}   ·   cpu {m.cpu_busy:.0f}%"
            f"   ·   [{color} b]{m.level.upper()}[/]"
        )
        self.update(line1 + "\n" + line2)


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [Binding("y", "yes", "Yes"), Binding("n,escape", "no", "No")]

    def __init__(self, title: str, body: str) -> None:
        super().__init__()
        self._title = title
        self._body = body

    def compose(self) -> ComposeResult:
        with Container(id="dialog"):
            yield Static(f"[b]{self._title}[/b]", id="dlg-title")
            yield Static(self._body, id="dlg-body")
            yield Static("[b green]y[/] confirm    [b red]n[/] cancel", id="dlg-help")

    def action_yes(self) -> None:
        self.dismiss(True)

    def action_no(self) -> None:
        self.dismiss(False)


class MemsweepApp(App):
    CSS = """
    Screen { layout: vertical; }
    #pressure { height: 4; padding: 1 2 0 2; }
    #groups { height: 1; padding: 0 2; color: $text-muted; }
    DataTable { height: 1fr; }
    #status { height: 1; padding: 0 2; color: $text-muted; }
    ConfirmScreen { align: center middle; }
    #dialog { width: 70; height: auto; border: round $warning; background: $panel; padding: 1 2; }
    #dlg-title { padding-bottom: 1; }
    #dlg-body { padding-bottom: 1; }
    """

    BINDINGS = [
        Binding("space", "toggle_select", "select"),
        Binding("k", "kill_selected", "kill sel"),
        Binding("u", "close_job", "unpin+close"),
        Binding("a", "reap_idle", "reap idle"),
        Binding("i", "toggle_idle_only", "idle-only"),
        Binding("r", "refresh_now", "refresh"),
        Binding("q,escape", "quit", "quit"),
    ]

    def __init__(self, idle_min: float = 600.0, interval: float = 3.0) -> None:
        super().__init__()
        self.monitor = ProcessMonitor()
        self.idle_min = idle_min
        self.interval = interval
        self.procs: list[Proc] = []
        self.protected: set[int] = set()
        self.selected: set[int] = set()
        self.idle_only = False
        self._busy = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield PressurePanel(id="pressure")
        yield Static(id="groups")
        yield DataTable(id="table", cursor_type="row", zebra_stripes=True)
        yield Static(id="status")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_columns("", "PID", "MEM", "CPU%", "IDLE", "GROUP", "WHAT", "FLAGS")
        self.set_interval(self.interval, self.refresh_data)
        self.refresh_data()

    # ----- data -----
    @work(thread=True, exclusive=True, group="scan")
    def refresh_data(self) -> None:
        mem = sample_system()
        procs = self.monitor.scan()
        self.protected = actions.annotate_protected(procs)
        self.procs = procs
        self.call_from_thread(self._render, mem, procs)

    def _render(self, mem: SystemMemory, procs: list[Proc]) -> None:
        self.query_one(PressurePanel).update_mem(mem)
        groups = group_totals(procs)
        gtxt = "   ".join(f"[b]{g}[/] {_fmt_gb(r)} ({n})" for g, n, r in groups[:6])
        self.query_one("#groups", Static).update(gtxt)

        table = self.query_one(DataTable)
        prev_key = None
        if table.row_count and table.cursor_row is not None:
            try:
                prev_key = table.coordinate_to_cell_key((table.cursor_row, 0)).row_key.value
            except Exception:
                prev_key = None
        table.clear()

        shown = [p for p in procs if (p.idle or p.protected is False) ] if False else procs
        if self.idle_only:
            shown = [p for p in procs if p.idle and not p.protected]

        live_pids = {p.pid for p in procs}
        self.selected &= live_pids  # forget vanished selections

        for p in shown:
            sel = "●" if p.pid in self.selected else ""
            flags = []
            if p.is_self:
                flags.append("[cyan]me[/]")
            if p.protected:
                flags.append("[blue]🔒[/]")
            if p.pinned:
                flags.append("[magenta]pin[/]")
            if p.stale:
                flags.append("[red]stale[/]")
            if p.idle and not p.protected:
                flags.append("[yellow]idle[/]")
            mem_style = "b red" if p.rss_mb >= 200 else "yellow" if p.rss_mb >= 100 else "white"
            table.add_row(
                sel,
                str(p.pid),
                f"[{mem_style}]{p.rss_mb:.0f}M[/]",
                f"{p.cpu:.0f}",
                _fmt_idle(p.idle_seconds),
                p.group,
                p.label[:34],
                " ".join(flags),
                key=str(p.pid),
            )
        # restore cursor
        if prev_key is not None:
            try:
                idx = table.get_row_index(prev_key)
                table.move_cursor(row=idx)
            except Exception:
                pass

        n_idle = sum(1 for p in procs if p.idle and not p.protected)
        freed = sum(p.rss_mb for p in actions.idle_candidates(procs, self.protected, self.idle_min))
        self.query_one("#status", Static).update(
            f"{len(procs)} procs · {n_idle} idle · reapable ≈ {_fmt_gb(freed)}"
            f"   |   selected: {len(self.selected)}"
            + ("   [reverse] working… [/]" if self._busy else "")
        )

    def action_refresh_now(self) -> None:
        self.refresh_data()

    def action_toggle_idle_only(self) -> None:
        self.idle_only = not self.idle_only
        self.refresh_data()

    # ----- selection -----
    def _cursor_pid(self) -> int | None:
        table = self.query_one(DataTable)
        if not table.row_count or table.cursor_row is None:
            return None
        try:
            key = table.coordinate_to_cell_key((table.cursor_row, 0)).row_key.value
            return int(key)
        except Exception:
            return None

    def action_toggle_select(self) -> None:
        pid = self._cursor_pid()
        if pid is None:
            return
        p = next((x for x in self.procs if x.pid == pid), None)
        if p is None or p.protected:
            self.bell()
            return
        self.selected.symmetric_difference_update({pid})
        self.refresh_data()

    # ----- destructive actions -----
    def action_kill_selected(self) -> None:
        targets = [p for p in self.procs if p.pid in self.selected and not p.protected]
        if not targets:
            # fall back to process under cursor
            pid = self._cursor_pid()
            p = next((x for x in self.procs if x.pid == pid), None)
            if p and not p.protected:
                targets = [p]
        if not targets:
            self.bell()
            return
        freed = sum(p.rss_mb for p in targets)
        body = self._target_summary(targets, freed)
        self.push_screen(ConfirmScreen(f"Terminate {len(targets)} process(es)?", body),
                         lambda ok: self._kill(targets) if ok else None)

    def action_close_job(self) -> None:
        pid = self._cursor_pid()
        p = next((x for x in self.procs if x.pid == pid), None)
        if not p or not p.job_id or p.protected:
            self.bell()
            return
        job = p.job_id
        members = [x for x in self.procs if x.job_id == job and not x.protected]
        freed = sum(x.rss_mb for x in members)
        pinned = " (pinned — will be unpinned first)" if p.pinned else ""
        body = (f"Job [b]{job[:8]}[/]{pinned}\n"
                f"{len(members)} process(es), ≈ {_fmt_gb(freed)}\n"
                f"pins.json is backed up before editing.")
        self.push_screen(ConfirmScreen("Unpin + close Claude job?", body),
                         lambda ok: self._close_job(job) if ok else None)

    def action_reap_idle(self) -> None:
        cands = actions.idle_candidates(self.procs, self.protected, self.idle_min)
        if not cands:
            self.notify("Nothing idle to reap.", severity="information")
            return
        freed = sum(p.rss_mb for p in cands)
        body = self._target_summary(cands, freed)
        self.push_screen(ConfirmScreen(f"Reap {len(cands)} idle item(s)?", body),
                         lambda ok: self._reap(cands) if ok else None)

    def _target_summary(self, targets: list[Proc], freed: float) -> str:
        lines = [f"Frees ≈ [b]{_fmt_gb(freed)}[/]\n"]
        for p in targets[:10]:
            tag = f" job {p.job_id[:8]}" if p.job_id else ""
            lines.append(f"  {p.pid:>6}  {p.rss_mb:>5.0f}M  {p.group}{tag}  {p.label[:24]}")
        if len(targets) > 10:
            lines.append(f"  … +{len(targets)-10} more")
        return "\n".join(lines)

    @work(thread=True, group="kill")
    def _kill(self, targets: list[Proc]) -> None:
        self._busy = True
        for p in targets:
            if p.job_id and p.pinned:
                actions.close_job(p.job_id, self.procs, self.protected)
            else:
                actions.terminate_pid(p.pid, self.protected)
        self._busy = False
        self.call_from_thread(self.refresh_data)

    @work(thread=True, group="kill")
    def _close_job(self, job: str) -> None:
        self._busy = True
        actions.close_job(job, self.procs, self.protected)
        self._busy = False
        self.call_from_thread(self.refresh_data)

    @work(thread=True, group="kill")
    def _reap(self, cands: list[Proc]) -> None:
        self._busy = True
        done_jobs: set[str] = set()
        for p in cands:
            if p.job_id:
                if p.job_id not in done_jobs:
                    actions.close_job(p.job_id, self.procs, self.protected)
                    done_jobs.add(p.job_id)
            else:
                actions.terminate_pid(p.pid, self.protected)
        self._busy = False
        self.call_from_thread(self.refresh_data)


def run() -> None:
    MemsweepApp().run()
