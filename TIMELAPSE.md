# ffmpeg でタイムラプスを作る（HDR10 / SDR）

`dt-ultrahdr` は現像した静止画を書き出すだけで、動画化は行いません。
`OUTPUT_MODE=hdr10` で書き出した 16bit PNG 連番は、同梱の `timelapse.sh`
（ffmpeg / libx265）で **HDR10 の H.265 MP4** にできます。
ここでは `timelapse.sh` の使い方と、SDR（sRGB JPEG）から作る手順をまとめます。

`timelapse.sh` は既定で Docker 版 ffmpeg を使い、`FFMPEG_LOCAL=1` でローカルの
ffmpeg に切り替わります。`PEAK_NITS` / `MAXFALL` は既定で `auto` になり、入力 PNG の
16bit PQ 値から自動計算します（ホストに python3 と numpy が必要）。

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
- 各画像の処理結果に `ピーク=xxxx.x nit` が表示されます。`timelapse.sh` は既定で
  入力 PNG から最大ピークと MaxFALL を自動計算するため、通常は手動指定不要です。
- `HDR_MAX_NITS=auto`（既定）は PQ 上限の 10000 nit までクリップせず保持し、実際のピーク nit を表示します。
  明るさの上限を固定したい場合は `HDR_MAX_NITS=1000` のように数値で指定します（格子状のハイライトがその値でクリップされます）。
  `HDR_MAX_NITS=1000` で現像した場合は PNG のピークが 1000 nit 前後に収まり、自動計算の `PEAK_NITS` もそれに合います。
- 解像度は既定で元サイズ（`MAX_DIM=0`）です。縮小する場合だけ `MAX_DIM` を指定します
  （例: `MAX_DIM=2048`）。縮小すると HDR10 動画も軽くなります。
- 16bit RGB PNG は 1 枚あたり数十 MB〜100 MB を超えることがあります。動画化が終わったら削除して構いません。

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

## 2. HDR10 の H.265 MP4 にする（`timelapse.sh`）

```sh
./timelapse.sh frames_hdr10 timelapse_hdr10.mp4
```

- 入力は `frames_hdr10/frame_%04d.png` の 10fps ペース、出力は 30fps、CRF 22 の HDR10 MP4 になります。
- 解像度は入力 PNG のまま（a7III の 6000×4000 など）で、拡大・縮小しません。
- レベルは指定せず、x265 が解像度・出力 fps・VBV から準拠レベルを自動選択します（後述）。
- 出力サイズは `MAXRATE` で上限が決まります（目安: 秒数 × `MAXRATE` ÷ 8 ＋ バッファ余裕）。
- 1 枚の表示ペースは `FPS_IN` で変えられます（「5. フレームレートの調整」参照）。
- `PEAK_NITS` / `MAXFALL` は既定で入力 PNG から自動計算します（最大ピクセル輝度と、
  BT.2020 線形輝度のフレーム平均の最大値）。整数を指定するとそちらで上書きします。

### 環境変数

| 変数 | 既定 | 説明 |
| --- | --- | --- |
| `FPS_IN` | `10` | 入力 PNG 1 枚を何 fps として並べるか（表示ペース）。`1` なら 1 秒に 1 枚、`1/2` なら 2 秒に 1 枚 |
| `FPS_OUT` | `30` | 出力 fps。`fps` フィルタで変換します |
| `FRAME_PATTERN` | `frame_%04d.png` | 入力ファイル名パターン |
| `PRESET` | `slow` | libx265 プリセット |
| `CRF` | `22` | 画質（0..51）。小さいほど高画質・大容量 |
| `MAXRATE` | `40M` | VBV 最大ビットレート。容量上限と自動レベル判定に使います |
| `BUFSIZE` | `40M` | VBV バッファサイズ |
| `PEAK_NITS` | `auto` | mastering display 最大輝度 / MaxCLL（nit）。`auto` は入力 PNG の最大ピクセル輝度から自動計算。整数で上書き可 |
| `MAXFALL` | `auto` | MaxFALL（nit）。`auto` は入力 PNG のフレーム平均輝度（BT.2020 線形）の最大から自動計算。整数で上書き可 |
| `X265_EXTRA` | （空） | 追加の x265 パラメータ（コロン区切り） |
| `FFMPEG_IMAGE` | `lscr.io/linuxserver/ffmpeg:latest` | Docker 版 ffmpeg イメージ |
| `FFMPEG_LOCAL` | `0` | `1` で Docker を使わずローカルの ffmpeg を使う（libx265 対応が必要） |

