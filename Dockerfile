# syntax=docker/dockerfile:1

ARG ALPINE_VERSION=3.25
ARG ULTRAHDR_VERSION=v2.0.2

# ---------------------------------------------------------------- builder
FROM alpine:${ALPINE_VERSION} AS builder

ARG ULTRAHDR_VERSION

RUN apk add --no-cache \
        build-base \
        cmake \
        ninja \
        linux-headers \
        libjpeg-turbo-dev \
        libjpeg-turbo-static

# libultrahdr のサンプル CLI (ultrahdr_app) を静的リンクでビルドする。
# HEIF/AVIF は使わないので無効化し、libjpeg-turbo は静的ライブラリを使う。
ADD https://github.com/google/libultrahdr/archive/refs/tags/${ULTRAHDR_VERSION}.tar.gz /tmp/libultrahdr.tar.gz

WORKDIR /src
RUN tar -xzf /tmp/libultrahdr.tar.gz --strip-components=1 \
    && cmake -S . -B build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=OFF \
        -DUHDR_BUILD_EXAMPLES=ON \
        -DUHDR_BUILD_TESTS=OFF \
        -DUHDR_BUILD_BENCHMARK=OFF \
        -DUHDR_BUILD_FUZZERS=OFF \
        -DUHDR_ENABLE_HEIF=OFF \
        -DUHDR_ENABLE_INSTALL=OFF \
        -DUHDR_ENABLE_WERROR=OFF \
    && cmake --build build --target ultrahdr_app --parallel 2 \
    && strip build/ultrahdr_app \
    && install -D -m 0755 build/ultrahdr_app /out/ultrahdr_app

# ---------------------------------------------------------------- runtime
FROM alpine:${ALPINE_VERSION}

LABEL org.opencontainers.image.title="dt-ultrahdr" \
      org.opencontainers.image.description="RAW (Sony ARW etc.) to Ultra HDR / sRGB / HDR10 PNG converter"

RUN apk add --no-cache \
        darktable \
        exiftool \
        python3 \
        py3-numpy \
        py3-pillow \
    && rm -rf /var/cache/apk/* \
    && mkdir -p /usr/share/locale \
    && for p in \
        mesa mesa-gl mesa-gles mesa-gbm mesa-egl \
        llvm23-libs spirv-tools \
        gtk4.0 gstreamer gst-plugins-base gst-plugins-bad flite \
        py3-numpy-tests; do \
        apk info -L "$p" 2>/dev/null | grep '^usr/' | while IFS= read -r f; do \
            if [ -f "/$f" ] || [ -L "/$f" ]; then rm -f "/$f"; fi; \
        done; \
    done

COPY --from=builder /out/ultrahdr_app /usr/local/bin/ultrahdr_app
COPY dt-ultrahdr.py /usr/local/bin/dt-ultrahdr.py
RUN chmod 0755 /usr/local/bin/dt-ultrahdr.py \
    && addgroup -S -g 1000 dt \
    && adduser -S -D -H -u 1000 -G dt -h /tmp -s /sbin/nologin dt \
    && chmod 1777 /tmp

# 読み取り専用ルートファイルシステム + cap-drop=ALL で動かせるよう、
# 書き込み先 (TMPDIR / HOME / カレントディレクトリ) は /tmp に集約する。
# --read-only で実行する場合は /tmp に tmpfs またはボリュームをマウントすること。
WORKDIR /tmp
ENV HOME=/tmp \
    TMPDIR=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    XDG_CONFIG_HOME=/tmp/.config
USER dt
ENTRYPOINT ["/usr/local/bin/dt-ultrahdr.py"]
