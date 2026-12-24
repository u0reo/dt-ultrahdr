# dt-ultrahdr

Sony ARW などの RAW を **Ultra HDR JPEG**（Display P3 ベース画像 + ゲインマップ）、
SDR **sRGB JPEG**、または HDR10 動画用の **PQ / BT.2020 16bit PNG** に現像するスクリプトです。
darktable-cli でシーンリニア現像し、numpy / Pillow でトーンマップ、
libultrahdr の `ultrahdr_app` で Ultra HDR を生成します。

- ホワイトバランスは RAW の撮影時設定（as-shot）を使用（`WB_TEMPERATURE` で色温度を指定可能）
- ノイズ軽減は `NOISE_REDUCTION` で有効化（輝度・色差のエッジ保存型 guided filter）
- 露出補正は RAW の `ExposureCompensation` を自動適用（`EXPOSURE_EV=auto`）
- `CAMERA_LOOK=auto` で Sony RAW の DRO / CreativeStyle を既存のトーン操作へ近似反映
- レンズ補正は RAW 内蔵メタデータ優先、無ければ Lensfun にフォールバック
- 出力は RAW の `DefaultCropOrigin` / `DefaultCropSize` でクロップし、`Orientation` の向きで保存
- 元 RAW の標準 EXIF・GPS・Sony メーカーノートを出力 JPEG に引き継ぐ
  （向き補正済みのため `Orientation=1`、画像サイズ更新、Sony IDC の ARW 編集履歴は除外）
- 適用オプションは EXIF `UserComment` に `key=value,key=value,...` 形式で記録
  （`lens_applied` に実際に使われたレンズ補正方式 `none` / `embedded` / `lensfun` を記録。
  `shadows` / `highlights` / `whites` / `blacks` / `clarity` / `dehaze`、
  `wb_temperature` / `wb_tint`、`noise_reduction` / `nr_edge` / `nr_color` も記録。
  `CAMERA_LOOK` が `off` 以外のときは `camera_look` / `camera_look_applied` /
  `camera_style` / `camera_dro` も記録）
- ベース JPEG は 4:2:2・品質 95（`JPEG_QUALITY=95`）、ゲインマップは 1/4 スケール・品質 95

## 環境変数

現像・出力オプションは、スクリプト直接実行でも `docker-run.sh` でも同じ環境変数名で指定できます。
実行環境・スクリプト設定も `docker-run.sh` がそれぞれの用途に合わせて反映します
（`DT_IMAGE` / `DT_DISK_TMP` は `docker-run.sh` 専用です）。

### 現像・出力オプション