`./timelapse.sh` を引数なしで実行すると、この使い方と変数一覧が表示されます。
`PEAK_NITS` / `MAXFALL` の自動計算にはホストの python3 と numpy を使います（Docker 実行時も
ホスト側で実行）。両方を数値指定すると自動計算を省略できます。`MAXFALL` の自動計算は
全フレームの全画素を PQ 逆変換するため、6K では時間がかかります。自動値は 16bit PQ 値から
算出して整数 nit に切り上げます。`MAXFALL <= PEAK_NITS` を満たさない指定はエラーになります。

### レベルは指定せず VBV で自動選択させる

`timelapse.sh` は `-level` を付けません。代わりに `-maxrate` / `-bufsize`（VBV）と
`high-tier=0` を渡します。x265 は解像度・出力 fps・VBV から、Main tier で準拠する
最小のレベルを自動選択します。既定の `MAXRATE=40M` / `BUFSIZE=40M` では:

| 入力解像度（30fps 出力） | 自動選択されるレベル |
| --- | --- |
| 3840×2160（4K） | Level 5.1 Main |
| 6000×4000（6K / a7III） | Level 6.0 Main |
| 7680×4320（8K） | Level 6.0 Main |

- VBV の値も自動判定に使われるため、小さい解像度に 40M を指定すると不要に高いレベルになります。
  例: 1920×1080@30 なら `MAXRATE=15M BUFSIZE=15M` で Level 4.1 Main になります。
  解像度に応じて `MAXRATE` / `BUFSIZE` を下げてください。
- `MAXRATE` を変えたら `BUFSIZE` も同程度にします。
- x265 の起動ログに `Main 10 profile, Level-6 (Main tier)` のように出るか、
  `mediainfo` の `Format profile: Main 10@L6@Main` で確認できます。

### 実行例

```sh
# 1 秒に 1 枚のペース、CRF 24、最大 20 Mbps
FPS_IN=1 CRF=24 MAXRATE=20M BUFSIZE=20M ./timelapse.sh frames_hdr10 timelapse_hdr10.mp4

# メタデータを固定したい場合（通常は auto のままで可）
PEAK_NITS=800 MAXFALL=300 ./timelapse.sh frames_hdr10 timelapse_hdr10.mp4

# Docker を使わずローカル ffmpeg で（libx265 対応が必要）
FFMPEG_LOCAL=1 ./timelapse.sh frames_hdr10 timelapse_hdr10.mp4
```

## 3. ショット別チューニング（夜景・高感度の 6K など）

`timelapse.sh` の既定は汎用（CRF 22 / 40M）です。6K（a7III 6000×4000 など）で
高感度・夜景のようにノイズが乗る素材は、現像側と x265 側の両方で粒子を抑えると
容量を大きく下げられます。ここに書く値は一例で、素材・ISO・好みに合わせて調整してください。

### 現像側の見直し

- 既定の `CONTRAST=1` は影側を沈める S カーブなので、夜景で `EXPOSURE_EV=1.5` や
  `BLACKS=50` で無理に持ち上げると、影のノイズも増幅されます。
- `CONTRAST=0` にして EV を下げる方が、同じくらいの明るさでもノイズ・容量が減ります。
- `DEHAZE` はノイズ軽減の後に掛かるため粒子を強調しやすいので、夜景では 0 が無難です。
- `NOISE_REDUCTION` は PQ 変換前のリニア域で効くので容量削減効果が大きいです。
- `HDR_MAX_NITS=1000` で現像するとピークが 1000 nit に収まり、自動計算の `PEAK_NITS` もそれに合います。

```sh
OUTPUT_MODE=hdr10 CONTRAST=0 EXPOSURE_EV=1.0 BLACKS=0 DEHAZE=0 \
  WB_TEMPERATURE=3200K NOISE_REDUCTION=70 NR_EDGE=50 NR_COLOR=60 \
  HDR_MAX_NITS=1000 \
  ./dt-ultrahdr.py 20260411_223910_00.arw frames_hdr10/frame_0001.png
```

`WB_TEMPERATURE` はシーン依存です（上の例は 3200K の夜景向け）。
まず 1 枚だけ現像して `ls -lh` で旧レシピの PNG とサイズを比べると判断しやすいです。

