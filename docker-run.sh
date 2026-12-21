#!/bin/sh -eu

# docker-run.sh - dt-ultrahdr を Docker で簡単に実行するラッパー
#
# 既定で非 root・read-only rootfs・cap-drop=ALL・/tmp tmpfs で実行する。
# 入出力ディレクトリだけをコンテナにマウントする。

## 使い方:
##   ./docker-run.sh 入力.ARW 出力.jpg
## 環境変数:
##   DT_IMAGE           使用する Docker イメージ
##                      (既定: ローカルの dt-ultrahdr、なければ ghcr.io/u0reo/dt-ultrahdr)
##   DT_DISK_TMP=1      /tmp を tmpfs ではなくディスク上の一時ディレクトリで使う
##   OUTPUT_MODE, EXPOSURE_EV, LOCAL_TONE_STRENGTH, CONTRAST, SATURATION,
##   SHADOWS, HIGHLIGHTS, WHITES, BLACKS, CLARITY, DEHAZE,
##   WB_TEMPERATURE, WB_TINT, NOISE_REDUCTION, NR_EDGE, NR_COLOR,
##   LENS_PROFILE, LENS_CAMERA, HDR_MAX_NITS, MAX_DIM, JPEG_QUALITY,
##   GAINMAP_QUALITY, GAINMAP_SCALE, THREADS, VERBOSE
##                      設定するとコンテナへ -e で渡す
## 例:
##   ./docker-run.sh photo.arw out.jpg
##   OUTPUT_MODE=srgb MAX_DIM=2048 ./docker-run.sh photo.arw out.jpg
##   OUTPUT_MODE=hdr10 ./docker-run.sh photo.dng frame_0001.png
##   DT_DISK_TMP=1 ./docker-run.sh photo.arw out.jpg
##   DT_IMAGE=ghcr.io/u0reo/dt-ultrahdr ./docker-run.sh photo.arw out.jpg

PROG=$(basename "$0")
die() {
  printf '%s: エラー: %s\n' "$PROG" "$*" >&2
  exit 1
}

command -v docker >/dev/null 2>&1 || die "docker コマンドが見つかりません"

IMAGE=${DT_IMAGE:-}
USE_TMPFS=1
if [ "${DT_DISK_TMP:-0}" = "1" ]; then
  USE_TMPFS=0
fi

[ $# -eq 2 ] || {
  grep '^## ' "$0" | sed 's/^## //' >&2
  exit 2
}

input=$1
output=$2

[ -f "$input" ] || die "入力ファイルが見つかりません: $input"
in_dir=$(CDPATH='' cd -- "$(dirname -- "$input")" && pwd -P) \
  || die "入力ディレクトリを解決できません: $input"
in_base=$(basename -- "$input")
in_abs="$in_dir/$in_base"

out_dir_arg=$(dirname -- "$output")
[ -d "$out_dir_arg" ] || die "出力先ディレクトリが見つかりません: $out_dir_arg"
out_dir=$(CDPATH='' cd -- "$out_dir_arg" && pwd -P) \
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
  if docker image inspect dt-ultrahdr >/dev/null 2>&1; then
    IMAGE=dt-ultrahdr
  else
    IMAGE=ghcr.io/u0reo/dt-ultrahdr
  fi
fi

# DT_DISK_TMP=1 のときはホストのディスク上に固定の /var/tmp 配下へ一時ディレクトリを作る
disk_tmp=""
cleanup() {
  if [ -n "$disk_tmp" ]; then
    rm -rf "$disk_tmp"
  fi
}
trap cleanup EXIT HUP INT TERM

if [ "$USE_TMPFS" = 0 ]; then
  [ -d /var/tmp ] || die "一時ディレクトリの親が見つかりません: /var/tmp"
  disk_tmp=$(mktemp -d /var/tmp/dt-ultrahdr-docker.XXXXXX) \
    || die "一時ディレクトリを作成できません: /var/tmp"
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

# 一時ファイル用の /tmp を用意、既定は RAM 上の tmpfs (size=1g)
if [ "$USE_TMPFS" = 1 ]; then
  # DT_DISK_TMP=1 のときは、上で作ったディスク上の一時ディレクトリを /tmp にマウント
  set -- "$@" --tmpfs "/tmp:rw,nosuid,nodev,size=1g"
else
  set -- "$@" -v "$disk_tmp:/tmp"
fi

if [ "$in_dir" = "$out_dir" ]; then
  # 同じディレクトリなら 1 回だけ rw でマウント
  set -- "$@" -v "$out_dir:$out_dir:rw"
else
  # 入力ディレクトリは読み取り専用、出力先ディレクトリは書き込み可能でマウント
  set -- "$@" -v "$in_dir:$in_dir:ro" -v "$out_dir:$out_dir:rw"
fi
# コンテナのカレントディレクトリを出力先に合わせる。
set -- "$@" -w "$out_dir"

# ホスト環境から既知の現像オプションをコンテナへ引き継ぐ
# 変数名ごとにホスト側の値を確認し、設定済みの場合だけ -e に渡す
for var in \
  OUTPUT_MODE EXPOSURE_EV LOCAL_TONE_STRENGTH CONTRAST SATURATION \
  SHADOWS HIGHLIGHTS WHITES BLACKS CLARITY DEHAZE \
  WB_TEMPERATURE WB_TINT NOISE_REDUCTION NR_EDGE NR_COLOR \
  LENS_PROFILE LENS_CAMERA HDR_MAX_NITS MAX_DIM \
  JPEG_QUALITY GAINMAP_QUALITY GAINMAP_SCALE THREADS VERBOSE
do
  eval "is_set=\${$var+yes}"
  if [ "${is_set:-}" = "yes" ]; then
    eval "val=\${$var}"
    # shellcheck disable=SC2154  # val は上の eval で動的に生成
    set -- "$@" -e "$var=$val"
  fi
done

set -- "$@" "$IMAGE" "$in_abs" "$out_abs"
"$@"