| 変数 | 既定値 | 最小 | 最大 | 説明 |
| --- | --- | ---: | ---: | --- |
| OUTPUT_MODE | ultrahdr | — | — | ultrahdr（Display P3 Ultra HDR JPEG）、srgb（SDR sRGB JPEG）、または hdr10（HDR10 動画用 16bit PQ/BT.2020 PNG） |
| EXPOSURE_EV | auto | -10 | 10 | 露出補正（段）。auto は RAW の撮影時露出補正を適用、数値で上書き |
| CAMERA_LOOK | off | — | — | Sony の DRO / CreativeStyle を近似反映。off / auto / sony（下記「Sony のカメラ設定を近似する」参照） |
| LOCAL_TONE_STRENGTH | 0 | 0 | 1 | ローカルトーン補正（暗部を持ち上げ明部を抑える局所的な明暗補正）の強さ |
| CONTRAST | 1.0 | 0 | 2 | S カーブの強さ（0 = なし、1 = 標準、2 = 強め） |
| SATURATION | 1.0 | 0 | 2 | 彩度係数 |
| SHADOWS | 0 | -100 | 100 | シャドウ。負で暗部を暗く、正で明るくする |
| HIGHLIGHTS | 0 | -100 | 100 | ハイライト。正で明部を明るく、負で抑える |
| WHITES | 0 | -100 | 100 | 白レベル。明部を中心に全体の明るさを調整 |
| BLACKS | 0 | -100 | 100 | 黒レベル。正で黒基準を持ち上げ、負で潰す（リニア RGB への加算オフセット） |
| CLARITY | 0 | -100 | 100 | 明瞭度。低解像度の log 輝度を使った中周波の局所コントラスト |
| DEHAZE | 0 | 0 | 100 | かすみ除去。暗チャンネルプライアで空気光と透過マップを低解像度推定して除去（0 = オフ） |
| WB_TEMPERATURE | auto | 1901 | 25000 | ホワイトバランスの色温度（K）。auto は RAW の撮影時設定（as-shot）。数値指定時は darktable の temperature モジュールに反映（末尾 K も可） |
| WB_TINT | 1.0 | 0.135 | 2.326 | ホワイトバランスのティント（1.0 = 標準）。WB_TEMPERATURE に数値を指定したときだけ有効 |
| NOISE_REDUCTION | 0 | 0 | 100 | ノイズ軽減の強さ（0 = オフ）。log 輝度と色差の guided filter で平滑化 |
| NR_EDGE | 50 | 0 | 100 | エッジ部のノイズ軽減（NOISE_REDUCTION > 0 のとき有効） |
| NR_COLOR | 50 | 0 | 100 | 色ノイズ軽減（NOISE_REDUCTION > 0 のとき有効） |
| LENS_PROFILE | auto | — | — | auto / none / embedded / Lensfun レンズ名 |
| LENS_CAMERA | 空 | — | — | レンズ名指定時のカメラ Model 上書き |
| HDR_MAX_NITS | auto | 203 | 10000 | Ultra HDR の HDR 上限（nit）。auto はゲインマップ解像度のブロック平均ピーク（最大 RGB）を 1000 nit 単位で切り上げて、さらに +1000 した値（下限 1000・上限 10000）、数値は固定。HDR10 では auto は PQ 上限の 10000 nit まで保持して実際のピーク nit を表示、数値はクリップ上限 |
| MAX_DIM | 0 | 0 | 100000 | 出力長辺の最大ピクセル数（0 = 元サイズ） |
| JPEG_QUALITY | 95 | 1 | 100 | ベース SDR JPEG の品質（Ultra HDR / sRGB 用） |
| GAINMAP_QUALITY | 95 | 1 | 100 | ゲインマップ JPEG の品質（Ultra HDR 用） |
| GAINMAP_SCALE | 4 | 1 | 128 | ゲインマップの縮小率（Ultra HDR 用） |

### 実行環境・スクリプト設定

| 変数 | 既定値 | 説明 |
| --- | --- | --- |
| THREADS | nproc | darktable、トーンマップ処理（numpy）、HDR10 PNG の deflate 圧縮に使うワーカースレッド数。複数枚を並列実行するときは `-P` と `THREADS` の積が論理 CPU 数を超えないよう調整 |
| VERBOSE | 0 | 1 で darktable / 処理ログを表示 |
| ULTRAHDR_APP | 自動検索 | ultrahdr_app のパス。docker-run.sh では指定したホスト側の実行ファイルをコンテナの /usr/local/bin/ultrahdr_app に読み取り専用マウントして使用（コンテナ内で実行可能なバイナリであること） |
| TMPDIR | /tmp | 一時ファイル置き場（PFM が約 290 MB になるため、小さな tmpfs の場合は別ディスクを指定）。docker-run.sh では指定したホスト側ディレクトリ配下に一時ディレクトリを作り、コンテナの /tmp にマウントする |
| KEEP_TEMP | 0 | 1 で一時ディレクトリを終了時に保持。docker-run.sh ではホスト側の一時ディレクトリを保持し、保存先を表示する |
| DT_IMAGE | ローカルまたは GHCR | docker-run.sh が使用する Docker イメージ（既定はローカルの dt-ultrahdr、無ければ ghcr.io/u0reo/dt-ultrahdr） |
| DT_DISK_TMP | 0 | docker-run.sh で 1 にすると、TMPDIR 未指定時は /var/tmp 配下の一時ディレクトリをコンテナの /tmp にマウントする |

