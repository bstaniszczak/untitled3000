#!/usr/bin/env bash
# Build Untitled 3000 for Linux x86_64 as an AppImage.
#
#   bash packaging/build_linux.sh
#
# Run it on Ubuntu 22.04 - WSL2 "Ubuntu-22.04" with a Windows checkout under /mnt/<drive>, a
# native install, or the release workflow's ubuntu-22.04 runner (under xvfb-run): the AppImage
# runs on distributions whose glibc is at least the build machine's (22.04 = glibc 2.35), so
# never build on a newer system. Prerequisites (see docs/dev/packaging.md): uv, the GTK 3 / WebKitGTK 4.1 / GL /
# image development packages wxPython's source build needs, libfuse2 to run AppImages.
#
# Steps: uv sync into a Linux-only environment (wxPython 4.3 has no Linux wheels on PyPI: uv
# builds it from the sdist once, ~6 min, then reuses its cache) -> PyInstaller onedir ->
# bundled tools (ruff, basedpyright + Node.js, standalone Python, ripgrep, uv:
# packaging/bundle_tools.py) into _internal/tools + a glibc check of every ELF file in them ->
# AppDir (AppRun, .desktop, icon) -> appimagetool + type2 runtime (pinned versions, SHA-256
# checked, downloaded once into the tools dir) ->
# dist/:
#   untitled3000-<version>-linux-x86_64.AppImage        release copy (+ .zsync for updates)
#   Untitled3000-x86_64.AppImage                        the same file under the name users keep
#
# Environment:
#   U3K_LINUX_BUILD_DIR      work dir on a Linux file system (default ~/.cache/untitled3000-build)
#   U3K_LINUX_VENV           virtual environment (default <build dir>/venv); never the repo's
#                            .venv, which belongs to Windows when the repo lives on /mnt/<drive>
#   APPIMAGETOOL             an appimagetool to use instead of downloading the pinned one
#                            (the pinned type2 runtime is used either way)
#   U3K_APPIMAGE_UPDATE_INFO update information embedded in the AppImage (default: GitHub
#                            releases of mstaniszczak/untitled3000; empty = none)
#   U3K_SKIP_SELFTEST=1      do not run the built AppImage's --self-test (needs a display)
#   U3K_NO_TOOLS=1           leave the bundled tools out (quick test build)
#   U3K_STRICT=1             release builds (.github/workflows/release.yml): a glibc newer than
#                            2.35 or no display for the self-test is an error, not a warning
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

