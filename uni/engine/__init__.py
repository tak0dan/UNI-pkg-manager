"""The UNI engine: everything an app store does, without a window.

Catalogue and search (index, catalogue, sources, identity), categories, add-ons, widgets,
news, icons, profiles and settings (prefs), what to run (actions, queue) and the privileged
helper. Front ends sit on top: `uni store` is the terminal one; Sunshine Store is the graphical
one. A front end draws and asks; the engine decides and does.
"""

from __future__ import annotations

import os

# Some engine commands start Python again (`python -m uni.engine.addons`). They must find this
# same copy of uni, also when it is bundled with a front end instead of installed system-wide.
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_paths = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
if ROOT not in _paths and not ROOT.endswith("site-packages"):
    os.environ["PYTHONPATH"] = os.pathsep.join([ROOT, *_paths])
