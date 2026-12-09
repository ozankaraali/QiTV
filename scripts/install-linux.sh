#!/usr/bin/env bash
# QiTV Linux installer
# Installs the latest QiTV release (or a local binary / dev checkout) into ~/.local
# with desktop menu integration and a `qitv` command (no root required).
#
# Usage:
#   One-line install (latest release):
#     curl -fsSL https://raw.githubusercontent.com/ozankaraali/QiTV/main/scripts/install-linux.sh | bash
#   Specific release tag:
#     curl -fsSL ... | bash -s -- --version v2.16.0
#   Local release binary:
#     ./scripts/install-linux.sh /path/to/qitv-linux
#   Development (repo checkout with .venv or venv):
#     ./scripts/install-linux.sh
#   Uninstall:
#     ./scripts/install-linux.sh --uninstall

set -euo pipefail

REPO_SLUG="ozankaraali/QiTV"
DEFAULT_RELEASE_URL="https://github.com/${REPO_SLUG}/releases/latest/download/qitv-linux"
DEFAULT_ICON_URL="https://raw.githubusercontent.com/${REPO_SLUG}/main/assets/qitv.png"

ICON_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"
DESKTOP_DIR="$HOME/.local/share/applications"
BIN_DIR="$HOME/.local/bin"

SCRIPT_PATH="${BASH_SOURCE[0]:-}"
REPO_DIR=""
if [ -n "$SCRIPT_PATH" ] && [ -f "$SCRIPT_PATH" ]; then
    SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd -P)"
    CANDIDATE_REPO="$(dirname "$SCRIPT_DIR")"
    if [ -f "$CANDIDATE_REPO/main.py" ] && [ -f "$CANDIDATE_REPO/assets/qitv.desktop" ]; then
        REPO_DIR="$CANDIDATE_REPO"
    fi
fi

ICON_SRC="${REPO_DIR:+$REPO_DIR/assets/qitv.png}"
DESKTOP_SRC="${REPO_DIR:+$REPO_DIR/assets/qitv.desktop}"

TMP_FILES=()
cleanup() {
    local f
    for f in "${TMP_FILES[@]+"${TMP_FILES[@]}"}"; do
        rm -f "$f" 2>/dev/null || true
    done
}
trap cleanup EXIT

# --- helpers ---------------------------------------------------------------
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
note() { printf '%s\n' "$*"; }

resolve_path() {
    if command -v realpath >/dev/null 2>&1; then
        realpath "$1"
    else
        local dir base
        dir="$(cd "$(dirname "$1")" && pwd -P)"
        base="$(basename "$1")"
        printf '%s/%s\n' "$dir" "$base"
    fi
}

download_file() {
    local url="$1" dest="$2" show_progress="${3:-0}"
    if command -v curl >/dev/null 2>&1; then
        if [ "$show_progress" = "1" ] && [ -t 2 ]; then
            curl -fL --progress-bar -o "$dest" "$url"
        else
            curl -fsSL -o "$dest" "$url"
        fi
    elif command -v wget >/dev/null 2>&1; then
        if [ "$show_progress" = "1" ] && [ -t 2 ]; then
            wget --show-progress -q -O "$dest" "$url"
        else
            wget -q -O "$dest" "$url"
        fi
    else
        die "Neither curl nor wget is installed. Install curl and try again."
    fi
}

check_system_for_release() {
    [ "${QITV_SKIP_CHECKS:-0}" = "1" ] && return 0

    local arch
    arch="$(uname -m)"
    if [ "$arch" != "x86_64" ]; then
        die "Prebuilt Linux releases are x86_64 only (this system is $arch). Run QiTV from source instead: https://github.com/${REPO_SLUG}#running-from-source"
    fi

    if command -v ldd >/dev/null 2>&1; then
        local ver major minor
        ver="$(ldd --version 2>&1 | head -n 1 | grep -oE '[0-9]+\.[0-9]+' | tail -n 1 || true)"
        if [ -n "$ver" ]; then
            major="${ver%%.*}"
            minor="${ver#*.}"
            if [ "$major" -lt 2 ] || { [ "$major" -eq 2 ] && [ "$minor" -lt 38 ]; }; then
                note "Warning: detected glibc $ver, but qitv-linux requires glibc 2.38 or newer."
                note "If QiTV fails to start, run from source: https://github.com/${REPO_SLUG}#running-from-source"
            fi
        fi
    fi
}

verify_elf_binary() {
    [ "${QITV_SKIP_CHECKS:-0}" = "1" ] && return 0
    local file="$1" magic
    [ -s "$file" ] || die "Downloaded file is empty."
    magic="$(od -An -tx1 -N4 "$file" 2>/dev/null | tr -d ' \n' || true)"
    if [ "$magic" != "7f454c46" ]; then
        die "Downloaded file is not a valid Linux binary (check your network or release tag)."
    fi
}

