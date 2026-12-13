#!/bin/zsh
# Test the artifact and the intended upload arguments entirely in a disposable checkout.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
area="$(mktemp -d)"
trap 'rm -rf "$area"' EXIT
repo="$area/fixture repo's checkout"
mkdir -p "$repo" "$area/bin"
cp -R "$root"/{src,packaging,tests,ci,probe,.github} "$repo/"
cp "$root"/{pyproject.toml,uv.lock,.python-version,.env.example,NOTICE,README.md,PRIVACY.md,LICENSE,start.command} "$repo"
cd "$repo"
git init -q
export GIT_ALLOW_PROTOCOL=file GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
export GIT_AUTHOR_NAME=Fixture GIT_COMMITTER_NAME=Fixture
export GIT_AUTHOR_EMAIL=fixture@example.invalid GIT_COMMITTER_EMAIL=fixture@example.invalid
git commit -q --allow-empty -m fixture
git tag v0.0.0
for i in {1..25}; do git commit -q --allow-empty -m "fixture $i"; done
tag="v$(sed -n 's/^version *= *"\([^"]*\)".*/\1/p' pyproject.toml)"
git tag -a "$tag" -m fixture-release

# Record GitHub operations without contacting a remote.
cat > "$area/bin/gh" <<'FAKE'
#!/bin/sh
case "$1 $2" in
    'release view') cat "$FIXTURE_AREA/release.json" 2>/dev/null; exit $? ;;
    'release upload') printf '%s\n' "$@" > "$FIXTURE_AREA/upload"; exit 0 ;;
    'release download') cp "$FIXTURE_AREA/published.zip" "$7"; exit $? ;;
esac
[ "$1 $2" = "release create" ] || exit 1
printf '%s\n' "$@" > "$FIXTURE_AREA/upload"
while [ "$#" -gt 1 ]; do
    if [ "$1" = "--notes-file" ]; then cp "$2" "$FIXTURE_AREA/notes"; break; fi
    shift
done
exit 47
FAKE
chmod +x "$area/bin/gh"
export FIXTURE_AREA="$area" PATH="$area/bin:$PATH" UV_OFFLINE=1
export JEV_TEST_PYTHON="$(cd "$root" && uv run --locked python -c 'import sys; print(sys.executable)')"
ln -s "${JEV_TEST_PYTHON:h:h}" "$repo/.venv"
export GITHUB_ACTIONS=true GITHUB_EVENT_NAME=push
mkdir -p src/apps/__pycache__
touch src/apps/__pycache__/stale.pyc
short="$(git rev-parse --short HEAD)"
rc=0
./packaging/release.sh --target "$short" --publish > "$area/build.log" 2>&1 || rc=$?
if [[ $rc != 47 ]]; then cat "$area/build.log"; exit 1; fi
[[ "$(awk '/^--target$/{getline; print}' "$area/upload")" = "$(git rev-parse HEAD)" ]]
grep -qx -- '--latest' "$area/upload"
grep -qx -- '--verify-tag' "$area/upload"
[[ "$(grep -c '^- fixture ' "$area/notes")" = 20 ]]
grep -qx -- '- fixture 25' "$area/notes"
unzip -q dist/javi-macos-latest.zip -d "$area/unpack"
app="$area/unpack/Javi.app/Contents"
cmp NOTICE "$app/Resources/app/NOTICE"
cmp PRIVACY.md "$app/Resources/app/PRIVACY.md"
[[ -s "$app/Resources/AppIcon.icns" && -x "$app/MacOS/javi" ]]
[[ "$(lipo -archs "$app/MacOS/javi")" = "arm64" ]]
[[ -z "$(find "$app/Resources/app/src" -name __pycache__ -print)" ]]
(cd dist && shasum -a 256 -c SHA256SUMS)
cmp dist/javi-macos-v*.zip dist/javi-macos-latest.zip

# Each damaged artifact must fail independently. Only mutate the disposable unpack.
check_unpacked() {
    ./packaging/check_bundle.sh "$area/unpack/Javi.app" "$(cat .python-version)" > "$area/check.log" 2>&1
}
check_unpacked
for member in MacOS/javi Info.plist Resources/launcher.zsh \
        Resources/app/{src/hud.py,pyproject.toml,uv.lock,packaging/bootstrap_uv.sh,.python-version,LICENSE,NOTICE,PRIVACY.md}; do
    mv "$app/$member" "$area/saved-member"
    if check_unpacked; then echo "Accepted missing $member" >&2; exit 1; fi
    mv "$area/saved-member" "$app/$member"
done
for member in Resources/app/{src/hud.py,pyproject.toml,uv.lock,LICENSE,NOTICE,PRIVACY.md}; do
    mv "$app/$member" "$area/saved-member"
    touch "$app/$member"
    if check_unpacked; then echo "Accepted empty $member" >&2; exit 1; fi
    mv -f "$area/saved-member" "$app/$member"
