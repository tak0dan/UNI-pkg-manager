#!/bin/sh
# UNI installer for Linux systems that are not based on Arch (Debian, Ubuntu, Fedora, openSUSE, Void...) and for
# Termux on Android.
#
#   curl -fsSL https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.sh | sh
#
# Running it again updates UNI. Each run detects the system's base and package managers again.
# A new version is built next to the old one and switched in only after it works, so a failed or
# interrupted installation leaves the previous one in place. An older version never replaces a newer
# one unless UNI_ALLOW_DOWNGRADE=1.
# UNI_EXTRA_PACKAGES adds Python packages to UNI's environment; UNI_ENGINE_CHECK names a front end's
# enginever.py that the new version has to satisfy.
# The next line tells the Sunshine Store installer what this script can do. Keep it.
# uni-installer-features: staged, engine-check
# UNI goes into its own Python environment under ~/.local/share/uni. Root is only used to install
# missing system packages (Python, and npm and pip for those package sources) and the small helper that asks for your password through polkit.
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
    install_system() {      # install_system "PACKAGE..."
        say "Installing missing system packages:$1"
        # "curl | sh" leaves no keyboard on standard input, so questions are answered on the terminal
        if (: </dev/tty) 2>/dev/null; then tty=/dev/tty; else tty=/dev/stdin; fi
        yes=; quiet=
        if [ -n "${UNI_YES:-}" ]; then yes=-y; quiet=--non-interactive; tty=/dev/null; fi
        case $base in
            apt)    as_root apt-get update && as_root apt-get install $yes $1 <"$tty" ;;
            dnf)    as_root dnf install $yes $1 <"$tty" ;;
            zypper) as_root zypper $quiet install $1 <"$tty" ;;
            xbps)   as_root xbps-install -S $yes $1 <"$tty" ;;
            pkg)    pkg install $yes $1 <"$tty" ;;
        esac
    }
    [ -z "$wanted" ] || install_system "$wanted"
    # openSUSE Tumbleweed ships pkexec in a package of its own; elsewhere it came with polkit above
    if [ "$base" = zypper ] && ! command -v pkexec >/dev/null 2>&1; then
        as_root zypper ${quiet:-} install pkexec <"${tty:-/dev/tty}" || true
    fi
    python=$(find_python) || die "Python 3.11 or newer with venv is needed; this distribution release may be too old"

    # npm and pip, for UNI's language sources. Asked for separately: UNI works without them, so a
    # refusal or a conflict (a Node.js from elsewhere) does not stop the installation.
    wanted=
    case $base in
        apt|dnf|zypper) npm=npm pip=python3-pip ;;
        xbps)           npm=nodejs pip=python3-pip ;;
        pkg)            npm=npm pip=python-pip ;;
        *)              npm= ;;
    esac
    if [ -n "$npm" ]; then
        command -v npm >/dev/null 2>&1 || wanted="$wanted $npm"
        "$python" -I -m pip --version >/dev/null 2>&1 || wanted="$wanted $pip"
    fi
    if [ -n "$wanted" ]; then
        install_system "$wanted" || echo "    not installed:$wanted (the npm and pip sources stay unavailable until they are)"
    fi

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

    # ---- build the new environment beside the old one; $venv is a link that is switched at the end
    say "Installing UNI into $venv"
    root=$data/uni
    mkdir -p "$root" "$bin"
    stage=$(mktemp -d "$root/v-XXXXXX")
    committed=
    previous=
    cleanup() {
        if [ -z "$committed" ]; then
            # stopped between the two renames of the switch: put the previous one back
            if [ -n "$previous" ] && [ ! -e "$venv" ] && [ ! -L "$venv" ]; then mv "$root/$previous" "$venv"; fi
            rm -rf "$stage"
        fi
    }
    trap cleanup EXIT
    trap 'exit 130' HUP INT TERM
    "$python" -m venv "$stage"
    chmod 755 "$stage"
    # The new environment starts empty: an installed Sunshine Store keeps its toolkit and its minimum.
    extras=${UNI_EXTRA_PACKAGES:-} check=${UNI_ENGINE_CHECK:-}
    store=$data/sunshine-store/app
    if [ -f "$store/app.py" ]; then
        [ "$base" = pkg ] || case " $extras " in *" PyQt6 "*) ;; *) extras="$extras PyQt6" ;; esac     # no PyQt6 on Termux
        if [ -z "$check" ] && [ -f "$store/enginever.py" ]; then check=$store/enginever.py; fi
        if [ -f "$store/tui.py" ]; then extras="$extras textual rich"; fi      # its terminal front end
    fi
    # word splitting is wanted: extras is a list of package names
    "$stage/bin/python" -m pip install --quiet --disable-pip-version-check "$source" $extras
    new=$("$stage/bin/python" -I -c 'import uni; print(uni.__version__)') || die "the new UNI does not start"
    if [ -n "$check" ]; then
        "$stage/bin/python" -I -B "$check" check "$new" || die "UNI $new is too old for this program"
    fi
    old=$("$venv/bin/python" -I -c 'import uni; print(uni.__version__)' 2>/dev/null) || old=
    if [ -n "$old" ] && [ -z "${UNI_ALLOW_DOWNGRADE:-}" ] && "$stage/bin/python" -I -c '
