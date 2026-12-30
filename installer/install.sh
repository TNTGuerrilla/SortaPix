#!/usr/bin/env bash
# Installs SortaPix on Linux, for the user who runs it:
#
#     bash install.sh [--yes] [--card auto|none|cu126|cu128] [--zip FILE]
#
# --yes answers every question with its default. --zip installs a downloaded
# release instead of the newest one. Nothing here needs root, except Tesseract,
# for which it asks.
set -euo pipefail

RELEASES="https://api.github.com/repos/TNTGuerrilla/SortaPix/releases/latest"
APP="${SORTAPIX_FOLDER:-$HOME/.local/share/sortapix}"
COMMAND="$HOME/.local/bin/sortapix"
SERVICE="$HOME/.config/systemd/user/sortapix.service"
YES="" CARD="auto" ZIP="" UNPACKED=""

say() { printf '%s\n' "$*"; }
stop() { printf '\n%s\n' "$*" >&2; exit 1; }

ask() { # question, default (y or n)
    local answer hint="[Y/n]"
    [ "$2" = n ] && hint="[y/N]"
    if [ -n "$YES" ]; then
        [ "$2" = y ]
        return
    fi
    read -r -p "$1 $hint " answer </dev/tty || answer=""
    case "${answer:-$2}" in [Yy]*) return 0 ;; *) return 1 ;; esac
}

find_python() {
    local name
    for name in python3 python3.13 python3.12 python3.11; do
        if command -v "$name" >/dev/null && "$name" -I -c 'import sys, venv, ensurepip
sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 13))' 2>/dev/null; then
            command -v "$name"
            return
        fi
    done
    return 1
}

# Prints the folder with the unpacked release. The checksum comes from GitHub.
unpack() {
    "$PYTHON" -I - "$RELEASES" "$ZIP" "$1" <<'PYTHON'
import hashlib, json, sys, urllib.request, zipfile
address, file, folder = sys.argv[1:]
try:
    if not file:
        with urllib.request.urlopen(address, timeout=60) as answer:
            release = json.load(answer)
        name = f"sortapix-{release['tag_name'].removeprefix('v')}.zip"
        found = next(asset for asset in release["assets"] if asset["name"] == name)
        file, digest = folder + "/release.zip", hashlib.sha256()
        with urllib.request.urlopen(found["browser_download_url"], timeout=60) as source, open(file, "wb") as target:
            while chunk := source.read(1 << 20):
                digest.update(chunk)
                target.write(chunk)
        if found["digest"] != "sha256:" + digest.hexdigest():
            sys.exit("The download was damaged. Please try again.")
    with zipfile.ZipFile(file) as archive:
        archive.extractall(folder)
except StopIteration:
    sys.exit("The newest release has no file for this. Please try again later.")
except (OSError, KeyError, ValueError, zipfile.BadZipFile) as error:
    sys.exit(f"SortaPix could not be downloaded. {error}")
PYTHON
}

while [ $# -gt 0 ]; do
    case "$1" in
        --yes) YES=1 ;;
        --card) CARD="${2:?}"; shift ;;
        --zip) ZIP="$(realpath "${2:?}")"; shift ;;
        *) stop "Unknown option: $1" ;;
    esac
    shift
done

{ : </dev/tty; } 2>/dev/null || YES=1  # there is nobody to ask
[ "$(uname -s)" = Linux ] || stop "This installs SortaPix on Linux. For Windows, there is a setup program on the releases page."
case "$(uname -m)" in x86_64 | aarch64) ;; *) stop "SortaPix needs a 64-bit system. This one is $(uname -m)." ;; esac
PYTHON="$(find_python)" || stop "SortaPix needs Python 3.11, 3.12 or 3.13, with its venv part. On Debian, Ubuntu and Raspberry Pi OS:
    sudo apt install python3 python3-venv
If that installs an older Python, this version of the system is too old."

say "SortaPix will be installed in $APP."
say "It downloads about 0.5 GB, or 3.5 GB if you have an NVIDIA graphics card, and later about 1.6 GB of AI models."
ask "Go on?" y || exit 0

# What was chosen before is the default, so it also stays when nobody is asked.
OTHERS=no START=no OTHERS_BEFORE=y START_BEFORE=y
grep -Eqs '"OTHER_DEVICES": *false' "$APP/data/config.json" && OTHERS_BEFORE=n
ask "Let phones and computers in your home network open SortaPix?" "$OTHERS_BEFORE" && OTHERS=yes
HAS_SYSTEMD=""
if command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then
    HAS_SYSTEMD=1
    [ -f "$SERVICE" ] && ! systemctl --user is-enabled --quiet sortapix.service && START_BEFORE=n
    ask "Start SortaPix by itself when this computer starts?" "$START_BEFORE" && START=yes
fi
if ! command -v tesseract >/dev/null && command -v apt-get >/dev/null && [ -z "$YES" ] &&
        ask "Install Tesseract, which reads the text in photos? This asks for your password." y; then
    sudo apt-get install -y tesseract-ocr </dev/tty || say "Tesseract was not installed. SortaPix works without it."
