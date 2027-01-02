#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
cp pro_ota_secret.h.example "$TMP/pro_ota_secret.h"
FLAGS=(
  --target=armv7-none-eabi -mcpu=cortex-a7 -mfpu=vfpv4-d16 -mfloat-abi=softfp -marm
  -O2 -Wall -DPRO_STILLS=1 -DPRO_OTA_ENABLE_HW_PROBE=1
  -I. -I./include -I"$TMP" -fsyntax-only
)
for f in pro_bg_wifi.c pro_ota_client.c pro_stills_hil.c; do
  echo "[CLANG] checking $f ..."
  clang "${FLAGS[@]}" "$f"
done
echo "PASS: all firmware C sources syntax-checked cleanly for ARMv7 Cortex-A7!"
