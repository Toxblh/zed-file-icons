#!/usr/bin/env python3
"""
Build script: downloads sources and converts file-icons/vscode font-based icon theme → Zed SVG icon theme.

Phases:
  1. download  — clone VSCode repo to vendor/vscode/, cache SVG originals to cache/svgs/
  2. build     — extract font glyphs → SVGs in icons/, generate icon_themes/file-icons.json
  3. mapping   — write mapping.json with glyph→SVG provenance for every icon

Usage:
  python3 build.py                   # all phases
  python3 build.py --download-only   # only Phase 1
  python3 build.py --build-only      # only Phase 2+3 (skip download)
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_DIR   = Path(__file__).parent
VENDOR_DIR    = PROJECT_DIR / "vendor" / "vscode"
CACHE_SVG_DIR = PROJECT_DIR / "cache" / "svgs"
ICONS_DIR     = PROJECT_DIR / "icons"
THEMES_DIR    = PROJECT_DIR / "icon_themes"
MAPPING_FILE  = PROJECT_DIR / "mapping.json"

REPO_URL = "https://github.com/file-icons/vscode"

FONT_MAP = {
    "fi":       "file-icons.woff2",
    "devicons": "devopicons.woff2",
    "fa":       "fontawesome.woff2",
    "mf":       "mfixx.woff2",
    "octicons": "octicons.woff2",
}

SIZE = 32  # SVG viewBox size


# ── Phase 1: Download ──────────────────────────────────────────────────────────

def download_vscode_repo():
    """Clone or update file-icons/vscode into vendor/vscode/."""
    if not VENDOR_DIR.exists():
        print("Cloning file-icons/vscode...")
        VENDOR_DIR.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--depth=1", REPO_URL, str(VENDOR_DIR)],
            check=True,
        )
        print("  Cloned.")
    else:
        print("Updating file-icons/vscode...")
        result = subprocess.run(
            ["git", "-C", str(VENDOR_DIR), "pull", "--ff-only"],
            capture_output=True, text=True,
        )
        print(f"  {result.stdout.strip() or result.stderr.strip()}")



def _download_svg_sources():
    """Download original SVG sources for all 5 font families into cache/svgs/."""
    CACHE_SVG_DIR.mkdir(parents=True, exist_ok=True)
    _download_fi_svgs()
    _download_oct_svgs()
    _download_devicons_svgs()
    _download_mf_svgs()
    _download_fa_svgs()


SVG_REPOS = {
    "fi":       "https://github.com/file-icons/icons",
    "oct":      "https://github.com/primer/octicons",
    "devicons": "https://github.com/vorillaz/devicons",
    "mf":       "https://github.com/file-icons/MFixx",
    "fa":       "https://github.com/FortAwesome/Font-Awesome",
}


def _clone_or_update(url: str, dest: Path):
    if not dest.exists():
        print(f"  Cloning {url} → {dest.relative_to(PROJECT_DIR)} ...")
        subprocess.run(["git", "clone", "--depth=1", url, str(dest)], check=True)
    else:
        print(f"  Updating {dest.relative_to(PROJECT_DIR)} ...")
        result = subprocess.run(
            ["git", "-C", str(dest), "pull", "--ff-only"],
            capture_output=True, text=True,
        )
        print(f"    {result.stdout.strip() or result.stderr.strip()}")


def _download_svg_sources():
    """Clone all 5 SVG source repos into cache/svgs/."""
    CACHE_SVG_DIR.mkdir(parents=True, exist_ok=True)
    for key, url in SVG_REPOS.items():
        _clone_or_update(url, CACHE_SVG_DIR / key)


def download():
    print("=== Phase 1: Download ===")
    download_vscode_repo()
    print("Downloading SVG source indexes...")
    _download_svg_sources()
    print()


# ── SVG source lookups (lazy per-icon downloads) ───────────────────────────────

def _make_fi_lookup():
    """file-icons/icons — codepoint→SVG via icons.tsv, SVGs in svg/."""
    repo = CACHE_SVG_DIR / "fi"
    tsv_path = repo / "icons.tsv"
    cp_to_svg: dict[int, str] = {}
    if tsv_path.exists():
        for line in tsv_path.read_text().splitlines():
            if line.startswith("#") or not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) < 4:
                continue
            cp_str, svg_file = parts[0].strip(), parts[3].strip()
            if svg_file and cp_str.startswith("U+"):
                try:
                    cp_to_svg[int(cp_str[2:], 16)] = svg_file
                except ValueError:
                    pass

    def get_svg(cp: int) -> tuple[str | None, str | None]:
        svg_name = cp_to_svg.get(cp)
        if not svg_name:
            return None, None
        p = repo / "svg" / svg_name
        if p.exists():
            return p.read_text(), str(p.relative_to(PROJECT_DIR))
        return None, None

    return get_svg


def _make_oct_lookup():
    """primer/octicons — SVGs in icons/, named like 'file-16.svg'."""
    repo = CACHE_SVG_DIR / "oct"
    font_path = VENDOR_DIR / "icons" / "octicons.woff2"
    from fontTools.ttLib import TTFont
    cmap = TTFont(str(font_path)).getBestCmap() or {}

    ALIASES = {
        "file-text": "file", "file-code": "file-code", "file-pdf": "file",
        "clippy": "paste", "trashcan": "trash", "primitive-square": "square-fill",
        "primitive-dot": "dot-fill", "octoface": "smiley",
    }

    def get_svg(cp: int) -> tuple[str | None, str | None]:
        glyph = cmap.get(cp)
        if not glyph:
            return None, None
        base = ALIASES.get(glyph, glyph).replace("_", "-").lower()
        for variant in [base + "-16.svg", base + "-24.svg", base + ".svg"]:
            p = repo / "icons" / variant
            if p.exists():
                return p.read_text(), str(p.relative_to(PROJECT_DIR))
        return None, None

    return get_svg


def _make_devicons_lookup():
    """vorillaz/devicons — SVGs in !SVG/."""
    repo = CACHE_SVG_DIR / "devicons"
    font_path = VENDOR_DIR / "icons" / "devopicons.woff2"
    from fontTools.ttLib import TTFont
    cmap = TTFont(str(font_path)).getBestCmap() or {}

    def get_svg(cp: int) -> tuple[str | None, str | None]:
        glyph = cmap.get(cp)
        if not glyph:
            return None, None
        for name in [glyph + ".svg", glyph.replace("_", "-") + ".svg"]:
            p = repo / "!SVG" / name
            if p.exists():
                return p.read_text(), str(p.relative_to(PROJECT_DIR))
        return None, None

    return get_svg


def _make_mf_lookup():
    """file-icons/MFixx — codepoints from charmap.md, SVGs in svg/."""
    repo = CACHE_SVG_DIR / "mf"
    cp_to_svg: dict[int, str] = {}
    charmap_path = repo / "charmap.md"
    if charmap_path.exists():
        pattern = re.compile(
            r'href="[^"]*?/svg/([^"?]+\.svg)[^"]*".*?<a name="([0-9A-Fa-f]+)">',
            re.DOTALL,
        )
        for m in pattern.finditer(charmap_path.read_text()):
            try:
                cp_to_svg[int(m.group(2), 16)] = m.group(1)
            except ValueError:
                pass

    def get_svg(cp: int) -> tuple[str | None, str | None]:
        svg_name = cp_to_svg.get(cp)
        if not svg_name:
            return None, None
        p = repo / "svg" / svg_name
        if p.exists():
            return p.read_text(), str(p.relative_to(PROJECT_DIR))
        return None, None

    return get_svg


def _make_fa_lookup():
    """FortAwesome/Font-Awesome — SVGs in svgs/{solid,brands,regular}/."""
    repo = CACHE_SVG_DIR / "fa"
    font_path = VENDOR_DIR / "icons" / "fontawesome.woff2"
    from fontTools.ttLib import TTFont
    cmap = TTFont(str(font_path)).getBestCmap() or {}

    def get_svg(cp: int) -> tuple[str | None, str | None]:
        glyph = cmap.get(cp)
        if not glyph:
            return None, None
        name = glyph.replace("_", "-") + ".svg"
        for category in ["solid", "brands", "regular"]:
            p = repo / "svgs" / category / name
            if p.exists():
                return p.read_text(), str(p.relative_to(PROJECT_DIR))
        return None, None

    return get_svg


# ── Phase 2: Font extraction helpers ──────────────────────────────────────────

def load_font(font_path):
    from fontTools.ttLib import TTFont
    return TTFont(font_path)


def get_glyph_svg_path(font, codepoint):
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.boundsPen import BoundsPen

    cmap = font.getBestCmap()
    if cmap is None:
        return None, None
    glyph_name = cmap.get(codepoint)
    if glyph_name is None:
        return None, None
    glyph_set = font.getGlyphSet()
    if glyph_name not in glyph_set:
        return None, None

    glyph = glyph_set[glyph_name]
    width = glyph.width
    units_per_em = font["head"].unitsPerEm

    try:
        ascender = font["OS/2"].sTypoAscender
        descender = font["OS/2"].sTypoDescender
    except Exception:
        ascender = font["hhea"].ascent
        descender = font["hhea"].descent

    pen = SVGPathPen(glyph_set)
    glyph.draw(pen)
    path_data = pen.getCommands()

    bp = BoundsPen(glyph_set)
    glyph.draw(bp)
    glyph_bounds = bp.bounds

    return path_data, (width, ascender, descender, units_per_em, glyph_bounds)


def make_svg(path_data, metrics, color, font_size_pct=100.0, icon_name=""):
    width, ascender, descender, units_per_em, glyph_bounds = metrics

    if units_per_em <= 0:
        units_per_em = 1000
    if width <= 0:
        width = units_per_em

    PADDING = 1.0

    if glyph_bounds is not None:
        bx_min, by_min, bx_max, by_max = glyph_bounds
        b_width = bx_max - bx_min
        b_height = by_max - by_min
    else:
        bx_min = 0
        by_min = ascender - units_per_em if ascender else -(units_per_em // 2)
        bx_max = width if width > 0 else units_per_em
        by_max = ascender if ascender else units_per_em // 2
        b_width = bx_max - bx_min
        b_height = by_max - by_min

    if b_width <= 0 or b_height <= 0:
        b_width = units_per_em
        b_height = units_per_em
        bx_min = 0
        by_min = 0
        bx_max = b_width
        by_max = b_height

    usable = SIZE - 2 * PADDING
    scale = min(usable / b_width, usable / b_height)
    scale *= font_size_pct / 100.0
    max_scale = usable / max(b_width, b_height)
    scale = min(scale, max_scale)

    # Left-align horizontally (matches VSCode: textAlign='left')
    # Center vertically
    y_center_font = (by_min + by_max) / 2
    tx = PADDING / scale - bx_min
    ty = -(SIZE / (2 * scale)) - y_center_font

    transform = f"scale({scale:.6f},{-scale:.6f}) translate({tx:.4f},{ty:.4f})"

    thin_stroke = icon_name.startswith("_cpp_")
    extra = (
        f' stroke="{color}" vector-effect="non-scaling-stroke"'
        f' stroke-width="0.6" stroke-linecap="round" stroke-linejoin="round"'
        if thin_stroke else ""
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {SIZE} {SIZE}">'
        f'<path fill="{color}"{extra} transform="{transform}" d="{path_data}"/>'
        f'</svg>'
    )


def parse_font_char(font_char_str):
    if "\\" in font_char_str:
        return int(font_char_str.replace("\\", "").strip(), 16)
    elif len(font_char_str) == 1:
        return ord(font_char_str)
    else:
        return int(font_char_str.strip(), 16)


def sanitize_name(name):
    return re.sub(r'[^a-zA-Z0-9_\-]', '_', name)


def make_default_folder_svg(color="#90a4ae"):
    # octicon-file-directory-fill (from file-icons/vscode GitHub extension)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path fill="{color}" d="M1.75 1A1.75 1.75 0 0 0 0 2.75v10.5C0 14.216.784 15 1.75 15h12.5A1.75 1.75 0 0 0 16 13.25v-8.5A1.75 1.75 0 0 0 14.25 3H7.5a.25.25 0 0 1-.2-.1l-.9-1.2C6.07 1.26 5.55 1 5 1H1.75Z"/></svg>'

def make_default_folder_open_svg(color="#90a4ae"):
    # octicon-file-directory-open-fill (from file-icons/vscode GitHub extension)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path fill="{color}" d="M.513 1.513A1.75 1.75 0 0 1 1.75 1h3.5c.55 0 1.07.26 1.4.7l.9 1.2a.25.25 0 0 0 .2.1H13a1 1 0 0 1 1 1v.5H2.75a.75.75 0 0 0 0 1.5h11.978a1 1 0 0 1 .994 1.117L15 13.25A1.75 1.75 0 0 1 13.25 15H1.75A1.75 1.75 0 0 1 0 13.25V2.75c0-.464.184-.91.513-1.237Z"/></svg>'



# ── Phase 2: Build ─────────────────────────────────────────────────────────────

def build() -> dict:
    """Generate SVGs from font glyphs. Returns mapping data dict."""
    print("=== Phase 2: Build ===")

    # Clear output folders before (re)generating
    if ICONS_DIR.exists():
        for f in ICONS_DIR.glob("*.svg"):
            f.unlink()
        print(f"  Cleared {ICONS_DIR.name}/")
    ICONS_DIR.mkdir(exist_ok=True)
    THEMES_DIR.mkdir(exist_ok=True)

    theme_json_path = VENDOR_DIR / "icons" / "file-icons-icon-theme.json"
    with open(theme_json_path) as f:
        theme = json.load(f)

    icon_defs = theme.get("iconDefinitions", {})
    file_extensions = theme.get("fileExtensions", {})
    file_names = theme.get("fileNames", {})
    language_ids = theme.get("languageIds", {})
    folder_names = theme.get("folderNames", {})
    folder_names_expanded = theme.get("folderNamesExpanded", {})

    # Build SVG source lookups (lazy per-icon downloads)
    print("Loading SVG source maps...")
    svg_lookups = {
        "fi":       _make_fi_lookup(),
        "octicons": _make_oct_lookup(),
        "devicons": _make_devicons_lookup(),
        "fa":       _make_fa_lookup(),
        "mf":       _make_mf_lookup(),
    }

    # Load fonts lazily
    loaded_fonts: dict = {}
    def get_font(font_id):
        if font_id not in loaded_fonts:
            font_file = FONT_MAP.get(font_id)
            if not font_file:
                return None
            font_path = VENDOR_DIR / "icons" / font_file
            if not font_path.exists():
                return None
            loaded_fonts[font_id] = load_font(str(font_path))
        return loaded_fonts[font_id]

    icon_to_svg: dict[str, str] = {}
    mapping_icons: dict[str, dict] = {}
    failed: list[str] = []

    print(f"Processing {len(icon_defs)} icon definitions...")
    for name, defn in icon_defs.items():
        font_id = defn.get("fontId", "fi")
        font_char = defn.get("fontCharacter", "")
        color = defn.get("fontColor", "#ffffff")
        font_size_str = defn.get("fontSize", "100%")
        try:
            font_size_pct = float(font_size_str.replace("%", "").strip())
        except Exception:
            font_size_pct = 100.0

        if not font_char:
            failed.append(name)
            continue

        try:
            codepoint = parse_font_char(font_char)
        except Exception:
            failed.append(name)
            continue

        font = get_font(font_id if font_id in FONT_MAP else "fi")
        if font is None:
            failed.append(name)
            continue

        path_data, metrics = get_glyph_svg_path(font, codepoint)
        if not path_data:
            failed.append(name)
            continue

        svg_content = make_svg(path_data, metrics, color, font_size_pct, name)
        svg_filename = sanitize_name(name) + ".svg"
        svg_path = ICONS_DIR / svg_filename
        svg_path.write_text(svg_content)
        icon_to_svg[name] = svg_filename

        # Try to find the original source SVG
        lookup = svg_lookups.get(font_id if font_id in svg_lookups else "fi")
        source_svg_path: str | None = None
        if lookup:
            _, source_svg_path = lookup(codepoint)

        mapping_icons[name] = {
            "font_id": font_id if font_id in FONT_MAP else "fi",
            "codepoint": codepoint,
            "codepoint_hex": format(codepoint, "04X"),
            "color": color,
            "font_size_pct": font_size_pct,
            "source_svg": source_svg_path,
            "generated_svg": f"icons/{svg_filename}",
        }

    print(f"Generated {len(icon_to_svg)} SVGs, failed: {len(failed)}")
    if failed:
        print(f"  Failed: {failed[:10]}{'...' if len(failed) > 10 else ''}")

    # Default folder icons (octicon-file-directory, replaces font glyph)
    (ICONS_DIR / "_folder.svg").write_text(make_default_folder_svg())
    (ICONS_DIR / "_folder_open.svg").write_text(make_default_folder_open_svg())
    # Note: _file.svg comes from the font glyph above — do NOT override it

    # Build Zed theme JSON
    file_icons_map = {n: {"path": f"./icons/{f}"} for n, f in icon_to_svg.items()}

    file_suffixes = {
        ext: icon for ext, icon in file_extensions.items() if icon in icon_to_svg
    }

    CASE_ALIASES = {
        "cmakelists.txt": "CMakeLists.txt", "gnumakefile": "GNUmakefile",
        "bsdmakefile": "BSDmakefile", "dockerfile": "Dockerfile",
        "makefile": "Makefile", "rakefile": "Rakefile", "gemfile": "Gemfile",
        "guardfile": "Guardfile", "procfile": "Procfile",
        "vagrantfile": "Vagrantfile", "podfile": "Podfile",
        "fastfile": "Fastfile", "appfile": "Appfile", "matchfile": "Matchfile",
        "snapfile": "Snapfile", "gymfile": "Gymfile", "dangerfile": "Dangerfile",
        "berksfile": "Berksfile", "cheffile": "Cheffile", "thorfile": "Thorfile",
        "brewfile": "Brewfile",
    }
    LANG_TO_FILENAME = {"dockerfile": "Dockerfile", "docker": "Dockerfile"}

    file_stems: dict[str, str] = {}
    for fname, icon_name in file_names.items():
        if icon_name in icon_to_svg:
            variants = {fname, fname.upper()}
            if fname:
                variants.add(fname[0].upper() + fname[1:])
            if fname in CASE_ALIASES:
                variants.add(CASE_ALIASES[fname])
            for v in variants:
                file_stems[v] = icon_name

    for lang_id, icon_name in language_ids.items():
        if icon_name in icon_to_svg and lang_id.lower() in LANG_TO_FILENAME:
            fname = LANG_TO_FILENAME[lang_id.lower()]
            for v in {fname, fname.upper(), fname[0].upper() + fname[1:]}:
                file_stems.setdefault(v, icon_name)

    def _stems_from_map(fn_map: dict) -> dict:
        stems: dict = {}
        for fname, icon_name in fn_map.items():
            if icon_name not in icon_to_svg:
                continue
            variants = {fname, fname.upper()}
            if fname:
                variants.add(fname[0].upper() + fname[1:])
            if fname in CASE_ALIASES:
                variants.add(CASE_ALIASES[fname])
            for v in variants:
                stems[v] = icon_name
        return stems

    def _named_dirs(fn_map, fe_map) -> dict:
        result: dict = {}
        for dname, icon_name in fn_map.items():
            if icon_name in icon_to_svg:
                expanded = fe_map.get(dname, icon_name)
                result[dname] = {
                    "collapsed": f"./icons/{icon_to_svg[icon_name]}",
                    "expanded": f"./icons/{icon_to_svg.get(expanded, icon_to_svg[icon_name])}",
                }
        return result

    # Dark theme mappings (base)
    named_directory_icons = _named_dirs(folder_names, folder_names_expanded)

    # Light theme mappings — override dark with light variants where present
    light = theme.get("light", {})
    light_file_suffixes = {
        ext: icon for ext, icon in {**file_extensions, **light.get("fileExtensions", {})}.items()
        if icon in icon_to_svg
    }
    light_file_stems = {**file_stems, **_stems_from_map(light.get("fileNames", {}))}
    light_named_dirs = _named_dirs(
        {**folder_names, **light.get("folderNames", {})},
        folder_names_expanded,
    )

    zed_theme = {
        "$schema": "https://zed.dev/schema/icon_themes/v0.3.0.json",
        "name": "File Icons",
        "author": "file-icons",
        "themes": [
            {
                "name": "File Icons",
                "appearance": "dark",
                "directory_icons": {
                    "collapsed": "./icons/_folder.svg",
                    "expanded": "./icons/_folder_open.svg",
                },
                "named_directory_icons": named_directory_icons,
                "file_stems": file_stems,
                "file_suffixes": file_suffixes,
                "file_icons": file_icons_map,
            },
            {
                "name": "File Icons Light",
                "appearance": "light",
                "directory_icons": {
                    "collapsed": "./icons/_folder.svg",
                    "expanded": "./icons/_folder_open.svg",
                },
                "named_directory_icons": light_named_dirs,
                "file_stems": light_file_stems,
                "file_suffixes": light_file_suffixes,
                "file_icons": file_icons_map,
            },
        ],
    }

    out_theme = THEMES_DIR / "file-icons.json"
    with open(out_theme, "w") as f:
        json.dump(zed_theme, f, indent=2)

    print(f"Theme JSON: {out_theme}")
    print(f"  file_suffixes: {len(file_suffixes)}, file_stems: {len(file_stems)}, file_icons: {len(file_icons_map)}")

    return mapping_icons


# ── Phase 3: Save mapping ──────────────────────────────────────────────────────

def save_mapping(mapping_icons: dict):
    print("=== Phase 3: Mapping ===")

    # Get vscode commit hash
    vscode_commit = None
    try:
        result = subprocess.run(
            ["git", "-C", str(VENDOR_DIR), "rev-parse", "HEAD"],
            capture_output=True, text=True,
        )
        vscode_commit = result.stdout.strip() or None
    except Exception:
        pass

    mapping = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "vscode_commit": vscode_commit,
        "icons": mapping_icons,
    }

    with open(MAPPING_FILE, "w") as f:
        json.dump(mapping, f, indent=2)

    print(f"Mapping saved: {MAPPING_FILE} ({len(mapping_icons)} icons)")


# ── CLI ────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Build Zed file-icons extension")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--download-only", action="store_true", help="Only Phase 1: download")
    group.add_argument("--build-only", action="store_true", help="Only Phase 2+3: build+mapping (skip download)")
    args = parser.parse_args()

    if args.download_only:
        download()
    elif args.build_only:
        mapping_icons = build()
        save_mapping(mapping_icons)
    else:
        download()
        mapping_icons = build()
        save_mapping(mapping_icons)

    print("Done!")


if __name__ == "__main__":
    main()