出力先が CIFS などのネットワークファイルシステムの場合、最終出力は宛先と同じ
ディレクトリの一時ファイルへコピーしてから置き換えます。CIFS で一時的に起きる
`ENOENT` / `ESTALE` / `ETIMEDOUT` などは短い間隔を空けて数回再試行します。

`HDR_MAX_NITS=auto`（既定）は、ゲインマップ生成と同じ
`GAINMAP_SCALE`×`GAINMAP_SCALE` のブロック平均で HDR 実効ピーク輝度（最大 RGB）を
求め、1000 nit 単位で切り上げたうえでさらに 1000 nit を加えた値をターゲット表示ピーク
（`hdrCapacityMax`）に使います（下限 1000・上限 10000）。たとえば実効ピークが
0 nit なら 1000 nit、1〜1000 nit なら 2000 nit、1000〜2000 nit なら 3000 nit です。ブロック平均により
1〜2 画素の孤立した超高輝度に引っ張られるのを防ぎ、+1000 nit の余裕でゲインマップ
復元時の局所的なオーバーシュートも吸収します。HDR 画素自体は PQ 上限の 10000 nit
まで保持します。UserComment には `hdr_max_nits=auto` と実際に使った
`hdr_max_nits_effective=<nit>` を記録します。

数値で固定すると、その値を HDR 画素のクリップ上限とターゲット表示ピークの両方に
使います。1000 は 1000 nit 級の端末向け、2600 は S26 Ultra の表示ピーク（約 2600 nit）
に合わせる場合の目安です。10000 は現行端末には過剰で、表示側でゲインマップが
部分的にしか適用されずハイライトが控えめに見えることがあります。

`OUTPUT_MODE=hdr10` では、`HDR_MAX_NITS=auto`（既定）は PQ 上限の 10000 nit まで
クリップせずに保持し、書き出した画像の実効ピーク nit を結果に表示します。
数値で固定すると、その値を HDR10 のクリップ上限にします（Ultra HDR の
ターゲット表示ピーク計算は行いません）。

### レンズ補正の適用結果 (`lens_applied`)

UserComment（HDR10 PNG では Comment）の `lens_applied` に、指定した
`LENS_PROFILE` ではなく darktable が実際に使う補正方式を記録します。

- `none`: 補正なし（`LENS_PROFILE=none`、内蔵メタデータなしで Lensfun にも一致なし）
- `embedded`: RAW 内蔵の補正メタデータを使用
- `lensfun`: Lensfun データベースのプロファイルを使用
- `unknown`: exiftool がないなどで判定できない

`VERBOSE=1` では `レンズ補正: 指定=auto, 適用=none` のようにログにも表示します。

## HDR10 連番フレーム出力

`OUTPUT_MODE=hdr10` は、ffmpeg などで HDR10（H.265 Main 10）の MP4 を作るための
連番 PNG を書き出します。sRGB / Ultra HDR の既定動作は変わりません。

```sh
OUTPUT_MODE=hdr10 ./dt-ultrahdr.py input.dng frame_0001.png
```

- 16bit RGB PNG、PQ（SMPTE ST 2084）、BT.2020、full range。`cICP` チャンク付き
- 元 RAW の EXIF/GPS は付与しません。適用オプションは PNG の `Comment` (`tEXt`) に記録
- JPG 用の `JPEG_QUALITY` や `GAINMAP_*` は使いません。`ultrahdr_app` も不要です
- `HDR_MAX_NITS=auto` は 10000 nit 上限で保持し、実際のピーク nit を表示します。
  出力を 1000 nit 級に抑えたい場合は `HDR_MAX_NITS=1000` を指定します

ffmpeg での HDR10 動画化は `timelapse.sh` を使います（解像度は入力のまま、
30fps 出力、VBV で容量上限、レベルは自動選択）。使い方と SDR の手順は
[TIMELAPSE.md](TIMELAPSE.md) を参照してください。

## Docker で使う（推奨）

### docker-run.sh を使う

リポジトリ同梱の `docker-run.sh` を使うと、read-only・cap-drop=ALL・`/tmp` tmpfs などの
オプションを毎回書かずに実行できます。入力ディレクトリは読み取り専用、出力先ディレクトリは
書き込み可能でマウントし、ホストの uid/gid に合わせて実行します。