install_binary_atomic() {
    local src="$1"
    mkdir -p "$BIN_DIR"
    local staged="$BIN_DIR/.qitv-linux.$$.tmp"
    TMP_FILES+=("$staged")
    cp "$src" "$staged"
    chmod 755 "$staged"
    mv -f "$staged" "$BIN_DIR/qitv-linux"
    ln -sf "qitv-linux" "$BIN_DIR/qitv"
    note "Installed QiTV to $BIN_DIR/qitv-linux (symlinked as $BIN_DIR/qitv)"
}

install_icon() {
    mkdir -p "$ICON_DIR"
    if [ -n "$ICON_SRC" ] && [ -f "$ICON_SRC" ]; then
        cp "$ICON_SRC" "$ICON_DIR/qitv.png"
        chmod 644 "$ICON_DIR/qitv.png"
        note "Installed icon to $ICON_DIR/qitv.png"
        return 0
    fi

    local icon_url="${QITV_ICON_URL:-$DEFAULT_ICON_URL}"
    local tmp_icon="$ICON_DIR/.qitv.png.$$.tmp"
    TMP_FILES+=("$tmp_icon")
    if download_file "$icon_url" "$tmp_icon" 0 2>/dev/null && [ -s "$tmp_icon" ]; then
        chmod 644 "$tmp_icon"
        mv -f "$tmp_icon" "$ICON_DIR/qitv.png"
        note "Installed icon to $ICON_DIR/qitv.png"
    else
        rm -f "$tmp_icon" 2>/dev/null || true
        note "Note: could not fetch icon (non-fatal; QiTV will still run)."
    fi
}

# The characters the Desktop Entry spec reserves in an Exec argument: one holding any is quoted.
EXEC_RESERVED=$' \t\n"\'\\><~|&;$*?#()`'

# One argument as the Exec key wants it: in double quotes when it holds a reserved character,
# with " ` $ and \ escaped there; a % doubled (% starts a field code); then every \ doubled
# again (the string's own escape) and a line break written \n. Nothing in it is read by sed
# or the shell: a path may hold any character.
exec_arg() {
    local arg="$1" out="" c i quote=""
    for (( i = 0; i < ${#arg}; i++ )); do
        c="${arg:i:1}"
        if [[ "$EXEC_RESERVED" == *"$c"* ]]; then
            quote='"'
        fi
        case "$c" in
            '\') out+='\\\\' ;;
            '"' | '`' | '$') out+='\\'"$c" ;;
            '%') out+='%%' ;;
            $'\n') out+='\n' ;;
            $'\r') out+='\r' ;;
            *) out+="$c" ;;
        esac
    done
    printf '%s' "$quote$out$quote"
}

write_desktop_template() {
    if [ -n "$DESKTOP_SRC" ] && [ -f "$DESKTOP_SRC" ]; then
        cat "$DESKTOP_SRC"
    else
        cat <<'EOF'
[Desktop Entry]
Name=QiTV
Comment=A cross-platform IPTV and STB player client
Exec=qitv-linux %F
Icon=qitv
Terminal=false
Type=Application
Categories=AudioVideo;Video;Player;TV;
Keywords=IPTV;STB;TV;streaming;video;
StartupWMClass=qitv
EOF
    fi
}

# The desktop entry, its Exec= line starting the program and arguments given, plus %F for files.
install_desktop_entry() {
    local exec_line="" arg line
    for arg in "$@"; do
        exec_line+="${exec_line:+ }$(exec_arg "$arg")"
    done
    exec_line+=" %F"
    mkdir -p "$DESKTOP_DIR"

    local tmp_desktop="$DESKTOP_DIR/.qitv.desktop.$$.tmp"
    TMP_FILES+=("$tmp_desktop")
    while IFS= read -r line || [ -n "$line" ]; do
        if [[ "$line" == Exec=* ]]; then
            printf 'Exec=%s\n' "$exec_line"
        else
            printf '%s\n' "$line"
        fi
    done < <(write_desktop_template) > "$tmp_desktop"
    chmod 644 "$tmp_desktop"
    mv -f "$tmp_desktop" "$DESKTOP_DIR/qitv.desktop"
    note "Installed desktop entry to $DESKTOP_DIR/qitv.desktop"

    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
    fi
    if command -v kbuildsycoca6 >/dev/null 2>&1; then
        kbuildsycoca6 >/dev/null 2>&1 || true
    elif command -v kbuildsycoca5 >/dev/null 2>&1; then
        kbuildsycoca5 >/dev/null 2>&1 || true
    fi
}

print_post_install_tips() {
    note ""
    note "QiTV has been installed. Launch it from your application menu or run: qitv"
    case ":${PATH:-}:" in
        *":$BIN_DIR:"*) ;;
        *)
            note ""
            note "Tip: $BIN_DIR is not in your PATH. Add this to your ~/.bashrc or ~/.zshrc:"
            note '  export PATH="$HOME/.local/bin:$PATH"'
            ;;
    esac
}

