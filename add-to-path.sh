#!/bin/sh
# ============================================================================
#  MultiAgent - put the "multiagent" command on your PATH (Linux, macOS, WSL).
#    ./add-to-path.sh            link bin/multiagent into ~/.local/bin; add that folder to your PATH if it is missing
#    ./add-to-path.sh remove     undo both
#  Options:  -y  answer yes to every question        -q  no questions (nothing is installed; the commands are printed)
#  Only files in your home folder are changed, and a startup file is copied to ~/.config/multiagent/backups first.
#  If this Python lacks the packages MultiAgent needs, it offers to put them in a private environment
#  (~/.local/share/multiagent/venv) - this works on systems where pip refuses to touch the system Python.
#  Open a NEW terminal afterwards.
# ============================================================================
set -u

say() { printf '%s\n' "$*"; }
die() { printf '%s\n' "$*" >&2; exit 1; }

# This script's real folder (it may be started through a link).
self=$0
while [ -h "$self" ]; do
    dir=$(cd "$(dirname "$self")" && pwd -P)
    link=$(readlink "$self")
    case $link in
        /*) self=$link ;;
        *) self=$dir/$link ;;
    esac
done
ROOT=$(cd "$(dirname "$self")" 2>/dev/null && pwd -P)
if [ -z "$ROOT" ] || [ ! -f "$ROOT/multiagent/__main__.py" ] || [ ! -f "$ROOT/bin/multiagent" ]; then
    die "MultiAgent's files were not found next to this script.
Extract the whole zip first, then run add-to-path.sh from the extracted folder."
fi
[ -n "${HOME:-}" ] && [ -d "$HOME" ] || die "Your HOME folder is not set, so there is nowhere to put the command."

ACTION=add
ASK=ask
for arg in "$@"; do
    case $arg in
        remove | --remove) ACTION=remove ;;
        -y | --yes) ASK=yes ;;
        -q | --quiet | /q) ASK=no ;;
        -h | --help) sed -n '2,11p' "$self" | sed 's/^# \{0,2\}//'; exit 0 ;;
        *) die "Unknown option: $arg  (try --help)" ;;
    esac
done

BIN_DIR=$HOME/.local/bin
LINK=$BIN_DIR/multiagent
CONF=${MULTIAGENT_HOME:-${XDG_CONFIG_HOME:-$HOME/.config}/multiagent}
VENV=${XDG_DATA_HOME:-$HOME/.local/share}/multiagent/venv
MARK_BEGIN='# >>> MultiAgent >>>'
MARK_END='# <<< MultiAgent <<<'
FISH_CONF=${XDG_CONFIG_HOME:-$HOME/.config}/fish/conf.d/multiagent.fish

confirm() {       # confirm "question": 0 = yes
    case $ASK in
        yes) return 0 ;;
        no) return 1 ;;
    esac
    [ -t 0 ] || return 1
    printf '%s [Y/n] ' "$1"
    read -r answer || return 1
    case $answer in
        '' | y | Y | yes | YES | Yes) return 0 ;;
        *) return 1 ;;
    esac
}

backup() {        # backup FILE: keep a copy before MultiAgent changes a startup file
    [ -f "$1" ] || return 0
    mkdir -p "$CONF/backups" 2>/dev/null || return 0
    name=$(basename "$1").$(date +%Y%m%d-%H%M%S)
    if cp -p "$1" "$CONF/backups/$name" 2>/dev/null; then
        say "(Your $(basename "$1") was copied to $CONF/backups/$name first.)"
    fi
}

is_ours() {       # is this link target a MultiAgent launcher (or one that was, before its folder was deleted)?
    case $1 in
        */bin/multiagent)
            top=${1%/bin/multiagent}
            [ -f "$top/multiagent/__main__.py" ] || [ ! -e "$1" ]
            ;;
        *) return 1 ;;
    esac
}

on_path() { case ":$PATH:" in *":$BIN_DIR:"*) return 0 ;; esac; return 1; }

