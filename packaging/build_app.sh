#!/bin/zsh
# Build Javi.app — a native macOS bundle around the Python app.
#
# Why a launcher bundle instead of py2app/PyInstaller: freezing torch + transformers
# produces a 2-4 GB app. This bundle stays ~100 KB: it carries the Python source and
# bootstraps a uv-managed virtualenv under ~/Library/Application Support on first launch.
#
# What the bundle buys you (the reason to do this at all):
#   * double-click launch, no terminal
#   * its own TCC identity — Screen Recording / Accessibility are granted to
#     "Javi", not to whatever terminal happened to start it
#   * LSUIElement: a floating helper, no Dock icon, never steals focus
#
# Usage:  ./packaging/build_app.sh          -> builds ./Javi.app
#         (to package the result for other people: ./packaging/release.sh)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/Javi.app"
BUNDLE_ID="io.github.arukas.javi"

# Every local install must include and exercise the capture recovery regressions.
# Run before replacing the previous build so a failed check leaves it intact.
echo "==> 抓图恢复与 HUD 回归检查"
test -f "$ROOT/tests/test_capture_recovery.py"
if [ -n "${JEV_TEST_PYTHON:-}" ]; then
    "$JEV_TEST_PYTHON" -B -m unittest discover -s "$ROOT/tests"
elif [ -x "$ROOT/.venv/bin/python" ]; then
    "$ROOT/.venv/bin/python" -B -m unittest discover -s "$ROOT/tests"
else
    uv run --directory "$ROOT" --frozen python -B -m unittest discover -s "$ROOT/tests"
fi
BUILD_REVISION="$(git -C "$ROOT" rev-parse --short HEAD)"

