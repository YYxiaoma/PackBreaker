#!/bin/sh
# 在 Alpine 构建阶段编译精简版 ffmpeg（仅截图/探测所需组件），供发种素材提取使用。
# 需要环境变量：FFMPEG_VERSION、FFMPEG_SHA256；调用前已安装 build-base/pkgconf/curl/xz/
# zimg-dev/libplacebo-dev/dav1d-dev。
set -eu

version="${FFMPEG_VERSION:?FFMPEG_VERSION is required}"
sha256="${FFMPEG_SHA256:?FFMPEG_SHA256 is required}"

cd /tmp
curl -fsSL -o "ffmpeg-${version}.tar.xz" "https://ffmpeg.org/releases/ffmpeg-${version}.tar.xz"
printf '%s  %s\n' "$sha256" "ffmpeg-${version}.tar.xz" | sha256sum -c -
tar -xf "ffmpeg-${version}.tar.xz"
cd "ffmpeg-${version}"

./configure \
  --prefix=/usr/local \
  --disable-everything \
  --disable-autodetect \
  --disable-doc \
  --disable-htmlpages \
  --disable-manpages \
  --disable-podpages \
  --disable-txtpages \
  --disable-network \
  --disable-debug \
  --disable-ffplay \
  --disable-avdevice \
  --disable-x86asm \
  --enable-gpl \
  --enable-small \
  --enable-libzimg \
  --enable-libplacebo \
  --enable-libdav1d \
  --enable-vulkan \
  --enable-protocol=file,pipe \
  --enable-demuxer=matroska,mov,mpegts,mpegtsraw,mpegps,avi,flv,asf,mpegvideo,ogg,rm,dv,image2,mjpeg,h264,hevc,av1 \
  --enable-decoder=h264,hevc,mpeg2video,mpeg4,mpeg1video,vc1,wmv3,wmv2,flv,msmpeg4v2,msmpeg4v3,h263,rv10,rv20,rv30,rv40,vp8,vp9,libdav1d,mjpeg,prores,dnxhd,rawvideo,tscc,cinepak,svq3 \
  --enable-parser=h264,hevc,av1,mpeg4video,mpegvideo,vc1,vp8,vp9,mjpeg \
  --enable-encoder=mjpeg \
  --enable-muxer=image2 \
  --enable-filter=scale,zscale,tonemap,libplacebo,format,crop,pad,transpose,setsar,setpts,null \
  --enable-bsf=extract_extradata,h264_mp4toannexb,hevc_mp4toannexb

make -j"$(nproc)"
make install
rm -rf "/tmp/ffmpeg-${version}" "/tmp/ffmpeg-${version}.tar.xz"