### x265 側の追加パラメータ（`X265_EXTRA`）

旧 PNG のまま（焼き込まれた粒子を抑えめに符号化）:

```sh
CRF=27 \
X265_EXTRA="aq-mode=3:aq-strength=0.8:psy-rd=0.2:psy-rdoq=0.2:nr-intra=300:nr-inter=300:ref=3:bframes=3:slices=4:keyint=120:min-keyint=30" \
./timelapse.sh frames_hdr10 timelapse_hdr10_6k.mp4
```

再現像した PNG 向け（NR 済みなので弱め）:

```sh
CRF=26 \
X265_EXTRA="aq-mode=3:aq-strength=0.8:psy-rd=0.4:psy-rdoq=0.4:nr-intra=100:nr-inter=100:ref=3:bframes=3:slices=4:keyint=120:min-keyint=30" \
./timelapse.sh frames_hdr10 timelapse_hdr10_6k.mp4
```

| パラメータ | 効果 |
| --- | --- |
| `psy-rd` / `psy-rdoq` | 既定 2.0 / 1.0 は細部・粒子を残す方向。下げるほど粒子にビットを割かない（0.2〜0.4 は強め） |
| `nr-intra` / `nr-inter` | x265 内蔵ノイズ除去（0..2000）。現像側 NR ありなら 100 前後、旧 PNG なら 300 前後 |
| `aq-mode=3` / `aq-strength=0.8` | 暗部優先 AQ（既定 2）。夜景 HDR 向け。strength は既定 1.0 から少し弱める |
| `ref=3:bframes=3` | 参照・B フレームを 4→3 に減らして DPB / メモリ帯域を削減（6K 10bit は 1 フレーム約 72 MB） |
| `slices=4` | 1 フレームを 4 スライスに分割し、ソフトデコードのマルチコア並列性を向上（圧縮効率はわずかに低下） |
| `keyint=120:min-keyint=30` | キーフレーム間隔を短くしてシークしやすくする（既定 250）。`keyint=60` にすると更に速いが I フレーム増でサイズ増 |
| `CRF=26〜27` | 既定 22 から容量を抑える |
| `PEAK_NITS` / `MAXFALL` | 既定の `auto` で入力 PNG から自動計算。固定したい場合だけ数値指定。`MAXFALL` はピークではなくフレーム平均から決まる |

6K30 はデコード負荷自体が高い（多くのハードウェアデコーダは Level 5.1 まで）ので、
容量を下げても再生は重いままです。保存用マスターとは別に、再生用は
`MAX_DIM=3600` で PNG を作り直し、`MAXRATE=25M BUFSIZE=25M` で `timelapse.sh` に
かけると自動で Level 5.1 Main（3600×2400）になり、再生互換が広がります。

## 4. 手動で ffmpeg を叩く場合（`timelapse.sh` の中身）

`timelapse.sh` の既定値（`FPS_IN=10`、`FPS_OUT=30`、`CRF=22`、
`MAXRATE=40M`、`BUFSIZE=40M`、`PEAK_NITS=auto`、`MAXFALL=auto`）に相当するコマンドです。
ただし `PEAK_NITS` / `MAXFALL` は入力 PNG から自動計算されるため、下のコマンドでは
例として 1000 / 400 を固定値で書いています。実際の入力に合わせる場合は、自動計算された値
（または実測値）に置き換えてください。ショット別の追加は `-x265-params` の末尾に
コロン区切りで足します。

ローカル:

```sh
ffmpeg -y -hide_banner \
  -framerate 10 -i frames_hdr10/frame_%04d.png \
  -vf "scale=in_range=full:out_range=limited:out_color_matrix=bt2020:flags=accurate_rnd+full_chroma_int,format=yuv420p10le,fps=30" \
  -c:v libx265 -preset slow -crf 22 -profile:v main10 \
  -maxrate 40M -bufsize 40M \
  -x265-params "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited:master-display=G(8500,39850)B(6550,2300)R(35400,14600)WP(15635,16450)L(10000000,1):max-cll=1000,400:repeat-headers=1:aud=1:open-gop=0:high-tier=0" \
  -color_primaries bt2020 -color_trc smpte2084 \
  -colorspace bt2020nc -color_range tv \
  -tag:v hvc1 -movflags +faststart \
  timelapse_hdr10.mp4
```

