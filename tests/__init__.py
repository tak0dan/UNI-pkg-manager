"""Most tests describe the store on an Arch system. They must mean the same wherever they run (CI is
Ubuntu), so when a test does not name a system, it is an Arch one with Flatpak and Snap. Tests about
other systems pass their own description (tests/test_systems.py)."""
import os
import tempfile

from uni.engine import helper, system

# runs write undo scripts and the store probe keeps a cache: never in the developer's own home
for _name in ("XDG_STATE_HOME", "XDG_CACHE_HOME"):
    os.environ[_name] = tempfile.mkdtemp(prefix="uni-test-")

ARCH = {"ID": "arch"}
_TOOLS = ("pacman", "pacman-conf", "flatpak", "snap")


def _tools(name):
    return "/usr/bin/" + name if name in _TOOLS else None


def _pretend(real, takes_tools=True):
    def wrapper(os_release=None, *rest):
        if os_release is None:
            os_release, rest = ARCH, rest or ((_tools,) if takes_tools else ())
        return real(os_release, *rest)
    return wrapper


system.native = _pretend(system.native)
system.linux_sources = _pretend(system.linux_sources)
system.available_sources = _pretend(system.available_sources)
system.family = _pretend(system.family, takes_tools=False)
helper.system = lambda: ("pacman", False)