# the version has exactly one home: pyproject.toml
VERSION="$(sed -n 's/^version *= *"\([^"]*\)".*/\1/p' "$ROOT/pyproject.toml" | head -1)"
if [ -z "$VERSION" ]; then
    echo "读不到 pyproject.toml 里的 version" >&2
    exit 1
fi

# Pin the interpreter to the repo's .python-version. The bundle installs its own venv,
# and without a pin uv picks whatever it defaults to — that is how the .app ended up on
# 3.13 while ./start.command ran 3.12, i.e. two "同一份代码" that were not the same runtime.
PY_PIN="$(head -1 "$ROOT/.python-version" 2>/dev/null | tr -d '[:space:]')"
[ -n "$PY_PIN" ] || PY_PIN="3.12"

echo "==> 清理旧包"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app"

echo "==> 拷贝 Python 源码（版本 $VERSION / Python $PY_PIN）"
cd "$ROOT"
cp -R src "$APP/Contents/Resources/app/src"
cp pyproject.toml uv.lock README.md PRIVACY.md .python-version LICENSE NOTICE "$APP/Contents/Resources/app/"
mkdir -p "$APP/Contents/Resources/app/packaging"
cp packaging/bootstrap_uv.sh "$APP/Contents/Resources/app/packaging/"
if [ -f .env.example ]; then cp .env.example "$APP/Contents/Resources/app/"; fi
# never ship local secrets or caches
find "$APP/Contents/Resources/app/src" -name __pycache__ -type d -prune -exec rm -rf {} +
find "$APP/Contents/Resources/app" -name '.DS_Store' -delete

echo "==> 写 Info.plist"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>              <string>Javi</string>
    <key>CFBundleDisplayName</key>       <string>Javi</string>
    <key>CFBundleIdentifier</key>        <string>${BUNDLE_ID}</string>
    <key>CFBundleVersion</key>           <string>${VERSION}</string>
    <key>JEVBuildRevision</key>          <string>${BUILD_REVISION}</string>
    <key>CFBundleShortVersionString</key><string>${VERSION}</string>
    <key>CFBundlePackageType</key>       <string>APPL</string>
    <key>CFBundleExecutable</key>        <string>javi</string>
    <key>CFBundleIconFile</key>          <string>AppIcon</string>
    <key>LSMinimumSystemVersion</key>    <string>13.0</string>
    <!-- torch ships no x86_64 macOS wheel (#19): keep the app on arm64 even when
         Finder "Open using Rosetta" is ticked, instead of dying at first uv sync -->
    <key>LSArchitecturePriority</key>
    <array>
        <string>arm64</string>
    </array>
    <!-- floating helper: no Dock icon, never becomes the active app -->
    <key>LSUIElement</key>               <true/>
    <key>NSHighResolutionCapable</key>   <true/>
    <!-- permission prompts are shown by the system; these strings explain why -->
    <key>NSScreenCaptureUsageDescription</key>
    <string>Javi 需要读取聊天窗口的画面，才能在本地识别消息文字（不上传）。</string>
    <key>NSAppleEventsUsageDescription</key>
    <string>Javi 需要把选中的回复粘贴到聊天输入框。</string>
</dict>
</plist>
PLIST

echo "==> 写 bootstrap"
cat > "$APP/Contents/Resources/launcher.zsh" <<'LAUNCHER'
#!/bin/zsh
# Bootstrap: prepare the uv environment, then run the app under the native launcher.
set -u
export PYTHONDONTWRITEBYTECODE=1  # keep the signed app bundle immutable at runtime

RES="$(cd "$(dirname "$0")" && pwd)"
SUPPORT="$HOME/Library/Application Support/javi"
CONFIG="$HOME/.config/javi"
LEGACY_CONFIG="$HOME/.config/jev-jarvis"
VENV="$SUPPORT/venv"
LOG="$HOME/Library/Logs/javi.log"
mkdir -p "$SUPPORT" "$(dirname "$LOG")"

# Finder launches have a minimal PATH; add the usual install locations for uv
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

log() { print -r -- "[$(date '+%F %T')] $*" >> "$LOG"; }

die() {  # show a native dialog, then exit
    log "FATAL: $1"
    osascript -e "display alert \"Javi 启动失败\" message \"$1\n\n详情: $LOG\" as critical" >/dev/null 2>&1
    exit 1
}

source "$RES/app/packaging/bootstrap_uv.sh" || die "包内缺少 uv 安装脚本，请重新下载应用"
if [ -f "$CONFIG/env" ]; then
    jev_load_env "$CONFIG/env"
elif [ -f "$LEGACY_CONFIG/env" ]; then
    jev_load_env "$LEGACY_CONFIG/env"
fi
if ! jev_check_arch; then
    die "$JEV_ARCH_ERROR"
fi
if ! command -v uv >/dev/null 2>&1; then
    # non-blocking: a Finder launch has no terminal, and a silent multi-minute wait
    # for uv + deps is indistinguishable from "the app is broken"
    osascript -e 'display notification "首次启动：正在安装 uv（约 10 MB）" with title "Javi"' >/dev/null 2>&1
fi
if ! jev_ensure_uv "$LOG"; then
    die "$JEV_UV_ERROR。也可手动运行 brew install uv 后重试。"
fi

export UV_PROJECT_ENVIRONMENT="$VENV"
export USE_TF=0                  # laya/transformers: skip the TensorFlow probe
export HF_HUB_DISABLE_TELEMETRY=1

if [ ! -x "$VENV/bin/python" ]; then
    log "正在创建虚拟环境并安装依赖（需要几分钟，请保持联网）"
    osascript -e 'display notification "正在准备运行环境（几分钟，需联网）" with title "Javi"' >/dev/null 2>&1
fi
# A matching interpreter can exist halfway through another launch's installation.
# Let uv synchronize against the shipped lock, including after a bundle upgrade.
if ! uv sync --frozen --inexact --python "@PYTHON_PIN@" --project "$RES/app" --quiet >>"$LOG" 2>&1; then
    die "依赖安装失败，请查看日志"
fi

log "启动 hud.py"
exec "$VENV/bin/python" "$RES/app/src/hud.py" >>"$LOG" 2>&1
LAUNCHER

# the pin is injected here rather than written into the heredoc: the heredoc is quoted
# (so nothing else in the launcher gets expanded at build time), this keeps it that way
sed -i '' "s/@PYTHON_PIN@/${PY_PIN}/g" "$APP/Contents/Resources/launcher.zsh"
if grep -q '@PYTHON_PIN@' "$APP/Contents/Resources/launcher.zsh"; then
    echo "bootstrap 里的 Python 版本占位符没替换成功" >&2
    exit 1
fi
chmod +x "$APP/Contents/Resources/launcher.zsh"

echo "==> 编译原生启动器"
if ! xcrun --find clang >/dev/null 2>&1; then
    echo "未找到 clang；构建 .app 需要 Xcode Command Line Tools" >&2
    exit 1
fi
xcrun clang -std=c11 -Os -Wall -Wextra -Werror \
    -arch arm64 \
    -mmacosx-version-min=13.0 \
    "$ROOT/packaging/launcher.c" -o "$APP/Contents/MacOS/javi"

echo "==> 生成图标"
PY="$ROOT/.venv/bin/python"
# a clean release worktree has no .venv: build one from the lockfile instead of
# falling through to a bare python3 (no pyobjc there, and the icon step fails muted)
if ! [ -x "$PY" ] && command -v uv >/dev/null 2>&1; then
    (cd "$ROOT" && uv sync --quiet)
fi
[ -x "$PY" ] || PY="$(command -v python3)"
"$PY" "$ROOT/packaging/make_icon.py" "$APP/Contents/Resources/AppIcon.iconset" 2>/dev/null \
  && iconutil -c icns "$APP/Contents/Resources/AppIcon.iconset" \
       -o "$APP/Contents/Resources/AppIcon.icns" \
  && rm -rf "$APP/Contents/Resources/AppIcon.iconset" \
  && echo "    图标已生成" \
  || echo "    跳过图标（生成失败，不影响使用）"

echo "==> 校验"
"$ROOT/packaging/check_bundle.sh" "$APP" "$PY_PIN"

echo "==> 完成"
du -sh "$APP" | awk '{print "    包体积: " $1}'
echo "    版本: $VERSION（来自 pyproject.toml）"
echo "    包内 Python: $PY_PIN（来自 .python-version）"
echo "    路径: $APP"
echo "    双击即可启动；首次启动会装依赖（几分钟）"
echo "    要发给别人：./packaging/release.sh"
