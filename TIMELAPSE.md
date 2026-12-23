# ffmpeg でタイムラプスを作る（HDR10 / SDR）

`dt-ultrahdr` は現像した静止画を書き出すだけで、動画化は行いません。
ここでは `OUTPUT_MODE=hdr10` で書き出した 16bit PNG 連番を ffmpeg で
**HDR10 の H.265 MP4** にする手順と、SDR（sRGB JPEG）から作る手順をまとめます。
ffmpeg は外部ツールとして使うため、ヘルパースクリプトは用意していません。

## 出力形式の違い

| モード | 出力 | 用途 |
| --- | --- | --- |
| `OUTPUT_MODE=ultrahdr`（既定） | Display P3 の Ultra HDR JPEG | 静止画の配布・閲覧 |
| `OUTPUT_MODE=srgb` | SDR sRGB JPEG | SDR 動画・SNS 向け |
| `OUTPUT_MODE=hdr10` | 16bit RGB PNG（PQ / BT.2020、full range） | HDR10 動画の連番フレーム |

- `hdr10` の PNG は **SMPTE ST 2084 (PQ) で符号化した BT.2020 の RGB** です。
  10bit ではなく 16bit で保持するので、ffmpeg 側で 10bit YUV に変換します。
- PNG には `cICP` チャンク（BT.2020 / PQ / RGB / full range）と、適用オプションを記録した `Comment`（`tEXt`）が入ります。
  元 RAW の EXIF/GPS は付与しません。
- Ultra HDR JPEG を ffmpeg に渡すとゲインマップが無視され SDR ベース画像になります。
  HDR10 動画にするときは必ず `OUTPUT_MODE=hdr10` の PNG を使ってください。

## 1. HDR10 用の連番 PNG を作る

### ローカルで実行する場合

`dt-ultrahdr.py` を使います（`docker-run.sh` ではなく直接実行）。
デフォルト値の環境変数は省略しています。

```sh
mkdir -p frames_hdr10
i=0
for f in interval_raw/*.dng; do
  i=$((i+1))
  OUTPUT_MODE=hdr10 ./dt-ultrahdr.py "$f" "frames_hdr10/frame_$(printf '%04d' "$i").png"
done
```

- 出力は `frames_hdr10/frame_0001.png` のような 4 桁連番になります。
- ファイル名順に並べています。順番を変えたい場合は連番の振り方を調整してください。
- 各画像の処理結果に `ピーク=xxxx.x nit` が表示されます。ヘッダの `max-cll` や mastering display の輝度を決める目安になります。
- `HDR_MAX_NITS=auto`（既定）は PQ 上限の 10000 nit までクリップせず保持し、実際のピーク nit を表示します。
  明るさの上限を固定したい場合は `HDR_MAX_NITS=1000` のように数値で指定します。（格子状のハイライトがその値でクリップされます）
- 2000×2000 のまま出力する場合は `MAX_DIM` を指定しません。（既定 0 = 元サイズ）

### Docker で現像する場合

```sh
mkdir -p frames_hdr10
i=0
for f in interval_raw/*.dng; do
  i=$((i+1))
  OUTPUT_MODE=hdr10 ./docker-run.sh "$f" "frames_hdr10/frame_$(printf '%04d' "$i").png"
done
```

### 複数枚を並列で現像する場合

入力ファイル名の順を保ったまま連番を振り、`xargs -P` で複数プロセスを並列実行します。
`THREADS` は 1 プロセス内の darktable / トーンマップ処理 / HDR10 PNG 圧縮のスレッド数です。
`-P` と `THREADS` の積が論理 CPU 数を超えないようにします（8 コア / 16 スレッドなら
`-P 4`・`THREADS=4` が目安。メモリが少ない場合は `-P` を下げます）。

ローカル:

```sh
mkdir -p frames_hdr10 .tmp
i=0
for f in interval_raw/*.dng; do
  i=$((i+1))
  printf '%s\0%s\0' "$i" "$f"
done | TMPDIR="$PWD/.tmp" THREADS=4 xargs -0 -n 2 -P 4 sh -c '
  n=$1
  src=$2
  OUTPUT_MODE=hdr10 ./dt-ultrahdr.py "$src" "frames_hdr10/frame_$(printf "%04d" "$n").png"
' _
```

