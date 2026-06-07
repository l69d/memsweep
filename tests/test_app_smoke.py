"""Headless smoke test: the TUI mounts, builds its table, and quits cleanly."""
import asyncio

from memsweep.app import MemsweepApp
from textual.widgets import DataTable


def test_app_mounts_and_builds_table():
    async def run():
        app = MemsweepApp(interval=999)  # don't auto-refresh during the test
        async with app.run_test() as pilot:
            await pilot.pause()
            table = app.query_one(DataTable)
            assert len(table.columns) == 8
            # toggling idle-only must not raise
            await pilot.press("i")
            await pilot.pause()
            await pilot.press("q")

    asyncio.run(run())
