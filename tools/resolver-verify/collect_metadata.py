"""Collect real, read-only metadata for every name in the draft table.

usage: python3 -I collect_metadata.py DATA_DIR TABLE_DIR OUT.json
DATA_DIR holds the downloaded public indexes (brew/, winget/index.db, nix/packages.json).
apt, dnf and zypper are asked inside throwaway containers (see containers.sh); pacman is asked
on this host (-Si only). Nothing is installed anywhere.
"""
import gzip, json, os, re, sqlite3, subprocess, sys, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

data, tabledir, outpath = sys.argv[1:4]
sys.path.append(tabledir)
from draft_table import rows  # noqa: E402

UA = "package-name-research/0.1"
out = json.load(open(outpath)) if os.path.exists(outpath) else {}
want: dict[str, set] = {}
for key, home, row, _ in rows():
    for eco, name in row.items():
        want.setdefault(eco, set()).add(name)

def get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()
    except Exception as exc:
        return None if "404" in str(exc) else f"ERR {exc}"

def put(eco, name, url="", desc="", version="", extra=None):
    out.setdefault(eco, {})[name] = {"url": url, "desc": desc, "version": version, **(extra or {})}

def save(stage):
    json.dump(out, open(outpath, "w"), indent=1, sort_keys=True)
    print("done:", stage, time.strftime("%T"), flush=True)

ONLY = set(sys.argv[4:])
for eco_name in list(want):
    if ONLY and eco_name not in ONLY:
        want[eco_name] = set()
if ONLY and "snap" in ONLY:
    want["snap"] -= {n for n, v in out.get("snap", {}).items() if v}

def miss(eco, name, why="absent"):
    out.setdefault(eco, {})[name] = None