```sh
./docker-run.sh input.ARW output.jpg

# 現像オプションやラップされたスクリプト設定は環境変数で渡す
OUTPUT_MODE=srgb MAX_DIM=2048 ./docker-run.sh input.ARW output.jpg

# HDR10 動画用の連番 PNG を出力
OUTPUT_MODE=hdr10 ./docker-run.sh input.dng frame_0001.png

# RAM を節約して /tmp をディスク上に置く
DT_DISK_TMP=1 ./docker-run.sh input.ARW output.jpg

# ホスト側の指定ディレクトリを一時領域に使い、終了後も保持する
TMPDIR="$PWD/.tmp" KEEP_TEMP=1 ./docker-run.sh input.ARW output.jpg

# イメージを明示
DT_IMAGE=ghcr.io/u0reo/dt-ultrahdr ./docker-run.sh input.ARW output.jpg
```

- ローカルに `dt-ultrahdr` があればそれを、無ければ GHCR の
  `ghcr.io/u0reo/dt-ultrahdr` を使います（`DT_IMAGE` で上書き可能）。
- 既定の `/tmp` は tmpfs（`size=1g`）。`TMPDIR=<dir>` を指定するとそのホスト側ディレクトリ配下に
  一時ディレクトリを作って `/tmp` にマウントし、`DT_DISK_TMP=1` だけの場合は `/var/tmp` を使います。
  終了時に削除し、`KEEP_TEMP=1` の場合は保持して保存先を表示します。
- 引数が足りない場合はスクリプト内の `##` コメントから使い方を表示します。

### docker run を直接使う

GHCR に公開されるイメージを使うと、依存パッケージや `ultrahdr_app` を用意せずに現像できます。
`<owner>` は GitHub のアカウント／組織名に置き換えてください。

```sh
docker pull ghcr.io/<owner>/dt-ultrahdr:latest

docker run --rm \
  --read-only \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,size=1g \
  -v "$PWD:$PWD" -w "$PWD" \
  ghcr.io/<owner>/dt-ultrahdr:latest \
  input.ARW output.jpg
```

イメージの既定値:

- 実行ユーザーは非 root（`dt`、uid/gid 1000）。`--user` 指定は不要です
- `HOME` / `TMPDIR` / カレントディレクトリ（`WORKDIR`）はすべて `/tmp`
- 一時ファイル（PFM・HDR raw など）は `/tmp` に書き込みます
- ルートファイルシステムは読み取り専用で実行できます（`--read-only`）。
  `--read-only` はイメージ側では強制できないため、実行時に指定してください
- 権限は `--cap-drop=ALL` と `--security-opt=no-new-privileges` で実行できます

注意点:

- 入出力ファイルはホストのカレントディレクトリを同じパスでマウントしているため、
  相対パスでも絶対パスでも指定できます。出力先のディレクトリは書き込み可能にしてください
- `/tmp` は `--tmpfs` により RAM 上に置かれます。フル解像度 1 枚では一時ファイルが
  ピーク約 700MB になるため、`size=1g` 程度を確保してください
- メモリが少ない環境では、`--tmpfs /tmp:...` の代わりにディスク上のディレクトリを
  マウントすると RAM を消費しません（ホストの uid が 1000 以外なら `--user "$(id -u):$(id -g)"` も指定）:

  ```sh
  mkdir -p "$PWD/.tmp"
  docker run --rm --read-only --cap-drop=ALL \
    --security-opt=no-new-privileges \
    -v "$PWD/.tmp:/tmp" \
    -v "$PWD:$PWD" -w "$PWD" \
    ghcr.io/<owner>/dt-ultrahdr:latest \
    input.ARW output.jpg
  ```

- 既定のコンテナ uid は 1000 です。ホストの uid と異なり出力ファイルの所有者を
  合わせたい場合は `--user "$(id -u):$(id -g)"` を追加してください
  （`HOME=/tmp` なので任意の uid でも動作します）
- 環境変数は `-e` で渡します。

