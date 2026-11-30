# SPDX-License-Identifier: GPL-3.0-or-later
"""Sunshine Store's category tree.

Written for this project from the freedesktop.org Desktop Menu Specification, whose category
names ("AudioVideo", "WebBrowser", "BoardGame", ...) are what packages declare in their
AppStream data. winget has no such categories, only free-form tags, so each entry also lists
the tags that mean the same thing there.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Category:
    id: str
    label: str
    emoji: str
    cats: tuple = ()      # freedesktop category names; any one is enough
    tags: tuple = ()      # winget tags; any one is enough
    color: str = ""
    subs: tuple = ()
    featured: tuple = ()  # pacman / Flatpak names shown first
    winget: tuple = ()    # winget ids shown first
    prefixes: tuple = ()  # repository package name prefixes, for things without AppStream data


def S(id, label, cats="", tags="", prefixes=""):
    return Category(id, label, "", tuple(cats.split()), tuple((tags or "").split()), prefixes=tuple(prefixes.split()))


def C(id, label, emoji, color, cats, tags, subs=(), featured="", winget="", prefixes=""):
    return Category(id, label, emoji, tuple(cats.split()), tuple(tags.split()), color, tuple(subs),
                    tuple(featured.split()), tuple(winget.split()), tuple(prefixes.split()))


CATEGORIES = (
    C("internet", "Internet", "🌐", "#2f7fd0", "Network", "browser web-browser email chat internet network", (
        S("browsers", "Web browsers", "WebBrowser", "browser web-browser"),
        S("chat", "Chat", "InstantMessaging Chat IRCClient", "chat messaging messenger"),
        S("mail", "Email", "Email", "email mail"),
        S("calls", "Calls & meetings", "VideoConference Telephony", "video-conference meeting voip"),
        S("transfer", "File transfer", "FileTransfer P2P", "download torrent ftp sync"),
        S("remote", "Remote access", "RemoteAccess", "remote-desktop remote ssh vnc"),
        S("news", "News & feeds", "News Feed", "rss news")),
      "firefox chromium thunderbird telegram-desktop discord signal-desktop qbittorrent filezilla",
      "Mozilla.Firefox Google.Chrome Brave.Brave Mozilla.Thunderbird Telegram.TelegramDesktop Discord.Discord "
      "OpenWhisperSystems.Signal qBittorrent.qBittorrent"),
    C("media", "Audio & Video", "🎬", "#a347ba", "AudioVideo Audio Video", "video audio music media player streaming", (
        S("players", "Players", "Player", "player media-player video-player music-player"),
        S("music", "Music", "Music", "music"),
        S("audio-edit", "Audio production", "Sequencer Midi Mixer", "audio-editor daw midi"),
        S("video-edit", "Video editing", "AudioVideoEditing", "video-editor video-editing"),
        S("record", "Recording", "Recorder", "recorder screen-recorder capture"),
        S("tv", "TV & streaming", "TV Tuner", "streaming iptv tv")),
      "vlc mpv spotify obs-studio audacity kdenlive strawberry handbrake",
      "VideoLAN.VLC Spotify.Spotify OBSProject.OBSStudio Audacity.Audacity KDE.Kdenlive HandBrake.HandBrake "
      "clsid2.mpc-hc"),
    C("games", "Games", "🎮", "#2f9e63", "Game", "game games gaming", (
        S("action", "Action", "ActionGame", "action"),
        S("adventure", "Adventure", "AdventureGame", "adventure"),
        S("arcade", "Arcade", "ArcadeGame", "arcade"),
        S("board", "Board & cards", "BoardGame CardGame", "board-game chess cards"),
        S("puzzle", "Puzzle & logic", "LogicGame BlocksGame", "puzzle"),
        S("rpg", "Role playing", "RolePlaying", "rpg"),
        S("shooter", "Shooters", "Shooter", "shooter fps"),
        S("sim", "Simulation", "Simulation", "simulator simulation"),
        S("sports", "Sports & racing", "SportsGame", "racing sports"),
        S("strategy", "Strategy", "StrategyGame", "strategy"),
        S("kids", "For children", "KidsGame", "kids"),
        S("emulators", "Emulators", "Emulator", "emulator emulation")),
      "steam lutris heroic-games-launcher-bin prismlauncher retroarch bottles supertuxkart 0ad",
      "Valve.Steam EpicGames.EpicGamesLauncher PrismLauncher.PrismLauncher Libretro.RetroArch "
      "HeroicGamesLauncher.HeroicGamesLauncher GOG.Galaxy"),
    C("graphics", "Graphics & Photo", "🎨", "#d1662b", "Graphics", "graphics image photo drawing design", (
        S("painting", "Painting & drawing", "2DGraphics RasterGraphics", "drawing painting image-editor"),
        S("vector", "Vector graphics", "VectorGraphics", "vector svg"),
        S("threed", "3D", "3DGraphics", "3d modeling"),
        S("photo", "Photography", "Photography", "photo photography raw"),
        S("viewers", "Viewers", "Viewer", "image-viewer viewer"),
        S("scan", "Scanning & publishing", "Scanning Publishing OCR", "scanner ocr")),
      "gimp krita inkscape blender darktable digikam gwenview",
      "GIMP.GIMP KDE.Krita Inkscape.Inkscape BlenderFoundation.Blender darktable.darktable "
      "dotPDN.PaintDotNet ShareX.ShareX"),
    C("office", "Office", "📄", "#b8912a", "Office", "office productivity document pdf notes", (
        S("writing", "Documents", "WordProcessor", "word-processor document markdown"),
        S("sheets", "Spreadsheets & slides", "Spreadsheet Presentation", "spreadsheet presentation"),
        S("finance", "Finance", "Finance", "finance accounting budget"),
        S("planning", "Calendars & projects", "Calendar ProjectManagement ContactManagement", "calendar todo project-management"),
        S("reading", "PDF & reading", "Viewer Literature", "pdf ebook reader")),
      "libreoffice-fresh onlyoffice-bin obsidian okular calibre zotero",
      "TheDocumentFoundation.LibreOffice ONLYOFFICE.DesktopEditors Obsidian.Obsidian SumatraPDF.SumatraPDF "
      "calibre.calibre DigitalScholar.Zotero Notion.Notion"),
    C("development", "Development", "💻", "#4a5fc1", "Development", "developer-tools programming development coding", (
        S("ides", "Editors & IDEs", "IDE", "ide code-editor"),
        S("vcs", "Version control", "RevisionControl", "git version-control"),
        S("debug", "Debuggers & profilers", "Debugger Profiling", "debugger profiler"),
        S("web", "Web development", "WebDevelopment", "web-development api"),
        S("data", "Databases", "Database", "database sql"),
        S("ui", "Interface design", "GUIDesigner", "ui-design")),
      "visual-studio-code-bin neovim docker git dbeaver godot",
      "Microsoft.VisualStudioCode Git.Git Neovim.Neovim Docker.DockerDesktop dbeaver.dbeaver GodotEngine.GodotEngine "
      "Python.Python.3.13 OpenJS.NodeJS"),
    C("education", "Education", "📚", "#8a6d3b", "Education", "education learning", (
        S("languages", "Languages", "Languages Translation Dictionary", "language translation dictionary"),
        S("kids", "For children", "KidsGame Amusement", "kids"),
        S("maps", "Maps & geography", "Geography Maps", "maps geography gis"),
        S("art", "Art & music", "Art Music", "music-theory")),
      "anki gcompris-qt marble stellarium",
      "Anki.Anki KDE.Marble Stellarium.Stellarium GeoGebra.Classic"),
    C("science", "Science & Engineering", "🔬", "#1f949a", "Science Engineering", "science math engineering", (
        S("math", "Mathematics", "Math NumericalAnalysis", "math mathematics"),
        S("astronomy", "Astronomy", "Astronomy", "astronomy"),
        S("physics", "Physics & chemistry", "Physics Chemistry", "physics chemistry"),
        S("life", "Biology & medicine", "Biology MedicalSoftware", "biology medical"),
        S("electronics", "Electronics & CAD", "Electronics Engineering", "electronics cad"),
        S("computing", "Computing & data", "ComputerScience DataVisualization ArtificialIntelligence Robotics",
          "data-science visualization"),
        S("earth", "Earth sciences", "Geoscience Geology", "geoscience"),
        S("radio", "Radio", "HamRadio", "ham-radio sdr")),
      "octave stellarium geogebra qalculate-gtk kicad freecad",
      "GNU.Octave KiCad.KiCad FreeCAD.FreeCAD Qalculate.Qalculate Stellarium.Stellarium"),
    C("system", "System", "🖥", "#52606d", "System", "system monitoring hardware", (
        S("monitor", "Monitors", "Monitor", "monitor monitoring system-monitor"),
        S("terminals", "Terminals", "TerminalEmulator", "terminal shell"),
        S("files", "File managers", "FileManager Filesystem FileTools", "file-manager disk"),
        S("security", "Security", "Security", "security antivirus firewall vpn"),
        S("settings", "Settings", "Settings HardwareSettings DesktopSettings", "settings tweak"),
        S("virtual", "Virtual machines", "Emulator", "virtualization virtual-machine")),
      "gparted timeshift btop konsole kitty virtualbox",
      "Microsoft.PowerToys Microsoft.WindowsTerminal CrystalDewWorld.CrystalDiskInfo Rufus.Rufus "
      "WinDirStat.WinDirStat Oracle.VirtualBox voidtools.Everything"),
    C("utilities", "Utilities", "🧰", "#68737d", "Utility", "utility tool", (
        S("editors", "Text editors", "TextEditor", "text-editor editor"),
        S("archive", "Archives", "Archiving Compression", "archive compression zip"),
        S("calc", "Calculators & clocks", "Calculator Clock", "calculator clock"),
        S("passwords", "Passwords", "Security", "password-manager password"),
        S("backup", "Backup", "Archiving", "backup")),
      "keepassxc bitwarden ark bleachbit kate flameshot",
      "7zip.7zip Notepad++.Notepad++ KeePassXCTeam.KeePassXC Bitwarden.Bitwarden Flameshot.Flameshot "
      "AutoHotkey.AutoHotkey"),
    C("accessibility", "Accessibility", "♿", "#2b8a9e", "Accessibility", "accessibility screen-reader", (),
      "orca kmag onboard", "NVAccess.NVDA"),
    C("fonts", "Fonts", "🔤", "#a0527a", "", "font fonts", (
        S("noto", "Noto", prefixes="noto-fonts"),
        S("nerd", "Nerd Fonts", prefixes="ttf-nerd otf- nerd-fonts", tags="nerd-font"),
        S("truetype", "TrueType", prefixes="ttf-"),
        S("opentype", "OpenType", prefixes="otf-")),
      "noto-fonts ttf-dejavu ttf-liberation ttf-jetbrains-mono ttf-fira-code inter-font",
      "DEVCOM.JetBrainsMonoNerdFont", "ttf- otf- noto-fonts"),
)

BY_ID = {c.id: c for c in CATEGORIES}


def get(cid: str, sub: str = "") -> Category | None:
    """A category, or one of its subcategories."""
    top = BY_ID.get(cid)
    if top is None or not sub:
        return top
    return next((s for s in top.subs if s.id == sub), None)
