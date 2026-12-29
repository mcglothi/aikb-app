#!/bin/bash
# Makes aikb.icns, aikb.ico and aikb.png from aikb.svg and aikb-small.svg (32 px and less). Needs rsvg-convert, magick and Xcode's iconutil.
# AIKB.icon is the same design in layers, for macOS 26 and newer: build.sh compiles it, and macOS tints it.
set -euo pipefail
cd "$(dirname "$0")"; T=$(mktemp -d); trap 'command rm -rf "$T"' EXIT; mkdir "$T/a.iconset"
art() { if [ "$1" -le 32 ]; then echo aikb-small.svg; else echo aikb.svg; fi; }
for s in 16 20 24 32 40 48 64 128 256; do rsvg-convert -w $s -h $s "$(art $s)" -o "$T/$s.png"; done
magick "$T"/{16,20,24,32,48,64,256}.png "$T/aikb.ico"
for p in 16 32 128 256 512; do for x in 1 2; do
  s=$((p * x)); i=$(((s * 824 + 512) / 1024)); n=icon_${p}x$p; [ $x = 1 ] || n=$n@2x  # the margin that Mac icons have
  rsvg-convert -w $i -h $i "$(art $s)" -o "$T/i.png"
  magick "$T/i.png" -background none -gravity center -extent ${s}x$s "PNG32:$T/a.iconset/$n.png"
done; done
iconutil -c icns "$T/a.iconset" -o "$T/aikb.icns"
command cp -f "$T/aikb.icns" "$T/aikb.ico" .; command cp -f "$T/256.png" aikb.png
