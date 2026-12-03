"""Most tests describe the store on an Arch system. They must mean the same wherever they run (CI is
Ubuntu), so when a test does not name a system, it is an Arch one with Flatpak and Snap. Tests about
other systems pass their own description (tests/test_systems.py)."""
import os

from uni.engine import helper, system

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
os.environ["UNI_FRONT_END_LANGUAGES"] = "1"   # tests act as a current front end
system.linux_sources = _pretend(system.linux_sources)
system.available_sources = _pretend(system.available_sources)
system.family = _pretend(system.family, takes_tools=False)
helper.system = lambda: ("pacman", False)


# the history and the queue of a test run never go into the real user's state folder
import os
import atexit, os, shutil, tempfile   # noqa: E401,E402

os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="uni-test-state-")
atexit.register(shutil.rmtree, os.environ["XDG_STATE_HOME"], True)
