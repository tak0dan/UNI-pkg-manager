#!/bin/sh
# UNI installer for Linux systems that are not based on Arch (Debian, Ubuntu, Fedora, openSUSE, Void...) and for
# Termux on Android.
#
#   curl -fsSL https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.sh | sh
#
# Running it again updates UNI. Each run detects the system's base and package managers again.
# UNI goes into its own Python environment under ~/.local/share/uni. Root is only used to install
# missing system packages and the small helper that asks for your password through polkit.
# The newest release is installed. Set UNI_REF to install another branch or tag, UNI_SOURCE to install from a folder.
# UNI_YES=1 answers yes to the package manager, for installations nobody is watching.

main() {
    set -eu
    ref=${UNI_REF:-}                  # empty: the newest release, found once Python is there
    source=${UNI_SOURCE:-}
    data=${XDG_DATA_HOME:-$HOME/.local/share}
    venv=$data/uni/venv
    bin=$HOME/.local/bin

    say() { printf '==> %s\n' "$*"; }
    die() { printf 'error: %s\n' "$*" >&2; exit 1; }
    as_root() { if [ "$(id -u)" = 0 ]; then "$@"; else command -v sudo >/dev/null 2>&1 || die "sudo is needed for: $*"; sudo "$@"; fi; }

    # ---- the base decides which manager is native (Debian's "pacman" command is a game)
    ids=$( . "${OS_RELEASE:-/etc/os-release}" 2>/dev/null && printf '%s %s' "${ID:-}" "${ID_LIKE:-}" ) || ids=
    base=
    for id in $ids; do
        case $id in
            arch) base=pacman ;;
            debian|ubuntu) base=apt ;;
            fedora|rhel|centos) base=dnf ;;
            suse|sles|opensuse*) base=zypper ;;
            void) base=xbps ;;
        esac
        [ -n "$base" ] && break
    done
    # Termux has no os-release; its programs live in $PREFIX and are never installed as root
    case ${ids:-}:${PREFIX:-} in
        :*com.termux*) base=pkg; bin=$PREFIX/bin ;;
    esac
    if [ "$base" = pacman ] && [ -z "${UNI_FORCE:-}" ]; then
        die "this is an Arch-based system: install from the AUR instead (paru -S sunshine-store)"
    fi
    if [ -z "$base" ]; then
        for tool in apt-get dnf zypper xbps-install; do
            command -v $tool >/dev/null 2>&1 && { base=${tool%-get}; base=${base%-install}; break; }
        done
    fi
    say "System base: ${base:-unknown}"

    find_python() {
        for p in python3 python3.14 python3.13 python3.12 python3.11; do
            if command -v "$p" >/dev/null 2>&1 &&
               "$p" -c 'import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
                command -v "$p"; return 0
            fi
        done
        return 1
    }

    # ---- only what is missing is installed; the package manager shows it and asks
    wanted=
    need() { command -v "$1" >/dev/null 2>&1 || wanted="$wanted $2"; }
    case $base in
        apt)    find_python >/dev/null || wanted="python3 python3-venv python3-pip"
                need bsdtar libarchive-tools; need pkexec pkexec ;;
        dnf)    find_python >/dev/null || wanted="python3 python3-pip"
                need bsdtar bsdtar; need pkexec polkit ;;
        zypper) find_python >/dev/null || wanted="python311 python311-pip"
                need bsdtar bsdtar; need pkexec polkit ;;
        xbps)   find_python >/dev/null || wanted="python3 python3-pip"
                need bsdtar bsdtar; need pkexec polkit ;;
        pkg)    find_python >/dev/null || wanted="python"
                need bsdtar bsdtar ;;
    esac
    if [ -n "$wanted" ]; then
        say "Installing missing system packages:$wanted"
        # "curl | sh" leaves no keyboard on standard input, so questions are answered on the terminal
        if (: </dev/tty) 2>/dev/null; then tty=/dev/tty; else tty=/dev/stdin; fi
        yes=; quiet=
        if [ -n "${UNI_YES:-}" ]; then yes=-y; quiet=--non-interactive; tty=/dev/null; fi
        case $base in
            apt)    as_root apt-get update; as_root apt-get install $yes $wanted <"$tty" ;;
            dnf)    as_root dnf install $yes $wanted <"$tty" ;;
            zypper) as_root zypper $quiet install $wanted <"$tty" ;;
            xbps)   as_root xbps-install -S $yes $wanted <"$tty" ;;
            pkg)    pkg install $yes $wanted <"$tty" ;;
        esac
    fi
    # openSUSE Tumbleweed ships pkexec in a package of its own; elsewhere it came with polkit above
    if [ "$base" = zypper ] && ! command -v pkexec >/dev/null 2>&1; then
        as_root zypper ${quiet:-} install pkexec <"${tty:-/dev/tty}" || true
    fi
    python=$(find_python) || die "Python 3.11 or newer with venv is needed; this distribution release may be too old"

    if [ -z "$source" ]; then
        if [ -z "$ref" ]; then          # git's own listing of tags; plain version tags only, no version is written here
            ref=$("$python" -I -c '
import re, urllib.request
data = urllib.request.urlopen("https://github.com/tak0dan/UNI-pkg-manager.git/info/refs?service=git-upload-pack", timeout=30).read()
names = [t.decode("ascii", "replace") for t in re.findall(rb"refs/tags/([^\s\x00^]+)", data)]
good = [n for n in names if re.fullmatch(r"v?[0-9]+(\.[0-9]+)+", n)]
print(max(good, key=lambda n: [int(x) for x in n.lstrip("v").split(".")]))') ||
                die "the newest UNI release could not be found out; set UNI_REF to a release tag (for example UNI_REF=main)"
        fi
        source=https://github.com/tak0dan/UNI-pkg-manager/archive/$ref.tar.gz
    fi

    say "Installing UNI into $venv"
    [ -x "$venv/bin/python" ] || "$python" -m venv "$venv"
    "$venv/bin/python" -m pip install --quiet --disable-pip-version-check --upgrade --force-reinstall "$source"
    mkdir -p "$bin"
    ln -sf "$venv/bin/uni" "$bin/uni"
    ln -sf "$venv/bin/sunstore" "$bin/sunstore"
    [ ! -x "$venv/bin/uni-cli" ] || ln -sf "$venv/bin/uni-cli" "$bin/uni-cli"     # releases up to 0.5 have no uni-cli
    # a restrictive umask or a default ACL (or a run through sudo) must not leave files their user cannot read
    chmod -R a+rX "$venv"

    # ---- the root helper: lets one password cover a whole queue
    engine=$("$venv/bin/python" -c 'import os, uni.engine as e; print(os.path.dirname(e.__file__))')
    # It runs as root, so its interpreter must be the system's own in /usr/bin, never one found on PATH.
    # (openSUSE can be without /usr/bin/python3.)
    root_python=
    for p in /usr/bin/python3 /usr/bin/python3.14 /usr/bin/python3.13 /usr/bin/python3.12 /usr/bin/python3.11; do
        [ -x "$p" ] && { root_python=$p; break; }
    done
    if [ -n "$root_python" ] && command -v pkexec >/dev/null 2>&1 && [ -z "${UNI_NO_HELPER:-}" ]; then
        say "Installing the privileged helper (asks for your password)"
        policy=$(mktemp)
        helper=$(mktemp)
        sed "1s|.*|#!$root_python -I|" "$engine/helper.py" > "$helper"
        if [ -n "${UNI_SOURCE:-}" ]; then
            cp "$UNI_SOURCE/packaging/io.github.tak0dan.uni.packages.policy" "$policy"
        else
            "$python" -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' \
                "https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/$ref/packaging/io.github.tak0dan.uni.packages.policy" "$policy"
        fi
        if as_root install -d -m755 /usr/lib/uni && as_root chmod a+rx /usr/lib/uni &&
           as_root install -Dm755 "$helper" /usr/lib/uni/sunstore-helper &&
           as_root install -Dm644 "$policy" /usr/share/polkit-1/actions/io.github.tak0dan.uni.packages.policy; then :
        else
            echo "    not installed; UNI still works and asks for the password for each command"
        fi
        rm -f "$policy" "$helper"
    fi

    say "Detecting package managers"
    "$bin/uni" scan --write
    case ":$PATH:" in *":$bin:"*) ;; *) echo "Add $bin to your PATH to use the uni and sunstore commands." ;; esac
    say "UNI is installed. Type: uni"
}

main "$@"
