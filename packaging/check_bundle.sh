#!/bin/zsh
# The same runtime contract applies to the local bundle and the unpacked release.
set -euo pipefail
contents="$1/Contents"
pin="$2"
app="$contents/Resources/app"
launcher="$contents/MacOS/javi"
bootstrap="$contents/Resources/launcher.zsh"
plist="$contents/Info.plist"

check() {
    local label="$1"
    shift
    if ! "$@" >/dev/null; then
        echo "    ✗ $label" >&2
        exit 1
    fi
    echo "    ✓ $label"
}

check "Info.plist 合法" plutil -lint "$plist"
check "启动器可执行" test -x "$launcher"
check "启动器是原生 Mach-O" test "$(file -b "$launcher" | cut -d ' ' -f 1)" = Mach-O
check "启动器仅含 arm64 切片" test "$(lipo -archs "$launcher")" = arm64
check "Info.plist 声明仅 arm64" test "$(plutil -extract LSArchitecturePriority.0 raw "$plist")" = arm64
check "bootstrap 可执行" test -x "$bootstrap"
nonempty_file() {
    [[ -f "$1" && -s "$1" ]]
}
for name in src/hud.py pyproject.toml uv.lock packaging/bootstrap_uv.sh .python-version LICENSE NOTICE PRIVACY.md; do
    check "包内文件 $name" nonempty_file "$app/$name"
done
check "包内 Python 版本" test "$(cat "$app/.python-version")" = "$pin"
check "启动器固定 Python 版本" grep -Fq -- "$pin" "$bootstrap"
check "运行时不会改写已签名包" grep -q '^export PYTHONDONTWRITEBYTECODE=1' "$bootstrap"
check "没夹带缓存" test -z "$(find "$app/src" -type d -name __pycache__ -print)"
# builtin.py holds the explicitly shipped default credential.
files=("$app/src")
[[ ! -f "$app/.env.example" ]] || files+=("$app/.env.example")
if grep -rEq --binary-files=without-match --exclude=builtin.py 'sk-[A-Za-z0-9]{20,}' "${files[@]}"; then
    echo "    ✗ 源码里疑似有 API key" >&2
    exit 1
else
    [[ $? = 1 ]] || exit 1
fi