fi

UNPACKED="$(mktemp -d)"
trap 'rm -rf "$UNPACKED"' EXIT
say "Getting SortaPix"
unpack "$UNPACKED" || exit 1
[ -f "$UNPACKED/SortaPix/install.py" ] || stop "This file is not a release of SortaPix that can be installed with this."

WAS_THERE=""
[ -x "$APP/.venv/bin/python" ] && WAS_THERE=1
[ -n "$HAS_SYSTEMD" ] && systemctl --user stop sortapix.service 2>/dev/null || true
mkdir -p "$APP"
cp -R "$UNPACKED/SortaPix/." "$APP/"

if ! "$PYTHON" "$APP/install.py" --card "$CARD"; then
    if [ -z "$WAS_THERE" ]; then
        # Only what was just copied, as there may be a library from before.
        "$PYTHON" "$APP/uninstall.py" --program
    fi
    stop "SortaPix was not installed."
fi
"$APP/.venv/bin/python" "$APP/main_web.py" --other-devices "$OTHERS"

mkdir -p "$(dirname "$COMMAND")"
cat >"$COMMAND" <<COMMAND
#!/usr/bin/env bash
# Made by the installer of SortaPix.
APP=$(printf %q "$APP")
COMMAND
cat >>"$COMMAND" <<'COMMAND'
export SORTAPIX_COMMAND=1
run() { exec "$APP/.venv/bin/python" "$APP/main_web.py" "$@"; }
service() { [ -f "$HOME/.config/systemd/user/sortapix.service" ] && systemctl --user "$@" sortapix.service; }
case "${1:-help}" in
    start) service start || run ;;
    stop) service stop || echo "Press Ctrl+C where SortaPix runs." ;;
    restart) service restart || echo "Press Ctrl+C where SortaPix runs, and start it again." ;;
    log) journalctl --user -u sortapix.service -n 100 --no-pager ;;
    open | link | users | erase) run "--$1" ;;
    uninstall)
        read -r -p "Uninstall SortaPix? Your photos stay. [y/N] " answer
        case "$answer" in [Yy]*) ;; *) exit 0 ;; esac
        read -r -p "Keep what SortaPix knows about them (tags, names, albums, users)? [Y/n] " answer
        # A copy, as the original goes with the rest. In a folder that only this
        # user can write to, and with -I, so that nobody else's code can run.
        python="$(readlink -f "$APP/.venv/bin/python")"
        [ -x "$python" ] || python=python3
        copy="$(mktemp -d)" || exit 1
        trap 'rm -rf "$copy"' EXIT
        cp "$APP/uninstall.py" "$copy/uninstall.py" || exit 1
        service disable --now 2>/dev/null
        rm -f "$HOME/.config/systemd/user/sortapix.service"
        systemctl --user daemon-reload 2>/dev/null
        case "$answer" in [Nn]*) "$python" -I "$copy/uninstall.py" --data --folder "$APP" ;; esac
        "$python" -I "$copy/uninstall.py" --program --folder "$APP"
        rm -f "$0"
        echo "SortaPix was uninstalled."
        [ -d "$APP" ] && echo "What was kept is in $APP."
        exit 0 ;;
    *) echo "sortapix start | stop | restart | open | link | users | erase | log | uninstall" ;;
esac
COMMAND
chmod +x "$COMMAND"

if [ -n "$HAS_SYSTEMD" ]; then
    mkdir -p "$(dirname "$SERVICE")"
    cat >"$SERVICE" <<SERVICE
[Unit]
Description=SortaPix

[Service]
Environment=SORTAPIX_COMMAND=1
ExecStart="$APP/.venv/bin/python" "$APP/main_web.py"
Restart=on-failure
NoNewPrivileges=yes

[Install]
WantedBy=default.target
SERVICE
    systemctl --user daemon-reload
    if [ "$START" = yes ]; then
        systemctl --user enable sortapix.service >/dev/null 2>&1
        # Also before someone signs in, as on a computer without a screen.
        loginctl enable-linger "$(id -un)" 2>/dev/null ||
            say "SortaPix starts when you sign in. To start it before that, run: sudo loginctl enable-linger $(id -un)"
    fi
    systemctl --user restart sortapix.service
    for _ in $(seq 60); do
        (cd "$APP" && .venv/bin/python -c 'import sys, launcher; sys.exit(not launcher.is_running())') 2>/dev/null && break
        sleep 1
    done
    say ""
    say "SortaPix is installed and runs."
    if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && [ -z "${SSH_CONNECTION:-}" ]; then
        say "To open it, run: sortapix open"
        "$COMMAND" open || true
    elif [ "$OTHERS" = yes ]; then
        "$COMMAND" link || true
    else
        say "Only this computer can open it, in a browser at http://localhost:8000"
    fi
else
    say ""
    say "SortaPix is installed. To start it, run: sortapix start"
fi
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) say "The command \"sortapix\" works after you sign in again." ;; esac
