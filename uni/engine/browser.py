#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The UNI store in the terminal:  uni store   (also: sunshine-store-tui)

The same engine Sunshine Store's window uses: catalogue, sources, queue, add-ons, widgets,
profiles and settings.
Commands run in the real terminal, so password prompts and package manager questions work as
they always do.
"""
from __future__ import annotations

import dataclasses
import os
import subprocess
import sys


from . import actions      # noqa: E402
from . import addons       # noqa: E402
from . import widgets as widgets_engine  # noqa: E402
from . import backend as bk  # noqa: E402
from . import categories   # noqa: E402
from . import index        # noqa: E402
from . import news         # noqa: E402
from . import prefs        # noqa: E402
from . import themes       # noqa: E402
from . import themes_extra  # noqa: E402

try:
    from rich.text import Text
    from textual import on, work
    from textual.app import App, ComposeResult
    from textual.binding import Binding
    from textual.containers import Horizontal, Vertical, VerticalScroll
    from textual.screen import ModalScreen
    from textual.theme import Theme
    from textual.widgets import (Button, DataTable, Footer, Header, Input, Label, OptionList, Select, Static, Switch,
                                 TabbedContent, TabPane)
    from textual.widgets.option_list import Option
except ImportError:      # pragma: no cover
    sys.exit("The terminal store needs the Python package 'textual' (python-textual or python3-textual).")

NAMES = {"winget": "winget", "msstore": "MS Store", "aur": "AUR", "pacman": "Pacman", "apt": "APT", "dnf": "DNF", "zypper": "Zypper", "xbps": "XBPS", "pkg": "Termux", "flatpak": "Flatpak",
         "appimage": "AppImage", "snap": "Snap", "wine": "Wine", "addon": "KDE Store"}
TOGGLES = (("show_news", "Show news"),
           ("fetch_icons", "Find missing icons"), ("auto_terminal", "Open the window's terminal automatically"),
           ("remember_auth", "Keep my authorisation for a few minutes"), ("check_updates", "Look for updates at start"),
           ("msstore_search", "Search the Microsoft Store"))


def ref_of(pkg) -> str:
    return pkg.app_id if pkg.source in ("flatpak", "appimage") else pkg.name


def textual_theme(t: dict) -> Theme:
    light = int(t["bg"][1:3], 16) * 0.3 + int(t["bg"][3:5], 16) * 0.59 + int(t["bg"][5:7], 16) * 0.11 > 140
    return Theme(name="sun-" + t["id"], primary=t["primary"], secondary=t["accent"], accent=t["primary"], foreground=t["secondary"],
                 background=t["bg"], surface=t["surface"], panel=t["surface"], dark=not light)


class AppDetail(ModalScreen):
    BINDINGS = [Binding("escape", "dismiss", "Close")]

    def __init__(self, app_entry):
        super().__init__()
        self.entry = app_entry

    def compose(self) -> ComposeResult:
        store = self.app
        pkg = self.entry.pick(store.order)
        with VerticalScroll(id="dialog"):
            yield Label(Text(self.entry.label, style="bold"), id="title")
            yield Static(Text(pkg.desc or "No description."), id="about")
            yield Label("Install from:")
            options = [(f"{NAMES[s]}  {self.entry.items[s].name} {self.entry.items[s].version}".strip(), s)
                       for s in store.order if s in self.entry.items]
            yield Select(options, value=pkg.source, allow_blank=False, id="from")
            yield Static("", id="command")
            with Horizontal(classes="buttons"):
                yield Button("Install now", id="now", variant="primary")
                yield Button("Add to queue", id="queue")
                yield Button("Remove", id="remove", variant="error")
                yield Button("♡ Favourite", id="favourite")
                yield Button("Close", id="close")

    def on_mount(self):
        self.show_command()

    @property
    def chosen(self):
        return self.entry.items[self.query_one("#from", Select).value]

    def show_command(self):
        pkg = self.chosen
        self.query_one("#command", Static).update(Text("$ " + bk.command_for(pkg), style="dim"))
        self.query_one("#remove", Button).display = pkg.installed
        marked = prefs.is_favourite(self.app.cfg, pkg.source, ref_of(pkg))
        self.query_one("#favourite", Button).label = "♥ Favourite" if marked else "♡ Favourite"

    @on(Select.Changed, "#from")
    def picked(self):
        self.show_command()

    @on(Button.Pressed)
    def pressed(self, event):
        pkg, which = self.chosen, event.button.id
        if which == "favourite":
            prefs.toggle_favourite(self.app.cfg, pkg.source, ref_of(pkg), pkg.label)
            bk.save_config(self.app.cfg)
            self.show_command()
            return
        self.dismiss(None)
        if which == "now":
            self.app.run_changes([actions.change_for(pkg)])
        elif which == "queue":
            self.app.enqueue(actions.change_for(pkg, pkg.installed))
        elif which == "remove":
            self.app.run_changes([actions.change_for(pkg, True)])


class Confirm(ModalScreen):
    BINDINGS = [Binding("escape", "no", "No")]

    def __init__(self, question: str):
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(Text(self.question))
            with Horizontal(classes="buttons"):
                yield Button("No", id="no", variant="primary")
                yield Button("Yes", id="yes")

    def action_no(self):
        self.dismiss(False)

    @on(Button.Pressed)
    def pressed(self, event):
        self.dismiss(event.button.id == "yes")


class StoreTUI(App):
    TITLE = "Sunshine Store"
    CSS = """
    #dialog { width: 86; max-width: 96%; height: auto; max-height: 90%; border: round $primary; background: $surface; padding: 1 2; }
    ModalScreen { align: center middle; }
    .buttons { height: auto; margin-top: 1; }
    .buttons Button { margin-right: 1; min-width: 10; }
    .hint { color: $text-muted; padding: 0 1; }
    #cats { width: 30; height: 1fr; }
    DataTable { height: 1fr; }
    .row { height: auto; }
    .row Label { padding: 1 1; }
    .row Input { width: 1fr; }
    .row Select { width: 34; }
    """
    BINDINGS = [
        Binding("slash", "focus_search", "Search", key_display="/"),
        Binding("a", "queue_row", "Queue"),
        Binding("i", "install_row", "Install"),
        Binding("f", "favourite_row", "♥"),
        Binding("u", "update_all", "Update all"),
        Binding("r", "refresh", "Refresh"),
        Binding("delete", "drop_row", "Unqueue", show=False),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self):
        super().__init__()
        self.cfg = bk.load_config()
        self.order = bk.source_order(self.cfg)
        self.queue = [actions.Change(**c) for c in self.cfg.get("queue", []) if isinstance(c, dict)]
        self.rows: dict = {}          # table id -> the objects behind its rows
        self.category = categories.CATEGORIES[0].id
        self._searches = 0

    # ---- layout
    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent(id="tabs"):
            with TabPane("Explore", id="explore"):
                with Horizontal():
                    options = []
                    for c in categories.CATEGORIES:
                        options.append(Option(Text(f"{c.emoji} {c.label}", style="bold"), id=c.id))
                        options += [Option(Text(f"    {s.label}"), id=f"{c.id}/{s.id}") for s in c.subs]
                    yield OptionList(*options, id="cats")
                    yield DataTable(id="t-explore", cursor_type="row")
            with TabPane("Search", id="search"):
                yield Input(placeholder="Search apps, games and tools in every source…", id="query")
                yield DataTable(id="t-search", cursor_type="row")
            with TabPane("Installed", id="installed"):
                yield DataTable(id="t-installed", cursor_type="row")
            with TabPane("Updates", id="updates"):
                yield Label("Press u to update everything.", classes="hint")
                yield DataTable(id="t-updates", cursor_type="row")
            with TabPane("Queue", id="queue"):
                with Horizontal(classes="buttons"):
                    yield Button("Apply all", id="apply", variant="primary")
                    yield Button("Clear", id="clear")
                yield Label("Delete takes the selected line out.", classes="hint")
                yield DataTable(id="t-queue", cursor_type="row")
            with TabPane("Add-ons", id="addons"):
                with Horizontal(classes="row"):
                    yield Select([(f"{k.emoji} {k.label}", k.id) for k in addons.available_kinds()],
                                 value=addons.available_kinds()[0].id, allow_blank=False, id="kind")
                    yield Input(placeholder="Search the KDE Store, then press Enter", id="addon-query")
                yield Label("Enter installs the selected add-on (or removes it, when installed).", classes="hint")
                yield DataTable(id="t-addons", cursor_type="row")
            with TabPane("Widgets", id="widgets"):
                yield Label("Enter turns the selected widget on or off (or installs it).", classes="hint")
                yield DataTable(id="t-widgets", cursor_type="row")
            with TabPane("News", id="news"):
                yield Label("Enter opens the story in your browser.", classes="hint")
                yield DataTable(id="t-news", cursor_type="row")
            with TabPane("Favourites", id="favourites"):
                yield DataTable(id="t-favourites", cursor_type="row")
            with TabPane("Profiles", id="profiles"):
                with Horizontal(classes="row"):
                    yield Input(placeholder="Name of a new profile", id="profile-name")
                    yield Button("Create", id="create", variant="primary")
                with Horizontal(classes="row"):
                    yield Input(placeholder="Path of a profile file to import", id="profile-path")
                    yield Button("Import", id="import")
                yield Label("Enter loads the selected profile.", classes="hint")
                yield DataTable(id="t-profiles", cursor_type="row")
            with TabPane("Settings", id="settings"):
                with VerticalScroll():
                    every = themes_extra.WORLDS + themes_extra.THEMES + themes.THEMES + prefs.user_themes(self.cfg)
                    current = self.cfg.get("theme", themes.DEFAULT_THEME)
                    with Horizontal(classes="row"):
                        yield Label("Theme")
                        yield Select([(t["label"], t["id"]) for t in every],
                                     value=current if current in {t["id"] for t in every} else themes.DEFAULT_THEME,
                                     allow_blank=False, id="theme")
                    for key, label in TOGGLES:
                        with Horizontal(classes="row"):
                            yield Switch(prefs.get(self.cfg, key), id="s-" + key)
                            yield Label(label)
                    yield Label("Source order: select a source and press Enter to move it up.", classes="hint")
                    yield OptionList(id="order")
        yield Footer()

    def on_mount(self):
        every = themes_extra.WORLDS + themes_extra.THEMES + themes.THEMES + prefs.user_themes(self.cfg)
        for t in every:
            self.register_theme(textual_theme(t))
        self.apply_theme(self.cfg.get("theme", themes.DEFAULT_THEME))
        columns = {"t-explore": ("App", "Sources", "Description"), "t-search": ("App", "Sources", "Description"),
                   "t-installed": ("App", "Source", "Version"), "t-updates": ("Source", "Update"),
                   "t-queue": ("Action", "App", "Source", "Package"), "t-addons": ("Add-on", "Author", "Downloads", "Installed"),
                   "t-widgets": ("Widget", "System", "State", "About"),
                   "t-news": ("Date", "From", "Headline"), "t-favourites": ("App", "Sources", "Description"),
                   "t-profiles": ("Profile", "Apps", "From")}
        for table, names in columns.items():
            self.query_one("#" + table, DataTable).add_columns(*names)
        self.show_order()
        self.show_queue()
        if not index.exists():
            self.notify("Preparing the app catalogue. This happens once.")
            self.build_catalogue()
        else:
            self.load_category(self.category)

    def apply_theme(self, theme_id):
        name = "sun-" + theme_id
        if name in self.available_themes:
            self.theme = name

    def table(self, name) -> DataTable:
        return self.query_one("#t-" + name, DataTable)

    def fill(self, name, objects, line):
        """Replace a table's rows. `line` turns an object into cells; cells are plain text, never markup."""
        table = self.table(name)
        table.clear()
        self.rows[name] = list(objects)
        for obj in self.rows[name]:
            table.add_row(*[Text(str(cell)) for cell in line(obj)])

    def selected(self, name):
        table, items = self.table(name), self.rows.get(name, [])
        return items[table.cursor_row] if 0 <= table.cursor_row < len(items) else None

    def app_line(self, entry):
        pkg = entry.pick(self.order)
        mark = ("✔ " if entry.installed else "") + entry.label
        return mark[:40], ", ".join(NAMES[s] for s in entry.sources), (pkg.desc or "")[:90]

    # ---- data, read on worker threads
    @work(thread=True)
    def build_catalogue(self):
        try:
            index.refresh(lambda message: self.call_from_thread(self.notify, message))
        except Exception as exc:
            self.call_from_thread(self.notify, f"The catalogue could not be built: {exc}", severity="error")
            return
        self.call_from_thread(self.load_category, self.category)

    def in_background(self, produce, show, group):
        def run():
            try:
                result = produce()
            except Exception as exc:        # a failing source must not end the program
                self.call_from_thread(self.notify, str(exc) or exc.__class__.__name__, severity="error")
                return
            self.call_from_thread(show, result)
        self.run_worker(run, thread=True, group=group, exclusive=True)

    def load_category(self, key):
        self.category = key
        top, _, sub = key.partition("/")
        self.in_background(lambda: bk.category_apps(top, sub, 80)[1],
                           lambda apps: self.fill("explore", apps, self.app_line), "explore")

    @on(OptionList.OptionSelected, "#cats")
    def category_picked(self, event):
        self.load_category(event.option.id)

    @on(Input.Submitted, "#query")
    def search(self, event):
        query = event.value.strip()
        if query:
            def show(results):
                self.fill("search", results, self.app_line)
                self.table("search").focus()
                if not results:
                    self.notify("Nothing found.")
            self.in_background(lambda: list(bk.search_all(query))[:120], show, "search")

    @on(TabbedContent.TabActivated)
    def tab_opened(self, event):
        tab = event.pane.id
        if tab == "installed":
            self.in_background(lambda: bk.list_installed(True),
                               lambda pkgs: self.fill("installed", pkgs, lambda p: (p.label, NAMES[p.source], p.version)), tab)
        elif tab == "updates":
            self.in_background(bk.list_updates, lambda found: self.fill(
                "updates", [(source, line) for source, lines in found.items() for line in lines],
                lambda item: (NAMES.get(item[0], item[0]), item[1])), tab)
        elif tab == "widgets":
            self.load_widgets()
        elif tab == "news":
            self.in_background(news.latest, lambda items: self.fill("news", items, lambda i: (i["date"], i["source"], i["title"])), tab)
        elif tab == "favourites":
            marked = prefs.favourites(self.cfg)
            self.in_background(lambda: bk.favourite_apps(marked), lambda apps: self.fill("favourites", apps, self.app_line), tab)
        elif tab == "profiles":
            self.show_profiles()
        elif tab == "addons" and "addons" not in self.rows:
            self.load_addons()

    # ---- rows
    @on(DataTable.RowSelected)
    def row_chosen(self, event):
        name = event.data_table.id[2:]
        item = self.selected(name)
        if item is None:
            return
        if name in ("explore", "search", "favourites"):
            self.push_screen(AppDetail(item))
        elif name == "installed":
            entry = bk.App(item.name)
            entry.items[item.source] = item
            if item.source in self.order:
                self.push_screen(AppDetail(entry))
        elif name == "news":
            import webbrowser

            webbrowser.open(item["url"])
        elif name == "addons":
            self.addon_chosen(item)
        elif name == "widgets":
            self.widget_chosen(*item)
        elif name == "profiles":
            self.load_profile(item)

    def current_table(self):
        tab = self.query_one("#tabs", TabbedContent).active
        return tab if tab in ("explore", "search", "installed", "favourites") else None

    def current_package(self):
        name = self.current_table()
        item = self.selected(name) if name else None
        if item is None:
            return None
        return item if isinstance(item, bk.Pkg) else item.pick(self.order)

    def action_focus_search(self):
        self.query_one("#tabs", TabbedContent).active = "search"
        self.query_one("#query", Input).focus()

    def action_queue_row(self):
        pkg = self.current_package()
        if pkg is not None and pkg.source != "wine":
            self.enqueue(actions.change_for(pkg, pkg.installed))

    def action_install_row(self):
        pkg = self.current_package()
        if pkg is not None and pkg.source != "wine":
            self.run_changes([actions.change_for(pkg)])

    def action_favourite_row(self):
        pkg = self.current_package()
        if pkg is not None:
            added = prefs.toggle_favourite(self.cfg, pkg.source, ref_of(pkg), pkg.label)
            bk.save_config(self.cfg)
            self.notify(("Added to favourites: " if added else "Removed from favourites: ") + pkg.label)

    def action_refresh(self):
        self.notify("Refreshing the catalogue…")
        self.build_catalogue()

    # ---- queue and running
    def save_queue(self):
        self.cfg["queue"] = [dataclasses.asdict(c) for c in self.queue]
        bk.save_config(self.cfg)
        self.show_queue()

    def enqueue(self, change):
        self.queue = [c for c in self.queue if c.key != change.key] + [change]
        self.save_queue()
        self.notify(f"Queued: {change.verb.lower()} {change.label}")

    def show_queue(self):
        self.fill("queue", self.queue, lambda c: (c.verb, c.label, NAMES.get(c.source, c.source), c.ref))
        self.sub_title = f"{len(self.queue)} queued" if self.queue else ""

    def action_drop_row(self):
        if self.query_one("#tabs", TabbedContent).active == "queue":
            item = self.selected("queue")
            if item is not None:
                self.queue = [c for c in self.queue if c.key != item.key]
                self.save_queue()

    @on(Button.Pressed, "#apply")
    def apply_queue(self):
        if self.queue:
            self.run_changes(list(self.queue))

    @on(Button.Pressed, "#clear")
    def clear_queue(self):
        self.queue = []
        self.save_queue()

    def hand_over(self, steps, stop_on_error=True) -> tuple:
        """Run the steps in the real terminal. Returns (changes done, steps failed)."""
        done, failed = [], 0
        with self.suspend():
            for step in steps:
                print(f"\n== {step.title}\n$ {' '.join(step.argv)}", flush=True)
                try:
                    code = subprocess.run(actions.unib.resolve_argv(step.argv), check=False).returncode
                except (OSError, KeyboardInterrupt) as exc:
                    print(f"error: {exc}")
                    code = 1
                if code == 0 or code in step.ok_codes:
                    done += step.changes
                else:
                    failed += 1
                    print(f"\nThis step failed (exit {code}).")
                    if stop_on_error:
                        break
            try:
                input("\nPress Enter to return to the store…")
            except (EOFError, KeyboardInterrupt):
                pass
        bk.refresh_installed()
        return done, failed

    def run_changes(self, changes):
        try:
            steps = actions.plan(changes, prefs.get(self.cfg, "remember_auth"))
        except ValueError as exc:
            self.notify(str(exc), severity="error")
            return
        done, failed = self.hand_over(steps)
        finished = {c.key for c in done}
        self.queue = [c for c in self.queue if c.key not in finished]
        self.save_queue()
        self.notify("Done." if not failed else "Not everything worked; what is left stays queued.",
                    severity="information" if not failed else "warning")

    def action_update_all(self):
        def decided(yes):
            if yes:
                _done, failed = self.hand_over(actions.update_plan(prefs.get(self.cfg, "remember_auth")), stop_on_error=False)
                self.notify("Everything is updated." if not failed else "Some updates did not finish.")
        self.push_screen(Confirm("Update everything now?"), decided)

    # ---- add-ons
    def load_addons(self):
        kind, query = self.query_one("#kind", Select).value, self.query_one("#addon-query", Input).value.strip()
        self.rows["addons"] = []

        def show(result):
            installed = addons.load()
            self.fill("addons", result[0], lambda a: (a.name[:44], a.author, f"{a.downloads:,}", "✔" if a.id in installed else ""))
        self.in_background(lambda: addons.browse(kind, query, size=40), show, "addons")

    @on(Select.Changed, "#kind")
    def kind_changed(self):
        if self.query_one("#tabs", TabbedContent).active == "addons":
            self.load_addons()

    @on(Input.Submitted, "#addon-query")
    def addon_search(self):
        self.load_addons()

    def addon_chosen(self, addon):
        installed = addon.id in addons.load()
        if not installed and not addon.files:
            self.notify("This add-on has no direct download: " + addon.page)
            return
        warning = ""
        if not installed and addons.BY_ID[addon.kind].runs_code:
            warning = "\n\nIt can contain code that runs on your desktop. Install it only if you trust the author."
        question = (f"Remove “{addon.name}”?" if installed else
                    f"Install “{addon.name}” by {addon.author}?\nFile: {addon.files[0].name}{warning}")

        def decided(yes):
            if yes:
                self.run_changes([actions.addon_change(addon, 0 if installed else addon.files[0].number, installed)])
                self.load_addons()
        self.push_screen(Confirm(question), decided)

    # ---- widgets
    def load_widgets(self):
        def show(found):
            rows = [(system, widget) for system, items, _error in found for widget in items]
            self.fill("widgets", rows, lambda r: (r[1].name, r[0].label,
                                                  "not installed" if not r[1].installed else "on" if r[1].enabled else "off" if r[1].enabled is False else "",
                                                  r[1].about[:70]))
            for _system, _items, error in found:
                if error:
                    self.notify(error, severity="warning")
        self.in_background(widgets_engine.listing, show, "widgets")

    def widget_chosen(self, system, widget):
        if not widget.installed:
            if widget.package:
                self.enqueue(actions.Change(widget.package[0], widget.package[1], widget.name))
            else:
                self.notify(widget.note or "This widget cannot be installed from here.")
            return
        turn_on = not widget.enabled
        try:
            message = system.enable(widget.id) if turn_on else system.disable(widget.id)
        except widgets_engine.WidgetError as exc:
            self.notify(str(exc), severity="warning")
            return
        self.notify(message)
        self.load_widgets()

    # ---- profiles
    def show_profiles(self):
        self.fill("profiles", prefs.list_profiles(prefs.profiles_dir(bk.CONFIG_PATH)),
                  lambda item: (item[1]["name"], len(item[1]["apps"]), item[1]["system"].title()))

    @on(Button.Pressed, "#create")
    def create_profile(self):
        name = self.query_one("#profile-name", Input).value
        if not prefs.clean_text(name):
            self.notify("Give the profile a name first.")
            return
        cfg = dict(self.cfg)

        def save(pkgs):
            apps = [{"source": p.source, "ref": ref_of(p), "label": p.label} for p in pkgs]
            profile = prefs.make_profile(name, cfg, apps)
            prefs.save_profile(profile, prefs.profiles_dir(bk.CONFIG_PATH))
            self.show_profiles()
            self.notify(f"Saved “{profile['name']}” with {len(profile['apps'])} apps.")
        self.notify("Reading your installed apps…")
        self.in_background(lambda: bk.list_installed(True), save, "profile")

    @on(Button.Pressed, "#import")
    def import_profile(self):
        path = os.path.expanduser(self.query_one("#profile-path", Input).value.strip())
        try:
            profile = prefs.import_profile(path)
            prefs.save_profile(profile, prefs.profiles_dir(bk.CONFIG_PATH))
        except prefs.PrefsError as exc:
            self.notify(str(exc), severity="error")
            return
        self.show_profiles()
        self.notify(f"Imported “{profile['name']}”.")

    def load_profile(self, item):
        profile = item[1]

        def decided(yes):
            if not yes:
                return
            prefs.apply_profile(self.cfg, profile)
            bk.save_config(self.cfg)
            self.order = bk.source_order(self.cfg)
            self.apply_theme(self.cfg.get("theme", themes.DEFAULT_THEME))
            self.show_order()

            def offer(pkgs):
                missing, _foreign = prefs.missing_apps(profile, {(p.source, ref_of(p)) for p in pkgs})
                for entry in missing:
                    change = actions.Change(entry["source"], entry["ref"], entry["label"])
                    if all(c.key != change.key for c in self.queue):
                        self.queue.append(change)
                self.save_queue()
                self.notify(f"Settings loaded. {len(missing)} missing app(s) are in the queue for you to review.")
            self.in_background(lambda: bk.list_installed(False), offer, "profile")
        self.push_screen(Confirm(f"Load “{profile['name']}”? It replaces your settings. Missing apps are only queued."), decided)

    # ---- settings
    def show_order(self):
        box = self.query_one("#order", OptionList)
        at = box.highlighted
        box.clear_options()
        box.add_options([Option(f"{n}. {NAMES[s]}", id=s) for n, s in enumerate(self.order, 1)])
        if at is not None:
            box.highlighted = max(0, at - 1)

    @on(OptionList.OptionSelected, "#order")
    def move_up(self, event):
        order = list(self.order)
        at = order.index(event.option.id)
        if at:
            order[at - 1], order[at] = order[at], order[at - 1]
            self.cfg["hierarchy"] = order
            bk.save_config(self.cfg)
            self.order = tuple(order)
            self.show_order()

    @on(Select.Changed, "#theme")
    def theme_changed(self, event):
        if event.value != self.cfg.get("theme", themes.DEFAULT_THEME):
            self.cfg["theme"] = event.value
            bk.save_config(self.cfg)
        self.apply_theme(event.value)

    @on(Switch.Changed)
    def switched(self, event):
        self.cfg[event.switch.id[2:]] = event.value
        bk.save_config(self.cfg)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "-h" in argv or "--help" in argv:
        print(__doc__)
        return 0
    StoreTUI().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