Docker:

```sh
docker run --rm \
  -v "$PWD:$PWD" -w "$PWD" \
  -e PUID="$(id -u)" -e PGID="$(id -g)" \
  lscr.io/linuxserver/ffmpeg:latest \
  -y -hide_banner \
  -framerate 10 -i frames_hdr10/frame_%04d.png \
  -vf "scale=in_range=full:out_range=limited:out_color_matrix=bt2020:flags=accurate_rnd+full_chroma_int,format=yuv420p10le,fps=30" \
  -c:v libx265 -preset slow -crf 22 -profile:v main10 \
  -maxrate 40M -bufsize 40M \
  -x265-params "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited:master-display=G(8500,39850)B(6550,2300)R(35400,14600)WP(15635,16450)L(10000000,1):max-cll=1000,400:repeat-headers=1:aud=1:open-gop=0:high-tier=0" \
  -color_primaries bt2020 -color_trc smpte2084 \
  -colorspace bt2020nc -color_range tv \
  -tag:v hvc1 -movflags +faststart \
  timelapse_hdr10.mp4
```

各オプションの意味:

- `-framerate 10` … 入力 PNG の表示ペース（fps）。`-i` の前に置くのが重要です。
  この値を変えると 1 枚あたりの表示時間を調整できます。
- `-vf "scale=...,format=yuv420p10le,fps=30"` … PNG の full-range RGB を BT.2020 の
  限定レンジ YUV 4:2:0 10bit に変換し、30fps に揃えます。
  `scale` に幅・高さを書いていないので解像度はそのままです（`lanczos` などの
  リサイズフラグは不要）。`fps` は単純なフレーム複製なので後ろに置いています
  （色変換の回数が減り、出力は同じです）。
- `-c:v libx265 -profile:v main10` … H.265 / HEVC の Main 10（HDR10 用）。
- `-crf 22` … 画質と容量のバランス。小さいほど高画質・大容量。
  ノイズの多い 6K 夜景は 26〜27 が目安です（「3.」参照）。
- `-preset slow` … 時間がかかる場合は `medium` に。
- `-maxrate 40M -bufsize 40M` … VBV。出力ビットレートの上限を決め、同時に
  x265 のレベル自動判定の入力になります。`-level` は指定しません。
  `high-tier=0` を `-x265-params` に入れているので Main tier で自動選択されます。
- `-x265-params` … HDR10 のカラーメタデータと互換設定です。
  - `colorprim=bt2020` / `transfer=smpte2084` / `colormatrix=bt2020nc` / `range=limited`
  - `master-display=...L(10000000,1)` … BT.2020 の色域、最小 0.0001 nit、最大 1000 nit。
    `PEAK_NITS=1000` の場合は `1000 × 10000 = 10000000`（0.0001 nit 単位）。
    `auto` では入力 PNG から求めた最大ピーク nit が入ります。
  - `max-cll=1000,400` … MaxCLL / MaxFALL（nits）。`auto` では入力 PNG から求めた
    最大ピクセル輝度 / 最大フレーム平均輝度が入ります（厳密な値が不要なら `max-cll` 自体を
    省略しても構いません）。
  - `repeat-headers=1` … 各キーフレームに VPS/SPS/PPS を入れて再生互換性を上げます。
  - `aud=1` … 各フレーム先頭に Access Unit Delimiter を入れ、一部の機器・編集ソフトの互換性を上げます。
  - `open-gop=0` … クローズド GOP。シーク・編集・頭出しが確実になります。
  - `high-tier=0` … 自動レベル選択を Main tier に限定します。
- `-color_primaries bt2020 -color_trc smpte2084 -colorspace bt2020nc -color_range tv`
  … MP4 の `colr` などに記録するカラー情報です。`-x265-params` と揃えてください。
- `-tag:v hvc1` … Apple 環境（QuickTime / Safari / iOS など）での再生互換用。
- `-movflags +faststart` … MP4 の moov を先頭へ移動し、ストリーミング再生しやすくします。

`max-cll` と mastering display の輝度は、`timelapse.sh` では入力 PNG から自動計算します。
手動で ffmpeg を叩く場合は、`PEAK_NITS` / `MAXFALL` に相当する値を `L(...)` と
`max-cll=...,...` に反映してください。`HDR_MAX_NITS=1000` で現像した場合はピークが
1000 nit 前後に収まり、`L(10000000,1)` と `max-cll=1000,...` が目安になります。

