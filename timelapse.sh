#!/bin/sh -eu

# timelapse.sh - HDR10 (PQ/BT.2020) の PNG 連番を HDR10 H.265 MP4 にする汎用エンコーダ
#
# 解像度は入力 PNG のまま。レベルは指定せず、VBV (MAXRATE/BUFSIZE) と解像度・
# 出力 fps から x265 に Main tier の準拠レベルを自動選択させる (high-tier=0)。
# 出力サイズの上限は MAXRATE で決まる (目安: 秒数 x MAXRATE / 8)。
# PEAK_NITS / MAXFALL の既定は auto で、入力 PNG の 16bit PQ 値から自動計算する。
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
##   PEAK_NITS=auto      mastering display 最大輝度 / MaxCLL (nit)
##                       auto は入力 PNG の最大ピクセル輝度から計算 (整数で上書き可)
##   MAXFALL=auto        MaxFALL (nit)
##                       auto は入力 PNG のフレーム平均輝度の最大から計算 (整数で上書き可)
##   X265_EXTRA=         追加の x265 パラメータ (コロン区切り)
##   FFMPEG_IMAGE=lscr.io/linuxserver/ffmpeg:latest  Docker イメージ
##   FFMPEG_LOCAL=1      Docker を使わずローカルの ffmpeg を使う (libx265 必要)
## 自動計算には python3 と numpy が必要。PEAK_NITS / MAXFALL を両方数値指定すると
## 自動計算を行わない。
## 例:
##   ./timelapse.sh frames_hdr10 timelapse_hdr10.mp4
##   FPS_IN=1 CRF=24 PEAK_NITS=800 MAXFALL=300 ./timelapse.sh frames_hdr10 out.mp4
##   CRF=27 \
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
PEAK_NITS=${PEAK_NITS:-auto}
MAXFALL=${MAXFALL:-auto}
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

need_peak=0
need_fall=0
case $PEAK_NITS in
  auto) need_peak=1 ;;
  *) validate_int PEAK_NITS "$PEAK_NITS" 1 10000 ;;
esac
case $MAXFALL in
  auto) need_fall=1 ;;
  *) validate_int MAXFALL "$MAXFALL" 1 65535 ;;
esac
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

