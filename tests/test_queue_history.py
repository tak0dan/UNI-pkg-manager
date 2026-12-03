import contextlib
import io
import json
import time
import unittest
from unittest import mock

from uni import backends, commands, config, menu
from uni.engine import files, history
from uni.queue import Action, Queue, QueueBusy
from tests.fakeworld import world
from tests.test_updates import Home

install = lambda ref, source="pacman": Action("install", source, ref)  # noqa: E731


class Machine:
    """Installed state that the pretend commands change."""

    def __init__(self, installed=(), failing=()):
        self.installed, self.failing, self.ran = set(installed), set(failing), []
        self.ctx = world("pacman", ["pacman", "flatpak"])
        for backend in self.ctx.backends.values():
            backend.installed = lambda ref: ref in self.installed

    def execute(self, steps, label, info, emit):
        rc = 0
        for step in steps:
            self.ran.append(step.argv)
            removing = any(a in step.argv for a in ("-R", "uninstall"))
            for ref in [a for a in step.argv[2:] if not a.startswith("-") and a != "flathub"]:
                if ref in self.failing:
                    rc = 1
                elif removing:
                    self.installed.discard(ref)
                else:
                    self.installed.add(ref)
        info["snapshot"] = "7"
        emit("done something https://u:secret@host/x")
        return rc


class QueueTests(Home):
    def run_queue(self, queue, machine, **kw):
        events = []
        rc = queue.run(machine.ctx.backends, machine.execute, "pacman", True, on_event=events.append, **kw)
        return rc, events

    def test_success_empties_the_queue_and_writes_history(self):
        q, m = Queue(), Machine({"old"})
        q.add(install("a"), Action("remove", "pacman", "old"), origin="store")
        rc, events = self.run_queue(q, m, origin="store")
        self.assertEqual((rc, q.items()), (0, []))
        self.assertEqual([a[1] for a in m.ran], ["-R", "-S"])  # removals first
        self.assertEqual([e["op"] for e in history.entries()], ["remove", "install"])
        last = history.entries()[-1]
        self.assertEqual((last["origin"], last["snapshot"], last["packages"][0]["before"]), ("store", "7", False))
        self.assertNotIn("secret", json.dumps(history.entries()))
        self.assertEqual(events[-1], {"type": "done", "code": 0})

    def test_failure_is_per_item_and_other_sources_go_on(self):
        q, m = Queue(), Machine(failing={"bad"})
        q.add(install("good"), install("bad"), install("org.x.App", "flatpak"))
        rc, _ = self.run_queue(q, m)
        self.assertEqual(rc, 1)
        self.assertEqual({e.ref: e.state for e in q.items()},
                         {"good": "succeeded", "bad": "failed", "org.x.App": "succeeded"})
        m.failing.clear()
        self.assertEqual(self.run_queue(q, m)[0], 0)  # "fix the problem and run it again"
        self.assertEqual([e.state for e in q.items()], ["succeeded", "succeeded"])

    def test_foreign_source_needs_confirmation(self):
        q, m = Queue(), Machine()
        q.add(install("x", "apt"))
        rc, _ = self.run_queue(q, m)
        self.assertEqual((rc, q.items()[0].state, m.ran), (4, "skipped", []))

    def test_move_cancel_retry_remove(self):
        q = Queue()
        q.add(install("a"), install("b"), install("c", "flatpak"))
        ids = {e.ref: e.id for e in q.items()}
        q.move(ids["c"], "next")
        self.assertEqual([e.ref for e in q.items()], ["c", "a", "b"])
        q.cancel(ids["a"])
        self.assertEqual([a.ref for a in q.load()], ["c", "b"])
        self.assertEqual(q.retry(ids["a"]), 1)
        q.remove(ids["a"])
        self.assertEqual(q.cancel(), 2)
        q.clear_finished()
        self.assertEqual(q.items(), [])
        for bad in (lambda: q.remove(99), lambda: q.move(1, "sideways")):
            with self.assertRaises(ValueError):
                bad()

    def test_dead_runner_leaves_interrupted_never_replayed(self):
        q, m = Queue(), Machine()
        q.add(install("a"))
        data = json.loads(q.path.read_text())
        data["items"][0]["state"] = "running"
        q.path.write_text(json.dumps(data))
        self.assertEqual(q.items()[0].state, "interrupted")
        self.assertEqual((self.run_queue(q, m)[0], m.ran), (0, []))

    def test_interrupt_and_crash_do_not_leave_running(self):
        q, m = Queue(), Machine()
        q.add(install("a"))
        with self.assertRaises(KeyboardInterrupt):
            q.run(m.ctx.backends, mock.Mock(side_effect=KeyboardInterrupt), "pacman")
        self.assertEqual(q.items()[0].state, "interrupted")
        q.retry(q.items()[0].id)
        q.run(m.ctx.backends, mock.Mock(side_effect=RuntimeError("boom")), "pacman")
        self.assertEqual((q.items()[0].state, q.items()[0].reason), ("failed", "boom"))

    def test_one_runner_at_a_time(self):
        q = Queue()
        q.add(install("a"))
        with files.lock(q._runner, wait=False):
            with self.assertRaises(QueueBusy):
                q.run({}, None)

    def test_hostile_and_damaged(self):
        q = Queue()
        for ref in ("-Syu", "a b", "a\nb", ""):
            with self.assertRaises(ValueError):
                q.add(install(ref))
        q.path.parent.mkdir(parents=True, exist_ok=True)
        q.path.write_text("{broken")
        with self.assertRaises(config.ConfigError):
            q.add(install("a"))
        self.assertEqual(q.path.read_text(), "{broken")

    def test_old_queue_file_is_taken_over(self):
        q = Queue()
        q.path.parent.mkdir(parents=True, exist_ok=True)
        q.path.write_text('[{"op": "install", "source": "pacman", "ref": "a", "remote": null}]')
        self.assertEqual(q.load(), [install("a")])
        q.add(install("b"))
        self.assertEqual(json.loads(q.path.read_text())["format"], "uni.queue")

    def test_events_need_yes(self):
        ctx = world("pacman", ["pacman"])
        with mock.patch.object(menu, "run_queue") as run, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(commands.main(["queue", "run", "--events"], ctx.cfg, ctx, None, "uni"), 4)
        run.assert_not_called()


