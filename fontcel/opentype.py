from __future__ import annotations

import math
import os
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol, cast

from fontTools import unicodedata as ft_ud
from fontTools.colorLib.builder import buildCOLR, buildCPAL
from fontTools.misc.timeTools import epoch_diff as _MAC_EPOCH_DIFF
from fontTools.ttLib import TTFont, newTable, woff2
from fontTools.ttLib.tables._k_e_r_n import KernTable_format_0

try:
    import ots as _ots_module
except ImportError:  # pragma: no cover - optional fallback when uninstalled
    _ots_module = None

from .model import ColorLayer, FaceInfo, Family, all_unicodes

DEFAULT_FONT_EPOCH = 1767225600  # 2026-01-01T00:00:00Z


def resolve_font_timestamp(timestamp: int | None = None) -> int:
    """Resolve deterministic Unix timestamp (SOURCE_DATE_EPOCH > explicit > fixed default)."""
    env_val = os.environ.get("SOURCE_DATE_EPOCH")
    if env_val is not None and env_val.strip():
        try:
            return int(env_val.strip())
        except ValueError:
            pass
    if timestamp is not None:
        return int(timestamp)
    return DEFAULT_FONT_EPOCH


def unix_to_mac_timestamp(unix_ts: int) -> int:
    """Convert Unix epoch seconds to OpenType/Mac 1904 epoch seconds."""
    return max(0, int(unix_ts) - int(_MAC_EPOCH_DIFF))


class _Header(Protocol):
    unitsPerEm: int
    macStyle: int
    fontRevision: float
    flags: int
    created: int
    modified: int
    xMin: int
    yMin: int
    xMax: int
    yMax: int


class _Gasp(Protocol):
    version: int
    gaspRange: dict[int, int]


class _Panose(Protocol):
    bFamilyType: int
    bSerifStyle: int
    bWeight: int
    bProportion: int
    bContrast: int
    bStrokeVariation: int
    bArmStyle: int
    bLetterForm: int
    bMidline: int
    bXHeight: int


class _OS2(Protocol):
    version: int
    panose: _Panose
    achVendID: str
    fsType: int
    usWidthClass: int
    usWeightClass: int
    fsSelection: int
    sTypoAscender: int
    sTypoDescender: int
    sTypoLineGap: int
    usWinAscent: int
    usWinDescent: int
    sxHeight: int
    sCapHeight: int
    ySubscriptXSize: int
    ySubscriptYSize: int
    ySubscriptXOffset: int
    ySubscriptYOffset: int
    ySuperscriptXSize: int
    ySuperscriptYSize: int
    ySuperscriptXOffset: int
    ySuperscriptYOffset: int
    yStrikeoutSize: int
    yStrikeoutPosition: int
    ulUnicodeRange1: int
    ulUnicodeRange2: int
    ulUnicodeRange3: int
    ulUnicodeRange4: int
    ulCodePageRange1: int
    ulCodePageRange2: int
    usMaxContext: int

    def recalcUnicodeRanges(
        self, ttFont: TTFont, pruneOnly: bool = False
    ) -> set[int]: ...
    def recalcCodePageRanges(
        self, ttFont: TTFont, pruneOnly: bool = False
    ) -> set[int]: ...


class _Hhea(Protocol):
    ascent: int
    descent: int
    lineGap: int
    advanceWidthMax: int
    minLeftSideBearing: int
    minRightSideBearing: int
    xMaxExtent: int
    caretSlopeRise: int
    caretSlopeRun: int
    caretOffset: int


def header(font: TTFont) -> _Header:
    return cast(_Header, font["head"])


def gasp_table(table: object) -> _Gasp:
    return cast(_Gasp, table)


def os2_table(font: TTFont) -> _OS2:
    return cast(_OS2, font["OS/2"])


def panose(font: TTFont) -> _Panose:
    return os2_table(font).panose


def hhea_table(font: TTFont) -> _Hhea:
    return cast(_Hhea, font["hhea"])


@dataclass(frozen=True)
class RibbiNames:
    family_name: str  # nameID 1
    style_name: str  # nameID 2
    typographic_family: str | None  # nameID 16
    typographic_subfamily: str | None  # nameID 17
    full_name: str  # nameID 4
    is_bold: bool
    is_italic: bool
    is_oblique: bool
    is_regular: bool


_CANONICAL_RIBBI = {
    "regular": "Regular",
    "italic": "Italic",
    "bold": "Bold",
    "bold italic": "Bold Italic",
}