```sh
# SDR sRGB JPEG を出力
docker run --rm --read-only --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,size=1g \
  -v "$PWD:$PWD" -w "$PWD" \
  -e OUTPUT_MODE=srgb \
  ghcr.io/<owner>/dt-ultrahdr:latest input.ARW output_srgb.jpg

# 露出補正・出力サイズを上書き
docker run --rm --read-only --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,size=1g \
  -v "$PWD:$PWD" -w "$PWD" \
  -e EXPOSURE_EV=-0.7 -e MAX_DIM=2048 \
  ghcr.io/<owner>/dt-ultrahdr:latest input.ARW output_small.jpg
```

### ローカルでイメージをビルドする

```sh
docker build -t dt-ultrahdr:latest .

docker run --rm --read-only --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,size=1g \
  -v "$PWD:$PWD" -w "$PWD" \
  dt-ultrahdr:latest input.ARW output.jpg
```

Dockerfile は Alpine 3.25 の multi-stage ビルドです。builder ステージで
libultrahdr v2.0.2 の `ultrahdr_app` を静的リンクでビルドし、runtime ステージに
darktable・exiftool・Python・numpy・Pillow と一緒に同梱します。
ビルド引数 `ALPINE_VERSION` / `ULTRAHDR_VERSION` でバージョンを変更できます。

複数アーキテクチャ向けにビルドしてレジストリへ push する場合（Buildx）:

```sh
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  -t ghcr.io/<owner>/dt-ultrahdr:latest \
  --push .
```

ローカルで単一アーキテクチャのイメージを読み込む場合は `--platform linux/arm64`
（またはホストに合わせたアーキテクチャ）と `--load` を指定します。

## Docker を使わない場合

### 依存パッケージ

- darktable（`darktable-cli` を含むもの。4.2 以降 / 5.x で動作確認）
- exiftool（Perl 版 `Image::ExifTool`）
- Python 3 + numpy + Pillow
- `ultrahdr_app`（Ultra HDR 出力時のみ。`OUTPUT_MODE=srgb` / `hdr10` では不要）

Debian / Ubuntu:

```sh
sudo apt install darktable exiftool python3 python3-numpy python3-pil
```

Alpine Linux:

```sh
sudo apk add darktable exiftool python3 py3-numpy py3-pillow
```

### ultrahdr_app の用意

libultrahdr v2.0.2 をソースからビルドして `PATH` の通った場所に置きます
（Debian 系のビルド依存は `build-essential cmake ninja-build libjpeg62-turbo-dev`
（Ubuntu では `libjpeg-turbo8-dev`）、Alpine は
`build-base cmake ninja linux-headers libjpeg-turbo-dev libjpeg-turbo-static`）。

```sh
git clone --branch v2.0.2 --depth 1 https://github.com/google/libultrahdr.git
cmake -S libultrahdr -B libultrahdr/build -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DBUILD_SHARED_LIBS=OFF \
  -DUHDR_BUILD_EXAMPLES=ON \
  -DUHDR_BUILD_TESTS=OFF \
  -DUHDR_BUILD_BENCHMARK=OFF \
  -DUHDR_BUILD_FUZZERS=OFF \
  -DUHDR_ENABLE_HEIF=OFF \
  -DUHDR_ENABLE_INSTALL=OFF \
  -DUHDR_ENABLE_WERROR=OFF
cmake --build libultrahdr/build --target ultrahdr_app --parallel
sudo install -m 0755 libultrahdr/build/ultrahdr_app /usr/local/bin/
```

### 実行

```sh
./dt-ultrahdr.py input.ARW output.jpg
# または shell 版
./dt-ultrahdr.sh input.ARW output.jpg
```

環境変数はコマンドの前に付けるか、スクリプトの引数として渡せます。

```sh
OUTPUT_MODE=srgb MAX_DIM=2048 ./dt-ultrahdr.py input.ARW output_srgb.jpg
./dt-ultrahdr.py EXPOSURE_EV=-0.7 LOCAL_TONE_STRENGTH=0.2 input.ARW output.jpg
```

`./dt-ultrahdr.py --help` で全オプションを確認できます。

