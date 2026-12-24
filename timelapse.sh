#!/bin/sh -eu

# timelapse.sh - HDR10 (PQ/BT.2020) の PNG 連番を HDR10 H.265 MP4 にする汎用エンコーダ
#
# 解像度は入力 PNG のまま。レベルは指定せず、VBV (MAXRATE/BUFSIZE) と解像度・
# 出力 fps から x265 に Main tier の準拠レベルを自動選択させる (high-tier=0)。
# 出力サイズの上限は MAXRATE で決まる (目安: 秒数 x MAXRATE / 8)。
# ノイズの多い 6K 夜景などは X265_EXTRA で x265 パラメータを追加する。
#
## 使い方:
##   ./timelapse.sh <frames_dir> <output.mp4>
##   frames_dir に frame_0001.png のような連番 PNG が必要
## 環境変数:
##   FPS_IN=10           入力 PNG 1 枚の表示ペース (入力 fps、既定 10)
##   FPS_OUT=30          出力 fps (既定 30)
##   FRAME_PATTERN=frame_%04d.png  入力ファイル名パターン
##   PRESET=slow         libx265 プリセット
##   CRF=22              CRF (0..51、小さいほど高画質・大容量)
##   MAXRATE=40M         VBV 最大ビットレート (容量上限と自動レベル判定に使う)
##   BUFSIZE=40M         VBV バッファサイズ
##   PEAK_NITS=1000      mastering display 最大輝度 / MaxCLL (nit)
##   MAXFALL=400         MaxFALL (nit)
##   X265_EXTRA=         追加の x265 パラメータ (コロン区切り)
##   FFMPEG_IMAGE=lscr.io/linuxserver/ffmpeg:latest  Docker イメージ
##   FFMPEG_LOCAL=1      Docker を使わずローカルの ffmpeg を使う (libx265 必要)
## 例:
##   ./timelapse.sh frames_hdr10 timelapse_hdr10.mp4
##   FPS_IN=1 CRF=24 PEAK_NITS=800 MAXFALL=300 ./timelapse.sh frames_hdr10 out.mp4
##   CRF=27 PEAK_NITS=1000 MAXFALL=300 \
##     X265_EXTRA="aq-mode=3:aq-strength=0.8:psy-rd=0.2:psy-rdoq=0.2:nr-intra=300:nr-inter=300:ref=3:bframes=3:slices=4:keyint=120:min-keyint=30" \
##     ./timelapse.sh frames_hdr10 timelapse_hdr10_6k.mp4
##   FFMPEG_LOCAL=1 ./timelapse.sh frames_hdr10 timelapse_hdr10.mp4

PROG=$(basename "$0")
die() {
  printf '%s: エラー: %s\n' "$PROG" "$*" >&2
  exit 1
}

[ $# -eq 2 ] || {
  grep '^## ' "$0" | sed 's/^## //' >&2
  exit 2
}

frames_dir=$1
output=$2

FPS_IN=${FPS_IN:-10}
FPS_OUT=${FPS_OUT:-30}
FRAME_PATTERN=${FRAME_PATTERN:-frame_%04d.png}
PRESET=${PRESET:-slow}
CRF=${CRF:-22}
MAXRATE=${MAXRATE:-40M}
BUFSIZE=${BUFSIZE:-40M}
PEAK_NITS=${PEAK_NITS:-1000}
MAXFALL=${MAXFALL:-400}
FFMPEG_IMAGE=${FFMPEG_IMAGE:-lscr.io/linuxserver/ffmpeg:latest}
X265_EXTRA=${X265_EXTRA:-}
FFMPEG_LOCAL=${FFMPEG_LOCAL:-0}

validate_int() {
  name=$1
  value=$2
  min=$3
  max=$4
  case $value in
    ''|*[!0-9]*) die "$name は整数で指定してください: $value" ;;
  esac
  if [ "$value" -lt "$min" ] || [ "$value" -gt "$max" ]; then
    die "$name は $min..$max で指定してください: $value"
  fi
}

validate_rate() {
  name=$1
  value=$2
  case $value in
    ''|*[!0-9kKmMgG]*) die "$name は 40M のような数値+単位で指定してください: $value" ;;
  esac
}