## 5. フレームレートの調整

`timelapse.sh` の出力 fps は `FPS_OUT`（既定 30fps）です。
表示ペースは入力側の `FPS_IN` で決めます。`FPS_IN` は PNG 1 枚を何 fps として
並べるか（1 枚あたりの表示時間）なので、30 でも 10 でも 1 でも `1/2` でも設定できます。

30fps への変換は `fps=30` フィルタが行います。
`FPS_IN` が 30 未満なら同じ絵を繰り返して 30fps に埋め、30 を超える場合は
30fps に間引きます。そのため、すべての画像を 1 枚ずつ見せたい場合は
`FPS_IN` を `FPS_OUT` 以下にしてください。

例: 1 秒に 1 枚（`FPS_IN=1`）の 6 枚を、30fps の 6 秒動画にする場合:

```sh
FPS_IN=1 ./timelapse.sh frames_hdr10 timelapse_hdr10_1fps_30p.mp4
```

- `FPS_IN=1` で 6 枚 = 6 秒の入力タイムラインになり、`fps=30` で各コマを 30 回ずつ
  繰り返して 180 フレーム・30fps・6 秒の動画になります。
- 0.5fps（2 秒に 1 枚）にしたい場合は `FPS_IN=1/2` にします。（6 枚なら 12 秒、30fps で 360 フレーム）
- `fps` フィルタは `timelapse.sh` 内で `scale`（色変換）より後に置いています。
  フレーム複製は単純な繰り返しなので、色変換を先に済ませても出力は同じで、
  変換回数が減って速くなります。
- 30 の約数（30, 15, 10, 6, 5, 3, 2, 1 など）を指定すると、各コマの表示時間が均等になります。
  24 のような約数でない値でも動作しますが、フレームの重複間隔がわずかに不揃いになります。

目安:

| 1 枚の表示ペース | `FPS_IN` | 出力 fps（既定） | 6 枚の長さ |
| ---: | ---: | ---: | ---: |
| 30fps | 30 | 30fps | 0.2 秒 |
| 24fps | 24 | 30fps | 0.25 秒 |
| 12fps | 12 | 30fps | 0.5 秒 |
| 10fps | 10 | 30fps | 0.6 秒 |
| 6fps | 6 | 30fps | 1 秒 |
| 1fps | 1 | 30fps | 6 秒 |
| 0.5fps | `1/2` | 30fps | 12 秒 |

## 6. SDR のタイムラプスを作る場合

SDR は `OUTPUT_MODE=srgb` の JPEG を連番にして、BT.709 の H.265 にします。
HDR10 の PNG を SDR に変換するより、`srgb` 出力を使う方が簡単で色も安定します。
`timelapse.sh` は HDR10（PQ/BT.2020）専用なので、SDR は ffmpeg を直接使います。

```sh
mkdir -p frames_srgb
i=0
for f in interval_raw/*.dng; do
  i=$((i+1))
  OUTPUT_MODE=srgb ./dt-ultrahdr.py "$f" "frames_srgb/frame_$(printf '%04d' "$i").jpg"
done

ffmpeg -y -hide_banner \
  -framerate 30 -i frames_srgb/frame_%04d.jpg \
  -vf "scale=in_range=full:out_range=limited:out_color_matrix=bt709:flags=accurate_rnd+full_chroma_int,format=yuv420p,fps=30" \
  -c:v libx265 -preset slow -crf 22 \
  -color_primaries bt709 -color_trc bt709 \
  -colorspace bt709 -color_range tv \
  -tag:v hvc1 -movflags +faststart \
  timelapse_sdr.mp4
```

SDR でも HDR10 と同じく出力は 30fps 固定で、表示ペースは `-framerate` で
調整します。「5. フレームレートの調整」を参照してください。

## 7. 書き出し結果の確認

ffprobe でコーデック・解像度・レベル・HDR メタデータを確認できます。

```sh
ffprobe -v error -select_streams v:0 \
  -show_entries stream=codec_name,profile,level,width,height,pix_fmt,r_frame_rate,nb_frames,color_primaries,color_transfer,color_space,color_range \
  -of default=nw=1 timelapse_hdr10.mp4
```

HDR10（6000×4000 を既定設定で出力）の例では次のように表示されます。