uninstall_qitv() {
    rm -f "$BIN_DIR/qitv-linux"
    if [ -L "$BIN_DIR/qitv" ]; then
        rm -f "$BIN_DIR/qitv"
    fi
    rm -f "$DESKTOP_DIR/qitv.desktop"
    rm -f "$DESKTOP_DIR/qitv-open.desktop"
    rm -f "$ICON_DIR/qitv.png"
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
    fi
    if command -v kbuildsycoca6 >/dev/null 2>&1; then
        kbuildsycoca6 >/dev/null 2>&1 || true
    elif command -v kbuildsycoca5 >/dev/null 2>&1; then
        kbuildsycoca5 >/dev/null 2>&1 || true
    fi
    note "Removed QiTV from $BIN_DIR and your application menu."
    note "Your settings in ~/.config/qitv were kept."
}

install_from_release() {
    local version="${1:-}" url
    check_system_for_release
    if [ -n "${QITV_RELEASE_URL:-}" ]; then
        url="$QITV_RELEASE_URL"
    elif [ -n "$version" ]; then
        case "$version" in
            v*) ;;
            *) version="v$version" ;;
        esac
        url="https://github.com/${REPO_SLUG}/releases/download/${version}/qitv-linux"
    else
        url="$DEFAULT_RELEASE_URL"
    fi

    mkdir -p "$BIN_DIR"
    local tmp_bin="$BIN_DIR/.qitv-linux.download.$$.tmp"
    TMP_FILES+=("$tmp_bin")
    note "Downloading QiTV from $url ..."
    download_file "$url" "$tmp_bin" 1
    verify_elf_binary "$tmp_bin"
    chmod 755 "$tmp_bin"
    mv -f "$tmp_bin" "$BIN_DIR/qitv-linux"
    ln -sf "qitv-linux" "$BIN_DIR/qitv"
    note "Installed QiTV to $BIN_DIR/qitv-linux (symlinked as $BIN_DIR/qitv)"

    install_icon
    install_desktop_entry "$BIN_DIR/qitv-linux"
    print_post_install_tips
}

usage() {
    cat <<'EOF'
Usage: install-linux.sh [OPTIONS | /path/to/qitv-linux]

  (no arguments, piped from curl)  Download and install the latest QiTV release
  --latest                         Download and install the latest QiTV release
  --version <tag>                  Download and install a specific release (e.g. v2.16.0)
  /path/to/qitv-linux              Install a local release binary
  (no arguments, inside repo)      Install desktop entry for the local dev checkout
  --uninstall                      Remove QiTV from ~/.local (keeps ~/.config/qitv)
  -h, --help                       Show this help
EOF
}

# --- main ------------------------------------------------------------------
MODE=""
VERSION=""
LOCAL_BINARY=""

while [ $# -gt 0 ]; do
    case "$1" in
        --latest)
            MODE="remote"
            shift
            ;;
        --version)
            [ $# -ge 2 ] || die "--version requires a release tag (e.g. --version v2.16.0)"
            MODE="remote"
            VERSION="$2"
            shift 2
            ;;
        --uninstall)
            MODE="uninstall"
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        -*)
            die "Unknown option: $1 (try --help)"
            ;;
        *)
            [ -z "$LOCAL_BINARY" ] || die "Unexpected extra argument: $1"
            MODE="local"
            LOCAL_BINARY="$1"
            shift
            ;;
    esac
done

if [ -z "$MODE" ]; then
    if [ -n "$REPO_DIR" ]; then
        MODE="dev"
    else
        MODE="remote"
    fi
fi

case "$MODE" in
    uninstall)
        uninstall_qitv
        ;;
    remote)
        install_from_release "$VERSION"
        ;;
    local)
        BINARY="$(resolve_path "$LOCAL_BINARY")"
        [ -f "$BINARY" ] || die "File not found: $LOCAL_BINARY"
        install_binary_atomic "$BINARY"
        install_icon
        install_desktop_entry "$BIN_DIR/qitv-linux"
        print_post_install_tips
        ;;
    dev)
        VENV_PYTHON=""
        if [ -f "$REPO_DIR/venv/bin/python" ]; then
            VENV_PYTHON="$REPO_DIR/venv/bin/python"
        elif [ -f "$REPO_DIR/.venv/bin/python" ]; then
            VENV_PYTHON="$REPO_DIR/.venv/bin/python"
        fi
        MAIN_PY="$REPO_DIR/main.py"
        [ -n "$VENV_PYTHON" ] || die "Virtual environment not found at $REPO_DIR/.venv or $REPO_DIR/venv. Run: uv sync (or python3 -m venv venv && pip install -r requirements.txt)"
        [ -f "$MAIN_PY" ] || die "main.py not found at $REPO_DIR"
        install_icon
        install_desktop_entry "$VENV_PYTHON" "$MAIN_PY"
        print_post_install_tips
        ;;
esac
