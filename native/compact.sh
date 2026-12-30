#!/bin/sh
# Host cross build, using a dedicated Mbed TLS source tree.
set -eu
cd "$(dirname "$0")"
: "${MBED_SRC:?specify absolute path to a clean mbedtls-3.6.8 tree}"
prefix=${CROSS_COMPILE:-mipsel-openwrt-linux-}
flags="-Os -mips32r2 -mtune=24kc -msoft-float -fPIC -flto -ffunction-sections -fdata-sections -fstack-protector-strong"
cp compact.h "$MBED_SRC/include/mbedtls/mbedtls_config.h"
make -s -C "$MBED_SRC/library" clean
make -s -C "$MBED_SRC/library" -j4 libmbedcrypto.a libmbedx509.a libmbedtls.a \
  CC="${prefix}gcc" AR="${prefix}gcc-ar" \
  CFLAGS="$flags -Wno-unterminated-string-initialization"
"${prefix}gcc" $flags -std=c11 -Wall -Wextra -Werror -shared \
  -Wl,-z,now,-z,relro,-z,defs,-z,max-page-size=4096,--build-id=none \
  -Wl,--gc-sections,--exclude-libs,ALL -s -I"$MBED_SRC/include" \
  -pthread telegram.c "$MBED_SRC/library/libmbedtls.a" "$MBED_SRC/library/libmbedx509.a" \
  "$MBED_SRC/library/libmbedcrypto.a" -o ../app/telegram.so