### Sony のカメラ設定を近似する (`CAMERA_LOOK`)

カメラ現像 JPEG との差の大きな要因のひとつは、Sony の **DRO
(DynamicRangeOptimizer)** と **CreativeStyle** が RAW 現像時に暗部〜中間調を
持ち上げ、ハイライトを肩で圧縮している点です。`CAMERA_LOOK` は exiftool で
RAW の Sony MakerNote を読み、既存のトーン操作
(`EXPOSURE_EV` / `CONTRAST` / `SATURATION` / `SHADOWS` / `HIGHLIGHTS`) へ
近似マッピングします。

- `off`（既定）: 何もしません。従来と同じ画素・UserComment を出力します
- `auto`: Sony RAW で DRO / CreativeStyle が取得できたときだけ適用します。
  非 Sony・タグなし・exiftool なしの場合は従来どおり出力します
  （`VERBOSE=1` で理由を表示）
- `sony`: `auto` と同じですが、Sony 以外・タグなし・exiftool なしなどで
  適用できなかったときに警告を表示します

```sh
# sunrise/DSC09135.ARW (CreativeStyle=Standard, DRO=Auto) の例
CAMERA_LOOK=auto OUTPUT_MODE=srgb ./dt-ultrahdr.py sunrise/DSC09135.ARW out.jpg
```

主な近似内容:

- CreativeStyle の基本ルック（`Standard` なら露出 +0.9 EV、コントラスト 0.35、
  彩度 1.0。`Vivid` / `Neutral` / `Portrait` / `Landscape` なども定義）
- DRO の追加補正（`Auto` なら露出 +0.45 EV、シャドウ +48、ハイライト -13。
  `Off` は追加なし。`Standard` / `Lv1`〜`Lv5` は段階マップ）
- CreativeStyle の `Contrast` / `Saturation` 調整値（-5〜+5）を基本値へ加算
- `EXPOSURE_EV`（`auto` 以外を明示した場合）/ `CONTRAST` / `SATURATION` /
  `SHADOWS` / `HIGHLIGHTS` を環境変数で明示した場合は、その項目だけ
  カメラ由来値で上書きしません

注意点:

- Sony の DRO / CreativeStyle の内部トーンカーブは非公開のため、これは
  完全再現ではなく近似です。係数はサンプルから調整した値で、シーンや機種に
  よって最適値は変わります
- カメラ側のシャープネス・明るさ調整・ピクチャーエフェクト・ノイズ軽減・
  色味そのものは完全には再現しません。`Sharpness` / `Brightness` は
  `VERBOSE=1` のログに表示し、未対応の `PictureProfile` / `PictureEffect`
  には警告を出します
- exiftool が必要です（Docker イメージには同梱済み）。Docker で使う場合は
  更新後のイメージを再ビルドまたは再取得してください
- `CAMERA_LOOK` が `off` 以外のとき、実際の適用結果を出力の
  `camera_look` / `camera_look_applied` / `camera_style` / `camera_dro` に
  記録します（HDR10 PNG では `Comment` チャンク）

### Imaging Edge の調整値に寄せる例

Imaging Edge Desktop で編集した ARW は、RAW 内の SonyIDC 情報と XML に
露出・コントラスト・シャドウ・黒レベル・明瞭度・色温度などの調整値が残ります。
`SHADOWS` / `HIGHLIGHTS` / `WHITES` / `BLACKS` / `CLARITY` は Imaging Edge の
スライダーと同じ -100..100 の向きで指定できます。ホワイトバランスは既定では
darktable の撮影時設定（as-shot）を使い、`WB_TEMPERATURE` で色温度（K）を
指定できます。`WB_TINT` は色温度指定時のティント補正です。
`NOISE_REDUCTION` / `NR_EDGE` / `NR_COLOR` は Sony のノイズ軽減値
（NoiseReductionValue / EdgeNoiseReduction / ColorNoiseReduction）に対応する
0..100 の強さで指定します。

