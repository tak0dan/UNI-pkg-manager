"""Parse read-only metadata dumps from throwaway containers (apt, dnf, zypper). Standard library only."""
import re


def _lines(path):
    try:
        with open(path, errors="replace") as f:
            return f.read().splitlines()
    except OSError:
        return []


def _blocks(path, ident, fields):
    out, name = {}, None
    for line in _lines(path):
        if line.startswith("@@ "):
            name = line[3:].strip()
            out[name] = None
            continue
        if name is None:
            continue
        key, sep, val = line.partition(":")
        key, val = key.strip(), val.strip()
        if not sep:
            continue
        if key.endswith("-md5"):
            continue
        if key == ident and val == name:
            out[name] = {"version": "", "url": "", "desc": ""}
        elif out[name] is not None:
            for prefix, field in fields:
                if key.startswith(prefix):
                    out[name][field] = val
                    break
    return out


def load_apt(path):
    return _blocks(path, "Package", (("Version", "version"), ("Homepage", "url"), ("Description", "desc")))


def load_zypper(path):
    return _blocks(path, "Name", (("Version", "version"), ("Upstream URL", "url"), ("Summary", "desc")))


def load_dnf(path):
    out = {}
    for line in _lines(path):
        parts = line.replace("\\t", "\t").split("\t")
        if len(parts) >= 4 and parts[0] and parts[0] not in out:
            out[parts[0]] = {"version": parts[1], "url": parts[2], "desc": parts[3]}
    return out


def homepage_matches(url, homes):
    u = re.sub(r"^https?://", "", (url or "").lower())
    u = re.sub(r"^www\.", "", u)
    return bool(u) and any(h.lower() in u for h in homes)