if [ "$need_peak" = 1 ] || [ "$need_fall" = 1 ]; then
  command -v python3 >/dev/null 2>&1 ||
    die "自動計算には python3 が必要です (PEAK_NITS / MAXFALL を数値指定すると省略できます)"
  python3 -c 'import numpy' >/dev/null 2>&1 ||
    die "自動計算には Python の numpy が必要です (PEAK_NITS / MAXFALL を数値指定すると省略できます)"

  printf '%s: 入力 PNG から PEAK_NITS / MAXFALL を自動計算しています...\n' "$PROG" >&2

  PYCODE=$(cat <<'PY'
import math
import os
import re
import struct
import sys
import numpy as np

frames_abs = os.environ["TL_FRAMES_ABS"]
pattern = os.environ["TL_FRAME_PATTERN"]
need_peak = os.environ["TL_NEED_PEAK"] == "1"
need_fall = os.environ["TL_NEED_FALL"] == "1"

# FRAME_PATTERN (%04d など) から入力ファイル名の正規表現を作る
parts = []
i = 0
while i < len(pattern):
    if pattern.startswith("%%", i):
        parts.append("%")
        i += 2
        continue
    if pattern[i] == "%":
        m = re.match(r"%0?(\d*)d", pattern[i:])
        if m:
            width = m.group(1)
            if width:
                parts.append(r"\d{%d,}" % int(width))
            else:
                parts.append(r"\d+")
            i += m.end()
            continue
    parts.append(re.escape(pattern[i]))
    i += 1
rx = re.compile("^" + "".join(parts) + "$")

try:
    names = sorted(n for n in os.listdir(frames_abs) if rx.match(n))
except OSError as e:
    raise SystemExit("エラー: 入力ディレクトリを読めません: %s" % e)
if not names:
    raise SystemExit("エラー: 入力 PNG が見つかりません: %s/%s"
                     % (frames_abs, pattern))

first = os.path.join(frames_abs, names[0])
try:
    with open(first, "rb") as f:
        if f.read(8) != b"\x89PNG\r\n\x1a\n":
            raise SystemExit("エラー: PNG ではありません: " + first)
        length, chunk = struct.unpack(">I4s", f.read(8))
        if chunk != b"IHDR" or length < 13:
            raise SystemExit("エラー: PNG に IHDR がありません: " + first)
        ihdr = f.read(length)
        width, height, bit_depth, color_type = struct.unpack(">IIBB", ihdr[:10])
except OSError as e:
    raise SystemExit("エラー: PNG を開けません: %s" % e)

if bit_depth != 16 or color_type not in (2, 6):
    raise SystemExit(
        "エラー: 16bit RGB PNG が必要です (%s: %dbit color_type=%d)"
        % (first, bit_depth, color_type))
if width <= 0 or height <= 0:
    raise SystemExit("エラー: PNG のサイズが不正です: " + first)

M1 = np.float32(2610.0 / 16384.0)
M2 = np.float32(2523.0 / 4096.0 * 128.0)
C1 = np.float32(3424.0 / 4096.0)
C2 = np.float32(2413.0 / 4096.0 * 32.0)
C3 = np.float32(2392.0 / 4096.0 * 32.0)


def pq_nits(code):
    p = (code / 65535.0) ** (1.0 / float(M2))
    if p <= float(C1):
        return 0.0
    return 10000.0 * ((p - float(C1)) / (float(C2) - float(C3) * p)) ** (1.0 / float(M1))


def pq_linear(codes):
    v = codes.astype(np.float32) * np.float32(1.0 / 65535.0)
    p = np.power(v, np.float32(1.0) / M2)
    return np.power(
        np.maximum(p - C1, np.float32(0.0)) / (C2 - C3 * p),
        np.float32(1.0) / M1)


pixels = width * height
frame_bytes = pixels * 6
chunk_pixels = 2_000_000
total_files = len(names)
peak_code = 0
max_fall = 0.0
count = 0
stdin = sys.stdin.buffer


def read_frame(n):
    data = stdin.read(n)
    if not data:
        return b""
    if len(data) == n:
        return data
    parts = [data]
    got = len(data)
    while got < n:
        more = stdin.read(n - got)
        if not more:
            break
        parts.append(more)
        got += len(more)
    return b"".join(parts)


while True:
    raw = read_frame(frame_bytes)
    if not raw:
        break
    if len(raw) != frame_bytes:
        raise SystemExit("エラー: デコード出力が途中で切れました (%d フレーム目)"
                         % (count + 1))
    count += 1
    codes = np.frombuffer(raw, dtype="<u2")
    code_max = int(codes.max())
    if code_max > peak_code:
        peak_code = code_max
    if need_fall:
        px = codes.reshape(-1, 3)
        total = 0.0
        for start in range(0, pixels, chunk_pixels):
            lin = pq_linear(px[start:start + chunk_pixels])
            y = (np.float32(0.2627) * lin[:, 0] +
                 np.float32(0.6780) * lin[:, 1] +
                 np.float32(0.0593) * lin[:, 2])
            total += float(y.sum(dtype=np.float64))
        fall = total / pixels * 10000.0
        if fall > max_fall:
            max_fall = fall
    step = max(1, total_files // 10)
    if count == 1 or count % step == 0:
        print("解析: %d/%d フレーム" % (count, total_files), file=sys.stderr)

if count == 0:
    raise SystemExit("エラー: PNG 連番をデコードできませんでした: %s/%s"
                     % (frames_abs, pattern))

peak_nits_float = pq_nits(peak_code)
# 16bit 量子化による整数直上への微差を丸め、表示（小数 1 桁）と切り上げを揃える
peak_auto = max(1, int(math.ceil(round(peak_nits_float, 1))))
fall_auto = (max(1, int(math.ceil(round(max_fall, 1))))
             if need_fall else 0)

# shell 側で使う値だけを stdout に出す (1 行目 = PEAK_NITS、2 行目 = MAXFALL)
print(peak_auto if need_peak else 0)
print(fall_auto if need_fall else 0)

summary = "解析完了: %d フレーム, 最大ピーク=%.1f nit" % (count, peak_nits_float)
if need_fall:
    summary += ", 最大フレーム平均=%.1f nit" % max_fall
print(summary, file=sys.stderr)
PY
)

  auto_stats=$(
    run_ffmpeg -v error -framerate "$FPS_IN" \
      -i "$frames_abs/$FRAME_PATTERN" \
      -f rawvideo -pix_fmt rgb48le - |
    TL_FRAMES_ABS="$frames_abs" \
    TL_FRAME_PATTERN="$FRAME_PATTERN" \
    TL_NEED_PEAK="$need_peak" \
    TL_NEED_FALL="$need_fall" \
    python3 -c "$PYCODE"
  ) || die "PEAK_NITS / MAXFALL の自動計算に失敗しました"

  auto_peak=$(printf '%s\n' "$auto_stats" | sed -n '1p')
  auto_fall=$(printf '%s\n' "$auto_stats" | sed -n '2p')
  if [ "$need_peak" = 1 ]; then
    PEAK_NITS=$auto_peak
  fi
  if [ "$need_fall" = 1 ]; then
    MAXFALL=$auto_fall
  fi
  validate_int PEAK_NITS "$PEAK_NITS" 1 10000
  validate_int MAXFALL "$MAXFALL" 1 65535
  printf '%s: 自動計算: PEAK_NITS=%s, MAXFALL=%s\n' "$PROG" "$PEAK_NITS" "$MAXFALL" >&2
fi

if [ "$MAXFALL" -gt "$PEAK_NITS" ]; then
  die "MAXFALL ($MAXFALL) が PEAK_NITS ($PEAK_NITS) を超えています"
fi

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
