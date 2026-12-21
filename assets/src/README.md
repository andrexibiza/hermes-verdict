# Graphic sources

The PNGs in `assets/` are rendered from the HTML files in this directory with headless
Chromium. Edit the HTML, run `render.sh`, and commit the updated PNG.

```bash
CHROME=/path/to/chrome ./render.sh
```

| Source | Output | Size |
| --- | --- | --- |
| `banner.html` | `banner.png` | 1920×600 (1.5×) |
| `logo.html` | `logo.png` | 512×512 (alpha) |
| `architecture.html` | `architecture.png` | 1400×860 |
| `knowledge-graph.html` | `knowledge-graph.png` | 1400×820 |
| `social.html` | `social-preview.png` | 1280×640 |
| `terminal-explain.html` | `terminal-explain.png` | 2320×984 (2×) |
| `terminal-file.html` | `terminal-file.png` | 2320×1136 (2×) |

`render.sh` downloads Inter, Space Grotesk and JetBrains Mono (SIL OFL) into `fonts/` on first
run; the fonts are ignored by git. Text is kept in HTML, so version numbers, test counts and
copy changes are a one-line edit plus a re-render. The terminal screenshots reproduce real
`hermes verdict explain` and `hermes verdict file --short` output; refresh them when those
outputs change.
