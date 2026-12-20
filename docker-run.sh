#!/bin/sh
# docker-run.sh - dt-ultrahdr を Docker で簡単に実行するラッパー
#
# 既定で非 root・read-only rootfs・cap-drop=ALL・/tmp tmpfs で実行する。
# 入出力ディレクトリだけをコンテナにマウントする。
set -eu

PROG=$(basename "$0")
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)

die() {
  printf '%s: エラー: %s\n' "$PROG" "$*" >&2
  exit 1
}

usage() {
  cat <<EOF
使い方:
  ./docker-run.sh [オプション] [環境変数=値 ...] 入力.ARW 出力.jpg

オプション:
  --image IMAGE      使用する Docker イメージ
                     (既定: ローカルに dt-ultrahdr:latest があればそれ、
                      無ければ git の origin から ghcr.io/<owner>/<repo>:latest)
  --disk-tmp         /tmp に tmpfs ではなくディスク上の一時ディレクトリを使う
  --tmpfs-size SIZE  tmpfs のサイズ (既定: 1g)
  -h, --help         このヘルプを表示

環境変数:
  DT_IMAGE           使用する Docker イメージ
  DT_DISK_TMP=1      --disk-tmp と同じ
  DT_DISK_TMP_DIR    --disk-tmp 時の一時ディレクトリの親 (既定: /var/tmp)
  DT_TMPFS_SIZE      --tmpfs-size と同じ (既定: 1g)
  OUTPUT_MODE, EXPOSURE_EV, DRO_STRENGTH, CONTRAST, SATURATION,
  LENS_PROFILE, LENS_CAMERA, HDR_MAX_NITS, MAX_DIM, JPEG_QUALITY,
  GAINMAP_QUALITY, GAINMAP_SCALE, THREADS, VERBOSE
                     設定するとコンテナへ -e で渡す

例:
  ./docker-run.sh photo.arw out.jpg
  OUTPUT_MODE=srgb MAX_DIM=2048 ./docker-run.sh photo.arw out.jpg
  ./docker-run.sh OUTPUT_MODE=srgb photo.arw out.jpg
  ./docker-run.sh --disk-tmp photo.arw out.jpg
  ./docker-run.sh --image ghcr.io/owner/dt-ultrahdr:latest photo.arw out.jpg
EOF
}

command -v docker >/dev/null 2>&1 || die "docker コマンドが見つかりません"

IMAGE=${DT_IMAGE:-}
USE_TMPFS=1
if [ "${DT_DISK_TMP:-0}" = "1" ]; then
  USE_TMPFS=0
fi
TMPFS_SIZE=${DT_TMPFS_SIZE:-1g}
DISK_TMP_DIR=${DT_DISK_TMP_DIR:-/var/tmp}
ENV_ASSIGNMENTS=""

# オプションと先頭の NAME=VALUE を解釈する
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --image)
      [ $# -ge 2 ] || die "--image には値が必要です"
      IMAGE=$2
      shift 2
      ;;
    --image=*)
      IMAGE=${1#*=}
      shift
      ;;
    --disk-tmp)
      USE_TMPFS=0
      shift
      ;;
    --tmpfs-size)
      [ $# -ge 2 ] || die "--tmpfs-size には値が必要です"
      TMPFS_SIZE=$2
      shift 2
      ;;
    --tmpfs-size=*)
      TMPFS_SIZE=${1#*=}
      shift
      ;;
    --)
      shift
      break
      ;;
    -*)
      die "不明なオプションです: $1 (--help を参照)"
      ;;
    *=*)
      name=${1%%=*}
      case "$name" in
        ""|[0-9]*|*[!A-Za-z0-9_]*)
          break
          ;;
      esac
      ENV_ASSIGNMENTS="${ENV_ASSIGNMENTS}${1}
"
      shift
      ;;
    *)
      break
      ;;
  esac
done

[ $# -eq 2 ] || {
  usage >&2
  exit 2
}

input=$1
output=$2

[ -f "$input" ] || die "入力ファイルが見つかりません: $input"
in_dir=$(CDPATH= cd -- "$(dirname -- "$input")" && pwd -P) \
  || die "入力ディレクトリを解決できません: $input"
in_base=$(basename -- "$input")
in_abs="$in_dir/$in_base"

out_dir_arg=$(dirname -- "$output")
[ -d "$out_dir_arg" ] || die "出力先ディレクトリが見つかりません: $out_dir_arg"
out_dir=$(CDPATH= cd -- "$out_dir_arg" && pwd -P) \
  || die "出力ディレクトリを解決できません: $out_dir_arg"
