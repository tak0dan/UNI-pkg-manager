"""The terminal interface, driven headlessly on a small catalogue."""
import asyncio
import os
import sys
import tempfile
import unittest
from unittest import mock

from tests import test_catalogue as T   # noqa: E402  (puts src/ on sys.path and sets offline mode)

try:
    import textual  # noqa: F401
    HAVE = True
except ImportError:      # pragma: no cover
    HAVE = False


@unittest.skipUnless(HAVE, "textual not installed")
class Tui(unittest.TestCase):
    def setUp(self):
        self.dir = T.fresh_env(self)
        cfg = tempfile.mkdtemp(prefix="sstore-tui-")
        T.index.refresh(lambda m: None, source_list=T.sources(), enrich=False)
        from uni.engine import browser as tui
        self.tui = tui
        real = tui.bk.CONFIG_PATH
        tui.bk.CONFIG_PATH = os.path.join(cfg, "config.json")
        self.addCleanup(setattr, tui.bk, "CONFIG_PATH", real)

    def drive(self, steps):
        async def run():
            app = self.tui.StoreTUI()
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                await steps(app, pilot)
        asyncio.run(run())

    async def settle(self, app, pilot, ready):
        for _ in range(100):
            if ready():
                return True
            await pilot.pause(0.05)
        return False

    def test_search_queue_and_apply(self):
        ran = []

        async def steps(app, pilot):
            await pilot.press("slash")
            for ch in "discord":
                await pilot.press(ch)
            await pilot.press("enter")
            self.assertTrue(await self.settle(app, pilot, lambda: app.rows.get("search")))
            await pilot.press("a")
            self.assertEqual(len(app.queue), 1)
            self.assertEqual(len(self.tui.bk.load_config()["queue"]), 1)
            # the top result may be an AUR package: planning it needs a helper, which a CI machine lacks
            with mock.patch.object(self.tui.actions, "aur_helper", return_value="paru"), \
                    mock.patch.object(app, "hand_over", side_effect=lambda s, **k: (ran.extend(s) or [c for x in s for c in x.changes], 0)):
                app.apply_queue()
            self.assertEqual(app.queue, [])
        self.drive(steps)
        self.assertTrue(ran)

    def test_failed_steps_stay_queued(self):
        async def steps(app, pilot):
            app.enqueue(self.tui.actions.Change("pacman", "a", "a"))
            with mock.patch.object(app, "hand_over", return_value=([], 1)):
                app.apply_queue()
            self.assertEqual(len(app.queue), 1)
        self.drive(steps)

    def test_every_tab_opens_and_order_can_change(self):
        async def steps(app, pilot):
            from textual.widgets import TabbedContent, OptionList
            tabs = app.query_one("#tabs", TabbedContent)
            with mock.patch.object(app, "load_addons"), mock.patch.object(self.tui.bk, "list_installed", return_value=[]), \
                    mock.patch.object(self.tui.bk, "list_updates", return_value={}):
                for name in ("explore", "search", "installed", "updates", "queue", "addons", "news", "favourites", "profiles", "settings"):
                    tabs.active = name
                    await pilot.pause()
            second = app.order[1]
            box = app.query_one("#order", OptionList)
            box.focus()
            box.highlighted = 1
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual(app.order[0], second)
            self.assertEqual(self.tui.bk.load_config()["hierarchy"][0], second)
        self.drive(steps)

    def test_package_text_is_not_treated_as_markup(self):
        async def steps(app, pilot):
            pkg = self.tui.bk.Pkg(name="x", source="pacman", desc="[bold red]boom[/] [link=file:///]x", title="[b]t")
            entry = self.tui.bk.App("x")
            entry.items["pacman"] = pkg
            app.fill("search", [entry], app.app_line)
            app.push_screen(self.tui.AppDetail(entry))
            await pilot.pause()
        self.drive(steps)


if __name__ == "__main__":
    unittest.main()