```sh
# startrail/DSC02607.ARW の例:
# Exposure=+1.00 EV, Shadows=-80, Blacks=+80, Clarity=+50
# 色温度 3700K、ノイズ軽減 70（エッジ 50・色 50）
# 夜空は既定の S カーブだと暗く潰れやすいので CONTRAST=0
EXPOSURE_EV=1 CONTRAST=0 \
  SHADOWS=-80 BLACKS=80 CLARITY=50 \
  WB_TEMPERATURE=3700 NOISE_REDUCTION=70 NR_EDGE=50 NR_COLOR=50 \
  ./dt-ultrahdr.py startrail/DSC02607.ARW startrail/DSC02607_ie.jpg
```

`DEHAZE` はかすみのある風景向けです（例: `DEHAZE=30`）。0 でオフになり、
既定の現像結果には影響しません。

## 並列処理

複数枚の RAW は、スクリプトの外側でファイルごとに並列実行できます。
`THREADS` は darktable、Python のトーンマップ処理、HDR10 PNG の deflate 圧縮に
使われます。JPEG エンコードや Ultra HDR の仕上げ（ultrahdr_app）は
1 プロセス内では並列にならないため、複数枚は `-P` でプロセス並列にするのも効果的です。
1 プロセスあたりフル解像度で一時ファイルがピーク約 700MB になり、darktable と
numpy もメモリを使うため、並列数は RAM に合わせて調整してください。
`-P`（同時プロセス数）と `THREADS`（プロセス内スレッド数）の積が論理 CPU 数を
超えないようにします。4 コア / 3.7GiB 程度の環境では、まず `-P 2`（2 並列）・
`THREADS=2` 程度が目安です。8 コア / 16 スレッド・十分な RAM なら `-P 4`・
`THREADS=4` 程度から試してください。

### Docker（`docker-run.sh`）で並列実行

並列実行時は、各コンテナの `/tmp` が tmpfs で RAM を消費しないよう
`DT_DISK_TMP=1` を環境変数で指定するのがおすすめです。

`xargs -P` を使う例（追加ツール不要）:

```sh
mkdir -p out
find . -maxdepth 1 -iname '*.arw' -print0 |
  THREADS=2 xargs -0 -n 1 -P 2 sh -c '
    src=$1
    name=$(basename "$src")
    DT_DISK_TMP=1 ./docker-run.sh "$src" "out/${name%.*}.jpg"
  ' _
```

GNU parallel を使う例（進捗表示や失敗時の停止が便利）:

```sh
# Debian / Ubuntu: sudo apt install parallel
# Alpine:          sudo apk add parallel
mkdir -p out
parallel -j 2 --bar --halt now,fail=1 \
  env DT_DISK_TMP=1 ./docker-run.sh {} out/{/.}.jpg ::: *.arw
```

### Docker を使わない場合の並列実行

ホストの `/tmp` が tmpfs の場合は、`TMPDIR` をディスク上のディレクトリに向けてください。

```sh
mkdir -p out .tmp
find . -maxdepth 1 -iname '*.arw' -print0 |
  TMPDIR="$PWD/.tmp" THREADS=2 xargs -0 -n 1 -P 2 sh -c '
    src=$1
    name=$(basename "$src")
    ./dt-ultrahdr.py "$src" "out/${name%.*}.jpg"
  ' _
```

GNU parallel の場合は `-j` で並列数、`--bar` で進捗、`--eta` で残り時間、
`--dry-run` で実行内容の確認ができます。

```sh
mkdir -p out .tmp
parallel -j 2 --bar --halt now,fail=1 \
  env TMPDIR="$PWD/.tmp" THREADS=2 ./dt-ultrahdr.py {} out/{/.}.jpg ::: *.arw
```

## GitHub Actions によるイメージビルド

`.github/workflows/docker.yml` で以下のタイミングで `linux/amd64` と `linux/arm64` の
イメージをビルドし、GHCR（`ghcr.io/<owner>/<repo>`）へ push します。

- 毎週月曜 03:00 UTC（schedule）
- 手動実行（workflow_dispatch）
- `main` ブランチへの push と `v*` タグ

初回は GHCR のパッケージが非公開になる場合があるため、必要に応じて GitHub の
Packages 設定で公開に変更してください。