validate_fps() {
  name=$1
  value=$2
  case $value in
    ''|*[!0-9/]*) die "$name は 30 や 1/2 のような数値で指定してください: $value" ;;
  esac
}

validate_int PEAK_NITS "$PEAK_NITS" 1 10000
validate_int MAXFALL "$MAXFALL" 1 65535
validate_rate MAXRATE "$MAXRATE"
validate_rate BUFSIZE "$BUFSIZE"
validate_fps FPS_IN "$FPS_IN"
validate_fps FPS_OUT "$FPS_OUT"
case $CRF in
  ''|*[!0-9.]*) die "CRF は数値で指定してください: $CRF" ;;
esac
case $FRAME_PATTERN in
  *%*) ;;
  *) die "FRAME_PATTERN に %04d などの連番指定がありません: $FRAME_PATTERN" ;;
esac

[ -d "$frames_dir" ] || die "連番ディレクトリが見つかりません: $frames_dir"
frames_abs=$(CDPATH='' cd -- "$frames_dir" && pwd -P) ||
  die "連番ディレクトリを解決できません: $frames_dir"

out_dir_arg=$(dirname -- "$output")
[ -d "$out_dir_arg" ] || die "出力先ディレクトリが見つかりません: $out_dir_arg"
out_dir=$(CDPATH='' cd -- "$out_dir_arg" && pwd -P) ||
  die "出力先ディレクトリを解決できません: $out_dir_arg"
out_base=$(basename -- "$output")
case $out_base in
  ""|.|..) die "出力ファイル名が不正です: $output" ;;
esac
[ ! -d "$output" ] || die "出力先がディレクトリです: $output"
out_abs="$out_dir/$out_base"

# mastering display の最大輝度は 0.0001 nit 単位
MASTER_MAX=$(printf '%s0000' "$PEAK_NITS" | sed 's/^0*//')

# 色情報は x265 の VUI と ffmpeg のコンテナタグで揃える。
# レベル指定は入れない (VBV と解像度から x265 が自動選択する)。
PARAMS="colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited"
PARAMS="$PARAMS:master-display=G(8500,39850)B(6550,2300)R(35400,14600)WP(15635,16450)L(${MASTER_MAX},1)"
PARAMS="$PARAMS:max-cll=${PEAK_NITS},${MAXFALL}"
PARAMS="$PARAMS:repeat-headers=1:aud=1:open-gop=0:high-tier=0"
if [ -n "$X265_EXTRA" ]; then
  PARAMS="$PARAMS:$X265_EXTRA"
fi

if [ "$FFMPEG_LOCAL" = "1" ]; then
  command -v ffmpeg >/dev/null 2>&1 ||
    die "ffmpeg コマンドが見つかりません (libx265 対応が必要です)"
  run_ffmpeg() {
    ffmpeg "$@"
  }
else
  command -v docker >/dev/null 2>&1 ||
    die "docker コマンドが見つかりません (ローカル実行は FFMPEG_LOCAL=1)"
  if [ "$frames_abs" = "$out_dir" ]; then
    run_ffmpeg() {
      docker run --rm \
        -v "$out_dir:$out_dir" -w "$out_dir" \
        -e PUID="$(id -u)" -e PGID="$(id -g)" \
        "$FFMPEG_IMAGE" "$@"
    }
  else
    run_ffmpeg() {
      docker run --rm \
        -v "$frames_abs:$frames_abs:ro" \
        -v "$out_dir:$out_dir" \
        -w "$out_dir" \
        -e PUID="$(id -u)" -e PGID="$(id -g)" \
        "$FFMPEG_IMAGE" "$@"
    }
  fi
fi

run_ffmpeg -y -hide_banner \
  -framerate "$FPS_IN" -i "$frames_abs/$FRAME_PATTERN" \
  -vf "scale=in_range=full:out_range=limited:out_color_matrix=bt2020:flags=accurate_rnd+full_chroma_int,format=yuv420p10le,fps=$FPS_OUT" \
  -c:v libx265 -preset "$PRESET" -crf "$CRF" -profile:v main10 \
  -maxrate "$MAXRATE" -bufsize "$BUFSIZE" \
  -x265-params "$PARAMS" \
  -color_primaries bt2020 -color_trc smpte2084 \
  -colorspace bt2020nc -color_range tv \
  -tag:v hvc1 -movflags +faststart \
  "$out_abs"
