#!/bin/zsh
# Package Javi for other people: build the .app, zip it, checksum it, optionally publish.
#
# Why ditto instead of "访达右键压缩" or plain `zip`: ditto is the tool Apple itself uses
# to ship bundles — it keeps POSIX permissions, extended attributes and resource forks.
# More to the point, this script is the thing that *checks* the artifact: it unpacks the
# zip again and verifies the launcher came out executable, so a broken zip cannot be
# published silently.
#
# Usage:
#   ./packaging/release.sh                     # -> dist/javi-macos-v<version>.zip + SHA256SUMS
#   ./packaging/release.sh --out /tmp/rel      # somewhere else
#   ./packaging/release.sh --sign "Developer ID Application: X (TEAM)"
#                                              # 有开发者证书才用；--sign - 是 ad-hoc（不解决 Gatekeeper）
#   ./packaging/release.sh --publish           # 建 GitHub Release 并上传（需要 gh 已登录）
#                                              # 仅上游仓库的本地发布会同步其 Homebrew tap
#   ./packaging/release.sh --publish --target <commit>
#                                              # 把 release 钉在某个提交上（默认是默认分支最新提交）
#
# The build itself lives in build_app.sh — one build entry point, not two.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/dist"
SIGN=""
TARGET=""
PUBLISH=0

while [ $# -gt 0 ]; do
    case "$1" in
        --out)     OUT="${2:-}";     [ -n "$OUT" ]    || { echo "--out 需要目录" >&2; exit 2; }; shift 2 ;;
        --sign)    SIGN="${2:-}";    [ -n "$SIGN" ]   || { echo "--sign 需要证书名（ad-hoc 写 -）" >&2; exit 2; }; shift 2 ;;
        --target)  TARGET="${2:-}";  [ -n "$TARGET" ] || { echo "--target 需要提交/分支名" >&2; exit 2; }; shift 2 ;;
        --publish) PUBLISH=1; shift ;;
        -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
        *) echo "未知参数：$1（--help 看用法）" >&2; exit 2 ;;
    esac
done

