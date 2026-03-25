#!/usr/bin/env python3
"""
Playwright visual comparison test.
For each icon: renders font glyph and generated SVG at 32x32 on canvas,
compares pixel-by-pixel, checks correct size.

Usage:
  python3 test_icons.py                             # run all
  python3 test_icons.py --limit 50                  # quick smoke test
  python3 test_icons.py --threshold 5               # allow up to 5% pixel diff
  python3 test_icons.py --report                    # generate test_report.html (visual)
  python3 test_icons.py --ai-report                 # generate test_ai_report.json (AI-readable)
  python3 test_icons.py --report --ai-report        # both reports
"""

import argparse
import base64
import json
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).parent
VENDOR_DIR  = PROJECT_DIR / "vendor" / "vscode"
ICONS_DIR   = PROJECT_DIR / "icons"
MAPPING_FILE = PROJECT_DIR / "mapping.json"

FONT_MAP = {
    "fi":       "file-icons.woff2",
    "devicons": "devopicons.woff2",
    "fa":       "fontawesome.woff2",
    "mf":       "mfixx.woff2",
    "octicons": "octicons.woff2",
}
FONT_FAMILY = {
    "fi":       "FileIconsFont",
    "devicons": "DevopiconsFont",
    "fa":       "FontAwesomeFont",
    "mf":       "MfixxFont",
    "octicons": "OcticonsFont",
}

SIZE = 128  # render/compare size in px (higher = less anti-alias noise in IoU)

FONT_SERVER_URL = "http://127.0.0.1:8765"


def sanitize(name):
    return re.sub(r'[^a-zA-Z0-9_\-]', '_', name)


def parse_font_char(s):
    if "\\" in s:
        return int(s.replace("\\", "").strip(), 16)
    elif len(s) == 1:
        return ord(s)
    else:
        return int(s.strip(), 16)


def ensure_fonts_served():
    """Copy woff2 fonts from vendor/vscode/icons/ to fonts/ for the HTTP server."""
    fonts_dir = PROJECT_DIR / "fonts"
    fonts_dir.mkdir(exist_ok=True)
    for fname in FONT_MAP.values():
        src = VENDOR_DIR / "icons" / fname
        dst = fonts_dir / fname
        if src.exists() and not dst.exists():
            dst.write_bytes(src.read_bytes())


def build_font_face_css() -> str:
    css = ""
    for fid, fname in FONT_MAP.items():
        fam = FONT_FAMILY[fid]
        css += (
            f"@font-face {{ font-family: '{fam}'; "
            f"src: url('{FONT_SERVER_URL}/fonts/{fname}') format('woff2'); }}\n"
        )
    return css