Docker:

```sh
mkdir -p frames_hdr10
i=0
for f in interval_raw/*.dng; do
  i=$((i+1))
  printf '%s\0%s\0' "$i" "$f"
done | THREADS=4 xargs -0 -n 2 -P 4 sh -c '
  n=$1
  src=$2
  OUTPUT_MODE=hdr10 DT_DISK_TMP=1 ./docker-run.sh "$src" "frames_hdr10/frame_$(printf "%04d" "$n").png"
' _
```

- 並列実行時は `/tmp` が tmpfs だと PFM で RAM を消費するため、ローカルは `TMPDIR` をディスクへ、Docker は `DT_DISK_TMP=1` にしています。
- 出力は `frames_hdr10/frame_0001.png` のような 4 桁連番です。

## 2. HDR10 の H.265 MP4 にする（ローカル）

入力の `-framerate` は「1 枚を何秒で表示するか」に合わせて自由に変えられます。
（例: `-framerate 1` なら 1 秒に 1 枚のペースのまま `fps=30` で 30fps の動画になります）
詳しくは「4. フレームレートの調整」を参照してください。
解像度は指定していないので、PNG の 2000×2000 がそのまま維持されます。

```sh
ffmpeg -y -hide_banner \
  -framerate 30 -i frames_hdr10/frame_%04d.png \
  -vf "fps=30,scale=in_range=full:out_range=limited:out_color_matrix=bt2020:flags=accurate_rnd+full_chroma_int,format=yuv420p10le" \
  -c:v libx265 -preset slow -crf 16 -profile:v main10 \
  -x265-params "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited:master-display=G(8500,39850)B(6550,2300)R(35400,14600)WP(15635,16450)L(30000000,1):max-cll=3000,400:repeat-headers=1" \
  -color_primaries bt2020 -color_trc smpte2084 \
  -colorspace bt2020nc -color_range tv \
  -tag:v hvc1 -movflags +faststart \
  timelapse_hdr10.mp4
```

各オプションの意味:

- `-framerate 30` … 入力 PNG のフレーム間隔（fps）、`-i` の前に置くのが重要です。
  この値を変えると 1 枚あたりの表示時間を調整できます（後述）。
- `-vf "fps=30,scale=...,format=yuv420p10le"` … 出力を 30fps に固定し、
  PNG の full-range RGB を BT.2020 の限定レンジ YUV 4:2:0 10bit に変換します。
  `out_color_matrix=bt2020` で BT.2020 の YCbCr 行列を明示しています。
- `-c:v libx265 -profile:v main10` … H.265 / HEVC の Main 10。
- `-crf 16` … 画質と容量のバランス。星景は 14〜18 程度が目安です（小さいほど高画質・大容量）。
- `-preset slow` は時間がかかる場合 `medium` に。
- `-pix_fmt` は `-vf` 内の `format=yuv420p10le` で指定しています。`-pix_fmt yuv420p10le` を併記しても構いません。
- `-x265-params` … HDR10 のカラーメタデータです。
  - `colorprim=bt2020` / `transfer=smpte2084` / `colormatrix=bt2020nc` / `range=limited`
  - `master-display=...L(30000000,1)` … BT.2020 の色域、最小 0.0001 nit、最大 3000 nit を想定した mastering display メタデータ。
  - `max-cll=3000,400` … MaxCLL / MaxFALL（nits）の目安。
    実際のピークに合わせて調整するか、厳密な値が不要なら `max-cll` 自体を省略しても構いません。
  - `repeat-headers=1` … 各キーフレームに VPS/SPS/PPS を入れて再生互換性を上げます。
- `-color_primaries bt2020 -color_trc smpte2084 -colorspace bt2020nc -color_range tv`
  … MP4 の `colr` などに記録するカラー情報です。`-x265-params` と揃えてください。
- `-tag:v hvc1` … Apple 環境（QuickTime / Safari / iOS など）での再生互換用。
- `-movflags +faststart` … MP4 の moov を先頭へ移動し、ストリーミング再生しやすくします。