def ribbi_names(family_name: str, info: FaceInfo) -> RibbiNames:
    """Resolve OpenType RIBBI nameIDs (1/2 vs 16/17) and OS/2/head style bits."""
    raw_style = info.style.strip() or "Regular"
    lower = raw_style.lower()
    is_oblique = info.is_oblique or "oblique" in lower or "slanted" in lower

    if info.style_map_family or info.style_map_style:
        sm_family = info.style_map_family or family_name
        sm_style = _CANONICAL_RIBBI.get(info.style_map_style.lower(), "Regular")
        is_bold = sm_style in ("Bold", "Bold Italic")
        is_italic = sm_style in ("Italic", "Bold Italic")
        needs_typo = (sm_family != family_name) or (sm_style != raw_style)
        return RibbiNames(
            family_name=sm_family,
            style_name=sm_style,
            typographic_family=family_name if needs_typo else None,
            typographic_subfamily=raw_style if needs_typo else None,
            full_name=f"{family_name} {raw_style}",
            is_bold=is_bold,
            is_italic=is_italic,
            is_oblique=is_oblique,
            is_regular=not (is_bold or is_italic or is_oblique),
        )

    if lower in _CANONICAL_RIBBI:
        sm_style = _CANONICAL_RIBBI[lower]
        is_bold = sm_style in ("Bold", "Bold Italic")
        is_italic = sm_style in ("Italic", "Bold Italic")
        if not is_italic and info.italic_angle != 0 and not is_oblique:
            sm_style = "Bold Italic" if is_bold else "Italic"
            is_italic = True
        return RibbiNames(
            family_name=family_name,
            style_name=sm_style,
            typographic_family=None,
            typographic_subfamily=None,
            full_name=f"{family_name} {raw_style}",
            is_bold=is_bold,
            is_italic=is_italic,
            is_oblique=is_oblique,
            is_regular=not (is_bold or is_italic or is_oblique),
        )

    # Non-RIBBI subfamily (Thin, Light, Medium, SemiBold, ExtraBold, Black, Condensed, Oblique)
    has_italic_word = "italic" in lower or (info.italic_angle != 0 and not is_oblique)
    stripped = re.sub(
        r"\b(italic|oblique|slanted)\b", "", raw_style, flags=re.IGNORECASE
    )
    stripped = re.sub(r"\s+", " ", stripped).strip()
    if stripped.lower() in ("", "regular"):
        sm_family = family_name
        sm_style = "Italic" if (has_italic_word or is_oblique) else "Regular"
    else:
        sm_family = f"{family_name} {stripped}"
        sm_style = "Italic" if (has_italic_word or is_oblique) else "Regular"
    is_italic = sm_style == "Italic"
    is_bold = (
        False  # Non-RIBBI heavy weights (ExtraBold/Black) are style-linked as Regular
    )
    return RibbiNames(
        family_name=sm_family,
        style_name=sm_style,
        typographic_family=family_name,
        typographic_subfamily=raw_style,
        full_name=f"{family_name} {raw_style}",
        is_bold=is_bold,
        is_italic=is_italic,
        is_oblique=is_oblique,
        is_regular=not (is_bold or is_italic or is_oblique),
    )


_LANGSYS_STMT_RE = re.compile(
    r"^\s*languagesystem\s+([A-Za-z0-9_ ]{1,4}?)\s+([A-Za-z0-9_ ]{1,4}?)\s*;\s*(?:#.*)?$"
)


def strip_fea_comments(fea: str) -> str:
    """Strip `# ...` comments from FEA text while preserving line structure."""
    return "\n".join(line.split("#", 1)[0] for line in fea.splitlines())


_FEA_DECL_KEYWORDS = frozenset(
    {
        "feature",
        "lookup",
        "table",
        "script",
        "language",
        "languagesystem",
        "include",
        "featureNames",
        "cvParameters",
        "sizemenuname",
    }
)


def _split_fea_segments(code: str) -> list[tuple[bool, str]]:
    """Split a comment-free FEA line into (is_string_literal, text) segments."""
    out: list[tuple[bool, str]] = []
    pos = 0
    for m in re.finditer(r'"[^"]*"', code):
        if m.start() > pos:
            out.append((False, code[pos : m.start()]))
        out.append((True, m.group(0)))
        pos = m.end()
    if pos < len(code):
        out.append((False, code[pos:]))
    return out