def build_base_page(font_face_css: str) -> str:
    fam_list = json.dumps(list(FONT_FAMILY.values()))
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<style>
{font_face_css}
body {{ margin: 0; background: #1e1e1e; }}
canvas {{ display: none; }}
</style>
</head>
<body>
<div id="status">loading fonts...</div>
<script>
// Force all fonts to download before document.fonts.ready resolves
(async () => {{
  const spans = {fam_list}.map(fam => {{
    const s = document.createElement('span');
    s.style.cssText = `font-family:'${{fam}}';font-size:1px;position:fixed;top:-9999px;opacity:0`;
    s.textContent = 'X';
    document.body.appendChild(s);
    return s;
  }});
  await document.fonts.ready;
  spans.forEach(s => s.remove());
  document.getElementById('status').textContent = 'fonts ready';
}})();
</script>
</body>
</html>"""


# ── JS batch runner injected once into page ─────────────────────────────────

_BATCH_JS_TEMPLATE = """
() => {
  window.__runBatch = async function(icons) {
    const SIZE = __SIZE__;
    const FONT_FAMILY = __FONT_FAMILY__;

    function binarize(pixels, thr = 30) {
      const mask = new Uint8Array(SIZE * SIZE);
      for (let i = 0; i < pixels.length; i += 4)
        mask[i / 4] = pixels[i + 3] > thr ? 1 : 0;
      return mask;
    }
    function iou(a, b) {
      let inter = 0, union = 0;
      for (let i = 0; i < a.length; i++) {
        if (a[i] || b[i]) union++;
        if (a[i] && b[i]) inter++;
      }
      return union === 0 ? 1.0 : inter / union;
    }
    function dilate(mask, w, h) {
      const out = new Uint8Array(w * h);
      for (let y = 0; y < h; y++) {
        for (let x = 0; x < w; x++) {
          const i = y * w + x;
          if (mask[i] || (x>0&&mask[i-1]) || (x<w-1&&mask[i+1]) ||
              (y>0&&mask[i-w]) || (y<h-1&&mask[i+w])) out[i] = 1;
        }
      }
      return out;
    }
    function tolerantIou(a, b, w, h) {
      const da = dilate(a, w, h), db = dilate(b, w, h);
      let mA=0, mB=0, tA=0, tB=0;
      for (let i = 0; i < a.length; i++) {
        if (a[i]) { tA++; if (db[i]) mA++; }
        if (b[i]) { tB++; if (da[i]) mB++; }
      }
      const t = tA + tB;
      return t === 0 ? 1.0 : (mA + mB) / t;
    }
    function checkSize(svgText) {
      const vb = svgText.match(/viewBox=["']([^"']+)["']/);
      if (!vb) return { ok: false, reason: 'no viewBox' };
      const p = vb[1].trim().split(/[\\s,]+/).map(Number);
      if (p.length !== 4) return { ok: false, reason: 'invalid viewBox' };
      const [,, w, h] = p;
      if (w !== h) return { ok: false, reason: `non-square ${w}x${h}` };
      if (w <= 0 || w > 64) return { ok: false, reason: `unusual size ${w}` };
      return { ok: true, w, h };
    }

    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = SIZE;
    const ctx = canvas.getContext('2d');

    const diffCanvas = document.createElement('canvas');
    diffCanvas.width = diffCanvas.height = SIZE;
    const dctx = diffCanvas.getContext('2d');

    const results = [];

    for (const icon of icons) {
      const result = { name: icon.name, pass: true, errors: [] };

      // 1. Size check
      const sizeCheck = checkSize(icon.svgContent);
      if (!sizeCheck.ok) { result.pass = false; result.errors.push('size: ' + sizeCheck.reason); }
      else result.svgSize = `${sizeCheck.w}x${sizeCheck.h}`;

      // 2. Render font glyph — two renders:
      //    A) VSCode-style (16×22px box, top-left) → for visual display in report
      //    B) Square canvas, centered             → for IoU comparison (same normalization as SVG)
      //
      // Using two renders avoids aspect-ratio mismatch: VSCode box is 16:22 (portrait),
      // SVG is square. If we autoCrop both from different aspect-ratio sources, they fill
      // different fractions of the comparison canvas → false shape differences.

      const SCALE = 16;
      const BASE_PX = 13;      // VSCode workbench base font size
      const DEFAULT_PCT = 150; // file-icons theme default font-size
      const effectivePct = icon.fontSize || DEFAULT_PCT;
      const fontPx = BASE_PX * (effectivePct / 100) * SCALE;
      const fontFamily = FONT_FAMILY[icon.fontId] || FONT_FAMILY['fi'];

      // A) VSCode-style display render: 16×22px box, top-left, for the report column
      const BOX_W = 16 * SCALE, BOX_H = 22 * SCALE;
      const vscCanvas = document.createElement('canvas');
      vscCanvas.width = BOX_W; vscCanvas.height = BOX_H;
      const vctx = vscCanvas.getContext('2d');
      vctx.fillStyle = icon.color;
      vctx.font = `${fontPx}px '${fontFamily}'`;
      vctx.textBaseline = 'top';
      vctx.textAlign = 'left';
      vctx.fillText(icon.char, 0, 0);
      result.glyphDataUrl = vscCanvas.toDataURL('image/png');

      // B) Square comparison render: centered in SIZE×SIZE, same conditions as SVG render
      const SQ = SIZE * SCALE;  // large square to avoid clipping, then downscale
      const sqCanvas = document.createElement('canvas');
      sqCanvas.width = sqCanvas.height = SQ;
      const sqctx = sqCanvas.getContext('2d');
      sqctx.fillStyle = icon.color;
      sqctx.font = `${fontPx}px '${fontFamily}'`;
      sqctx.textBaseline = 'middle';
      sqctx.textAlign = 'center';
      sqctx.fillText(icon.char, SQ / 2, SQ / 2);

      // autoCrop: find glyph bbox, fit into SIZE×SIZE square (preserving aspect ratio)
      function autoCrop(srcCanvas, srcW, srcH) {
        const pd = srcCanvas.getContext('2d').getImageData(0, 0, srcW, srcH).data;
        let ax0=srcW, ax1=0, ay0=srcH, ay1=0;
        for (let y=0; y<srcH; y++) for (let x=0; x<srcW; x++) {
          if (pd[(y*srcW+x)*4+3] > 10) {
            if (x<ax0) ax0=x; if (x>ax1) ax1=x;
            if (y<ay0) ay0=y; if (y>ay1) ay1=y;
          }
        }
        if (ax1<=ax0 || ay1<=ay0) return null;
        const PAD=2, cw=ax1-ax0+1+PAD*2, ch=ay1-ay0+1+PAD*2;
        const side=Math.max(cw,ch);
        const out=document.createElement('canvas'); out.width=out.height=SIZE;
        const octx=out.getContext('2d');
        octx.drawImage(srcCanvas, ax0-PAD, ay0-PAD, cw, ch,
          (SIZE-(SIZE*cw/side))/2, (SIZE-(SIZE*ch/side))/2,
          SIZE*cw/side, SIZE*ch/side);
        return out;
      }

      const croppedGlyph = autoCrop(sqCanvas, SQ, SQ);
      ctx.clearRect(0, 0, SIZE, SIZE);
      if (croppedGlyph) ctx.drawImage(croppedGlyph, 0, 0);
      const glyphPixels = new Uint8ClampedArray(ctx.getImageData(0, 0, SIZE, SIZE).data);

      const glyphFilled = Array.from(glyphPixels).filter((_, i) => i % 4 === 3 && glyphPixels[i] > 10).length;
      if (glyphFilled < 4) { result.pass = false; result.errors.push('glyph blank (font not loaded or missing codepoint)'); }

      // 3. Render SVG at SIZE, crop to bounding box for comparison
      const svgB64 = btoa(unescape(encodeURIComponent(icon.svgContent)));
      await new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => { ctx.clearRect(0,0,SIZE,SIZE); ctx.drawImage(img,0,0,SIZE,SIZE); resolve(); };
        img.onerror = reject;
        img.src = 'data:image/svg+xml;base64,' + svgB64;
      }).catch(e => { result.pass = false; result.errors.push('svg render: ' + e); });
      result.svgDataUrl = canvas.toDataURL('image/png');  // store before crop for display

      // Crop SVG to bounding box (same normalization as glyph)
      const croppedSvg = autoCrop(canvas, SIZE, SIZE);
      ctx.clearRect(0, 0, SIZE, SIZE);
      if (croppedSvg) ctx.drawImage(croppedSvg, 0, 0);
      const svgPixels = new Uint8ClampedArray(ctx.getImageData(0, 0, SIZE, SIZE).data);

      const svgFilled = Array.from(svgPixels).filter((_, i) => i % 4 === 3 && svgPixels[i] > 10).length;
      if (svgFilled < 4) { result.pass = false; result.errors.push('svg renders blank'); }

      // 4. Pixel comparison
      const maskG = binarize(glyphPixels);
      const maskS = binarize(svgPixels);
      let score = iou(maskG, maskS);
      if (score < icon.minIou) {
        const t = tolerantIou(maskG, maskS, SIZE, SIZE);
        if (t >= icon.minIou) score = t;
      }
      result.iou = parseFloat(score.toFixed(4));
      result.filledGlyph = maskG.reduce((s,v)=>s+v, 0);
      result.filledSvg   = maskS.reduce((s,v)=>s+v, 0);
      if (score < icon.minIou) {
        result.pass = false;
        result.errors.push(`IoU ${(score*100).toFixed(1)}% < ${(icon.minIou*100).toFixed(0)}% (glyph=${result.filledGlyph}px svg=${result.filledSvg}px)`);
      }

      // 5. Diff image
      //   glyph only  → red   (255, 68, 68)
      //   svg only    → blue  (68, 136, 255)
      //   both match  → gray  (150, 150, 150)
      //   neither     → transparent
      const diffData = dctx.createImageData(SIZE, SIZE);
      for (let i = 0; i < maskG.length; i++) {
        const g = maskG[i], s = maskS[i];
        const o = i * 4;
        if (g && s)       { diffData.data[o]=150; diffData.data[o+1]=150; diffData.data[o+2]=150; diffData.data[o+3]=180; }
        else if (g)       { diffData.data[o]=255; diffData.data[o+1]=68;  diffData.data[o+2]=68;  diffData.data[o+3]=220; }
        else if (s)       { diffData.data[o]=68;  diffData.data[o+1]=136; diffData.data[o+2]=255; diffData.data[o+3]=220; }
      }
      dctx.clearRect(0, 0, SIZE, SIZE);
      dctx.putImageData(diffData, 0, 0);
      result.diffDataUrl = diffCanvas.toDataURL('image/png');

      results.push(result);
    }
    return results;
  };
}
"""

BATCH_JS = (
    _BATCH_JS_TEMPLATE
    .replace("__SIZE__", str(SIZE))
    .replace("__FONT_FAMILY__", json.dumps(FONT_FAMILY))
)


# ── Main test runner ──────────────────────────────────────────────────────────

def _server_running(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def run_tests(limit=None, threshold=60, report=False, ai_report=False, batch_size=100):
    from playwright.sync_api import sync_playwright

    ensure_fonts_served()

    # Start HTTP server if not already running
    server_port = int(FONT_SERVER_URL.split(":")[-1])
    server_proc = None
    if not _server_running(server_port):
        server_proc = subprocess.Popen(
            ["python3", "-m", "http.server", str(server_port)],
            cwd=PROJECT_DIR,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # Wait until it's up
        for _ in range(20):
            if _server_running(server_port):
                break
            time.sleep(0.2)
        else:
            server_proc.kill()
            raise RuntimeError(f"HTTP server failed to start on port {server_port}")

    vscode_theme_path = VENDOR_DIR / "icons" / "file-icons-icon-theme.json"
    with open(vscode_theme_path) as f:
        vscode_theme = json.load(f)

    icon_defs = vscode_theme.get("iconDefinitions", {})
    items = list(icon_defs.items())
    if limit:
        items = items[:limit]

    icons_data = []
    skipped = []
    for name, defn in items:
        font_id = defn.get("fontId", "fi")
        font_char_raw = defn.get("fontCharacter", "")
        color = defn.get("fontColor", "#ffffff")
        svg_path = ICONS_DIR / (sanitize(name) + ".svg")

        if not font_char_raw:
            skipped.append((name, "no fontCharacter"))
            continue
        if not svg_path.exists():
            skipped.append((name, "svg missing"))
            continue

        try:
            cp = parse_font_char(font_char_raw)
            char = chr(cp)
        except Exception as e:
            skipped.append((name, f"parse error: {e}"))
            continue

        font_size_str = defn.get("fontSize", "100%")
        try:
            font_size_pct = float(font_size_str.replace("%", "").strip())
        except Exception:
            font_size_pct = 100.0

        icons_data.append({
            "name": name,
            "fontId": font_id if font_id in FONT_MAP else "fi",
            "char": char,
            "color": color,
            "fontSize": font_size_pct,
            "svgContent": svg_path.read_text(),
            "minIou": threshold / 100,
        })

    total = len(icons_data)
    print(f"Icons to test: {total} (skipped: {len(skipped)})")
    if skipped:
        for n, r in skipped[:5]:
            print(f"  skip {n}: {r}")

    all_results = []
    font_face_css = build_font_face_css()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox"])
        page = browser.new_page()

        base_html = build_base_page(font_face_css)
        (PROJECT_DIR / "test_base.html").write_text(base_html)
        page.goto(FONT_SERVER_URL + "/test_base.html")
        page.wait_for_load_state("networkidle")
        page.evaluate("() => document.fonts.ready")
        page.evaluate(BATCH_JS)

        for batch_start in range(0, total, batch_size):
            batch = icons_data[batch_start:batch_start + batch_size]
            batch_end = batch_start + len(batch)
            print(f"  Batch {batch_start+1}-{batch_end}/{total}...", end="", flush=True)

            results = page.evaluate("(icons) => window.__runBatch(icons)", batch)
            all_results.extend(results)

            passed = sum(1 for r in results if r["pass"])
            print(f" {passed}/{len(results)} passed")

        browser.close()

    if server_proc is not None:
        server_proc.terminate()

    # Summary
    total_pass = sum(1 for r in all_results if r["pass"])
    total_fail = len(all_results) - total_pass
    failed = [r for r in all_results if not r["pass"]]

    print(f"\n{'='*60}")
    print(f"RESULTS: {total_pass}/{len(all_results)} passed, {total_fail} failed")
    print(f"{'='*60}")

    if failed:
        print(f"\nFailed icons ({len(failed)}):")
        for r in failed:
            print(f"  ✗ {r['name']}")
            for e in r["errors"]:
                print(f"      → {e}")

    ious = [r["iou"] for r in all_results if r.get("iou") is not None]
    if ious:
        avg = sum(ious) / len(ious)
        mn = min(ious)
        worst = min(all_results, key=lambda r: r.get("iou", 1))
        print(f"\nIoU shape similarity:")
        print(f"  avg: {avg*100:.1f}%  min: {mn*100:.1f}%  worst: {worst['name']} ({mn*100:.1f}%)")

    if report:
        out = PROJECT_DIR / "test_report.html"
        _write_visual_report(all_results, total_pass, threshold, out)
        print(f"\nVisual report: {out}")

    if ai_report:
        out = PROJECT_DIR / "test_ai_report.json"
        _write_ai_report(all_results, threshold, out)
        print(f"AI report: {out}")

    return total_fail == 0


# ── Visual HTML report ────────────────────────────────────────────────────────

def _iou_color(iou_val: float | None) -> str:
    if iou_val is None:
        return "#888"
    pct = iou_val * 100
    if pct >= 80:
        return "#4caf50"
    if pct >= 60:
        return "#ff9800"
    return "#f44336"


def _write_visual_report(results: list, total_pass: int, threshold: float, out_path: Path):
    # Sort: failed first (by IoU asc), then passed
    failed = sorted([r for r in results if not r["pass"]], key=lambda r: r.get("iou", 0))
    passed = sorted([r for r in results if r["pass"]], key=lambda r: r.get("iou", 1))
    sorted_results = failed + passed

    ious = [r["iou"] for r in results if r.get("iou") is not None]
    avg_iou = sum(ious) / len(ious) * 100 if ious else 0
    total = len(results)
    total_fail = total - total_pass

    img_style = (
        f'width:64px;height:64px;background:#1e1e1e;border:1px solid #333;'
        f'image-rendering:pixelated;display:block'
    )

    rows = []
    for r in sorted_results:
        status = "✅" if r["pass"] else "❌"
        iou_val = r.get("iou")
        iou_pct = f"{iou_val*100:.1f}%" if iou_val is not None else "—"
        badge_color = _iou_color(iou_val)
        errors_html = "<br>".join(r.get("errors", []))
        size = r.get("svgSize", "—")
        row_bg = "" if r["pass"] else 'style="background:#2a1515"'

        glyph_img = (
            f'<img src="{r["glyphDataUrl"]}" style="{img_style}" title="VSCode glyph">'
            if r.get("glyphDataUrl") else '<span style="color:#555">—</span>'
        )
        svg_img = (
            f'<img src="{r["svgDataUrl"]}" style="{img_style}" title="Zed SVG">'
            if r.get("svgDataUrl") else '<span style="color:#555">—</span>'
        )
        diff_img = (
            f'<img src="{r["diffDataUrl"]}" style="{img_style}" title="Diff (red=glyph only, blue=svg only, gray=match)">'
            if r.get("diffDataUrl") else '<span style="color:#555">—</span>'
        )

        rows.append(
            f'<tr {row_bg} class="row" data-pass="{str(r["pass"]).lower()}">'
            f'<td style="font-size:16px;text-align:center">{status}</td>'
            f'<td style="font-family:monospace;font-size:11px;white-space:nowrap">{r["name"]}</td>'
            f'<td>{glyph_img}</td>'
            f'<td>{svg_img}</td>'
            f'<td>{diff_img}</td>'
            f'<td style="text-align:center">'
            f'  <span style="color:{badge_color};font-weight:bold;font-size:13px">{iou_pct}</span>'
            f'  <br><span style="color:#666;font-size:10px">{size}</span>'
            f'</td>'
            f'<td style="color:#f48771;font-size:11px">{errors_html}</td>'
            f'</tr>'
        )

    legend = (
        '<span style="display:inline-block;width:12px;height:12px;background:rgba(255,68,68,0.86);margin-right:4px;vertical-align:middle"></span>glyph only&nbsp;&nbsp;'
        '<span style="display:inline-block;width:12px;height:12px;background:rgba(68,136,255,0.86);margin-right:4px;vertical-align:middle"></span>SVG only&nbsp;&nbsp;'
        '<span style="display:inline-block;width:12px;height:12px;background:rgba(150,150,150,0.7);margin-right:4px;vertical-align:middle"></span>match'
    )

    html = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<title>Icon Test Report</title>
<style>
  body {{ background:#1e1e1e; color:#ccc; font-family:sans-serif; font-size:13px; margin:0; }}
  h2 {{ margin:0; padding:16px; color:#ddd; }}
  .summary {{ padding:8px 16px 16px; display:flex; gap:24px; align-items:center; }}
  .stat {{ background:#252526; border-radius:6px; padding:8px 16px; text-align:center; }}
  .stat-val {{ font-size:22px; font-weight:bold; }}
  .stat-lbl {{ font-size:11px; color:#888; }}
  .controls {{ padding:0 16px 12px; }}
  button {{ background:#3a3a3a; color:#ccc; border:1px solid #555; padding:6px 14px;
            border-radius:4px; cursor:pointer; font-size:12px; margin-right:8px; }}
  button.active {{ background:#0e639c; border-color:#1177bb; color:#fff; }}
  table {{ border-collapse:collapse; width:100%; }}
  th,td {{ padding:6px 10px; border-bottom:1px solid #2a2a2a; vertical-align:middle; }}
  th {{ background:#252526; color:#aaa; font-size:11px; position:sticky; top:0; z-index:10; }}
  tr:hover td {{ background:#252527; }}
</style>
</head>
<body>
<h2>Icon Test Report</h2>
<div class="summary">
  <div class="stat"><div class="stat-val">{total}</div><div class="stat-lbl">tested</div></div>
  <div class="stat"><div class="stat-val" style="color:#4caf50">{total_pass}</div><div class="stat-lbl">passed</div></div>
  <div class="stat"><div class="stat-val" style="color:#f44336">{total_fail}</div><div class="stat-lbl">failed</div></div>
  <div class="stat"><div class="stat-val" style="color:{_iou_color(avg_iou/100)}">{avg_iou:.1f}%</div><div class="stat-lbl">avg IoU</div></div>
  <div class="stat"><div class="stat-val">{threshold}%</div><div class="stat-lbl">threshold</div></div>
</div>
<div class="controls">
  <button class="active" onclick="filter('all',this)">Show all</button>
  <button onclick="filter('failed',this)">Failed only</button>
  &nbsp;&nbsp;Diff legend: {legend}
</div>
<table>
<thead><tr>
  <th></th><th>Name</th>
  <th>VSCode glyph</th><th>Zed SVG</th><th>Diff</th>
  <th>IoU</th><th>Errors</th>
</tr></thead>
<tbody>{''.join(rows)}</tbody>
</table>
<script>
function filter(mode, btn) {{
  document.querySelectorAll('button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('tr.row').forEach(tr => {{
    if (mode === 'all') tr.style.display = '';
    else tr.style.display = tr.dataset.pass === 'false' ? '' : 'none';
  }});
}}
</script>
</body>
</html>"""

    out_path.write_text(html)