done
check_unpacked
echo 'Rejected 11 missing and 6 empty bundle members.'

# Exercise a web release, an interrupted upload and a redelivered event on the built bundle.
printf '#!/bin/sh\nexit 0\n' > packaging/build_app.sh
# A reviewed version note takes precedence over generated commit summaries.
if [[ -s "$root/docs/release-notes-$tag.md" ]]; then
    mkdir -p docs
    cp "$root/docs/release-notes-$tag.md" docs/
    rc=0
    ./packaging/release.sh --target "$short" --publish > "$area/notes.log" 2>&1 || rc=$?
    [[ $rc = 47 ]]
    cmp "$root/docs/release-notes-$tag.md" "$area/notes"
fi
export GITHUB_EVENT_NAME=release
versioned="javi-macos-$tag.zip"
stable="javi-macos-latest.zip"
echo '{"isDraft":false,"assets":[]}' > "$area/release.json"
./packaging/release.sh --publish > "$area/web.log"
for file in "$versioned" "$stable" SHA256SUMS; do grep -Fxq "$repo/dist/$file" "$area/upload"; done
cp "dist/$versioned" "$area/published.zip"
jq -n --arg name "$versioned" '{isDraft:false, assets:[{name:$name,state:"uploaded"}]}' > "$area/release.json"
./packaging/release.sh --publish > "$area/retry.log"
cmp "$area/published.zip" "dist/$stable"
(cd dist && shasum -a 256 -c SHA256SUMS)
if grep -Fxq "$repo/dist/$versioned" "$area/upload"; then exit 1; fi
jq -n --args '{isDraft:false, assets:[$ARGS.positional[] | {name:.,state:"uploaded"}]}' "$versioned" "$stable" SHA256SUMS > "$area/release.json"
rm "$area/upload"
./packaging/release.sh --publish > "$area/retry.log"
[[ ! -e "$area/upload" ]]
# Two launches share a matching Python that is missing a locked local wheel.
# Replace only the unpacked fixture's project and HUD; keep the actual launcher.
project="$app/Resources/app"
wheel="$area/wheel"
info="ready_check-1.0.dist-info"
mkdir -p "$wheel/$info"
echo 'READY = True' > "$wheel/ready_check.py"
printf 'Metadata-Version: 2.1\nName: ready-check\nVersion: 1.0\n' > "$wheel/$info/METADATA"
printf 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n' > "$wheel/$info/WHEEL"
printf '%s,,\n' ready_check.py "$info"/{METADATA,WHEEL,RECORD} > "$wheel/$info/RECORD"
(cd "$wheel" && zip -qr "$project/ready_check-1.0-py3-none-any.whl" .)
cat > "$project/pyproject.toml" <<'PROJECT'
[project]
name = "fixture"
version = "1.0"
requires-python = ">=3.12"
dependencies = ["ready-check"]
[tool.uv.sources]
ready-check = { path = "ready_check-1.0-py3-none-any.whl" }
PROJECT
uv lock --offline --project "$project" --python "$JEV_TEST_PYTHON" --quiet
echo 'from ready_check import READY; assert READY; print("fixture ready")' > "$project/src/hud.py"
project_manifest() {
    (cd "$project" && find . -type f -exec shasum -a 256 {} + | LC_ALL=C sort)
}
project_manifest > "$area/before"
fixture_home="$area/home"
environment="$fixture_home/Library/Application Support/javi/venv"
mkdir -p "$fixture_home/.local/bin"
ln -s "$(command -v uv)" "$fixture_home/.local/bin/uv"
uv venv --offline --python "$JEV_TEST_PYTHON" "$environment" --quiet
launches=()
for n in 1 2; do
    env HOME="$fixture_home" UV_CACHE_DIR="$area/uv-cache" "$app/MacOS/javi" &
    launches+=("$!")
done
failed=0
for pid in "${launches[@]}"; do wait "$pid" || failed=1; done
if ((failed)); then cat "$fixture_home/Library/Logs/javi.log"; exit 1; fi
[[ "$(grep -c '^fixture ready$' "$fixture_home/Library/Logs/javi.log")" = 2 ]]
project_manifest > "$area/after"
cmp "$area/before" "$area/after"

# Run the compiled launcher with a fixture child. The native parent must stay alive
# for the bootstrap lifetime and forward the child's exit status (#16).
cat > "$app/Resources/launcher.zsh" <<'CHILD'
ps -p "$PPID" -o comm= > "$FIXTURE_AREA/parent"
exit 23
CHILD
rc=0
"$app/MacOS/javi" || rc=$?
[[ $rc = 23 ]]
grep -q 'javi$' "$area/parent"
echo 'Bundle, launcher lifetime, release notes and upload arguments passed.'
