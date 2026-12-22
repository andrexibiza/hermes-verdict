#!/usr/bin/env bash
# Render every README graphic from the HTML sources in this directory.
#
# Needs: Chromium/Chrome, Python 3 with Pillow. Fonts (Inter, Space Grotesk, JetBrains Mono,
# all SIL OFL) are downloaded into ./fonts on first run and are not committed.
#
# Usage: CHROME=/path/to/chrome ./render.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="$(cd "$here/.." && pwd)"
chrome="${CHROME:-$(command -v chromium || command -v chromium-browser || command -v google-chrome || true)}"
[ -n "$chrome" ] || { echo "set CHROME=/path/to/chrome" >&2; exit 1; }

mkdir -p "$here/fonts"
get() { [ -f "$here/fonts/$1" ] || curl -sL -o "$here/fonts/$1" "$2"; }
get Inter.ttf "https://github.com/google/fonts/raw/main/ofl/inter/Inter%5Bopsz%2Cwght%5D.ttf"
get SpaceGrotesk.ttf "https://github.com/google/fonts/raw/main/ofl/spacegrotesk/SpaceGrotesk%5Bwght%5D.ttf"
get JetBrainsMono.ttf "https://github.com/google/fonts/raw/main/ofl/jetbrainsmono/JetBrainsMono%5Bwght%5D.ttf"

# render <source> <width> <height> <scale> <output> [quantize|keep-alpha]
render() {
  local src="$1" w="$2" h="$3" scale="$4" dst="$5" mode="${6:-quantize}"
  local raw="$here/.render-$src.png"
  "$chrome" --headless=new --no-sandbox --disable-gpu --hide-scrollbars \
    --allow-file-access-from-files --force-device-scale-factor="$scale" \
    --window-size="$w,$h" --virtual-time-budget=4000 \
    --default-background-color=00000000 --screenshot="$raw" "file://$here/$src.html" 2>/dev/null
  python3 - "$raw" "$out/$dst" "$mode" <<'PY'
import sys
from PIL import Image
raw, dst, mode = sys.argv[1], sys.argv[2], sys.argv[3]
im = Image.open(raw)
if mode == "quantize":
    im = im.convert("RGB")
    im.quantize(colors=256, method=Image.Quantize.MEDIANCUT,
                dither=Image.Dither.FLOYDSTEINBERG).save(dst, optimize=True)
else:
    im.save(dst, optimize=True)
print(f"{dst} {im.size[0]}x{im.size[1]}")
PY
  rm -f "$raw"
}

render banner         1280 400 1.5 banner.png
render architecture   1400 860 1   architecture.png
render knowledge-graph 1400 820 1  knowledge-graph.png
render social         1280 640 1   social-preview.png
render terminal-explain 1160 492 2 terminal-explain.png
render terminal-file  1160 568 2  terminal-file.png
render logo           512  512 1  logo.png keep-alpha

mkdir -p "$out/marketplace"
render terminal-gates       1160 520 2 marketplace/status.png
render terminal-calibrate   1160 580 2 marketplace/calibrate.png
render terminal-pretool     1160 430 2 marketplace/pre-tool-gate.png
render terminal-memory-gate 1160 430 2 marketplace/memory-gate.png
cp "$out/terminal-explain.png" "$out/marketplace/explain.png"