# ── AI-readable JSON report ───────────────────────────────────────────────────

def _write_ai_report(results: list, threshold: float, out_path: Path):
    """Write machine-readable report for failed icons, suitable for AI agent consumption."""
    failed = [r for r in results if not r["pass"]]
    failed_sorted = sorted(failed, key=lambda r: r.get("iou", 0))

    # Load mapping for source SVG content
    mapping_icons: dict = {}
    if MAPPING_FILE.exists():
        try:
            mapping_icons = json.loads(MAPPING_FILE.read_text()).get("icons", {})
        except Exception:
            pass

    ious = [r["iou"] for r in results if r.get("iou") is not None]
    avg_iou = sum(ious) / len(ious) * 100 if ious else 0

    icons_out = []
    for r in failed_sorted:
        name = r["name"]
        m = mapping_icons.get(name, {})

        # Load source SVG content if available
        source_svg = None
        source_svg_path = m.get("source_svg")
        if source_svg_path:
            p = PROJECT_DIR / source_svg_path
            if p.exists():
                source_svg = p.read_text()

        # Load generated SVG content
        generated_svg = None
        generated_svg_path = m.get("generated_svg") or f"icons/{sanitize(name)}.svg"
        gp = PROJECT_DIR / generated_svg_path
        if gp.exists():
            generated_svg = gp.read_text()

        icons_out.append({
            "name": name,
            "iou_pct": round(r.get("iou", 0) * 100, 1),
            "font_id": m.get("font_id"),
            "codepoint_hex": m.get("codepoint_hex"),
            "color": m.get("color"),
            "font_size_pct": m.get("font_size_pct"),
            "errors": r.get("errors", []),
            "svg_size": r.get("svgSize"),
            "filled_glyph_px": r.get("filledGlyph"),
            "filled_svg_px": r.get("filledSvg"),
            "generated_svg_path": generated_svg_path,
            "generated_svg": generated_svg,
            "source_svg_path": source_svg_path,
            "source_svg": source_svg,
        })

    report = {
        "threshold_pct": threshold,
        "tested": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "avg_iou_pct": round(avg_iou, 1),
        "note": (
            "Icons below IoU threshold. "
            "'generated_svg' is the current Zed SVG. "
            "'source_svg' is the original upstream SVG (null if unavailable). "
            "diff: red pixels = glyph only, blue = SVG only, gray = match."
        ),
        "icons": icons_out,
    }

    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False))


# ── CLI ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--threshold", type=float, default=60,
                        help="Min IoU shape similarity %% (default: 60)")
    parser.add_argument("--report", action="store_true",
                        help="Generate test_report.html (visual side-by-side)")
    parser.add_argument("--ai-report", action="store_true",
                        help="Generate test_ai_report.json (machine-readable, failed only)")
    parser.add_argument("--batch-size", type=int, default=100)
    args = parser.parse_args()

    ok = run_tests(
        limit=args.limit,
        threshold=args.threshold,
        report=args.report,
        ai_report=args.ai_report,
        batch_size=args.batch_size,
    )
    sys.exit(0 if ok else 1)
