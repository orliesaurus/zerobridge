#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
zero_source=${ZERO_SOURCE:-"$HOME/p/zerolang"}
slots=host_exit,host_read,host_write,host_mem_alloc
for side in request response; do
  node "$zero_source/src/cli.ts" xplat-pack --target darwin-aarch64 \
    --file "$here/${side}_convert_fixture.arm64.hex" \
    --rodata "$here/${side}_convert.rodata" --slots "$slots" \
    --out "$here/$side-convert" --compact
done
node "$zero_source/src/cli.ts" xplat-pack --target darwin-aarch64 \
  --file "$here/response_stream_fixture.arm64.hex" \
  --rodata "$here/response_stream.rodata" --slots "$slots" \
  --out "$here/response-stream-convert" --compact
if command -v cargo >/dev/null 2>&1; then
  (cd "$here" && cargo build --release --offline)
  cp "$here/target/release/zerobridge" "$here/zerobridge"
fi
