"""`uni options` (or `sunstore options`): every setting and maintenance task in one screen."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from . import backends, config, configfile, detect, migrate, scan, sources_setup, update
from .names import foreign_manager
from .engine import history, updates, upkeep
from .queue import Queue, QueueBusy, compose
from .render import record
from .term import Dialog, Item, Screen, handle
from .transaction import arun, execute

DESCRIPTIONS = {
    "winget": "winget (Windows Package Manager)",
    "msstore": "Microsoft Store",
    "choco": "Chocolatey",
    "scoop": "Scoop",
    "flatpak": "Flatpak + Flathub",
    "snap": "Snap",
    "aur": "AUR (Arch User Repository)",
    "nix": "Nix",
    "appimage": "AppImage",
    "brew": "Homebrew",
    "npm": "npm (JavaScript tools)",
    "pnpm": "pnpm (JavaScript tools)",
    "pip": "pip (Python tools, via pipx or a private environment)",
}


class Menu:
    def __init__(self, screen, config_path: Path | None = None):
        self.screen = screen
        self.config_path = config_path

    # ---- plumbing
    @property
    def cfg(self) -> dict:
        return config.load(self.config_path)

    def ask(self, d: Dialog) -> tuple[str, str]:
        while True:
            self.screen.draw(d)
            result = handle(d, self.screen.key())
            if result:
                return result

    def message(self, title: str, lines: list[str]) -> None:
        self.ask(Dialog(title, text=lines, buttons=("OK",), hint="Enter close"))

    def confirm(self, title: str, lines: list[str]) -> bool:
        action, _ = self.ask(Dialog(title, text=lines, buttons=("Yes", "No"), button=1,
                                    hint="Tab / ←→ choose   Enter confirm   Esc no"))
        return action == "yes"

    def shell(self, work: Callable[[], None]) -> None:
        """Leave the full-screen view so commands can print and ask for passwords."""
        self.screen.suspend()
        try:
            work()
        except KeyboardInterrupt:
            print("\ninterrupted")
        except Exception as exc:  # a failing tool must not take the menu down
            print(f"error: {exc}")
        try:
            input("\nPress Enter to return to the menu...")
        except (EOFError, KeyboardInterrupt):
            pass
        self.screen.resume()

    # ---- pages
    def run(self) -> int:
        d = Dialog("uni options", buttons=("OK", "Quit"))
        while True:
            queued = len(Queue().load())
            d.items = [Item("sources", "Package sources (enable Flatpak, Snap, ...)"),
                       Item("priority", "Source priority"),
                       Item("update", "Update everything")]
            if sys.platform == "win32":
                d.items.append(Item("migrate", "Migrate installed programs to package managers"))
            d.items += [Item("queue", f"Queued actions ({queued})"),
                        Item("scan", "Scan this system"),
                        Item("prefs", "Preferences"),
                        Item("quit", "Quit")]
            d.cursor = min(d.cursor, len(d.items) - 1)
            d.button = None
            action, key = self.ask(d)
            if action == "back" or key == "quit":
                return 0
            if action in ("select", "ok"):
                getattr(self, "page_" + key)()

    def page_sources(self) -> None:
        d = Dialog("Package sources", text=["Ticked sources are used to find and install software."])
        while True:
            cfg = self.cfg
            d.items = []
            for source in sources_setup.toggles():
                on = cfg["sources"].get(source, {}).get("enabled", False)
                if source == "winget" and "winget" not in cfg["sources"]:
                    on = cfg["sources"]["native"]["enabled"]
                have = sources_setup.installed(source)
                state = "" if have else "  (not installed)"
                d.items.append(Item(source, DESCRIPTIONS[source] + state, bool(on and have)))
            d.button = None
            action, key = self.ask(d)
            if action in ("back", "ok"):
                return
            if action == "toggle":
                ticked = next(i for i in d.items if i.key == key).checked
                if ticked:
                    configfile.set_source(key, enabled=False, path=self.config_path)
                else:
                    self.enable(key)

    def enable(self, source: str) -> None:
        setup = sources_setup.recipe(source)
        if setup.manual:
            self.message(f"Enable {source}", setup.notes)
            return
        if not setup.steps:
            configfile.set_source(source, enabled=True, path=self.config_path)
            return
        commands = ["$ " + " ".join(s.argv) for s in setup.steps]
        if not self.confirm(f"Enable {source}", setup.notes + ["", "These commands will run:", *commands]):
            return

        def work():
            rc = enable_source(source, setup, self.cfg, self.config_path)
            print(f"\n{source} is enabled." if rc == 0 else f"\n{source} was not enabled (exit {rc}).")

        self.shell(work)

    def page_priority(self) -> None:
        d = Dialog("Source priority", text=["The source at the top wins when several have the program.",
                                            "Press Enter on a source to move it up."],
                   buttons=("Back",))
        while True:
            cfg = self.cfg
            names = sorted(cfg["sources"], key=lambda s: cfg["sources"][s]["priority"])
            if "winget" in names and "native" in names:
                names.remove("native")  # on Windows the winget entry stands for native
            d.items = [Item(n, f"{pos}. {n}" + ("" if cfg["sources"][n]["enabled"] else "  (off)"))
                       for pos, n in enumerate(names, 1)]
            d.button = None
            action, key = self.ask(d)
            if action == "back":
                return
            if action == "select":
                at = names.index(key)
                if at:
                    names[at - 1], names[at] = names[at], names[at - 1]
                    for pos, name in enumerate(names, 1):
                        configfile.set_source(name, priority=pos, path=self.config_path)
                    d.cursor = at - 1

    def page_update(self) -> None:
        available = backends.make_backends(self.cfg)
        found = update.sections(available)
        if not found:
            return self.message("Update everything", ["No package manager was found."])
        d = Dialog("Update everything", text=["Choose what to update."], buttons=("Update", "Back"),
                   items=[Item(sid, sid, True) for sid, _ in found])
        while True:
            action, key = self.ask(d)
            if action == "back":
                return
            if action == "toggle":
                item = next(i for i in d.items if i.key == key)
                item.checked = not item.checked
            if action == "update":
                chosen = [i.key for i in d.items if i.checked]
                if chosen:
                    self.shell(lambda: run_update(update.sections(available, only=chosen), self.cfg))
                return

    def page_queue(self) -> None:
        queue = Queue()
        actions = queue.load()
        if not actions:
            return self.message("Queued actions", [
                "The queue is empty.", "",
                "Add to it with:  uni queue add install NAME...",
                "            or:  uni queue add remove NAME..."])
        d = Dialog("Queued actions", buttons=("Run all", "Clear", "Back"),
                   text=[f"{a.op:<8} {a.source:<8} {a.ref}" for a in actions])
        action, _ = self.ask(d)
        if action == "clear":
            queue.clear()
        elif action == "run all":
            native = detect.probe(set(backends.make_backends(self.cfg))).native
            foreign = sorted({a.source for a in actions if foreign_manager(a.source, native)})
            if foreign and not self.confirm("Another distribution's package manager", [
                    f"{' '.join(foreign)} is not this system's package manager.",
                    "It would put another distribution's packages over this one. Really run it?"]):
                return
            self.shell(lambda: run_queue(queue, self.cfg, allow_foreign=True))  # asked above

    def page_scan(self) -> None:
        result = scan.scan(self.cfg)
        if result.windows:
            if self.confirm("System scan", scan.report(result) + [
                    "", "Rank the providers with winget on top and save this to the config?"]):
                self.message("System scan", scan.apply(result, self.config_path))
        else:
            self.message("System scan", scan.report(result))

    def page_migrate(self) -> None:
        found: list[migrate.Item] = []

        def work():
            print("Scanning installed programs. This can take a few minutes...")
            others = backends.make_backends(self.cfg)
            found.extend(migrate.scan(others=others, progress=print))
            print("\n".join(migrate.summary(found)))

        self.shell(work)
        candidates = [i for i in found if i.package]
        if not candidates:
            return
        d = Dialog("Migrate programs", buttons=("Migrate", "Save plan", "Back"),
                   text=["Ticked programs are reinstalled by the package manager shown.",
                         "Nothing is uninstalled. Close those programs first."],
                   items=[Item(str(n), f"{i.name}  ->  {i.provider}: {i.package}", i.selected_by_default)
                          for n, i in enumerate(candidates)])
        while True:
            action, key = self.ask(d)
            if action == "back":
                return
            if action == "toggle":
                item = next(i for i in d.items if i.key == key)
                item.checked = not item.checked
            chosen = [candidates[int(i.key)] for i in d.items if i.checked]
            if action == "save plan":
                path = Path.home() / "uni-migration.json"
                migrate.export(chosen, path)
                self.message("Migrate programs", [f"Saved to {path}",
                                                  "Apply it with:  uni migrate --import FILE"])
            if action == "migrate" and chosen:
                if self.confirm("Migrate programs", [f"Reinstall {len(chosen)} program(s)?"]):
                    self.shell(lambda: run_migration(chosen, self.cfg))
                    return

    def page_prefs(self) -> None:
        entries = [("safety", "snapper", "Snapshot around changes (needs snapper)"),
                   ("resolver", "repology", "Look up package names on repology.org"),
                   ("syntax", "notice", "Explain translated commands"),
                   ("general", "log", "Keep an activity log")]
        d = Dialog("Preferences", buttons=("Back",))
        while True:
            cfg = self.cfg
            d.items = [Item(f"{s}.{k}", label, cfg[s][k]) for s, k, label in entries]
            d.button = None
            action, key = self.ask(d)
            if action == "back":
                return
            if action == "toggle":
                section, name = key.split(".")
                configfile.set_value(section, name, not cfg[section][name], path=self.config_path)


def enable_source(source: str, setup, cfg: dict, config_path: Path | None = None) -> int:
    """Run a setup recipe and switch the source on only when every step worked."""
    started = time.time()
    rc = execute(setup.steps, {**cfg, "safety": {**cfg["safety"], "snapper": False}},
                 dry_run=False, label=f"enable {source}")
    history.record("enable", [{"source": source, "name": source}], [s.argv for s in setup.steps], rc, started)
    if rc == 0:
        configfile.set_source(source, enabled=True, path=config_path)
    record({"type": "transaction", "op": "enable", "syntax": "uni", "resolved": [source], "rc": rc})
    return rc


def update_cfg(source: str, cfg: dict) -> dict:
    """Snapshots only help where an update changes the system, not per-user apps."""
    if source in detect.SYSTEM_SOURCES:
        return cfg
    return {**cfg, "safety": {**cfg["safety"], "snapper": False}}


def run_update(found, cfg: dict, yes: bool = False, once: frozenset = frozenset()) -> int:
    found, notes, guarded = updates.guard(found, backends.make_backends(cfg), yes, once)
    for note in notes:
        print(note)
    results, began = [], time.time()
    for source, steps in found:
        print(f"\n== {source} ==")
        started, info = time.time(), {}
        rc = execute(steps, update_cfg(source, cfg), dry_run=False, label=f"update {source}", info=info)
        history.record("update", [{"source": source, "name": "*"}], [s.argv for s in steps], rc, started,
                       snapshot=info.get("snapshot"))
        results.append((source, rc))
        record({"type": "transaction", "op": "update", "syntax": "uni", "resolved": [source], "rc": rc})
    new_files = upkeep.leftovers(since=began)[0] if any(s in upkeep.ORPHANS for s, _ in results) else []
    if new_files:
        print(f"\n{len(new_files)} new settings file(s) are waiting to be merged: uni pacnew")
    print("\nUpdate summary")
    for source, rc in results:
        print(f"  {source:<8} {'ok' if rc == 0 else f'failed (exit {rc})'}")
    return 0 if guarded and all(rc == 0 for _, rc in results) else 1


def run_queue(queue: Queue, cfg: dict, yes: bool = False, dry_run: bool = False, allow_foreign: bool = False,
              on_event=None) -> int:
    """`on_event` switches to captured output: every event of the run is handed to it."""
    actions = queue.load()
    if not actions:
        print("the queue is empty")
        return 0
    available = backends.make_backends(cfg)
    if dry_run:
        return execute(compose(actions, available, yes=yes), cfg, dry_run=True, label=f"queue of {len(actions)}")
    native = detect.probe(set(available)).native

    def run(steps, label, info, emit):
        if on_event is None:
            return execute(steps, cfg, dry_run=False, label=label, info=info)
        return asyncio.run(arun(steps, cfg, label, emit,
                                lambda argv: subprocess.run(argv, check=False).returncode, info))

    def say(event):
        if event["type"] == "done" and "ok" in event and not event["ok"]:
            print(f"queue item {event['op']}: {event['reason']}")

    try:
        rc = queue.run(available, run, native, yes, allow_foreign, on_event=on_event or say)
    except QueueBusy as exc:
        print(f"uni: {exc}", file=sys.stderr)
        return 1
    record({"type": "transaction", "op": "queue", "syntax": "uni",
            "resolved": [f"{a.op} {a.source}:{a.ref}" for a in actions], "rc": rc})
    if rc and on_event is None:
        print("What did not succeed is kept in the queue (uni queue list); fix the problem and run it again.")
    return rc


def run_migration(items: list[migrate.Item], cfg: dict) -> int:
    results = []
    for item in items:
        print(f"\n== {item.name} ==")
        step, started = migrate.step_for(item), time.time()
        rc = execute([step], cfg, dry_run=False, label=f"migrate {item.name}")
        history.record("migrate", [{"source": item.provider, "name": item.package}], [step.argv], rc, started)
        results.append((item, rc))
        record({"type": "transaction", "op": "migrate", "syntax": "uni",
                "resolved": [f"{item.provider}:{item.package}"], "rc": rc})
    failed = [i for i, rc in results if rc]
    print(f"\nMigrated {len(results) - len(failed)} of {len(results)}.")
    for item in failed:
        print(f"  failed: {item.name} ({item.provider} {item.package})")
    return 1 if failed else 0


def run(config_path: Path | None = None) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("uni options needs an interactive terminal", file=sys.stderr)
        return 1
    with Screen() as screen:
        return Menu(screen, config_path).run()