out_base=$(basename -- "$output")
case "$out_base" in
  ""|.|..)
    die "出力ファイル名が不正です: $output"
    ;;
esac
[ ! -d "$output" ] || die "出力先がディレクトリです: $output"
out_abs="$out_dir/$out_base"

# イメージの決定
if [ -z "$IMAGE" ]; then
  if docker image inspect dt-ultrahdr:latest >/dev/null 2>&1; then
    IMAGE=dt-ultrahdr:latest
  else
    origin=""
    if command -v git >/dev/null 2>&1; then
      origin=$(git -C "$SCRIPT_DIR" remote get-url origin 2>/dev/null || true)
    fi
    case "$origin" in
      git@github.com:*)
        repo=${origin#git@github.com:}
        repo=${repo%.git}
        IMAGE="ghcr.io/$repo:latest"
        ;;
      ssh://git@github.com/*)
        repo=${origin#ssh://git@github.com/}
        repo=${repo%.git}
        IMAGE="ghcr.io/$repo:latest"
        ;;
      https://github.com/*)
        repo=${origin#https://github.com/}
        repo=${repo%.git}
        IMAGE="ghcr.io/$repo:latest"
        ;;
      *)
        IMAGE=dt-ultrahdr:latest
        ;;
    esac
  fi
fi

if [ "$IMAGE" = "dt-ultrahdr:latest" ] \
    && ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  die "Docker イメージ $IMAGE が見つかりません。'docker build -t dt-ultrahdr:latest .' を実行するか、DT_IMAGE でイメージを指定してください"
fi

# --disk-tmp のときはホストのディスク上に一時ディレクトリを作る
disk_tmp=""
cleanup() {
  if [ -n "$disk_tmp" ]; then
    rm -rf "$disk_tmp"
  fi
}
trap cleanup EXIT HUP INT TERM

if [ "$USE_TMPFS" = 0 ]; then
  [ -d "$DISK_TMP_DIR" ] || die "一時ディレクトリの親が見つかりません: $DISK_TMP_DIR"
  disk_tmp=$(mktemp -d "${DISK_TMP_DIR%/}/dt-ultrahdr-docker.XXXXXX") \
    || die "一時ディレクトリを作成できません: $DISK_TMP_DIR"
  # root 実行時はコンテナの既定ユーザー (uid 1000) が書けるようにする
  if [ "$(id -u)" -eq 0 ]; then
    chmod 0777 "$disk_tmp"
  fi
fi

# docker run の引数を組み立てる
set -- docker run --rm \
  --read-only \
  --cap-drop=ALL \
  --security-opt=no-new-privileges

# 非 root のホストユーザーならコンテナ uid を合わせて出力の所有者を揃える
if [ "$(id -u)" -ne 0 ]; then
  set -- "$@" --user "$(id -u):$(id -g)"
fi

if [ "$USE_TMPFS" = 1 ]; then
  set -- "$@" --tmpfs "/tmp:rw,nosuid,nodev,size=$TMPFS_SIZE"
else
  set -- "$@" -v "$disk_tmp:/tmp"
fi

if [ "$in_dir" = "$out_dir" ]; then
  set -- "$@" -v "$out_dir:$out_dir:rw"
else
  set -- "$@" -v "$in_dir:$in_dir:ro" -v "$out_dir:$out_dir:rw"
fi
set -- "$@" -w "$out_dir"

# ホスト環境から既知の現像オプションを引き継ぐ
for var in \
  OUTPUT_MODE EXPOSURE_EV DRO_STRENGTH CONTRAST SATURATION \
  LENS_PROFILE LENS_CAMERA HDR_MAX_NITS MAX_DIM \
  JPEG_QUALITY GAINMAP_QUALITY GAINMAP_SCALE THREADS VERBOSE
do
  eval "is_set=\${$var+yes}"
  if [ "${is_set:-}" = "yes" ]; then
    eval "val=\${$var}"
    set -- "$@" -e "$var=$val"
  fi
done

# コマンドラインの NAME=VALUE を追加 (ホスト環境より優先)
if [ -n "$ENV_ASSIGNMENTS" ]; then
  while IFS= read -r assignment; do
    [ -n "$assignment" ] || continue
    set -- "$@" -e "$assignment"
  done <<EOF
$ENV_ASSIGNMENTS
EOF
fi

set -- "$@" "$IMAGE" "$in_abs" "$out_abs"
"$@"