# ------------------------------------------------------------------------------------------------- remove ---
strip_block() {   # strip_block FILE: take MultiAgent's lines out; 0 if there were any
    [ -f "$1" ] || return 1
    grep -q "^$MARK_BEGIN\$" "$1" 2>/dev/null || return 1
    backup "$1"
    tmp=$(mktemp "${TMPDIR:-/tmp}/multiagent.XXXXXX") || return 1
    if sed "/^$MARK_BEGIN\$/,/^$MARK_END\$/d" "$1" >"$tmp"; then
        cat "$tmp" >"$1"       # not mv: keeps the file's permissions, and a dotfile that is a link stays a link
    fi
    rm -f "$tmp"
    return 0
}

do_remove() {
    found=0
    if [ -h "$LINK" ] && is_ours "$(readlink "$LINK")"; then
        rm -f "$LINK" && say "Removed $LINK" && found=1
    fi
    for rc in "$HOME/.bashrc" "${ZDOTDIR:-$HOME}/.zshrc" "$HOME/.profile"; do
        if strip_block "$rc"; then
            say "Took MultiAgent's lines out of $rc"
            found=1
        fi
    done
    if [ -f "$FISH_CONF" ] && grep -q "MultiAgent" "$FISH_CONF" 2>/dev/null; then
        rm -f "$FISH_CONF" && say "Removed $FISH_CONF" && found=1
    fi
    [ "$found" = 1 ] || say "Nothing to remove: MultiAgent was not set up by this script."
    say "Kept: your settings and API keys ($CONF)"
    [ -d "$VENV" ] && say "Kept: the private Python environment ($VENV) - delete that folder yourself if you want it gone."
    say "Open a new terminal for this to take effect."
}

# ---------------------------------------------------------------------------------------------------- add ---
link_launcher() {
    if [ ! -x "$ROOT/bin/multiagent" ]; then
        chmod +x "$ROOT/bin/multiagent" 2>/dev/null || die "bin/multiagent is not executable and chmod failed. Run: chmod +x \"$ROOT/bin/multiagent\""
    fi
    mkdir -p "$BIN_DIR" || die "Could not create $BIN_DIR"
    if [ -h "$LINK" ]; then
        old=$(readlink "$LINK")
        is_ours "$old" || die "$LINK already exists and points to $old, which is not MultiAgent.
Move it away and run this again."
        if [ "$old" = "$ROOT/bin/multiagent" ]; then
            say "Already linked: $LINK"
            return 0
        fi
        say "Replacing the link to another MultiAgent copy: $old"
    elif [ -e "$LINK" ]; then
        die "$LINK already exists and is not a link made by MultiAgent.
Move it away and run this again."
    fi
    ln -sfn "$ROOT/bin/multiagent" "$LINK" || die "Could not create the link $LINK"
    say "Linked $LINK -> $ROOT/bin/multiagent"
}

NEW_TERMINAL=0
path_setup() {
    if on_path; then
        say "$BIN_DIR is already on your PATH."
        return 0
    fi
    case $(basename "${SHELL:-sh}") in
        fish)
            if [ -f "$FISH_CONF" ]; then
                say "Already set up for fish: $FISH_CONF"
            else
                mkdir -p "$(dirname "$FISH_CONF")" || die "Could not create $(dirname "$FISH_CONF")"
                # shellcheck disable=SC2016  # the $ signs are meant to be written literally into the startup file
                printf '%s\n' "$MARK_BEGIN" 'contains $HOME/.local/bin $PATH; or set -gx PATH $HOME/.local/bin $PATH' "$MARK_END" >"$FISH_CONF"
                say "Added $BIN_DIR to your PATH for fish ($FISH_CONF)"
            fi
            NEW_TERMINAL=1
            return 0
            ;;
        zsh) rc=${ZDOTDIR:-$HOME}/.zshrc ;;
        bash) rc=$HOME/.bashrc ;;
        *) rc=$HOME/.profile ;;
    esac
    if grep -q "^$MARK_BEGIN\$" "$rc" 2>/dev/null; then
        say "Already set up in $rc (open a new terminal)."
    else
        backup "$rc"
        {
            printf '\n%s\n' "$MARK_BEGIN"
            # shellcheck disable=SC2016  # written literally: the startup file expands it, not this script
            printf '%s\n' 'case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac'
            printf '%s\n' "$MARK_END"
        } >>"$rc" || die "Could not write to $rc"
        say "Added $BIN_DIR to your PATH in $rc"
    fi
    NEW_TERMINAL=1
    RC_FILE=$rc
}
RC_FILE=

