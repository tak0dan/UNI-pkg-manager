"""The optional full-screen picker, driven headlessly. Steps are harmless `echo` commands."""
import asyncio
import copy
import os
import unittest
from unittest import mock

from uni import planner, tui
from uni.backends import Step
from uni.engine import preview
from uni.model import Candidate, Intent
from uni.resolver import Resolution
from tests.fakeworld import world

try:
    import textual  # noqa: F401
    HAVE = True
except ImportError:  # pragma: no cover
    HAVE = False


class Usable(unittest.TestCase):
    def test_textual_stays_optional(self):
        with mock.patch("importlib.util.find_spec", return_value=None):
            self.assertFalse(tui.usable())
        with mock.patch.dict(os.environ, {"UNI_PLAIN": "1"}):
            self.assertFalse(tui.usable())


@unittest.skipUnless(HAVE, "textual not installed")
class Picker(unittest.TestCase):
    def drive(self, refs, keys, description=""):
        ctx = world("pacman", ["pacman"])
        backend = ctx.backends["pacman"]
        backend.install = lambda cands, yes: [Step(["echo", "ran", c.ref]) for c in cands]
        cfg = copy.deepcopy(ctx.cfg)
        cfg["safety"]["snapper"] = False
        ranked = [Candidate("pacman", r, description=description) for r in refs]
        draft = planner.Draft(Intent("install", terms=["pkg"]), [Resolution("pkg", ranked=ranked, tie=len(ranked) > 1)])
        done = []
        app = tui.make_app(tui.Job(draft, ctx, cfg, lambda *a: done.append(a)))

        async def run():
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                for key in keys:
                    await pilot.press(key)
                    await pilot.pause(0.2)
                for _ in range(100):
                    if app.result is not None:
                        break
                    await pilot.pause(0.05)

        with mock.patch.object(preview, "for_plan", return_value=preview.Summary()):
            asyncio.run(run())
        return app, done

    def test_pick_then_plan_then_run(self):
        app, done = self.drive(["a", "b"], ["down", "enter", "enter"])
        self.assertEqual(app.result, 0)
        self.assertIn("ran b", done[0][2])

    def test_escape_cancels_and_runs_nothing(self):
        for keys in (["escape"], ["enter", "escape"]):
            app, done = self.drive(["a", "b"], keys)
            self.assertEqual((app.result, done), (1, []), keys)

    def test_outside_text_is_not_markup(self):
        app, _ = self.drive(["a", "b"], ["escape"], description="[/nope] [link=file:///]\x1b[2J")
        self.assertEqual(app.result, 1)
        app, _ = self.drive(["x[/]"], ["enter"])
        self.assertEqual(app.result, 0)