def _is_fea_block_header_or_footer(segment: str, start: int, end: int) -> bool:
    before = segment[:start].rstrip()
    after = segment[end:].lstrip()
    if before.endswith("}") and after.startswith(";"):
        return True
    prev_word_m = re.search(r"([A-Za-z_][A-Za-z0-9_]*)$", before)
    return bool(prev_word_m and prev_word_m.group(1) in _FEA_DECL_KEYWORDS)


def fea_references_glyph(fea: str, gname: str) -> bool:
    """Return True if AFDKO FEA source references `gname` as a glyph token."""
    if not fea.strip() or not gname:
        return False
    pattern = re.compile(
        rf"(?<![A-Za-z0-9_.@-])(\\?){re.escape(gname)}(?![A-Za-z0-9_.-])"
    )
    for line in fea.splitlines():
        code = line.split("#", 1)[0]
        for is_str, seg in _split_fea_segments(code):
            if is_str:
                continue
            for m in pattern.finditer(seg):
                if not _is_fea_block_header_or_footer(seg, m.start(), m.end()):
                    return True
    return False


def rewrite_fea_glyph_name(fea: str, old_name: str, new_name: str) -> str:
    """Token-safely rewrite glyph name references in AFDKO FEA source."""
    if not fea or not old_name or old_name == new_name:
        return fea
    pattern = re.compile(
        rf"(?<![A-Za-z0-9_.@-])(\\?){re.escape(old_name)}(?![A-Za-z0-9_.-])"
    )
    out_lines: list[str] = []
    for line in fea.splitlines(keepends=True):
        if "#" in line:
            idx = line.index("#")
            code, comment = line[:idx], line[idx:]
        else:
            code, comment = line, ""
        rebuilt: list[str] = []
        for is_str, seg in _split_fea_segments(code):
            if is_str:
                rebuilt.append(seg)
                continue

            def _replace(m: re.Match[str], current_seg: str = seg) -> str:
                if _is_fea_block_header_or_footer(current_seg, m.start(), m.end()):
                    return m.group(0)
                return m.group(1) + new_name

            rebuilt.append(pattern.sub(_replace, seg))
        out_lines.append("".join(rebuilt) + comment)
    return "".join(out_lines)


def extract_languagesystems(fea: str) -> tuple[list[tuple[str, str]], str]:
    """Extract top-level `languagesystem` statements from FEA and return (pairs, body)."""
    pairs: list[tuple[str, str]] = []
    kept: list[str] = []
    for line in fea.splitlines():
        m = _LANGSYS_STMT_RE.match(line)
        if m:
            pair = (m.group(1).strip(), m.group(2).strip())
            if pair not in pairs:
                pairs.append(pair)
        else:
            kept.append(line)
    return pairs, "\n".join(kept).strip()


def merge_languagesystems(
    detected: Sequence[tuple[str, str]],
    explicit: Sequence[tuple[str, str]] = (),
) -> list[tuple[str, str]]:
    """Merge and order languagesystems with `DFLT dflt` first, then other `DFLT`, then rest."""
    all_pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for pair in (*explicit, *detected):
        norm = (pair[0].strip(), pair[1].strip())
        if norm not in seen:
            seen.add(norm)
            all_pairs.append(norm)
    dflt_dflt = [p for p in all_pairs if p == ("DFLT", "dflt")]
    dflt_other = [p for p in all_pairs if p[0] == "DFLT" and p[1] != "dflt"]
    rest = [p for p in all_pairs if p[0] != "DFLT"]
    return dflt_dflt + dflt_other + rest


def detect_languagesystems(family: Family) -> list[tuple[str, str]]:
    """Compute OpenType `languagesystem` pairs from glyph Unicode coverage + explicit entries."""
    pairs: list[tuple[str, str]] = [("DFLT", "dflt")]
    seen: set[tuple[str, str]] = {("DFLT", "dflt")}
    found_scripts: list[str] = []
    for g in family.glyphs:
        if not g.export:
            continue
        for cp in all_unicodes(g):
            script = ft_ud.script(chr(cp))
            if script in ("Zyyy", "Zinh", "Zzzz"):
                continue
            for tag in ft_ud.ot_tags_from_script(script):
                if tag not in found_scripts and tag != "DFLT":
                    found_scripts.append(tag)
    if not found_scripts:
        found_scripts.append("latn")
    for tag in found_scripts:
        pair = (tag, "dflt")
        if pair not in seen:
            seen.add(pair)
            pairs.append(pair)
    for script_tag, lang_tag in family.languagesystems:
        pair = (script_tag, lang_tag)
        if pair not in seen:
            seen.add(pair)
            pairs.append(pair)
    return pairs


