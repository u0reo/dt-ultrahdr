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
##   TMPDIR=<dir>       一時ファイルの親ディレクトリ。指定するとそのホスト側
##                      ディレクトリ配下を /tmp にマウントする
##   KEEP_TEMP=1        一時ファイルをコンテナ終了後もホスト側に保持する
##   ULTRAHDR_APP=<path> 使用する ultrahdr_app。コンテナ内蔵のバイナリを
##                      読み取り専用マウントで差し替える
##   OUTPUT_MODE, EXPOSURE_EV, CAMERA_LOOK, LOCAL_TONE_STRENGTH, CONTRAST,
##   SATURATION, SHADOWS, HIGHLIGHTS, WHITES, BLACKS, CLARITY, DEHAZE,
##   WB_TEMPERATURE, WB_TINT, NOISE_REDUCTION, NR_EDGE, NR_COLOR,
##   LENS_PROFILE, LENS_CAMERA, HDR_MAX_NITS, MAX_DIM, JPEG_QUALITY,
##   GAINMAP_QUALITY, GAINMAP_SCALE, THREADS, VERBOSE
##                      設定するとコンテナへ -e で渡す
## 例:
##   ./docker-run.sh photo.arw out.jpg
##   OUTPUT_MODE=srgb MAX_DIM=2048 ./docker-run.sh photo.arw out.jpg
##   CAMERA_LOOK=auto OUTPUT_MODE=srgb ./docker-run.sh photo.arw out.jpg
##   OUTPUT_MODE=hdr10 ./docker-run.sh photo.dng frame_0001.png
##   DT_DISK_TMP=1 ./docker-run.sh photo.arw out.jpg
##   TMPDIR="$PWD/.tmp" KEEP_TEMP=1 ./docker-run.sh photo.arw out.jpg
##   DT_IMAGE=ghcr.io/u0reo/dt-ultrahdr ./docker-run.sh photo.arw out.jpg

PROG=$(basename "$0")
die() {
  printf '%s: エラー: %s\n' "$PROG" "$*" >&2
  exit 1
}

command -v docker >/dev/null 2>&1 || die "docker コマンドが見つかりません"

IMAGE=${DT_IMAGE:-}
keep_temp=0
if [ "${KEEP_TEMP:-0}" = "1" ]; then
  keep_temp=1
fi
host_tmpdir=${TMPDIR:-}
USE_TMPFS=1
if [ "$keep_temp" = 1 ] || [ -n "$host_tmpdir" ] || [ "${DT_DISK_TMP:-0}" = "1" ]; then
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

# ULTRAHDR_APP がホスト側で指定された場合はコンテナ内の内蔵バイナリを差し替える
app_path=""
if [ -n "${ULTRAHDR_APP:-}" ]; then
  app_path=$ULTRAHDR_APP
  if [ ! -x "$app_path" ]; then
    app_resolved=$(command -v -- "$ULTRAHDR_APP" 2>/dev/null || true)
    [ -n "$app_resolved" ] || die "ULTRAHDR_APP が実行可能ファイルではありません: $ULTRAHDR_APP"
    app_path=$app_resolved
  fi
  app_dir=$(CDPATH='' cd -- "$(dirname -- "$app_path")" && pwd -P) \
    || die "ULTRAHDR_APP のディレクトリを解決できません: $app_path"
  app_path="$app_dir/$(basename -- "$app_path")"
  [ -x "$app_path" ] || die "ULTRAHDR_APP が実行可能ファイルではありません: $ULTRAHDR_APP"
fi

# イメージの決定
if [ -z "$IMAGE" ]; then
  if docker image inspect dt-ultrahdr >/dev/null 2>&1; then
    IMAGE=dt-ultrahdr
  else
    IMAGE=ghcr.io/u0reo/dt-ultrahdr
  fi
fi

# ディスク上の一時ディレクトリが必要な場合はホスト側に作る。
# TMPDIR が指定されていればその配下、なければ /var/tmp を使う。
disk_tmp=""
cleanup() {
  if [ -n "$disk_tmp" ] && [ "$keep_temp" != 1 ]; then
    rm -rf "$disk_tmp"
  fi
}
trap cleanup EXIT HUP INT TERM

if [ "$USE_TMPFS" = 0 ]; then
  if [ -n "$host_tmpdir" ]; then
    tmp_parent=$host_tmpdir
  else
    tmp_parent=/var/tmp
  fi
  [ -d "$tmp_parent" ] || die "一時ディレクトリの親が見つかりません: $tmp_parent"
  tmp_parent=$(CDPATH='' cd -- "$tmp_parent" && pwd -P) \
    || die "一時ディレクトリの親を解決できません: $tmp_parent"
  disk_tmp=$(mktemp -d "$tmp_parent/dt-ultrahdr-docker.XXXXXX") \
    || die "一時ディレクトリを作成できません: $tmp_parent"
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
  set -- "$@" --tmpfs "/tmp:rw,nosuid,nodev,size=1g"
else
  # TMPDIR または DT_DISK_TMP=1 で作ったディスク上の一時ディレクトリを /tmp にマウント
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

# ULTRAHDR_APP をコンテナ内蔵バイナリの位置へ読み取り専用マウントで差し替える
if [ -n "$app_path" ]; then
  set -- "$@" -v "$app_path:/usr/local/bin/ultrahdr_app:ro" \
    -e "ULTRAHDR_APP=/usr/local/bin/ultrahdr_app"
fi

# ホスト環境から既知の現像オプションをコンテナへ引き継ぐ
# 変数名ごとにホスト側の値を確認し、設定済みの場合だけ -e に渡す
for var in \
  OUTPUT_MODE EXPOSURE_EV CAMERA_LOOK LOCAL_TONE_STRENGTH CONTRAST SATURATION \
  SHADOWS HIGHLIGHTS WHITES BLACKS CLARITY DEHAZE \
  WB_TEMPERATURE WB_TINT NOISE_REDUCTION NR_EDGE NR_COLOR \
  LENS_PROFILE LENS_CAMERA HDR_MAX_NITS MAX_DIM \
  JPEG_QUALITY GAINMAP_QUALITY GAINMAP_SCALE THREADS VERBOSE KEEP_TEMP
do
  eval "is_set=\${$var+yes}"
  if [ "${is_set:-}" = "yes" ]; then
    eval "val=\${$var}"
    # shellcheck disable=SC2154  # val は上の eval で動的に生成
    set -- "$@" -e "$var=$val"
  fi
done

if [ "$keep_temp" = 1 ]; then
  printf '%s: 一時ファイルを保持します: %s\n' "$PROG" "$disk_tmp" >&2
fi

set -- "$@" "$IMAGE" "$in_abs" "$out_abs"
"$@"