# pacman (host, -Si only)
for n in sorted(want["pacman"]):
    p = subprocess.run(["pacman", "-Si", n], capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
    f = {}
    for line in p.stdout.splitlines():
        if ":" in line and not line[0].isspace():
            k, _, v = line.partition(":"); f.setdefault(k.strip(), v.strip())
    put("pacman", n, f.get("URL", ""), f.get("Description", ""), f.get("Version", "")) if f.get("Name") == n else miss("pacman", n)

save("pacman")
# AUR
names = sorted(want["aur"])
raw = get("https://aur.archlinux.org/rpc/v5/info?" + urllib.parse.urlencode([("arg[]", n) for n in names]))
res = {r["Name"]: r for r in json.loads(raw)["results"]}
for n in names:
    put("aur", n, res[n].get("URL") or "", res[n].get("Description") or "", res[n]["Version"]) if n in res else miss("aur", n)

save("aur")
# Flathub: the local AppStream catalogue
root = ET.parse(gzip.open("/var/lib/flatpak/appstream/flathub/x86_64/active/appstream.xml.gz")).getroot()
fh = {}
for c in root.findall("component"):
    bundle = (c.findtext("bundle") or "").split("/")
    if len(bundle) == 4 and bundle[0] == "app":
        fh[bundle[1]] = c
for n in want["flatpak"]:
    c = fh.get(n)
    if c is None:
        miss("flatpak", n)
    else:
        url = next((u.text for u in c.findall("url") if u.get("type") == "homepage"), "")
        rel = c.find("releases/release")
        put("flatpak", n, url, c.findtext("summary") or "", rel.get("version") if rel is not None else "")

save("flathub")
# Homebrew
for eco, fn, key in (("brew", "formula.json", "name"), ("cask", "cask.json", "token")):
    items = {r[key]: r for r in json.load(open(f"{data}/brew/{fn}"))}
    for n in want[eco]:
        r = items.get(n)
        if r is None:
            miss(eco, n)
        else:
            ver = r["versions"]["stable"] if eco == "brew" else r["version"]
            put(eco, n, r.get("homepage", ""), r.get("desc") or "", ver)

save("brew")
# nix
nix = json.load(open(f"{data}/nix/packages.json"))["packages"]
for n in want["nix"]:
    r = nix.get(n)
    if r is None:
        miss("nix", n)
    else:
        hp = r.get("meta", {}).get("homepage", "")
        put("nix", n, hp[0] if isinstance(hp, list) else hp, r.get("meta", {}).get("description", ""), r.get("version", ""))
del nix

save("nix")
# winget: the real source index, then the manifest for the homepage
db = sqlite3.connect(f"{data}/winget/index.db")
def path_of(i):
    parts = []
    while i:
        parent, part = db.execute("select parent, pathpart from pathparts where rowid=?", (i,)).fetchone()
        parts.append(part); i = parent
    return "/".join(reversed(parts))
def vkey(v):
    return [int(x) if x.isdigit() else 0 for x in re.split(r"[.\-+]", v)]
for n in sorted(want["winget"]):
    r = db.execute("select rowid, id from ids where lower(id)=lower(?)", (n,)).fetchone()
    if not r:
        near = [x for (x,) in db.execute("select id from ids where lower(id) like lower(?) limit 8", (n.split('.')[0] + ".%",))]
        out.setdefault("winget", {})[n] = None
        print("winget missing", n, "near:", near, file=sys.stderr); continue
    vs = db.execute("select v.version, m.pathpart from manifest m join versions v on v.rowid=m.version where m.id=?", (r[0],)).fetchall()
    ver, pp = max(vs, key=lambda x: vkey(x[0]))
    # The CDN that winget itself reads: one merged manifest per version.
    body = get("https://cdn.winget.microsoft.com/cache/" + urllib.parse.quote(path_of(pp)))
    url, desc = "", ""
    if isinstance(body, bytes):
        t = body.decode("utf-8", "replace")
        m = re.search(r"^PackageUrl:\s*(\S+)", t, re.M) or re.search(r"^PublisherUrl:\s*(\S+)", t, re.M)
        url = m.group(1).strip("'\"") if m else ""
        m = re.search(r"^ShortDescription:\s*(.+)$", t, re.M)
        desc = m.group(1) if m else ""
    put("winget", n, url, desc, ver, {"id": r[1], "manifest": isinstance(body, bytes)})

save("winget")
# scoop: official buckets
for n in sorted(want["scoop"]):
    for bucket in ("Main", "Extras", "Versions", "Java"):
        body = get(f"https://raw.githubusercontent.com/ScoopInstaller/{bucket}/master/bucket/{n}.json")
        if isinstance(body, bytes):
            j = json.loads(body)
            put("scoop", n, j.get("homepage", ""), j.get("description", ""), j.get("version", ""), {"bucket": bucket.lower()})
            break
    else:
        miss("scoop", n)

save("scoop")
# snap store (public info endpoint)
for n in sorted(want["snap"]):
    time.sleep(8)
    body = get(f"https://api.snapcraft.io/v2/snaps/info/{n}?fields=website,summary,title,publisher,links,store-url", {"Snap-Device-Series": "16"})
    if not isinstance(body, bytes):
        miss("snap", n) if body is None else print("snap", n, body, file=sys.stderr)
        continue
    s = json.loads(body)["snap"]
    links = s.get("links") or {}
    put("snap", n, s.get("website") or (links.get("website") or [""])[0], s.get("summary", ""), "",
        {"publisher": s["publisher"].get("username"), "validation": s["publisher"].get("validation"), "links": links})
    json.dump(out, open(outpath, "w"), indent=1, sort_keys=True)

save("snap")
# chocolatey community feed
for n in sorted(want["choco"]):
    q = urllib.parse.urlencode({"$filter": f"Id eq '{n}' and IsLatestVersion"}, quote_via=urllib.parse.quote)
    body = get("https://community.chocolatey.org/api/v2/Packages()?" + q)
    if not isinstance(body, bytes):
        print("choco", n, body, file=sys.stderr); continue
    ns = {"a": "http://www.w3.org/2005/Atom", "d": "http://schemas.microsoft.com/ado/2007/08/dataservices",
          "m": "http://schemas.microsoft.com/ado/2007/08/dataservices/metadata"}
    e = ET.fromstring(body).find("a:entry", ns)
    if e is None:
        miss("choco", n)
    else:
        p = e.find("m:properties", ns)
        put("choco", n, p.findtext("d:ProjectUrl", "", ns), (p.findtext("d:Description", "", ns) or "")[:100], p.findtext("d:Version", "", ns))
    time.sleep(0.3)
json.dump(out, open(outpath, "w"), indent=1, sort_keys=True)
print({k: (sum(1 for v in d.values() if v), len(d)) for k, d in out.items()})