def cff_private_dict(
    family: Family,
    *,
    stem_v: int | None = None,
    stem_h: int | None = None,
    overshoot: int | None = None,
) -> dict[str, Any]:
    """Build a valid Adobe CFF Private dictionary with alignment zones and stem hints."""
    info = family.face_info
    v = family.vertical
    upm = family.units_per_em
    ov = overshoot if overshoot is not None else max(8, round(upm * 0.014))

    if info.blue_values and len(info.blue_values) % 2 == 0:
        blue_values = list(info.blue_values)
    else:
        zones: list[tuple[int, int]] = [
            (-ov, 0),
            (v.x_height, v.x_height + ov),
        ]
        if v.cap_height > v.x_height + ov + 2:
            zones.append((v.cap_height, v.cap_height + ov))
        if v.ascender > v.cap_height + ov + 2:
            zones.append((v.ascender, v.ascender + ov))
        blue_values = [coord for pair in zones for coord in pair]

    if info.other_blues and len(info.other_blues) % 2 == 0:
        other_blues = list(info.other_blues)
    else:
        other_blues = [v.descender - ov, v.descender]

    vw = info.std_vw or stem_v or max(20, round(upm * 0.088))
    hw = info.std_hw or stem_h or max(16, round(vw * 0.88))
    private: dict[str, Any] = {
        "BlueValues": blue_values,
        "OtherBlues": other_blues,
        "BlueScale": 0.039625,
        "BlueShift": 7,
        "BlueFuzz": 1,
        "StdHW": hw,
        "StdVW": vw,
        "StemSnapH": sorted(set(info.stem_snap_h or [hw])),
        "StemSnapV": sorted(set(info.stem_snap_v or [vw])),
    }
    return private


def ensure_woff2_brotli() -> str:
    """Verify fontTools.ttLib.woff2 has a Python Brotli backend; returns backend name."""
    if getattr(woff2, "haveBrotli", False):
        return "python-brotli"
    raise ValueError(
        "WOFF2 encoding/decoding requires the Python `brotli` (or `brotlicffi`) package."
    )


def encode_web_font(sfnt_bytes: bytes, flavor: str) -> bytes:
    """Wrap SFNT (OTF/TTF/Variable) bytes into WOFF 1.0 or WOFF2."""
    if flavor not in ("woff", "woff2"):
        raise ValueError(f"Unsupported webfont flavor: {flavor!r}.")
    if flavor == "woff2":
        ensure_woff2_brotli()
    with TTFont(BytesIO(sfnt_bytes), recalcTimestamp=False) as tt:
        tt.flavor = flavor
        out = BytesIO()
        tt.save(out)
        return out.getvalue()


def decode_web_font(data: bytes) -> bytes:
    """Decompress WOFF 1.0 or WOFF2 bytes back to SFNT bytes."""
    magic = data[:4]
    if magic == b"wOF2":
        ensure_woff2_brotli()
    elif magic != b"wOFF":
        return data
    with TTFont(BytesIO(data), recalcTimestamp=False) as tt:
        tt.flavor = None
        out = BytesIO()
        tt.save(out)
        return out.getvalue()


def _parse_hex_rgba(value: str) -> tuple[float, float, float, float]:
    s = value.strip().lstrip("#")
    if len(s) == 6:
        r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
        return (r / 255.0, g / 255.0, b / 255.0, 1.0)
    if len(s) == 8:
        r, g, b, a = (
            int(s[0:2], 16),
            int(s[2:4], 16),
            int(s[4:6], 16),
            int(s[6:8], 16),
        )
        return (r / 255.0, g / 255.0, b / 255.0, a / 255.0)
    raise ValueError(f"Invalid palette color {value!r}; use #RRGGBB or #RRGGBBAA.")


def _color_line(layer: ColorLayer, palette_size: int) -> dict[str, Any]:
    stops = [
        {
            "StopOffset": st.offset,
            "PaletteIndex": st.palette_index,
            "Alpha": st.alpha,
        }
        for st in layer.stops
    ] or [
        {
            "StopOffset": 0.0,
            "PaletteIndex": layer.palette_index,
            "Alpha": 1.0,
        },
        {
            "StopOffset": 1.0,
            "PaletteIndex": min(layer.palette_index + 1, palette_size - 1),
            "Alpha": 1.0,
        },
    ]
    return {"Extend": layer.extend, "ColorStop": stops}


