"""Edit [sources] in config.toml without losing the user's comments."""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

from . import config

_HEADER = re.compile(r"^\[sources\]\s*(#.*)?$")


def _inline(table: dict) -> str:
    def value(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, int):
            return str(v)
        return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'

    keys = sorted(table, key=lambda k: (k != "enabled", k != "priority", k))
    return "{ " + ", ".join(f"{k} = {value(table[k])}" for k in keys) + " }"


def set_source(name: str, enabled: bool | None = None, priority: int | None = None,
               path: Path | None = None, top: bool = False) -> Path:
    """Change one [sources] entry. `top` moves it to the first line of the section."""
    path = path or config.default_config_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(config.TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    try:
        current = tomllib.loads(text).get("sources", {}).get(name)
    except tomllib.TOMLDecodeError as exc:
        raise config.ConfigError(f"cannot read {path}: {exc}") from exc

    entry = dict(config.DEFAULTS["sources"].get(name, {"enabled": False, "priority": 9}))
    entry.update(current or {})
    if enabled is not None:
        entry["enabled"] = enabled
    if priority is not None:
        entry["priority"] = priority

    lines = text.split("\n")
    start = next((i for i, line in enumerate(lines) if _HEADER.match(line)), None)
    if start is None:
        if current is not None:
            raise config.ConfigError(f"{path}: sources are not in a [sources] section; edit it by hand")
        lines += ["", "[sources]"]
        start = len(lines) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    at = next((i for i in range(start + 1, end)
               if re.match(rf"^\s*{re.escape(name)}\s*=\s*\{{", lines[i])), None)
    if at is None and current is not None:
        raise config.ConfigError(f"{path}: '{name}' is not written as one line; edit it by hand")

    comment = ""
    if at is not None:
        found = re.search(r"\}\s*(#.*)$", lines[at])
        comment = "   " + found.group(1) if found else ""
    line = f"{name:<7} = {_inline(entry)}{comment}"
    if at is not None and not top:
        lines[at] = line
    else:
        if at is not None:
            del lines[at]
        elif not top:
            # New entries go after the last entry of the section.
            at = end
            while at > start + 1 and not lines[at - 1].strip():
                at -= 1
        lines.insert(start + 1 if top else at, line)

    new = "\n".join(lines)
    tomllib.loads(new)  # never write a file uni cannot read back
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(new, encoding="utf-8")
    os.replace(tmp, path)
    return path


def set_value(section: str, key: str, value: bool, path: Path | None = None) -> Path:
    """Set a true/false setting in [section], keeping the rest of the file as it is."""
    path = path or config.default_config_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(config.TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    lines = path.read_text(encoding="utf-8").split("\n")
    word = "true" if value else "false"
    start = next((i for i, line in enumerate(lines) if line.split("#")[0].strip() == f"[{section}]"), None)
    if start is None:
        lines += ["", f"[{section}]", f"{key} = {word}"]
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
        at = next((i for i in range(start + 1, end) if re.match(rf"^\s*{re.escape(key)}\s*=", lines[i])), None)
        if at is None:
            lines.insert(start + 1, f"{key} = {word}")
        else:
            lines[at] = re.sub(r"(=\s*)(true|false)", rf"\g<1>{word}", lines[at], count=1)
    new = "\n".join(lines)
    tomllib.loads(new)
    path.write_text(new, encoding="utf-8")
    return path