`max-cll` と mastering display の輝度は、1. の実行時に表示された最大ピーク nit を目安に決めてください。
たとえば 1000 nit 級に収めるなら `L(10000000,1)` と `max-cll=1000,...`、3000 nit 級なら `L(30000000,1)` と `max-cll=3000,...` です。
`HDR_MAX_NITS=1000` で現像した場合はピークが 1000 nit を超えないので、メタデータも 1000 nit に揃えると整合します。

## 3. Docker 版 ffmpeg で HDR10 にエンコードする

```sh
docker run --rm \
  -v "$PWD:$PWD" -w "$PWD" \
  -e PUID="$(id -u)" -e PGID="$(id -g)" \
  lscr.io/linuxserver/ffmpeg:latest \
  -y -hide_banner \
  -framerate 30 -i frames_hdr10/frame_%04d.png \
  -vf "fps=30,scale=in_range=full:out_range=limited:out_color_matrix=bt2020:flags=accurate_rnd+full_chroma_int,format=yuv420p10le" \
  -c:v libx265 -preset slow -crf 16 -profile:v main10 \
  -x265-params "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited:master-display=G(8500,39850)B(6550,2300)R(35400,14600)WP(15635,16450)L(30000000,1):max-cll=3000,400:repeat-headers=1" \
  -color_primaries bt2020 -color_trc smpte2084 \
  -colorspace bt2020nc -color_range tv \
  -tag:v hvc1 -movflags +faststart \
  timelapse_hdr10.mp4
```

- 出力先をカレントディレクトリにしているため、`-v "$PWD:$PWD" -w "$PWD"` で同じパスとしてマウントしています。
- イメージに libx265 が入っているか確認する場合:

  ```sh
  docker run --rm lscr.io/linuxserver/ffmpeg:latest -hide_banner -encoders | grep libx265
  ```

- 別の ffmpeg イメージを使う場合は、そのイメージのエントリポイントに合わせて
  コマンド引数を調整してください。`jrottenberg/ffmpeg` なども利用できます。

## 4. フレームレートの調整

出力動画の fps は **30fps 固定**です。表示ペースは入力側の `-framerate` で決めます。
`-framerate` は PNG 1 枚を何 fps として並べるか（1 枚あたりの表示時間）なので、24 でも 12 でも 1 でも `1/2` でも自由に設定できます。

30fps への変換は `fps=30` フィルタが行います。
`-framerate` が 30 未満なら同じ絵を繰り返して 30fps に埋め、30 を超える場合は 30fps に間引きます。
そのため、すべての画像を 1 枚ずつ見せたい場合は `-framerate` を 30 以下にしてください。

例: 1 秒に 1 枚（`-framerate 1`）の 6 枚を、30fps の 6 秒動画にする場合:

```sh
ffmpeg -y -hide_banner \
  -framerate 1 -i frames_hdr10/frame_%04d.png \
  -vf "fps=30,scale=in_range=full:out_range=limited:out_color_matrix=bt2020:flags=accurate_rnd+full_chroma_int,format=yuv420p10le" \
  -c:v libx265 -preset slow -crf 16 -profile:v main10 \
  -x265-params "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited:master-display=G(8500,39850)B(6550,2300)R(35400,14600)WP(15635,16450)L(30000000,1):max-cll=3000,400:repeat-headers=1" \
  -color_primaries bt2020 -color_trc smpte2084 \
  -colorspace bt2020nc -color_range tv \
  -tag:v hvc1 -movflags +faststart \
  timelapse_hdr10_1fps_30p.mp4
```

- `-framerate 1` で 6 枚 = 6 秒の入力タイムラインになり、`fps=30` で各コマを 30 回ずつ繰り返して 180 フレーム・30fps・6 秒の動画になります。
- 0.5fps（2 秒に 1 枚）にしたい場合は `-framerate 1/2` にします。（6 枚なら 12 秒、30fps で 360 フレーム）
- `fps` フィルタは `scale` より前に置いてください。（先にフレームを増やしてから色変換・YUV 変換する順番です）
- 30 の約数（30, 15, 10, 6, 5, 3, 2, 1 など）を指定すると、各コマの表示時間が均等になります。
  24 のような約数でない値でも動作しますが、フレームの重複間隔がわずかに不揃いになります。

