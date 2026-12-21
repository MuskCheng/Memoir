#!/usr/bin/env bash
# 记忆相册 · 飞牛 fnOS 应用包（.fpk）构建脚本
#
# 用法（在仓库根目录或任意目录执行均可）：
#   bash scripts/build_fnos.sh
#   FNOS_SIGN=1 bash scripts/build_fnos.sh      # 已导入开发者证书时生成签名包
#
# 说明：
# - 不修改根目录 docker-compose.yml，Docker 部署方式保持不变。
# - 打包时把 fnos/ 复制到 build/fnos/memoir 临时目录，同步 VERSION 到 manifest，
#   并把当前源码复制进 app/docker/src（供 Dockerfile 在设备上构建 webui 镜像）。
# - 自用默认使用 --nosign；手动安装时 fnOS 可能提示未签名，确认继续即可。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STAGE_ROOT="$ROOT/build/fnos"
STAGE="$STAGE_ROOT/memoir"
DIST="$ROOT/dist"

# 1) 读取版本
if [ ! -f "$ROOT/VERSION" ]; then
  echo "错误：找不到 VERSION 文件：$ROOT/VERSION" >&2
  exit 1
fi
VERSION_STR="$(tr -d '\r\n' < "$ROOT/VERSION")"
[ -n "$VERSION_STR" ] || { echo "错误：VERSION 为空" >&2; exit 1; }

# 2) 查找 fnpack
FNPACK="${FNOS_FNPACK:-}"
if [ -z "$FNPACK" ]; then
  if command -v fnpack >/dev/null 2>&1; then
    FNPACK="$(command -v fnpack)"
  elif command -v fnpack.exe >/dev/null 2>&1; then
    FNPACK="$(command -v fnpack.exe)"
  elif [ -x "$ROOT/fnpack.exe" ]; then
    FNPACK="$ROOT/fnpack.exe"
  elif [ -x "$ROOT/fnpack" ]; then
    FNPACK="$ROOT/fnpack"
  fi
fi
if [ -z "$FNPACK" ] || [ ! -x "$FNPACK" ]; then
  cat >&2 <<'EOF'
错误：未找到 fnpack。
请先从飞牛官方下载并加入 PATH（或设置环境变量 FNOS_FNPACK 指向可执行文件）：
  Windows: https://static2.fnnas.com/fnpack/fnpack-1.3.4-windows-amd64  （可重命名为 fnpack.exe）
  Linux:   https://static2.fnnas.com/fnpack/fnpack-1.3.4-linux-amd64
  ARM:     https://static2.fnnas.com/fnpack/fnpack-1.3.4-linux-arm
EOF
  exit 1
fi

# 3) 准备临时打包目录
rm -rf "$STAGE"
mkdir -p "$STAGE" "$STAGE/app/docker/src" "$DIST"
cp -R "$ROOT/fnos/." "$STAGE/"
find "$STAGE" -name '.DS_Store' -delete 2>/dev/null || true

# 4) 同步版本号到 manifest 与 compose 镜像 tag
sed "s/^version=.*/version=${VERSION_STR}/" "$STAGE/manifest" > "$STAGE/manifest.tmp"
mv "$STAGE/manifest.tmp" "$STAGE/manifest"
sed "s/__VERSION__/${VERSION_STR}/g" "$STAGE/app/docker/docker-compose.yaml" > "$STAGE/compose.tmp"
mv "$STAGE/compose.tmp" "$STAGE/app/docker/docker-compose.yaml"

# 5) 复制 webui 镜像构建所需源码（与根目录 Dockerfile 使用同一份代码）
SRC="$STAGE/app/docker/src"
for f in Dockerfile requirements.txt VERSION LICENSE config_module.py filter.py orientation.py push.py score.py; do
  [ -f "$ROOT/$f" ] && cp "$ROOT/$f" "$SRC/$f"
done
[ -d "$ROOT/webui" ] && cp -R "$ROOT/webui" "$SRC/webui"
rm -rf "$SRC/webui/__pycache__" "$SRC/__pycache__"
find "$SRC" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
find "$SRC" -name '*.pyc' -delete 2>/dev/null || true
find "$SRC" -name '.DS_Store' -delete 2>/dev/null || true

# 水印字体（本地通常已有，ar 字体被 .gitignore 忽略；缺失时不影响启动）
if [ -f "$ROOT/ark-pixel-12px-monospaced-zh_cn.ttf" ]; then
  cp "$ROOT/ark-pixel-12px-monospaced-zh_cn.ttf" "$SRC/"
else
  echo "提示：未找到 ark-pixel-12px-monospaced-zh_cn.ttf，应用包将不包含水印字体。"
fi

echo "== 记忆相册 fnOS 应用包 v${VERSION_STR} =="
echo "打包目录：$STAGE"
echo "使用 fnpack：$FNPACK"

# 6) 打包（输出到 dist/）
BUILD_ARGS=(build --directory "$STAGE")
if [ "${FNOS_SIGN:-0}" != "1" ]; then
  BUILD_ARGS+=(--nosign)
fi
(
  cd "$DIST"
  "$FNPACK" "${BUILD_ARGS[@]}"
)

OUT="$DIST/memoir.fpk"
if [ ! -f "$OUT" ]; then
  echo "错误：未生成 memoir.fpk" >&2
  exit 1
fi
TAGGED="$DIST/memoir-${VERSION_STR}.fpk"
mv -f "$OUT" "$TAGGED"

echo "构建完成：$TAGGED"
if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "$TAGGED"
elif command -v shasum >/dev/null 2>&1; then
  shasum -a 256 "$TAGGED"
fi
echo "安装测试：fnOS 应用中心 → 手动安装 → 选择该 .fpk；或 appcenter-cli install-fpk memoir-${VERSION_STR}.fpk"