usable() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; }

ready() {         # does this Python have every package MultiAgent uses (and a new enough Textual)?
    PYTHONPATH=$ROOT "$1" -c '
import importlib.util as u, sys
from multiagent import checks
sys.exit(1 if checks.textual_too_old() or any(u.find_spec(m) is None for m in ("requests", "rich", "textual", "PIL")) else 0)
' >/dev/null 2>&1
}

PACKAGES_FAILED=0
packages() {
    if [ -x "$VENV/bin/python" ] && ready "$VENV/bin/python"; then
        say "Python packages: ready (private environment $VENV)"
        return 0
    fi
    py=
    for c in python3 python; do
        if command -v "$c" >/dev/null 2>&1 && usable "$c"; then
            py=$c
            break
        fi
    done
    if [ -z "$py" ]; then
        say ""
        say "Python 3.9 or newer was not found. Install it first, for example:"
        say "    Debian / Ubuntu:  sudo apt install python3 python3-venv"
        say "    Fedora:           sudo dnf install python3"
        say "    Arch:             sudo pacman -S python"
        PACKAGES_FAILED=1
        return 1
    fi
    if ready "$py"; then
        say "Python packages: ready ($py)"
        return 0
    fi
    say ""
    say "$py ($(command -v "$py")) does not have every package MultiAgent needs (requests, rich, textual, pillow)."
    manual="    $py -m venv \"$VENV\" && \"$VENV/bin/python\" -m pip install -r \"$ROOT/requirements.txt\""
    if ! confirm "Create a private Python environment in $VENV and install them there?"; then
        say "Skipped. Install them later with:"
        say "$manual"
        return 0
    fi
    if [ -e "$VENV/bin/python" ] && ! "$VENV/bin/python" -c pass >/dev/null 2>&1; then
        clear=--clear         # a leftover environment whose Python is gone (the system Python was upgraded)
    else
        clear=
    fi
    if [ ! -x "$VENV/bin/python" ] || [ -n "$clear" ]; then
        mkdir -p "$(dirname "$VENV")" || { PACKAGES_FAILED=1; return 1; }
        if ! "$py" -m venv ${clear:+"$clear"} "$VENV"; then
            say "Could not create the environment. On Debian / Ubuntu the venv module is a separate package:"
            say "    sudo apt install python3-venv"
            say "then run this script again. (Or install the packages yourself:  $py -m pip install --user -r \"$ROOT/requirements.txt\")"
            PACKAGES_FAILED=1
            return 1
        fi
    fi
    say "Installing the packages (this needs an internet connection) ..."
    if "$VENV/bin/python" -m pip install --disable-pip-version-check -r "$ROOT/requirements.txt"; then
        say "Packages installed in $VENV - the multiagent command uses this environment automatically."
    else
        say "pip did not finish. Run it yourself to see the error:"
        say "    \"$VENV/bin/python\" -m pip install -r \"$ROOT/requirements.txt\""
        PACKAGES_FAILED=1
        return 1
    fi
}

if [ "$ACTION" = remove ]; then
    do_remove
    exit 0
fi

link_launcher
path_setup
packages
say ""
if [ "$NEW_TERMINAL" = 1 ]; then
    say "Open a NEW terminal window (windows that are already open keep the old PATH)${RC_FILE:+, or run:  . \"$RC_FILE\"}"
    say "and type:"
else
    say "Type:"
fi
say "    multiagent"
say "or, to work in a project folder:  multiagent -w ~/path/to/project"
[ "$PACKAGES_FAILED" = 0 ]
# Updated 2026-10-28
