"""Compare the draft table with the collected metadata: missing names and unexpected homepages."""
import json, re, sys
sys.path.append(sys.argv[2])
from draft_table import rows
meta = json.load(open(sys.argv[1]))
import os
ctr = os.path.join(os.path.dirname(sys.argv[1]), "ctr")
def load_apt(fn):
    out, name = {}, None
    for line in open(fn, errors="replace"):
        if line.startswith("@@ "):
            name = line[3:].strip(); out[name] = None
        elif name:
            k, _, v = line.partition(":")
            if k == "Package" and v.strip() == name: out[name] = out[name] or {"url": "", "desc": "", "version": ""}
            elif out[name] is not None:
                if k == "Homepage": out[name]["url"] = v.strip()
                elif k.startswith("Description"): out[name]["desc"] = v.strip()
                elif k == "Version": out[name]["version"] = v.strip()
    return out
for tag, fn in (("apt", "apt_debian_trixie.txt"), ("apt@ubuntu", "apt_ubuntu_24_04.txt")):
    if os.path.exists(f"{ctr}/{fn}"): meta[tag] = load_apt(f"{ctr}/{fn}")
if os.path.exists(f"{ctr}/dnf.txt"):
    meta["dnf"] = {}
    for line in open(f"{ctr}/dnf.txt"):
        p = line.rstrip("\n").replace("\\t", "\t").split("\t")
        if len(p) >= 4: meta["dnf"][p[0]] = {"version": p[1], "url": p[2], "desc": p[3]}
if os.path.exists(f"{ctr}/zypper.txt") and os.path.getsize(f"{ctr}/zypper.txt"):
    out, name = {}, None
    for line in open(f"{ctr}/zypper.txt", errors="replace"):
        if line.startswith("@@ "): name = line[3:].strip(); out[name] = None; continue
        k, _, v = line.partition(":"); k, v = k.strip(), v.strip()
        if k == "Name" and v == name: out[name] = {"url": "", "desc": "", "version": ""}
        elif name and out[name] is not None:
            out[name][{"Upstream URL": "url", "Summary": "desc", "Version": "version"}.get(k, "x")] = v
    meta["zypper"] = out

def matches(url, homes):
    u = re.sub(r"^[a-z]+://(www\.)?", "", (url or "").lower())
    return any(h.lower() in u for h in homes)

report = {"missing": [], "other_home": [], "ok": 0, "unchecked": []}
for key, homes, row, _ in rows():
    for eco, name in row.items():
        for tag in ([eco] + (["apt@ubuntu"] if eco == "apt" else [])):
            if tag not in meta or name not in meta[tag] and not (eco in ("dnf", "zypper") and tag in meta):
                report["unchecked"].append((key, tag, name)); continue
            info = meta[tag].get(name)
            if info is None:
                report["missing"].append((key, tag, name))
            elif matches(info["url"], homes):
                report["ok"] += 1
            else:
                report["other_home"].append((key, tag, name, info["url"], info["desc"][:70]))
if __name__ == "__main__":
    print("homepage matches:", report["ok"])
    for k in ("missing", "other_home", "unchecked"):
        print(f"== {k}: {len(report[k])}")
        for r in report[k]:
            if k != "unchecked" or r[1] not in ("snap", "choco", "zypper"): print("  ", *r)