def add_color_tables(tt: TTFont, family: Family, names: dict[str, str]) -> bool:
    """Build CPAL + COLR (v0 when solid-only, v1 when gradients/alpha present)."""
    colored = [
        g for g in family.glyphs if g.export and g.color_layers and g.id in names
    ]
    if not colored:
        return False
    raw_palettes = family.color_palettes or [
        ["#111827", "#2563EB", "#DC2626", "#10B981"]
    ]
    palettes = [[_parse_hex_rgba(c) for c in pal] for pal in raw_palettes]
    tt["CPAL"] = buildCPAL(palettes)

    needs_v1 = any(
        layer.paint != "solid" or layer.alpha < 1.0
        for g in colored
        for layer in g.color_layers
    )
    if not needs_v1:
        colr_v0: dict[str, list[tuple[str, int]]] = {}
        for g in colored:
            layers_v0 = [
                (names[layer.glyph], layer.palette_index)
                for layer in g.color_layers
                if layer.glyph in names
            ]
            if layers_v0:
                colr_v0[names[g.id]] = layers_v0
        if colr_v0:
            tt["COLR"] = buildCOLR(cast(Any, colr_v0), version=0)
            return True
        return False

    colr_v1: dict[str, dict[str, Any]] = {}
    for g in colored:
        paints: list[dict[str, Any]] = []
        for layer in g.color_layers:
            if layer.glyph not in names:
                continue
            if layer.paint == "solid":
                paint: dict[str, Any] = {
                    "Format": 2,  # PaintSolid
                    "PaletteIndex": layer.palette_index,
                    "Alpha": layer.alpha,
                }
            elif layer.paint == "linear_gradient":
                x2 = (
                    layer.x2
                    if layer.x2 is not None
                    else layer.x0 - (layer.y1 - layer.y0)
                )
                y2 = (
                    layer.y2
                    if layer.y2 is not None
                    else layer.y0 + (layer.x1 - layer.x0)
                )
                paint = {
                    "Format": 4,  # PaintLinearGradient
                    "ColorLine": _color_line(layer, len(palettes[0])),
                    "x0": round(layer.x0),
                    "y0": round(layer.y0),
                    "x1": round(layer.x1),
                    "y1": round(layer.y1),
                    "x2": round(x2),
                    "y2": round(y2),
                }
            else:
                paint = {
                    "Format": 6,  # PaintRadialGradient
                    "ColorLine": _color_line(layer, len(palettes[0])),
                    "x0": round(layer.x0),
                    "y0": round(layer.y0),
                    "r0": round(layer.r0),
                    "x1": round(layer.x1),
                    "y1": round(layer.y1),
                    "r1": round(layer.r1),
                }
            paints.append(
                {
                    "Format": 10,  # PaintGlyph
                    "Glyph": names[layer.glyph],
                    "Paint": paint,
                }
            )
        if paints:
            colr_v1[names[g.id]] = (
                paints[0]
                if len(paints) == 1
                else {"Format": 1, "Layers": paints}  # PaintColrLayers
            )
    if colr_v1:
        tt["COLR"] = buildCOLR(cast(Any, colr_v1), version=1)
        return True
    return False


