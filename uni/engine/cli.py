"""The engine's commands: everything a front end can do.

  uni store                                open Sunshine Store in the terminal (when it is installed)
  uni catalog refresh [--force] | status | search WORDS... | tick
  uni addons kinds | browse KIND [--search TEXT] | install KIND ID [--file N] | remove ID | list
  uni widgets [list] | enable ID | disable ID [--system NAME]
  uni news
  uni profile list | save NAME | export NAME FILE | import FILE
  uni appimage install OWNER/REPO | remove OWNER/REPO | list
  uni winapps list | remove DESKTOP-FILE        (Windows programs run with Wine)
"""

from __future__ import annotations

import argparse
import sys

from ..sunshine_anim import fancy, spin, success

NAMES = ("store", "catalog", "addons", "widgets", "news", "profile", "appimage", "winapps")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="uni")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("store")      # listed for --help; main() hands it to the store before parsing
    c = sub.add_parser("catalog").add_subparsers(dest="action", required=True)
    c.add_parser("refresh").add_argument("--force", action="store_true")
    c.add_parser("status")
    c.add_parser("tick")
    c.add_parser("search").add_argument("words", nargs="+")
    a = sub.add_parser("addons").add_subparsers(dest="action", required=True)
    a.add_parser("kinds")
    a.add_parser("list")
    b = a.add_parser("browse")
    b.add_argument("kind")
    b.add_argument("--search", default="")
    i = a.add_parser("install")
    i.add_argument("kind")
    i.add_argument("id")
    i.add_argument("--file", type=int, default=1)
    a.add_parser("remove").add_argument("id")
    w = sub.add_parser("widgets")
    w.add_argument("action", nargs="?", default="list", choices=("list", "enable", "disable"))
    w.add_argument("id", nargs="?")
    w.add_argument("--system")
    sub.add_parser("news")
    pr = sub.add_parser("profile").add_subparsers(dest="action", required=True)
    pr.add_parser("list")
    pr.add_parser("save").add_argument("name")
    e = pr.add_parser("export")
    e.add_argument("name")
    e.add_argument("file")
    pr.add_parser("import").add_argument("file")
    return p


def _widgets(args) -> int:
    from . import widgets

    if args.action == "list":
        print(f"Desktop: {widgets.LABELS[widgets.detect()]}")
        for system, items, error in widgets.listing():
            print(f"\n{system.label}  [{system.id}]\n  {system.about}")
            if error:
                print(f"  {error}")
            for item in items:
                state = "not installed" if not item.installed else {True: "on", False: "off", None: ""}[item.enabled]
                print(f"  {item.id:<42} {state:<14} {item.name}")
        return 0
    if not args.id:
        print(f"uni widgets {args.action} needs a widget id", file=sys.stderr)
        return 1
    try:
        for system, items, _error in widgets.listing():
            if (args.system in (None, system.id)) and any(x.id == args.id for x in items):
                print(system.enable(args.id) if args.action == "enable" else system.disable(args.id))
                return 0
        print(f"no widget called {args.id}", file=sys.stderr)
        return 3
    except widgets.WidgetError as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _catalog(args) -> int:
    from . import backend, index

    if args.action == "refresh" and fancy():
        said: list = []  # nothing may write while the graph moves: the messages follow it
        with spin("Refreshing the catalogue"):
            result = index.refresh(said.append, force=args.force)
        print(*said, result, sep="\n")
        try:
            success("Catalogue ready")      # draws only on a terminal; the refresh is already done and printed
        except KeyboardInterrupt:
            pass
    elif args.action in ("refresh", "tick"):
        print(index.refresh(print, force=args.force) if args.action == "refresh" else index.tick(print))
    elif args.action == "status":
        for s in index.source_status():
            print(f"{s['source']:<9} {s['state']:<12} {s['count']:>8,} records  age {s['age_hours']} h  {s['error']}")
        if not index.exists():
            print("no catalogue yet: uni catalog refresh")
    else:
        if not index.exists():
            print("no catalogue yet: uni catalog refresh", file=sys.stderr)
            return 1
        for app in list(backend.search_all(" ".join(args.words)))[:25]:
            pkg = app.pick(backend.source_order(backend.load_config()))
            print(f"{app.label[:34]:<34} {', '.join(app.sources):<30} {pkg.desc[:60]}")
    return 0


def _profile(args) -> int:
    from . import backend, prefs

    folder = prefs.profiles_dir(backend.CONFIG_PATH)
    saved = prefs.list_profiles(folder)
    if args.action == "list":
        for _path, p in saved:
            print(f"{p['name']:<30} {len(p['apps'])} apps  from {p['system']}")
        if not saved:
            print("no saved profiles")
        return 0
    if args.action == "save":
        apps = [{"source": p.source, "ref": p.app_id if p.source in ("flatpak", "appimage") else p.name, "label": p.label}
                for p in backend.list_installed(True)]
        profile = prefs.make_profile(args.name, backend.load_config(), apps)
        print(f"saved {prefs.save_profile(profile, folder)} with {len(profile['apps'])} apps")
        return 0
    if args.action == "import":
        profile = prefs.import_profile(args.file)
        prefs.save_profile(profile, folder)
        print(f"imported {profile['name']} ({len(profile['apps'])} apps); load it in the store")
        return 0
    match = next((p for _path, p in saved if p["name"].lower() == args.name.lower()), None)
    if match is None:
        print(f"no profile called {args.name}", file=sys.stderr)
        return 3
    prefs.export_profile(match, args.file)
    print(f"exported to {args.file}")
    return 0


def main(argv: list[str]) -> int:
    # appimage and winapps keep their own argument handling
    if argv[:1] == ["appimage"]:
        from . import appimage

        return appimage.main(argv[1:])
    if argv[:1] == ["winapps"]:
        from . import windows

        return windows.main(argv[1:])
    if argv[:1] == ["store"]:
        from . import browser

        return browser.main(argv[1:])
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    if args.command == "widgets":
        return _widgets(args)
    if args.command == "catalog":
        return _catalog(args)
    if args.command == "news":
        from . import news

        with spin("Reading the news"):
            items = news.latest()
        for item in items:
            print(f"{item['date']}  {item['source']:<15} {item['title']}\n            {item['url']}")
        return 0
    if args.command == "profile":
        from . import prefs

        try:
            return _profile(args)
        except prefs.PrefsError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    from . import addons

    if args.action == "kinds":
        for k in addons.available_kinds():
            print(f"{k.id:<14} {k.label}")
        return 0
    if args.action == "browse":
        if args.kind not in addons.BY_ID:
            print(f"unknown kind '{args.kind}'; see: uni addons kinds", file=sys.stderr)
            return 1
        try:
            with spin("Asking the KDE Store"):
                found, total = addons.browse(args.kind, args.search, size=20)
        except addons.AddonError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        for item in found:
            print(f"{item.id:<9} {item.name[:40]:<40} {item.author[:18]:<18} {item.downloads:>10,}")
        print(f"{total:,} in total")
        return 0
    forwarded = {"list": ["list"], "remove": ["remove", getattr(args, "id", "")],
                 "install": ["install", getattr(args, "kind", ""), getattr(args, "id", ""), str(getattr(args, "file", 1))]}
    return addons.main(forwarded[args.action])