- `codec_name=hevc`
- `profile=Main 10`
- `level=180`（General Level IDC。Level 6.0 = 60 × 3 = 180）
- `width=6000` / `height=4000`
- `pix_fmt=yuv420p10le`
- `r_frame_rate=30/1`
- `color_primaries=bt2020`
- `color_transfer=smpte2084`
- `color_space=bt2020nc`
- `color_range=tv`

ファイルサイズとビットレートも確認できます。

```sh
ffprobe -v error -show_entries format=duration,size,bit_rate -of default=nw=1 timelapse_hdr10.mp4
```

- `mediainfo` では `Format profile: Main 10@L6@Main`（6000×4000@30 の既定設定）のように表示されます。
- x265 のエンコードログ冒頭に `Main 10 profile, Level-6 (Main tier)` のような行が出ます。
  指定した `MAXRATE` / `BUFSIZE` と解像度から自動選択されたレベルです。
- Docker 版 ffmpeg イメージに ffprobe が含まれている場合は、同じように
  `lscr.io/linuxserver/ffmpeg:latest` のコンテナ内で確認できます。

## 8. 補足・トラブルシューティング

- **色が白っぽい／暗い**: `-vf` の `out_color_matrix=bt2020` と `-color_*` /
  `-x265-params` の指定が揃っているか確認してください。
  HDR10 を正しく表示するには、HDR 対応のプレイヤー・ディスプレイが必要です。
- **Ultra HDR JPEG を入力にした**: ffmpeg はゲインマップを読まないため SDR のベース画像だけになります。必ず `OUTPUT_MODE=hdr10` の PNG を使います。
- **libx265 がないとエラーになる**: ローカル実行（`FFMPEG_LOCAL=1`）は libx265 入りの ffmpeg が必要です。
  Docker 実行に切り替えるか、`FFMPEG_IMAGE` を ffmpeg 引数を直接受け取る libx265 入りイメージに変更してください
  （既定は `lscr.io/linuxserver/ffmpeg:latest`）。
- **表示ペースを変えたい**: 出力は `FPS_OUT`（既定 30fps）のまま、`FPS_IN` を変更します。（例: 1 秒に 1 枚なら `FPS_IN=1`）
- **容量が大きい・重い**: `CRF` を上げる、`MAXRATE` / `BUFSIZE` を下げる、`PEAK_NITS` を実際のピークに合わせる。
  6K 夜景は「3.」の `X265_EXTRA` と現像レシピも確認してください。
  3 倍複製のフレームはほぼ無料なので、容量の大半は実フレームのノイズとディテールです。
- **再生が重い**: 6000×4000@30 10bit は多くのハードウェアデコーダの上限（Level 5.1）を超えます。
  保存用マスターはそのままに、`MAX_DIM=3600` で PNG を作り直し、
  `MAXRATE=25M BUFSIZE=25M` で `timelapse.sh` にかけると Level 5.1 Main の軽い版が作れます。
- **自動選択のレベルが高い**: `MAXRATE` / `BUFSIZE` も自動判定に使われます。
  1080p など小さい解像度では `MAXRATE` / `BUFSIZE` を下げてください
  （例: 1080p30 なら `15M/15M` で Level 4.1 Main）。
- **連番生成が重い・容量が大きい**: `hdr10` の PNG は 16bit RGB なので 1 枚あたり数十 MB〜100 MB を超えることがあります。
  動画化が終わったら PNG 連番は削除しても構いません。並列現像は「1.」を参照してください。
- **自動計算で python3 / numpy のエラーになる**: `PEAK_NITS` / `MAXFALL` は既定で `auto` のため、
  自動計算にホストの python3 と numpy を使います（Docker 実行時もホスト側）。導入できない場合は
  `PEAK_NITS=1000 MAXFALL=400` のように両方を数値指定すると自動計算を省略できます。
- **`HDR_MAX_NITS` とメタデータ**: 既定の `auto` は HDR10 では 10000 nit を上限に保持し、実際のピーク nit を表示します。
  `timelapse.sh` は `PEAK_NITS` / `MAXFALL` を既定で入力 PNG から自動計算します。固定したい場合だけ数値指定してください。
  視覚的なピークを抑えたい場合は `HDR_MAX_NITS=1000` などで現像すると、自動計算の `PEAK_NITS` も 1000 nit 前後になります。