def add_vertical_tables(
    tt: TTFont,
    family: Family,
    names: dict[str, str],
    bounds_map: dict[str, tuple[float, float, float, float]],
) -> bool:
    """Emit OpenType `vhea`, `vmtx`, and (for CFF) `VORG` when vertical metrics are present."""
    has_vertical = any(
        g.export and (g.vertical_advance is not None or g.vertical_origin is not None)
        for g in family.glyphs
    )
    if not has_vertical:
        return False
    upm = family.units_per_em
    default_vadv = upm
    default_vorg = family.vertical.ascender
    by_name = {names[g.id]: g for g in family.glyphs if g.export and g.id in names}
    order = tt.getGlyphOrder()

    vmtx: Any = newTable("vmtx")
    v_metrics: dict[str, tuple[int, int]] = {}
    vorg_map: dict[str, int] = {}
    max_vadv = 0
    min_tsb = 32767
    min_bsb = 32767
    y_max_ext = 0
    for gname in order:
        g = by_name.get(gname)
        vadv = (
            round(g.vertical_advance)
            if g and g.vertical_advance is not None
            else default_vadv
        )
        vorg = (
            round(g.vertical_origin)
            if g and g.vertical_origin is not None
            else default_vorg
        )
        box = bounds_map.get(gname)
        if box is not None:
            tsb = round(vorg - box[3])
            bsb = round(vadv - (vorg - box[1]))
            ext = round(vorg - box[1])
            min_tsb = min(min_tsb, tsb)
            min_bsb = min(min_bsb, bsb)
            y_max_ext = max(y_max_ext, ext)
        else:
            tsb = 0
        v_metrics[gname] = (vadv, tsb)
        if vorg != default_vorg:
            vorg_map[gname] = vorg
        max_vadv = max(max_vadv, vadv)
    vmtx.metrics = v_metrics
    tt["vmtx"] = vmtx

    vhea: Any = newTable("vhea")
    vhea.tableVersion = 0x00011000
    vhea.ascent = round(upm * 0.5)
    vhea.descent = -round(upm * 0.5)
    vhea.lineGap = 0
    vhea.advanceHeightMax = max_vadv
    vhea.minTopSideBearing = 0 if min_tsb == 32767 else min_tsb
    vhea.minBottomSideBearing = 0 if min_bsb == 32767 else min_bsb
    vhea.yMaxExtent = y_max_ext
    vhea.caretSlopeRise = 0
    vhea.caretSlopeRun = 1
    vhea.caretOffset = 0
    vhea.reserved1 = 0
    vhea.reserved2 = 0
    vhea.reserved3 = 0
    vhea.reserved4 = 0
    vhea.metricDataFormat = 0
    vhea.numberOfVMetrics = len(order)
    tt["vhea"] = vhea

    if "CFF " in tt or "CFF2" in tt:
        vorg_tbl: Any = newTable("VORG")
        vorg_tbl.majorVersion = 1
        vorg_tbl.minorVersion = 0
        vorg_tbl.defaultVertOriginY = default_vorg
        vorg_tbl.VOriginRecords = vorg_map
        tt["VORG"] = vorg_tbl
    return True


def add_legacy_kern_table(tt: TTFont, pairs: dict[tuple[str, str], int]) -> None:
    """Emit a Windows/Mac format 0 legacy `kern` table when requested."""
    if not pairs:
        return
    kern_tbl: Any = newTable("kern")
    kern_tbl.version = 0
    sub = KernTable_format_0(0)
    sub.coverage = 1
    sub.tupleIndex = 0
    sub.kernTable = dict(pairs)
    kern_tbl.kernTables = [sub]
    tt["kern"] = kern_tbl


def caret_slope(italic_angle: float, upm: int) -> tuple[int, int]:
    """Compute hhea caretSlopeRise and caretSlopeRun from italicAngle."""
    if abs(italic_angle) < 1e-4:
        return 1, 0
    rise = upm
    run = round(math.tan(math.radians(-italic_angle)) * rise)
    if run == 0:
        return 1, 0
    divisor = math.gcd(abs(rise), abs(run))
    return rise // divisor, run // divisor


def find_ots_sanitize() -> str | None:
    """Locate ots-sanitize (env override, PATH, or bundled by opentype-sanitizer)."""
    override = os.environ.get("FONTCEL_OTS_SANITIZE", "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    if found := shutil.which("ots-sanitize"):
        return found
    bundled = getattr(_ots_module, "OTS_SANITIZE", None) if _ots_module else None
    if bundled:
        candidate = Path(str(bundled))
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def find_diffenator3() -> str | None:
    """Locate an installed Google Fonts diffenator3 binary (env override, PATH, or ~/.cargo/bin)."""
    override = os.environ.get("FONTCEL_DIFFENATOR3", "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    if found := shutil.which("diffenator3"):
        return found
    cargo_bin = Path.home() / ".cargo" / "bin" / "diffenator3"
    if cargo_bin.is_file() and os.access(cargo_bin, os.X_OK):
        return str(cargo_bin)
    return None


def available_external_tools() -> dict[str, str | None]:
    """Report availability of optional external font-production binaries."""
    return {
        "ots-sanitize": find_ots_sanitize(),
        "fontbakery": shutil.which("fontbakery"),
        "diffenator3": find_diffenator3(),
        "ttfautohint": shutil.which("ttfautohint"),
        "psautohint": shutil.which("psautohint"),
        "cffsubr": shutil.which("cffsubr"),
        "fontmake": shutil.which("fontmake"),
        "woff2_compress": shutil.which("woff2_compress"),
        "ftxvalidator": shutil.which("ftxvalidator"),
        "python_brotli": "installed" if getattr(woff2, "haveBrotli", False) else None,
    }