VERSION="$(sed -n 's/^version *= *"\([^"]*\)".*/\1/p' "$ROOT/pyproject.toml" | head -1)"
if [ -z "$VERSION" ]; then
    echo "读不到 pyproject.toml 里的 version" >&2
    exit 1
fi
mkdir -p "$OUT"

# GitHub's release API only resolves a full commit SHA or a branch name for target_commitish
# (a short SHA comes back as "target_commitish is invalid"), so resolve it here
if [ -n "$TARGET" ]; then
    if ! TARGET_SHA="$(git -C "$ROOT" rev-parse --verify "$TARGET^{commit}" 2>/dev/null)" || [ -z "$TARGET_SHA" ]; then
        echo "--target 找不到这个提交：$TARGET" >&2
        exit 2
    fi
    TARGET="$TARGET_SHA"
fi

echo "==> 构建 .app"
"$ROOT/packaging/build_app.sh"
APP="$ROOT/Javi.app"

# the zip carries whatever is on disk, so say it out loud when that is not a commit
if [ -n "$(git -C "$ROOT" status --porcelain)" ]; then
    echo "    注意：工作区有未提交改动，zip 里是当前磁盘内容（不是某个提交的状态）"
fi

if [ -n "$SIGN" ]; then
    echo "==> 签名：$SIGN"
    # --deep: this bundle has no nested code, but it seals the launcher script too
    codesign --force --deep --sign "$SIGN" "$APP"
    codesign --verify --strict "$APP"
    echo "    签名已校验"
else
    echo "==> 跳过签名（本机没有开发者证书）"
fi

ZIP="$OUT/javi-macos-v$VERSION.zip"
rm -f "$ZIP"
echo "==> 压缩"
# --keepParent: the zip must contain Javi.app/ itself, so unzipping gives an app
ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"
( cd "$OUT" && shasum -a 256 "$(basename "$ZIP")" > SHA256SUMS )
# fixed asset name so releases/latest/download/<name> is a permanent link (brew taps,
# installers, docs): uploaded alongside the versioned zip on every release (#31)
STABLE="$OUT/javi-macos-latest.zip"
cp "$ZIP" "$STABLE"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "==> 校验（把 zip 解压回来，模拟别人拿到的样子）"
ditto -x -k "$ZIP" "$TMP"
"$ROOT/packaging/check_bundle.sh" "$TMP/Javi.app" "$(cat "$ROOT/.python-version")"
[[ -s "$TMP/Javi.app/Contents/Resources/AppIcon.icns" ]] || { echo "缺少发布图标" >&2; exit 1; }

echo "==> 完成"
du -sh "$ZIP" | awk '{print "    zip 体积: " $1}'
echo "    文件: $ZIP"
echo "    校验: $(cat "$OUT/SHA256SUMS")"

if [ "$PUBLISH" = 1 ]; then
    echo "==> 建 GitHub Release"
    command -v gh >/dev/null 2>&1 || { echo "    没装 gh，先 brew install gh" >&2; exit 1; }
    TAG="v$VERSION"
    if git -C "$ROOT" rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
        # tag 触发的 Release workflow 里 HEAD 就是刚推的 tag——这是正常发布场景，放行；
        # 其余情况（本地误发旧版）维持防呆报错
        if [ "$(git -C "$ROOT" rev-parse "refs/tags/$TAG^{commit}")" = "$(git -C "$ROOT" rev-parse HEAD)" ]; then
            echo "    标签 $TAG 已存在且指向当前提交（tag 触发场景），继续发布"
        else
            echo "    标签 $TAG 已存在但不指向当前提交，先在 pyproject.toml 里升版本" >&2
            exit 1
        fi
    fi
    if [[ ${GITHUB_ACTIONS:-} = true ]]; then
        if release="$(gh release view "$TAG" --json isDraft,assets)"; then
            # 重跑或补传时沿用已发出的 zip，确保两个下载名和校验和对应同一份字节。
            names="$(jq -r '.assets[] | select(.state == "uploaded") | .name' <<< "$release")"
            missing=()
            published_zip=""
            for zip in "$ZIP" "$STABLE"; do
                if grep -Fxq "${zip:t}" <<< "$names"; then
                    published_zip="${published_zip:-${zip:t}}"
                else
                    missing+=("$zip")
                fi
            done
            if (( ${#missing[@]} )) || ! grep -Fxq SHA256SUMS <<< "$names"; then
                if [[ -n "$published_zip" ]]; then
                    gh release download "$TAG" --pattern "$published_zip" --output "$TMP/published.zip"
                    cp "$TMP/published.zip" "$ZIP"
                    cp "$ZIP" "$STABLE"
                    (cd "$OUT" && shasum -a 256 "${ZIP:t}" > SHA256SUMS)
                fi
                gh release upload "$TAG" "${missing[@]}" "$OUT/SHA256SUMS" --clobber
            fi
            if [[ "$(jq -r '.isDraft' <<< "$release")" = true ]]; then
                gh release edit "$TAG" --draft=false
            fi
            exit 0
        elif [[ ${GITHUB_EVENT_NAME:-} = release ]]; then
            echo "读取已发布的 Release $TAG 失败" >&2
            exit 1
        fi
    fi
    NOTES="$TMP/notes.md"
    {
        echo "需要 **macOS 13+**。下载即用：解压后把 \`Javi.app\` 拖进「应用程序」。"
        echo
        echo "**第一次打开**：右键（或按住 Control 点）→ 打开 → 再点「打开」。未做 Apple 公证，双击会被 Gatekeeper 拦，只需这一次。"
        echo "若弹「**已损坏，无法打开**」（浏览器下载常见，右键无效）：终端执行 \`sudo xattr -r -d com.apple.quarantine /Applications/Javi.app\` 后再打开。"
        echo "**第一次启动**：联网装依赖（uv 缓存命中就很快）；只需给 \`Javi\` 授予「屏幕录制」权限，然后退出重开，无需单独授权 \`python3.12\`。"
        echo "**判断层默认跑本地模型，首次要下载约 3.8 GB**（之后离线可用）。不想下载：在 \`~/.config/javi/env\` 里给判断层配一个 key 走云端，见 README「配置」。"
        echo
        echo "### 本次包含"
        if git -C "$ROOT" rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
            # HEAD 就是刚推的 tag：describe 会返回 tag 自己，从它的父提交往回找上一版
            PREV="$(git -C "$ROOT" describe --tags --abbrev=0 "$TAG^" 2>/dev/null || true)"
        else
            PREV="$(git -C "$ROOT" describe --tags --abbrev=0 2>/dev/null || true)"
        fi
        if [ -n "$PREV" ]; then
            git -C "$ROOT" log -n 20 --pretty='- %s' "$PREV..HEAD"
        else
            git -C "$ROOT" log -n 20 --pretty='- %s'
        fi
    } > "$NOTES"
    # Use the reviewed release copy when the tag has its own notes.
    if [[ -s "$ROOT/docs/release-notes-$TAG.md" ]]; then
        NOTES="$ROOT/docs/release-notes-$TAG.md"
    fi
    RELEASE_ARGS=("$TAG" "$ZIP" "$STABLE" "$OUT/SHA256SUMS" --title "Javi $TAG" --notes-file "$NOTES" --latest)
    # pin the tag: without --target gh tags the default branch tip, which may have moved
    # since the zip was built
    [ -n "$TARGET" ] && RELEASE_ARGS+=(--target "$TARGET")
    [[ ${GITHUB_ACTIONS:-} != true ]] || RELEASE_ARGS+=(--verify-tag)
    gh release create "${RELEASE_ARGS[@]}"
    echo "    已发布 $TAG（含稳定名资产 javi-macos-latest.zip）"

    # post-publish self-check (#31): never trust the default "Latest" pointer — a late
    # hotfix of an old version would silently re-point every latest/ download URL
    echo "==> 发布自检（Latest 指针 + 稳定链接）"
    latest=""
    for _ in 1 2 3; do
        sleep 5
        latest="$(gh api repos/:owner/:repo/releases/latest --jq .tag_name 2>/dev/null || true)"
        [ "$latest" = "$TAG" ] && break
    done
    if [ "$latest" != "$TAG" ]; then
        echo "    ✗ Latest 指针指向 ${latest:-<无>} 而非 $TAG，手动修正：gh release edit $TAG --latest" >&2
        exit 1
    fi
    echo "    ✓ Latest 指针 = $TAG"
    slug="$(gh repo view --json nameWithOwner --jq .nameWithOwner)"
    code="$(curl -sIL -o /dev/null -w '%{http_code}' "https://github.com/$slug/releases/latest/download/javi-macos-latest.zip" || true)"
    if [ "$code" != "200" ]; then
        echo "    ✗ 稳定链接不可用（HTTP $code），检查资产 javi-macos-latest.zip 是否上传成功" >&2
        exit 1
    fi
    echo "    ✓ 稳定链接可下载（releases/latest/download/javi-macos-latest.zip）"

    [[ "$slug" = jev-chat/jev-chat-jarvis-mac && ${GITHUB_ACTIONS:-} != true ]] || exit 0
    # Homebrew tap 同步：漏了这步 brew 用户就永远拿不到新版，且没人记得 sha256 在哪——
    # 所以发布脚本自己做。sha 直接取上面 shasum 生成的 SHA256SUMS，不手算。
    echo "==> 同步 Homebrew tap"
    TAP_DIR="$TMP/homebrew-tap"
    # 与仓库一致的 SSH 远端（gh auth protocol 是 ssh）；https 匿名克隆 push 不动
    if ! git clone --depth 1 git@github.com:jev-chat/homebrew-tap.git "$TAP_DIR" >/dev/null 2>&1; then
        echo "    ✗ 克隆 homebrew-tap 失败，手动更新 Casks/jev-jarvis.rb 的 version/sha256" >&2
        exit 1
    fi
    SHA="$(awk -v zip="jev-jarvis-macos-v$VERSION.zip" '$2 == zip {print $1}' "$OUT/SHA256SUMS")"
    if [ -z "$SHA" ]; then
        echo "    ✗ SHA256SUMS 里找不到 jev-jarvis-macos-v$VERSION.zip 这一行" >&2
        exit 1
    fi
    # BSD sed（macOS 本脚本的运行平台）：-i '' 就地改
    sed -i '' -E "s/^  version \".*\"/  version \"$VERSION\"/; s/^  sha256 \".*\"/  sha256 \"$SHA\"/" "$TAP_DIR/Casks/jev-jarvis.rb"
    git -C "$TAP_DIR" add Casks/jev-jarvis.rb
    if git -C "$TAP_DIR" diff --cached --quiet; then
        echo "    cask 已是 $VERSION，无需改动"
    else
        git -C "$TAP_DIR" -c user.name="eatmoreduck" -c user.email="eatmoreduck@users.noreply.github.com" commit --quiet -m "jev-jarvis $VERSION"
        if ! git -C "$TAP_DIR" push --quiet origin HEAD; then
            echo "    ✗ tap push 失败，手动推：cd $TAP_DIR && git push" >&2
            exit 1
        fi
        echo "    ✓ tap 已更新到 $VERSION（brew users: brew upgrade 即可拿到）"
    fi
else
    echo
    echo "    下一步（发 GitHub Release）："
    echo "      gh release create v$VERSION \"$ZIP\" \"$STABLE\" \"$OUT/SHA256SUMS\" --title \"Javi v$VERSION\" --generate-notes --latest"
    echo "    或直接重跑：./packaging/release.sh --publish"
fi