class HistoryTests(Home):
    def add(self, op="install", before=False, rc=0, **kw):
        return history.record(op, [{"source": "pacman", "name": "a", "before": before}],
                              [["pacman", "-S", "a", "--token=abc"]], rc, time.time(), **kw)

    def test_mask_clip_and_find(self):
        ident = self.add(output=[str(n) for n in range(1000)])
        entry = history.find(ident)
        self.assertEqual(len(entry["output"]), 201)
        self.assertNotIn("abc", entry["commands"][0])
        self.assertEqual(history.mask("x?token=zz&a=1 --password hunter2"), "x?token=***&a=1 --password ***")
        with self.assertRaises(ValueError):
            history.find("nope")

    def test_revert_only_what_changed(self):
        self.assertEqual(history.revert(history.find(self.add())), [("remove", "pacman", "a")])
        self.assertEqual(history.revert(history.find(self.add("remove", True))), [("install", "pacman", "a")])
        for ident in (self.add(before=True), self.add(rc=1), self.add("update"), self.add(before=None)):
            with self.assertRaises(ValueError):
                history.revert(history.find(ident))

    def test_damaged_line_and_cap(self):
        self.add()
        with open(history.path(), "a") as fh:
            fh.write("garbage\n")
        with mock.patch.object(history, "MAX_ENTRIES", 5):
            for _ in range(10):
                self.add()
        self.assertLessEqual(len(history.entries()), 6)

    def test_cli_revert_only_queues_and_clear_asks(self):
        ident = self.add()
        ctx = world("pacman", ["pacman"])
        with contextlib.redirect_stdout(io.StringIO()), mock.patch("builtins.input", side_effect=EOFError):
            self.assertEqual(commands.main(["history", "revert", ident], ctx.cfg, ctx, None, "uni"), 0)
            self.assertEqual(commands.main(["history", "clear"], ctx.cfg, ctx, None, "uni"), 4)
            self.assertEqual(commands.main(["history", "show", ident], ctx.cfg, ctx, None, "uni"), 0)
        self.assertEqual([(a.op, a.ref) for a in Queue().load()], [("remove", "a")])
        self.assertEqual(len(history.entries()), 1)