import re, sys
def key(v):
    n = [int(x) for x in re.match(r"[0-9]+(\.[0-9]+)*", v).group().split(".")]
    return n + [0] * (6 - len(n))
sys.exit(not key(sys.argv[1]) > key(sys.argv[2]))' "$old" "$new"; then
        say "Keeping the installed UNI $old, which is newer than $new"
    else
        if [ -L "$venv" ]; then
            previous=$(readlink "$venv")
        elif [ -e "$venv" ]; then               # an installation made before the link: keep it as the previous one
            previous=v-before-$$
            mv "$venv" "$root/$previous"
        fi
        rm -f "$venv.new"
        if ! { ln -s "${stage##*/}" "$venv.new" && mv -T "$venv.new" "$venv"; }; then
            [ -e "$venv" ] || [ -z "$previous" ] || mv "$root/$previous" "$venv"
            die "could not switch to the new version"
        fi
        committed=1
        for dir in "$root"/v-*; do              # only the new and the previous one stay
            case ${dir##*/} in "${stage##*/}"|"${previous##*/}") ;; *) rm -rf "$dir" ;; esac
        done
    fi
    ln -sf "$venv/bin/uni" "$bin/uni"
    ln -sf "$venv/bin/sunstore" "$bin/sunstore"
    [ ! -x "$venv/bin/uni-cli" ] || ln -sf "$venv/bin/uni-cli" "$bin/uni-cli"     # releases up to 0.5 have no uni-cli
    # a restrictive umask or a default ACL (or a run through sudo) must not leave files their user cannot read
    chmod -R a+rX "$venv/."

    # ---- the root helper: lets one password cover a whole queue
    engine=$("$venv/bin/python" -c 'import os, uni.engine as e; print(os.path.dirname(e.__file__))')
    # It runs as root, so its interpreter must be the system's own in /usr/bin, never one found on PATH.
    # (openSUSE can be without /usr/bin/python3.)
    root_python=
    for p in /usr/bin/python3 /usr/bin/python3.14 /usr/bin/python3.13 /usr/bin/python3.12 /usr/bin/python3.11; do
        [ -x "$p" ] && { root_python=$p; break; }
    done
    if [ -n "$root_python" ] && command -v pkexec >/dev/null 2>&1 && [ -z "${UNI_NO_HELPER:-}" ]; then
        policy=$(mktemp)
        helper=$(mktemp)
        sed "1s|.*|#!$root_python -I|" "$engine/helper.py" > "$helper"
        if [ -n "${UNI_SOURCE:-}" ]; then
            cp "$UNI_SOURCE/packaging/io.github.tak0dan.uni.packages.policy" "$policy"
        else
            "$python" -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' \
                "https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/$ref/packaging/io.github.tak0dan.uni.packages.policy" "$policy"
        fi
        # compared by Python: a small openSUSE has no cmp
        if "$python" -I -c 'import filecmp, sys; a = sys.argv[1:]; sys.exit(not all(filecmp.cmp(x, y, False) for x, y in (a[:2], a[2:])))' \
               "$helper" /usr/lib/uni/sunstore-helper "$policy" /usr/share/polkit-1/actions/io.github.tak0dan.uni.packages.policy 2>/dev/null; then
            :                                   # unchanged: no reason to ask for a password
        else
            say "Installing the privileged helper (asks for your password)"
            if as_root install -d -m755 /usr/lib/uni && as_root chmod a+rx /usr/lib/uni &&
               as_root install -Dm755 "$helper" /usr/lib/uni/sunstore-helper &&
               as_root install -Dm644 "$policy" /usr/share/polkit-1/actions/io.github.tak0dan.uni.packages.policy; then :
            else
                echo "    not installed; UNI still works and asks for the password for each command"
            fi
        fi
        rm -f "$policy" "$helper"
    fi

    say "Detecting package managers"
    "$bin/uni" scan --write
    case ":$PATH:" in *":$bin:"*) ;; *) echo "Add $bin to your PATH to use the uni and sunstore commands." ;; esac
    say "UNI is installed. Type: uni"
}

main "$@"