目安:

| 1 枚の表示ペース | 入力 `-framerate` | 出力 fps | 6 枚の長さ |
| ---: | ---: | ---: | ---: |
| 30fps | 30 | 30fps | 0.2 秒 |
| 24fps | 24 | 30fps | 0.25 秒 |
| 12fps | 12 | 30fps | 0.5 秒 |
| 10fps | 10 | 30fps | 0.6 秒 |
| 6fps | 6 | 30fps | 1 秒 |
| 1fps | 1 | 30fps | 6 秒 |
| 0.5fps | `1/2` | 30fps | 12 秒 |

## 5. SDR のタイムラプスを作る場合

SDR は `OUTPUT_MODE=srgb` の JPEG を連番にして、BT.709 の H.265 にします。
HDR10 の PNG を SDR に変換するより、`srgb` 出力を使う方が簡単で色も安定します。

```sh
mkdir -p frames_srgb
i=0
for f in interval_raw/*.dng; do
  i=$((i+1))
  OUTPUT_MODE=srgb ./dt-ultrahdr.py "$f" "frames_srgb/frame_$(printf '%04d' "$i").jpg"
done

ffmpeg -y -hide_banner \
  -framerate 30 -i frames_srgb/frame_%04d.jpg \
  -vf "fps=30,scale=in_range=full:out_range=limited:out_color_matrix=bt709:flags=accurate_rnd+full_chroma_int,format=yuv420p" \
  -c:v libx265 -preset slow -crf 16 \
  -color_primaries bt709 -color_trc bt709 \
  -colorspace bt709 -color_range tv \
  -tag:v hvc1 -movflags +faststart \
  timelapse_sdr.mp4
```

SDR でも HDR10 と同じく出力は 30fps 固定で、表示ペースは `-framerate` で
調整します。「4. フレームレートの調整」を参照してください。

## 6. 書き出し結果の確認

ffprobe でコーデック・解像度・HDR メタデータを確認できます。

```sh
ffprobe -v error -select_streams v:0 \
  -show_entries stream=codec_name,profile,width,height,pix_fmt,r_frame_rate,nb_frames,color_primaries,color_transfer,color_space,color_range \
  -of default=nw=1 timelapse_hdr10.mp4
```

HDR10 の例では次のように表示されます。

- `codec_name=hevc`
- `profile=Main 10`
- `width=2000` / `height=2000`
- `pix_fmt=yuv420p10le`
- `color_primaries=bt2020`
- `color_transfer=smpte2084`
- `color_space=bt2020nc`
- `color_range=tv`

Docker 版 ffmpeg イメージに ffprobe が含まれている場合は、同じように `lscr.io/linuxserver/ffmpeg:latest` のコンテナ内で確認できます。

## 7. 補足・トラブルシューティング

- **色が白っぽい／暗い**: `-vf` の `out_color_matrix=bt2020` と `-color_*` / `-x265-params` の指定が揃っているか確認してください。
  HDR10 を正しく表示するには、HDR 対応のプレイヤー・ディスプレイが必要です。
- **Ultra HDR JPEG を入力にした**: ffmpeg はゲインマップを読まないため SDR のベース画像だけになります。必ず `OUTPUT_MODE=hdr10` の PNG を使います。
- **libx265 がないとエラーになる**: ffmpeg イメージを libx265 入りのものに変更するか、ローカルに libx265 対応の ffmpeg を入れてください。
- **表示ペースを変えたい**: 出力は 30fps 固定のまま、入力の `-framerate` を変更してください。（例: 1 秒に 1 枚なら `-framerate 1`）
  `fps=30` フィルタで各コマが 30fps に保持されます。
- **連番生成が重い・容量が大きい**: `hdr10` の PNG は 16bit RGB なので 1 枚あたり数 MB〜数十 MB になります。
  動画化が終わったら PNG 連番は削除しても構いません。並列現像は README の並列処理を参考にしてください。
- **`HDR_MAX_NITS` の既定**: `auto` は HDR10 では 10000 nit を上限に保持し、実際のピーク nit を表示します。
  メタデータや表示機器に合わせて固定したい場合は `HDR_MAX_NITS=1000` などを指定します。