step() { printf '\n\033[36m==> %s\033[0m\n' "$*"; }
die() { printf '\033[31merror: %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = Linux ] || die "run this on Linux (Ubuntu 22.04, natively or in WSL)"
[ "$(uname -m)" = x86_64 ] || die "only x86_64 is supported"
export PATH="$PATH:$HOME/.local/bin:$HOME/.cargo/bin"  # uv's installer puts it there
command -v uv >/dev/null || die "uv not found (curl -LsSf https://astral.sh/uv/install.sh | sh)"

# (sed reads everything: `head -n1` could end ldd with SIGPIPE, fatal under pipefail)
GLIBC="$(ldd --version | sed -n '1s/.* \([0-9][0-9]*\.[0-9][0-9]*\)$/\1/p')"
if [ "$(printf '%s\n2.35\n' "$GLIBC" | sort -V | tail -n1)" != 2.35 ]; then
    msg="glibc $GLIBC is newer than 2.35: the AppImage will not run on Ubuntu 22.04"
    [ "${U3K_STRICT:-}" != 1 ] || die "$msg"
    echo "warning: $msg" >&2
fi

BUILD="${U3K_LINUX_BUILD_DIR:-$HOME/.cache/untitled3000-build}"
export UV_PROJECT_ENVIRONMENT="${U3K_LINUX_VENV:-$BUILD/venv}"
TOOLS="$BUILD/tools"
mkdir -p "$BUILD" "$TOOLS" "$ROOT/dist"

step "uv sync (environment: $UV_PROJECT_ENVIRONMENT)"
uv sync --locked  # the editor's Python: .python-version
PY="$UV_PROJECT_ENVIRONMENT/bin/python"
"$PY" -c "import wx, wx.stc, wx.html2; print('wxPython', wx.version())"

VERSION="$("$PY" packaging/versions.py semver)"
echo "version $VERSION"

step "PyInstaller"
rm -rf "$BUILD/pyinstaller"
"$PY" -m PyInstaller --noconfirm --clean --log-level WARN \
    --distpath "$BUILD/pyinstaller/dist" --workpath "$BUILD/pyinstaller/work" \
    packaging/untitled3000.spec
APP="$BUILD/pyinstaller/dist/untitled3000"
[ -x "$APP/untitled3000" ] || die "PyInstaller did not produce $APP/untitled3000"

if [ "${U3K_NO_TOOLS:-}" != 1 ]; then
    step "Bundled tools (ruff, basedpyright, Node.js, Python, ripgrep, uv)"
    BEFORE="$(du -sm "$APP" | cut -f1)"
    "$PY" packaging/bundle_tools.py "$APP/_internal/tools" --cache "$BUILD/tools-cache"
    echo "app folder ${BEFORE} MB -> $(du -sm "$APP" | cut -f1) MB with the tools"
    # Every program must run on the oldest supported system (glibc 2.35 = Ubuntu 22.04).
    command -v objdump >/dev/null || die "objdump not found (apt-get install binutils)"
    worst=""
    checked=0
    while IFS= read -r -d '' f; do
        [ "$(head -c 4 "$f" 2>/dev/null | od -An -tx1 | tr -d ' \n')" = 7f454c46 ] || continue
        checked=$((checked + 1))
        need="$({ objdump -T "$f" 2>/dev/null || true; } | { grep -oE 'GLIBC_[0-9]+(\.[0-9]+)+' || true; } \
            | sed 's/GLIBC_//' | sort -Vu | tail -n1)"
        [ -n "$need" ] || continue
        if [ "$(printf '%s\n2.35\n' "$need" | sort -V | tail -n1)" != 2.35 ]; then
            worst="$worst $f:$need"
        fi
    done < <(find "$APP/_internal/tools" -type f -print0)
    [ -z "$worst" ] || die "bundled programs need a newer glibc than 2.35:$worst"
    echo "glibc: all $checked bundled ELF files run with glibc <= 2.35"
fi

step "AppDir"
APPDIR="$BUILD/AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/lib" "$APPDIR/usr/share/applications" \
    "$APPDIR/usr/share/icons/hicolor/256x256/apps" "$APPDIR/usr/share/metainfo"
cp -a "$APP" "$APPDIR/usr/lib/untitled3000"
cp packaging/linux/AppRun "$APPDIR/AppRun"
chmod +x "$APPDIR/AppRun"
cp packaging/linux/untitled3000.desktop "$APPDIR/untitled3000.desktop"
cp packaging/linux/untitled3000.desktop "$APPDIR/usr/share/applications/"
ICON="src/untitled3000/data/icons/untitled3000-256.png"
cp "$ICON" "$APPDIR/untitled3000.png"
cp "$ICON" "$APPDIR/usr/share/icons/hicolor/256x256/apps/untitled3000.png"
cp "$ICON" "$APPDIR/.DirIcon"
sed "s/@VERSION@/$VERSION/; s/@DATE@/$(date +%Y-%m-%d)/" packaging/linux/untitled3000.appdata.xml \
    > "$APPDIR/usr/share/metainfo/untitled3000.appdata.xml"

step "appimagetool"
# Pinned releases, verified by SHA-256 (GitHub's asset digests, checked against a download):
# never the moving "continuous" builds. appimagetool would download the newest type2 runtime
# on every run, so the runtime is pinned too and passed with --runtime-file.
APPIMAGETOOL_VERSION=1.9.1
APPIMAGETOOL_SHA256=ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0
RUNTIME_VERSION=20251108
RUNTIME_SHA256=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d

# fetch URL FILE SHA256: download once into the tools dir; a cached copy is re-verified
fetch() {
    local url="$1" file="$2" sha="$3"
    if [ -f "$file" ] && echo "$sha  $file" | sha256sum --check --status; then
        return
    fi
    echo "downloading $url"
    curl -fL --retry 3 -o "$file.part" "$url"
    echo "$sha  $file.part" | sha256sum --check --status \
        || { rm -f "$file.part"; die "SHA-256 mismatch for $url"; }
    mv "$file.part" "$file"
}

if [ -n "${APPIMAGETOOL:-}" ]; then
    TOOL="$APPIMAGETOOL"
else
    TOOL="$TOOLS/appimagetool-$APPIMAGETOOL_VERSION-x86_64.AppImage"
    fetch "https://github.com/AppImage/appimagetool/releases/download/$APPIMAGETOOL_VERSION/appimagetool-x86_64.AppImage" \
        "$TOOL" "$APPIMAGETOOL_SHA256"
    chmod +x "$TOOL"
fi
RUNTIME="$TOOLS/runtime-$RUNTIME_VERSION-x86_64"
fetch "https://github.com/AppImage/type2-runtime/releases/download/$RUNTIME_VERSION/runtime-x86_64" \
    "$RUNTIME" "$RUNTIME_SHA256"
RELEASE_NAME="untitled3000-$VERSION-linux-x86_64.AppImage"
UPDATE_INFO="${U3K_APPIMAGE_UPDATE_INFO-gh-releases-zsync|mstaniszczak|untitled3000|latest|untitled3000-*-linux-x86_64.AppImage.zsync}"
OUT="$BUILD/out"
rm -rf "$OUT"
mkdir -p "$OUT"
args=(--no-appstream --runtime-file "$RUNTIME")
[ -n "$UPDATE_INFO" ] && args+=(-u "$UPDATE_INFO")
# FUSE is not needed to *build*: let the tool extract itself when libfuse2 is missing
if ! ldconfig -p 2>/dev/null | grep -q 'libfuse\.so\.2'; then
    export APPIMAGE_EXTRACT_AND_RUN=1
fi
(cd "$OUT" && ARCH=x86_64 VERSION="$VERSION" "$TOOL" "${args[@]}" "$APPDIR" "$RELEASE_NAME")
[ -f "$OUT/$RELEASE_NAME" ] || die "appimagetool did not produce $RELEASE_NAME"

cp "$OUT/$RELEASE_NAME" "$ROOT/dist/$RELEASE_NAME"
[ -f "$OUT/$RELEASE_NAME.zsync" ] && cp "$OUT/$RELEASE_NAME.zsync" "$ROOT/dist/"
cp "$OUT/$RELEASE_NAME" "$ROOT/dist/Untitled3000-x86_64.AppImage"
chmod +x "$ROOT/dist/$RELEASE_NAME" "$ROOT/dist/Untitled3000-x86_64.AppImage"

if [ "${U3K_SKIP_SELFTEST:-}" != 1 ]; then
    step "Self-test of the AppImage (temporary U3K_HOME)"
    if [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
        [ "${U3K_STRICT:-}" != 1 ] || die "no display for the self-test (run it under xvfb-run -a)"
        echo "no display: skipped (set U3K_SKIP_SELFTEST=1 to silence)"
    else
        HOME3K="$(mktemp -d)"
        U3K_HOME="$HOME3K" "$OUT/$RELEASE_NAME" --self-test || die "self-test failed"
        rm -rf "$HOME3K"
        if [ "${U3K_NO_TOOLS:-}" != 1 ]; then
            # once more with only the system's directories on PATH: the language servers
            # (never in /usr/bin) must come from the bundle
            HOME3K="$(mktemp -d)"
            LOG="$HOME3K.log"
            env PATH=/usr/bin:/bin U3K_HOME="$HOME3K" "$OUT/$RELEASE_NAME" --self-test | tee "$LOG" \
                || die "self-test with a minimal PATH failed"
            grep -qE 'SELFTEST lsp ok .*basedpyright running \(bundled\).*ruff running \(bundled\)' "$LOG" \
                || die "the bundled language servers were not used"
            rm -rf "$HOME3K" "$LOG"
        fi
    fi
fi

step "Done"
ls -lh "$ROOT/dist/"*linux-x86_64.AppImage* "$ROOT/dist/Untitled3000-x86_64.AppImage"
