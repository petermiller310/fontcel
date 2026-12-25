"""Built-in OpenType / Variable Font / Webfont binary QA validator.

Performs OpenType Sanitizer (`ots-sanitize` via `opentype-sanitizer`) and
FontBakery-aligned structural, metadata, vertical-metrics, RIBBI naming,
outline, OpenType layout, variable-table, HarfBuzz shaping, and FreeType
rasterization checks using the installed fontTools + uharfbuzz + Pillow + OTS
stack, plus optional subprocess delegation to `fontbakery` and other external
tools when present on PATH (reporting unavailable tools honestly).
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import unicodedata as ud
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

import uharfbuzz as hb
from fontTools import unicodedata as ft_ud
from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

from . import interpolation
from .catalog import REPERTOIRE_PRESETS
from .drawing import resolved
from .font import font_bytes, is_undrawn_placeholder
from .model import Family
from .opentype import available_external_tools, decode_web_font, find_ots_sanitize

Status = Literal["pass", "warn", "fail"]

_PS_NAME_RE = re.compile(r"^[!-~]{1,63}$")
_PS_FORBIDDEN_RE = re.compile(r"[\[\](){}<>/%]")
_VERSION_RE = re.compile(r"^Version\s+(\d+)\.(\d{3})")
_RIBBI_STYLES = frozenset({"Regular", "Italic", "Bold", "Bold Italic"})

_EXTERNAL_SOURCES: dict[str, str] = {
    "ots-sanitize": "PyPI `opentype-sanitizer` (https://github.com/googlefonts/ots-python)",
    "fontbakery": "PyPI `fontbakery` (https://github.com/fonttools/fontbakery)",
    "psautohint": "PyPI `psautohint` (https://github.com/adobe-type-tools/psautohint)",
    "cffsubr": "PyPI `cffsubr` (https://github.com/adobe-type-tools/cffsubr)",
    "ttfautohint": "ttfautohint (https://freetype.org/ttfautohint/)",
    "ftxvalidator": "Apple Font Tools (macOS developer tools)",
    "fontmake": "PyPI `fontmake` (https://github.com/googlefonts/fontmake)",
}


def _check(
    check_id: str,
    status: Status,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"id": check_id, "status": status, "message": message}
    if details and status != "pass":
        out["details"] = details
    return out


def _detect_container(data: bytes) -> str:
    magic = data[:4]
    if magic == b"wOF2":
        return "woff2"
    if magic == b"wOFF":
        return "woff"
    if magic == b"OTTO":
        return "otf"
    if magic in (b"\x00\x01\x00\x00", b"true"):
        return "ttf"
    if magic == b"ttcf":
        return "ttc"
    return "unknown"


def _run_external_ots(
    data: bytes, binary: str, *, suffix: str = ".otf"
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="fontcel-ots-") as tmp:
        src = Path(tmp) / f"font{suffix}"
        dst = Path(tmp) / f"sanitized{suffix}"
        src.write_bytes(data)
        try:
            res = subprocess.run(
                [binary, str(src), str(dst)],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "status": "fail",
                "tool": binary,
                "message": f"ots-sanitize execution failed: {exc}",
            }
        lines = [
            line.strip()
            for line in (res.stdout + "\n" + res.stderr).splitlines()
            if line.strip()
        ]
        errors = [line for line in lines if line.startswith("ERROR:")]
        warnings = [line for line in lines if line.startswith("WARNING:")]
        detail_lines = (
            errors
            or warnings
            or [
                line
                for line in lines
                if line
                not in ("Failed to sanitize file!", "File sanitized successfully!")
            ]
        )
        detail = "; ".join(detail_lines)
        if res.returncode != 0:
            reason = detail[:400] if detail else f"exit code {res.returncode}"
            out: dict[str, Any] = {
                "status": "fail",
                "tool": binary,
                "message": f"ots-sanitize rejected the binary: {reason}",
            }
            if detail_lines:
                out["details"] = {"messages": detail_lines[:12]}
            return out
        if warnings:
            return {
                "status": "warn",
                "tool": binary,
                "message": f"ots-sanitize accepted with warnings: {'; '.join(warnings)[:400]}",
                "details": {"warnings": warnings[:12]},
            }
        return {
            "status": "pass",
            "tool": binary,
            "message": "ots-sanitize accepted the binary.",
        }


def _run_external_fontbakery(sfnt: bytes, binary: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="fontcel-fb-") as tmp:
        src = Path(tmp) / "font.ttf"
        src.write_bytes(sfnt)
        res = subprocess.run(
            [binary, "check-universal", str(src)],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        output = (res.stdout + "\n" + res.stderr).strip()
        return {
            "status": "pass" if res.returncode == 0 else "warn",
            "tool": binary,
            "returncode": res.returncode,
            "message": output[-500:] if output else f"exit code {res.returncode}",
        }


def validate_bytes(
    data: bytes,
    *,
    family: Family | None = None,
    face_index: int = 0,
    run_ots: bool = True,
    run_external: bool = True,
    target_repertoire: str | None = None,
    required_text: str | None = None,
) -> dict[str, Any]:
    """Run comprehensive production QA checks on compiled font bytes."""
    checks: list[dict[str, Any]] = []
    container = _detect_container(data)
    if container == "unknown":
        checks.append(
            _check(
                "container",
                "fail",
                f"Unrecognized font header magic bytes {data[:4]!r}.",
            )
        )
        return _finalize_report(container, checks, {})

    try:
        sfnt = decode_web_font(data) if container in ("woff", "woff2") else data
    except Exception as exc:
        checks.append(
            _check("container", "fail", f"Failed to decode {container.upper()}: {exc}")
        )
        return _finalize_report(container, checks, {})

    try:
        tt = TTFont(BytesIO(sfnt), fontNumber=face_index if container == "ttc" else -1)
    except Exception as exc:
        checks.append(
            _check("container", "fail", f"fontTools could not open binary: {exc}")
        )
        return _finalize_report(container, checks, {})

    with tt:
        # Verify lossless re-serialization (catches malformed table payloads).
        try:
            roundtrip_buf = BytesIO()
            tt.save(roundtrip_buf)
            sfnt_clean = roundtrip_buf.getvalue()
            checks.append(
                _check(
                    "container",
                    "pass",
                    f"Valid {container.upper()} container ({len(data):,} bytes, "
                    f"{len(tt.getGlyphOrder())} glyphs).",
                    {"container": container, "bytes": len(data)},
                )
            )
        except Exception as exc:
            checks.append(
                _check("container", "fail", f"Binary failed SFNT serialization: {exc}")
            )
            return _finalize_report(container, checks, {})

        is_variable = "fvar" in tt
        is_cff = "CFF " in tt or "CFF2" in tt
        is_ttf = "glyf" in tt

        # 1. Required tables
        required = {"head", "hhea", "maxp", "OS/2", "hmtx", "cmap", "name", "post"}
        missing = sorted(t for t in required if t not in tt)
        if not is_cff and not is_ttf:
            missing.append("glyf/CFF")
        if is_ttf and "loca" not in tt:
            missing.append("loca")
        if is_variable:
            if "STAT" not in tt:
                missing.append("STAT")
            if is_ttf and "gvar" not in tt:
                missing.append("gvar")
        if missing:
            checks.append(
                _check(
                    "required_tables",
                    "fail",
                    f"Missing required OpenType tables: {', '.join(missing)}.",
                    {"missing": missing},
                )
            )
            return _finalize_report(container, checks, {})
        table_tags = sorted(t for t in list(tt.keys()) if t != "GlyphOrder")
        checks.append(
            _check(
                "required_tables",
                "pass",
                f"All required SFNT tables present ({len(table_tags)} tables).",
                {"tables": table_tags},
            )
        )

        head: Any = tt["head"]
        hhea: Any = tt["hhea"]
        os2: Any = tt["OS/2"]
        post: Any = tt["post"]
        name_tbl: Any = tt["name"]
        hmtx: Any = tt["hmtx"]
        cmap_tbl: Any = tt["cmap"]
        order: list[str] = tt.getGlyphOrder()

        # 2. head table
        head_issues: list[str] = []
        if not 16 <= head.unitsPerEm <= 16384:
            head_issues.append(f"unitsPerEm {head.unitsPerEm} outside [16, 16384]")
        if head.magicNumber != 0x5F0F3CF5:
            head_issues.append(f"invalid head magicNumber {head.magicNumber:#x}")
        fs_bold = bool(os2.fsSelection & (1 << 5))
        fs_italic = bool(os2.fsSelection & (1 << 0))
        mac_bold = bool(head.macStyle & (1 << 0))
        mac_italic = bool(head.macStyle & (1 << 1))
        if fs_bold != mac_bold:
            head_issues.append("head.macStyle bold bit disagrees with OS/2.fsSelection")
        if fs_italic != mac_italic:
            head_issues.append(
                "head.macStyle italic bit disagrees with OS/2.fsSelection"
            )
        if family is not None and head.unitsPerEm != family.units_per_em:
            head_issues.append(
                f"head.unitsPerEm ({head.unitsPerEm}) != family.units_per_em ({family.units_per_em})"
            )
        checks.append(
            _check(
                "head_table",
                "fail" if head_issues else "pass",
                "; ".join(head_issues)
                if head_issues
                else f"head valid (UPM={head.unitsPerEm}, revision={head.fontRevision:.3f}).",
                {
                    "unitsPerEm": head.unitsPerEm,
                    "fontRevision": round(float(head.fontRevision), 3),
                    "bbox": [head.xMin, head.yMin, head.xMax, head.yMax],
                },
            )
        )

        # 3. OS/2 table
        os2_fails: list[str] = []
        os2_warns: list[str] = []
        if os2.version < 4:
            os2_warns.append(f"OS/2 version {os2.version} < 4")
        vend = str(getattr(os2, "achVendID", ""))
        if len(vend) != 4 or not all(32 <= ord(c) < 127 for c in vend):
            os2_fails.append(f"achVendID {vend!r} must be 4 printable ASCII chars")
        if not 1 <= os2.usWeightClass <= 1000:
            os2_fails.append(f"usWeightClass {os2.usWeightClass} outside [1, 1000]")
        if not 1 <= os2.usWidthClass <= 9:
            os2_fails.append(f"usWidthClass {os2.usWidthClass} outside [1, 9]")
        if os2.yStrikeoutSize <= 0:
            os2_fails.append("yStrikeoutSize must be > 0")
        best_cmap: dict[int, str] = cmap_tbl.getBestCmap() or {}
        if (
            best_cmap
            and (
                os2.ulUnicodeRange1
                | os2.ulUnicodeRange2
                | os2.ulUnicodeRange3
                | os2.ulUnicodeRange4
            )
            == 0
        ):
            os2_fails.append("OS/2 ulUnicodeRange1..4 are all zero")
        if best_cmap and (os2.ulCodePageRange1 | os2.ulCodePageRange2) == 0:
            os2_warns.append("OS/2 ulCodePageRange1..2 are both zero")
        if os2.fsType & 0x0002:
            os2_warns.append("fsType sets Restricted License embedding")
        checks.append(
            _check(
                "os2_table",
                "fail" if os2_fails else ("warn" if os2_warns else "pass"),
                "; ".join(os2_fails + os2_warns)
                if (os2_fails or os2_warns)
                else f"OS/2 v{os2.version} valid (weight={os2.usWeightClass}, "
                f"width={os2.usWidthClass}, vendor={vend!r}, fsType={os2.fsType}).",
                {
                    "version": os2.version,
                    "usWeightClass": os2.usWeightClass,
                    "usWidthClass": os2.usWidthClass,
                    "achVendID": vend,
                    "fsType": os2.fsType,
                    "unicodeRanges": [
                        os2.ulUnicodeRange1,
                        os2.ulUnicodeRange2,
                        os2.ulUnicodeRange3,
                        os2.ulUnicodeRange4,
                    ],
                },
            )
        )

        # 4. Cross-platform vertical metrics
        vm_fails: list[str] = []
        vm_warns: list[str] = []
        use_typo = bool(os2.fsSelection & (1 << 7))
        if not use_typo:
            vm_warns.append("OS/2.fsSelection USE_TYPO_METRICS (bit 7) is not set")
        if hhea.ascent != os2.sTypoAscender or hhea.descent != os2.sTypoDescender:
            vm_warns.append(
                f"hhea ({hhea.ascent}/{hhea.descent}) differs from "
                f"sTypo ({os2.sTypoAscender}/{os2.sTypoDescender})"
            )
        if hhea.lineGap != os2.sTypoLineGap:
            vm_warns.append(
                f"hhea.lineGap ({hhea.lineGap}) != sTypoLineGap ({os2.sTypoLineGap})"
            )
        if head.yMax > 0 and os2.usWinAscent < head.yMax:
            vm_fails.append(
                f"usWinAscent ({os2.usWinAscent}) < head.yMax ({head.yMax}): Windows GDI will clip ascenders/marks"
            )
        if head.yMin < 0 and os2.usWinDescent < -head.yMin:
            vm_fails.append(
                f"usWinDescent ({os2.usWinDescent}) < -head.yMin ({-head.yMin}): Windows GDI will clip descenders"
            )
        line_height_em = (hhea.ascent - hhea.descent + hhea.lineGap) / max(
            1, head.unitsPerEm
        )
        if line_height_em < 1.15:
            vm_warns.append(
                f"Tight default line height ({line_height_em:.2f} em from "
                f"hhea={hhea.ascent}/{hhea.descent}/{hhea.lineGap}); "
                "under 1.15 em can feel cramped in body text and PDFs"
            )
        checks.append(
            _check(
                "vertical_metrics",
                "fail" if vm_fails else ("warn" if vm_warns else "pass"),
                "; ".join(vm_fails + vm_warns)
                if (vm_fails or vm_warns)
                else f"Unified vertical metrics valid (hhea/typo={hhea.ascent}/{hhea.descent}/{hhea.lineGap}, "
                f"win={os2.usWinAscent}/{os2.usWinDescent}, USE_TYPO_METRICS=True).",
                {
                    "hhea": [hhea.ascent, hhea.descent, hhea.lineGap],
                    "typo": [os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap],
                    "win": [os2.usWinAscent, os2.usWinDescent],
                    "lineHeightEm": round(line_height_em, 3),
                    "useTypoMetrics": use_typo,
                },
            )
        )

        # 5. Name & RIBBI style linking
        name_fails: list[str] = []
        name_warns: list[str] = []
        win_names: dict[int, str] = {}
        for rec in name_tbl.names:
            if rec.platformID == 3 and rec.platEncID == 1 and rec.langID == 0x409:
                win_names[rec.nameID] = rec.toUnicode()
        for req_id in (1, 2, 4, 5, 6):
            if req_id not in win_names or not win_names[req_id].strip():
                name_fails.append(f"Missing Windows English nameID {req_id}")
        ps_name = win_names.get(6, "")
        if ps_name and (
            not _PS_NAME_RE.fullmatch(ps_name) or _PS_FORBIDDEN_RE.search(ps_name)
        ):
            name_fails.append(f"Invalid PostScript name (nameID 6): {ps_name!r}")
        subfamily = win_names.get(2, "")
        if subfamily and subfamily not in _RIBBI_STYLES:
            name_fails.append(
                f"nameID 2 ({subfamily!r}) is not a valid RIBBI subfamily "
                "(Regular / Italic / Bold / Bold Italic); use nameID 16/17 for non-RIBBI styles"
            )
        if (os2.usWeightClass not in (400, 700) or os2.usWidthClass != 5) and (
            16 not in win_names or 17 not in win_names
        ):
            name_warns.append(
                "Non-RIBBI weight/width should provide typographic nameIDs 16 and 17"
            )
        ver_str = win_names.get(5, "")
        if m := _VERSION_RE.match(ver_str):
            expected_rev = float(f"{m.group(1)}.{m.group(2)}")
            if abs(float(head.fontRevision) - expected_rev) > 0.002:
                name_fails.append(
                    f"nameID 5 ({ver_str!r}) disagrees with head.fontRevision ({head.fontRevision:.3f})"
                )
        elif ver_str:
            name_warns.append(
                f"nameID 5 ({ver_str!r}) does not start with 'Version X.YYY'"
            )
        checks.append(
            _check(
                "name_table",
                "fail" if name_fails else ("warn" if name_warns else "pass"),
                "; ".join(name_fails + name_warns)
                if (name_fails or name_warns)
                else f"RIBBI name table valid (1={win_names.get(1)!r}, 2={subfamily!r}, 6={ps_name!r}).",
                {
                    "family": win_names.get(1),
                    "subfamily": subfamily,
                    "fullName": win_names.get(4),
                    "psName": ps_name,
                    "typoFamily": win_names.get(16),
                    "typoSubfamily": win_names.get(17),
                },
            )
        )

        # 6. post table, italic caret slope & monospace consistency
        post_fails: list[str] = []
        post_warns: list[str] = []
        if post.underlineThickness <= 0:
            post_fails.append("post.underlineThickness must be > 0")
        if post.underlinePosition >= 0:
            post_warns.append(f"post.underlinePosition ({post.underlinePosition}) >= 0")
        if abs(post.italicAngle) > 0.01 and hhea.caretSlopeRun == 0:
            post_warns.append(
                f"post.italicAngle is {post.italicAngle}, but hhea.caretSlopeRun is 0"
            )
        if post.isFixedPitch:
            non_zero_widths = {
                w
                for gname, (w, _lsb) in hmtx.metrics.items()
                if gname != ".notdef" and w > 0
            }
            if len(non_zero_widths) > 1:
                post_fails.append(
                    f"post.isFixedPitch is set, but font has {len(non_zero_widths)} distinct non-zero widths"
                )
        checks.append(
            _check(
                "post_table",
                "fail" if post_fails else ("warn" if post_warns else "pass"),
                "; ".join(post_fails + post_warns)
                if (post_fails or post_warns)
                else f"post valid (italicAngle={post.italicAngle}, underline={post.underlinePosition}/{post.underlineThickness}, isFixedPitch={post.isFixedPitch}).",
            )
        )

        # 7. Glyph order & cmap
        cmap_fails: list[str] = []
        cmap_warns: list[str] = []
        if not order or order[0] != ".notdef":
            cmap_fails.append("Glyph index 0 must be '.notdef'")
        if 0x20 not in best_cmap:
            cmap_warns.append("U+0020 (space) is not mapped in cmap")
        has_format4 = any(
            st.format == 4 and st.platformID == 3 and st.platEncID == 1
            for st in cmap_tbl.tables
        )
        if not has_format4:
            cmap_fails.append("Missing Windows Unicode BMP format 4 cmap subtable")
        if any(cp > 0xFFFF for cp in best_cmap):
            has_format12 = any(st.format == 12 for st in cmap_tbl.tables)
            if not has_format12:
                cmap_fails.append("Non-BMP codepoints present without format 12 cmap")
        missing_targets = [
            f"U+{cp:04X}->{g}" for cp, g in best_cmap.items() if g not in order
        ]
        if missing_targets:
            cmap_fails.append(
                f"cmap maps to missing glyphs: {', '.join(missing_targets[:5])}"
            )
        empty_encoded = _empty_encoded_glyphs(tt, best_cmap)
        if empty_encoded:
            sample_empty = ", ".join(empty_encoded[:8])
            extra_empty = (
                f" (+{len(empty_encoded) - 8} more)" if len(empty_encoded) > 8 else ""
            )
            cmap_warns.append(
                f"{len(empty_encoded)} encoded non-whitespace glyph(s) have empty outlines "
                f"({sample_empty}{extra_empty}), blocking OS/browser fallback"
            )
        checks.append(
            _check(
                "cmap_table",
                "fail" if cmap_fails else ("warn" if cmap_warns else "pass"),
                "; ".join(cmap_fails + cmap_warns)
                if (cmap_fails or cmap_warns)
                else f"cmap valid ({len(best_cmap)} Unicode mappings, .notdef at GID 0).",
                {
                    "mappedCodepoints": len(best_cmap),
                    "emptyEncoded": empty_encoded[:16],
                },
            )
        )

        # 8. Outlines & Hinting readiness
        outline_warns: list[str] = []
        outline_fails: list[str] = []
        if "CFF " in tt:
            cff_tbl: Any = tt["CFF "]
            top_dict = cff_tbl.cff.topDictIndex[0]
            priv = getattr(top_dict, "Private", None)
            if priv is None:
                outline_fails.append("CFF table has no Private Dict")
            elif not getattr(priv, "BlueValues", None):
                outline_warns.append(
                    "CFF Private Dict has no BlueValues alignment zones"
                )
        if is_ttf:
            if "gasp" not in tt:
                outline_warns.append("TrueType font is missing a gasp table")
            glyf_tbl: Any = tt["glyf"]
            if len(glyf_tbl.glyphs) != len(order):
                outline_fails.append("glyf table glyph count disagrees with GlyphOrder")
            elif head.flags & 0x0002:
                hmtx_tbl: Any = tt["hmtx"]
                lsb_mismatches: list[str] = []
                for gname in order:
                    tg = glyf_tbl[gname]
                    if tg.numberOfContours != 0:
                        lsb = hmtx_tbl[gname][1]
                        if lsb != tg.xMin:
                            lsb_mismatches.append(
                                f"{gname} (lsb={lsb} != xMin={tg.xMin})"
                            )
                if lsb_mismatches:
                    outline_warns.append(
                        f"hmtx LSB disagrees with glyf xMin on {len(lsb_mismatches)} glyph(s): "
                        + ", ".join(lsb_mismatches[:5])
                    )
        checks.append(
            _check(
                "outlines_and_hinting",
                "fail" if outline_fails else ("warn" if outline_warns else "pass"),
                "; ".join(outline_fails + outline_warns)
                if (outline_fails or outline_warns)
                else (
                    "CFF2 outlines valid."
                    if "CFF2" in tt
                    else (
                        "CFF outlines & Private Dict alignment zones valid."
                        if "CFF " in tt
                        else "TrueType glyf outlines & gasp table valid."
                    )
                ),
            )
        )

        # 9. OpenType Layout (GDEF / GPOS / GSUB)
        layout_warns: list[str] = []
        has_gpos = "GPOS" in tt
        has_gsub = "GSUB" in tt
        has_gdef = "GDEF" in tt
        gpos_feats = _feature_tags(tt["GPOS"]) if has_gpos else []
        gsub_feats = _feature_tags(tt["GSUB"]) if has_gsub else []
        if (
            {"mark", "mkmk"} & set(gpos_feats) or "liga" in gsub_feats
        ) and not has_gdef:
            layout_warns.append(
                "Font uses mark/mkmk/liga features without a GDEF glyph class table"
            )
        for tbl_tag in ("GSUB", "GPOS"):
            if tbl_tag in tt:
                missing_reg = _script_feature_gaps(tt[tbl_tag], best_cmap)
                if missing_reg:
                    layout_warns.append(
                        f"{tbl_tag} feature(s) missing from script table(s): "
                        + ", ".join(missing_reg[:6])
                    )
        unreachable = _unreachable_unencoded_glyphs(tt, order, best_cmap)
        if unreachable:
            sample_unreach = ", ".join(unreachable[:8])
            extra_unreach = (
                f" (+{len(unreachable) - 8} more)" if len(unreachable) > 8 else ""
            )
            layout_warns.append(
                f"{len(unreachable)} unencoded glyph(s) are unreachable from GSUB/composites/COLR "
                f"({sample_unreach}{extra_unreach})"
            )
        checks.append(
            _check(
                "opentype_layout",
                "warn" if layout_warns else "pass",
                "; ".join(layout_warns)
                if layout_warns
                else f"OpenType layout valid (GDEF={'yes' if has_gdef else 'no'}, "
                f"GSUB={gsub_feats}, GPOS={gpos_feats}).",
                {
                    "gdef": has_gdef,
                    "gsub": gsub_feats,
                    "gpos": gpos_feats,
                    "unreachableGlyphs": unreachable[:16],
                },
            )
        )

        # 9b. Repertoire / required-text coverage & shipping metadata
        cov_warns: list[str] = []
        cov_details: dict[str, Any] = {}
        target_chars = _resolve_target_chars(family, target_repertoire, required_text)
        if target_chars:
            missing_chars = [ch for ch in target_chars if ord(ch) not in best_cmap]
            cov_details["targetCount"] = len(target_chars)
            cov_details["coveredCount"] = len(target_chars) - len(missing_chars)
            cov_details["missingCharacters"] = "".join(missing_chars[:40])
            if missing_chars:
                preview = "".join(missing_chars[:24])
                more = (
                    f" (+{len(missing_chars) - 24} more)"
                    if len(missing_chars) > 24
                    else ""
                )
                cov_warns.append(
                    f"Missing {len(missing_chars)} of {len(target_chars)} target character(s): {preview!r}{more}"
                )
        if family is not None:
            flat_fam = resolved(family)
            skipped_placeholders = [
                g.char or g.id
                for g in family.glyphs
                if g.export and is_undrawn_placeholder(g, flat_fam[g.id])
            ]
            if skipped_placeholders:
                cov_details["undrawnPlaceholders"] = len(skipped_placeholders)
                cov_warns.append(
                    f"{len(skipped_placeholders)} undrawn placeholder glyph(s) in project were omitted from cmap"
                )
        if cov_details:
            checks.append(
                _check(
                    "repertoire_coverage",
                    "warn" if cov_warns else "pass",
                    "; ".join(cov_warns)
                    if cov_warns
                    else f"All {cov_details.get('targetCount', 0)} target character(s) covered in cmap.",
                    cov_details,
                )
            )

        meta_warns: list[str] = []
        if vend.strip() == "FNCL":
            meta_warns.append("OS/2 achVendID is still default 'FNCL'")
        if 0 not in win_names and 13 not in win_names:
            meta_warns.append(
                "Missing copyright (nameID 0) and license description (nameID 13)"
            )
        checks.append(
            _check(
                "shipping_metadata",
                "warn" if meta_warns else "pass",
                "; ".join(meta_warns)
                if meta_warns
                else f"Shipping metadata populated (vendor={vend!r}, copyright/license set).",
                {
                    "vendorId": vend,
                    "hasCopyright": 0 in win_names,
                    "hasLicense": 13 in win_names,
                },
            )
        )

        # 10. Variable tables (when fvar present)
        if is_variable:
            var_fails: list[str] = []
            var_warns: list[str] = []
            fvar: Any = tt["fvar"]
            axis_tags = [a.axisTag for a in fvar.axes]
            for a in fvar.axes:
                if (
                    not a.minValue <= a.defaultValue <= a.maxValue
                    or a.minValue == a.maxValue
                ):
                    var_fails.append(
                        f"fvar axis {a.axisTag!r} has invalid range "
                        f"{a.minValue}..{a.defaultValue}..{a.maxValue}"
                    )
            if "STAT" in tt:
                stat_tbl: Any = tt["STAT"].table
                stat_tags = [
                    ax.AxisTag
                    for ax in (
                        stat_tbl.DesignAxisRecord.Axis
                        if stat_tbl.DesignAxisRecord
                        else []
                    )
                ]
                missing_stat = [t for t in axis_tags if t not in stat_tags]
                if missing_stat:
                    var_fails.append(
                        f"STAT table missing fvar axes: {', '.join(missing_stat)}"
                    )
                if getattr(stat_tbl, "AxisValueCount", 0) == 0:
                    var_fails.append(
                        "STAT table has 0 AxisValue records (style selectors on macOS/Windows/Office require axis values)"
                    )
            else:
                var_fails.append("Variable font missing STAT table")
            if is_ttf and "HVAR" not in tt:
                var_warns.append(
                    "Variable TrueType font has no HVAR table (recommended for fast advance-width variation)"
                )
            # Check for non-zero variation deltas across outline/metric tables
            varying_glyphs = _count_varying_glyphs(tt)
            has_hvar_deltas = _varstore_has_deltas(
                getattr(tt["HVAR"].table, "VarStore", None) if "HVAR" in tt else None
            )
            has_mvar_deltas = _varstore_has_deltas(
                getattr(tt["MVAR"].table, "VarStore", None) if "MVAR" in tt else None
            )
            has_gpos_deltas = _gpos_has_variation_deltas(tt)
            has_any_deltas = bool(
                varying_glyphs > 0
                or has_hvar_deltas
                or has_mvar_deltas
                or has_gpos_deltas
            )
            if not has_any_deltas:
                var_fails.append(
                    f"Variable font defines fvar axes ({', '.join(axis_tags)}) "
                    "but contains zero outline, advance, or metric variation deltas across masters"
                )
            # HarfBuzz variation shaping smoke check
            try:
                hb_face = hb.Face(sfnt_clean)
                hb_font = hb.Font(hb_face)
                sample = _pick_sample_text(best_cmap)
                for a in fvar.axes:
                    for val in (a.minValue, a.defaultValue, a.maxValue):
                        hb_font.set_variations({a.axisTag: float(val)})
                        buf = hb.Buffer()
                        buf.add_str(sample)
                        buf.guess_segment_properties()
                        hb.shape(hb_font, buf)
                        if not buf.glyph_infos:
                            var_fails.append(
                                f"HarfBuzz produced no glyphs at {a.axisTag}={val}"
                            )
                            break
            except Exception as exc:
                var_fails.append(f"HarfBuzz variable shaping failed: {exc}")
            checks.append(
                _check(
                    "variable_tables",
                    "fail" if var_fails else ("warn" if var_warns else "pass"),
                    "; ".join(var_fails + var_warns)
                    if (var_fails or var_warns)
                    else f"Variable tables valid (axes={axis_tags}, "
                    f"instances={len(fvar.instances)}, varyingGlyphs={varying_glyphs}, "
                    f"STAT=yes, HVAR={'yes' if 'HVAR' in tt else 'no'}, "
                    f"MVAR={'yes' if 'MVAR' in tt else 'no'}).",
                    {
                        "axes": [
                            {
                                "tag": a.axisTag,
                                "min": a.minValue,
                                "default": a.defaultValue,
                                "max": a.maxValue,
                            }
                            for a in fvar.axes
                        ],
                        "instances": len(fvar.instances),
                        "varyingGlyphCount": varying_glyphs,
                        "hasVariationDeltas": has_any_deltas,
                        "hasSTAT": "STAT" in tt,
                        "hasHVAR": "HVAR" in tt,
                        "hasMVAR": "MVAR" in tt,
                        "hasAvar": "avar" in tt,
                    },
                )
            )

            checks.append(_interpolation_check(tt))

        # 11. Shaping & FreeType rasterization smoke check
        sr_fails: list[str] = []
        sample_text = _pick_sample_text(best_cmap)
        try:
            hb_face = hb.Face(sfnt_clean)
            hb_font = hb.Font(hb_face)
            buf = hb.Buffer()
            buf.add_str(sample_text)
            buf.guess_segment_properties()
            hb.shape(hb_font, buf)
            if not buf.glyph_infos:
                sr_fails.append("HarfBuzz returned 0 glyphs for sample text")
        except Exception as exc:
            sr_fails.append(f"HarfBuzz shaping failed: {exc}")

        try:
            pil_font = ImageFont.truetype(BytesIO(sfnt_clean), 48)
            img = Image.new("L", (256, 96), 255)
            ImageDraw.Draw(img).text((12, 16), sample_text[:12], fill=0, font=pil_font)
        except Exception as exc:
            sr_fails.append(f"FreeType/Pillow rasterization failed: {exc}")

        checks.append(
            _check(
                "shaping_and_raster",
                "fail" if sr_fails else "pass",
                "; ".join(sr_fails)
                if sr_fails
                else f"HarfBuzz shaping and FreeType rasterization succeeded on {sample_text!r}.",
                {"sample": sample_text},
            )
        )

    # 12. OpenType Sanitizer (browser-equivalent validation on exact container bytes)
    ots_result: dict[str, Any] | None = None
    if run_ots or run_external:
        ots_bin = find_ots_sanitize()
        if ots_bin:
            ots_bytes = sfnt_clean if container == "ttc" else data
            ots_ext = ".ttf" if container == "ttc" else f".{container}"
            ots_result = _run_external_ots(ots_bytes, ots_bin, suffix=ots_ext)
        else:
            ots_result = {
                "status": "unavailable",
                "source": _EXTERNAL_SOURCES["ots-sanitize"],
            }

    if run_ots and ots_result is not None:
        if ots_result["status"] == "unavailable":
            checks.append(
                _check(
                    "ots_sanitize",
                    "warn",
                    "OpenType Sanitizer (ots-sanitize) is unavailable; install "
                    "`opentype-sanitizer` to enable browser-equivalent sanitization.",
                    {"source": _EXTERNAL_SOURCES["ots-sanitize"]},
                )
            )
        else:
            checks.append(
                _check(
                    "ots_sanitize",
                    ots_result["status"],
                    ots_result["message"],
                    ots_result.get("details"),
                )
            )

    # 13. Optional external tools (never fabricated!)
    ext_report: dict[str, dict[str, Any]] = {}
    if run_external:
        avail = available_external_tools()
        assert ots_result is not None
        ext_report["ots-sanitize"] = ots_result
        fb_bin = avail.get("fontbakery")
        if fb_bin:
            ext_report["fontbakery"] = _run_external_fontbakery(sfnt_clean, fb_bin)
        else:
            ext_report["fontbakery"] = {
                "status": "unavailable",
                "source": _EXTERNAL_SOURCES["fontbakery"],
            }
        for name in (
            "psautohint",
            "cffsubr",
            "ttfautohint",
            "ftxvalidator",
            "fontmake",
        ):
            ext_report[name] = (
                {"status": "available", "path": avail[name]}
                if avail.get(name)
                else {"status": "unavailable", "source": _EXTERNAL_SOURCES[name]}
            )

    return _finalize_report(container, checks, ext_report)


def validate_family(
    family: Family,
    *,
    fmt: Literal["otf", "ttf", "woff", "woff2"] = "otf",
    run_external: bool = True,
    target_repertoire: str | None = None,
    required_text: str | None = None,
) -> dict[str, Any]:
    """Compile a Family to the chosen format and run full binary QA validation."""
    try:
        raw = font_bytes(family, fmt)
    except Exception as exc:
        return _finalize_report(
            fmt,
            [_check("compile", "fail", f"Font compilation failed: {exc}")],
            {},
        )
    return validate_bytes(
        raw,
        family=family,
        run_external=run_external,
        target_repertoire=target_repertoire,
        required_text=required_text,
    )


def _interpolation_check(tt: TTFont) -> dict[str, Any]:
    """Point counts can agree while the points themselves cross between masters."""
    found = interpolation.scrambled_binary(tt)
    crossed = [n for n, why in found.items() if why != ["collapses between masters"]]
    thin = [n for n in found if n not in crossed]

    def names(glyphs: list[str]) -> str:
        more = f" (+{len(glyphs) - 12} more)" if len(glyphs) > 12 else ""
        return ", ".join(glyphs[:12]) + more

    messages = []
    if crossed:
        messages.append(
            f"{len(crossed)} glyph(s) scramble between masters because start points or "
            f"contour order differ: {names(crossed)}. Run font.fix_compatibility() in "
            "run_glyph_script, then validate again"
        )
    if thin:
        messages.append(
            f"{len(thin)} glyph(s) lose much of a contour halfway between masters: "
            f"{names(thin)}. Render them at a middle location and check the point order"
        )
    return _check(
        "interpolation",
        "fail" if crossed else "warn" if thin else "pass",
        ". ".join(messages) if messages else "No glyph scrambles between masters.",
        {"glyphs": found} if found else None,
    )


def _varstore_has_deltas(varstore: Any) -> bool:
    if varstore is None:
        return False
    for vd in getattr(varstore, "VarData", None) or ():
        for item in getattr(vd, "Item", None) or ():
            if any(delta != 0 for delta in item):
                return True
    return False


def _count_varying_glyphs(tt: TTFont) -> int:
    count = 0
    if "gvar" in tt:
        gvar_tbl: Any = tt["gvar"]
        for tvs in (gvar_tbl.variations or {}).values():
            if any(
                coord is not None and (coord[0] != 0 or coord[1] != 0)
                for tv in tvs
                for coord in (tv.coordinates or ())
            ):
                count += 1
    elif "CFF2" in tt:
        cff2_tbl: Any = tt["CFF2"]
        td = cff2_tbl.cff.topDictIndex[0]
        cs_index = getattr(td, "CharStrings", None)
        if cs_index is not None:
            for gname in tt.getGlyphOrder():
                if gname not in cs_index:
                    continue
                cs = cs_index[gname]
                cs.decompile()
                if "blend" in (cs.program or ()):
                    count += 1
        if count == 0:
            vs_wrap = getattr(td, "VarStore", None)
            if _varstore_has_deltas(getattr(vs_wrap, "otVarStore", None)):
                count = 1
    return count


def _gpos_has_variation_deltas(tt: TTFont) -> bool:
    if "GPOS" not in tt:
        return False
    gpos: Any = tt["GPOS"].table
    if getattr(gpos, "FeatureVariations", None) is not None:
        return True
    if "GDEF" in tt:
        gdef: Any = tt["GDEF"].table
        if _varstore_has_deltas(getattr(gdef, "VarStore", None)):
            return True
    return False


def _feature_tags(table: Any) -> list[str]:
    fl = getattr(table.table, "FeatureList", None)
    if not fl or not fl.FeatureRecord:
        return []
    return sorted({rec.FeatureTag for rec in fl.FeatureRecord})


def _is_whitespace_cp(cp: int) -> bool:
    if cp in (0x0020, 0x00A0, 0x1680, 0x3000, 0xFEFF) or 0x2000 <= cp <= 0x206F:
        return True
    return ud.category(chr(cp)) in ("Zs", "Cf")


def _empty_encoded_glyphs(tt: TTFont, best_cmap: dict[int, str]) -> list[str]:
    glyph_set = tt.getGlyphSet()
    empty: list[str] = []
    seen_glyphs: dict[str, bool] = {}
    for cp, gname in sorted(best_cmap.items()):
        if _is_whitespace_cp(cp) or gname in ("space", "nbspace", "uni00A0", ".notdef"):
            continue
        if gname not in seen_glyphs:
            if gname not in glyph_set:
                seen_glyphs[gname] = False
            else:
                pen = BoundsPen(glyph_set)
                try:
                    glyph_set[gname].draw(pen)
                    seen_glyphs[gname] = pen.bounds is not None
                except Exception:
                    seen_glyphs[gname] = True
        if not seen_glyphs[gname]:
            ch = chr(cp) if chr(cp).isprintable() else f"U+{cp:04X}"
            empty.append(f"{ch} ({gname})")
    return empty


def _script_feature_gaps(table: Any, best_cmap: dict[int, str]) -> list[str]:
    """Detect features registered on DFLT but missing from an active script in ScriptList."""
    t = table.table
    fl = getattr(t, "FeatureList", None)
    sl = getattr(t, "ScriptList", None)
    if not fl or not fl.FeatureRecord or not sl or not sl.ScriptRecord:
        return []
    features = [rec.FeatureTag for rec in fl.FeatureRecord]
    by_script: dict[str, set[str]] = {}
    for srec in sl.ScriptRecord:
        dls = getattr(srec.Script, "DefaultLangSys", None)
        if dls is None:
            continue
        tags = {
            features[idx]
            for idx in (dls.FeatureIndex or ())
            if 0 <= idx < len(features)
        }
        by_script[srec.ScriptTag] = tags
    if "DFLT" not in by_script or len(by_script) <= 1:
        return []
    cmap_scripts: set[str] = set()
    for cp in best_cmap:
        sc = ft_ud.script(chr(cp))
        if sc not in ("Zyyy", "Zinh", "Zzzz"):
            cmap_scripts.update(ft_ud.ot_tags_from_script(sc))
    critical = {"kern", "liga", "mark", "mkmk", "ccmp"}
    dflt_critical = by_script["DFLT"] & critical
    gaps: list[str] = []
    for stag, stags in sorted(by_script.items()):
        if stag == "DFLT" or (cmap_scripts and stag not in cmap_scripts):
            continue
        for feat in sorted(dflt_critical - stags):
            gaps.append(f"{feat} missing on {stag}")
    return gaps


def _gsub_output_glyphs(tt: TTFont) -> set[str]:
    out: set[str] = set()
    if "GSUB" not in tt:
        return out
    ll = getattr(tt["GSUB"].table, "LookupList", None)
    if not ll or not ll.Lookup:
        return out
    for lookup in ll.Lookup:
        for sub in lookup.SubTable or ():
            if hasattr(sub, "ExtSubTable"):
                sub = sub.ExtSubTable
            if hasattr(sub, "mapping") and isinstance(sub.mapping, dict):
                for val in sub.mapping.values():
                    if isinstance(val, str):
                        out.add(val)
                    elif isinstance(val, (list, tuple)):
                        out.update(v for v in val if isinstance(v, str))
            if hasattr(sub, "alternates") and isinstance(sub.alternates, dict):
                for alts in sub.alternates.values():
                    out.update(a for a in alts if isinstance(a, str))
            if hasattr(sub, "ligatures") and isinstance(sub.ligatures, dict):
                for lig_list in sub.ligatures.values():
                    for lig in lig_list:
                        if hasattr(lig, "LigGlyph"):
                            out.add(lig.LigGlyph)
            if hasattr(sub, "Substitute") and isinstance(sub.Substitute, list):
                out.update(s for s in sub.Substitute if isinstance(s, str))
    return out


def _unreachable_unencoded_glyphs(
    tt: TTFont, order: list[str], best_cmap: dict[int, str]
) -> list[str]:
    reachable: set[str] = {".notdef", *best_cmap.values(), *_gsub_output_glyphs(tt)}
    if "glyf" in tt:
        glyf_tbl: Any = tt["glyf"]
        for gname in order:
            tg = glyf_tbl[gname]
            if tg.isComposite():
                for comp in tg.components:
                    reachable.add(comp.glyphName)
    if "COLR" in tt:
        colr: Any = tt["COLR"]
        if getattr(colr, "version", 0) == 0 and hasattr(colr, "ColorLayers"):
            for layers in colr.ColorLayers.values():
                for layer in layers:
                    reachable.add(layer.name)
        elif hasattr(colr, "table") and getattr(colr.table, "BaseGlyphList", None):
            for rec in colr.table.BaseGlyphList.BaseGlyphPaintRecord or ():
                stack = [rec.Paint]
                while stack:
                    paint = stack.pop()
                    if paint is None:
                        continue
                    if hasattr(paint, "Glyph") and paint.Glyph:
                        reachable.add(paint.Glyph)
                    if hasattr(paint, "Paint"):
                        stack.append(paint.Paint)
                    if hasattr(paint, "SourcePaint"):
                        stack.append(paint.SourcePaint)
                    if hasattr(paint, "BackdropPaint"):
                        stack.append(paint.BackdropPaint)
    return [g for g in order if g not in reachable]


def _resolve_target_chars(
    family: Family | None,
    target_repertoire: str | None,
    required_text: str | None,
) -> list[str]:
    raw: list[str] = []
    if required_text:
        raw.extend(ch for ch in required_text if ch.isprintable())
    if target_repertoire:
        key = target_repertoire.lower().strip()
        if key in REPERTOIRE_PRESETS:
            raw.extend(REPERTOIRE_PRESETS[key])
        else:
            raw.extend(ch for ch in target_repertoire if ch.isprintable())
    elif not raw and family is not None and family.repertoire:
        raw.extend(ch for ch in family.repertoire if ch.isprintable())
    return list(dict.fromkeys(raw))


def _pick_sample_text(cmap: dict[int, str]) -> str:
    if not cmap:
        return " "
    preferred = [ord(ch) for ch in "Hamburgefontsiv 0123456789" if ord(ch) in cmap]
    if preferred:
        return "".join(chr(cp) for cp in preferred[:16])
    printable = [
        cp for cp in sorted(cmap) if 0x20 <= cp <= 0x10FFFF and chr(cp).isprintable()
    ]
    if printable:
        return "".join(chr(cp) for cp in printable[:12])
    return chr(next(iter(cmap)))


def _finalize_report(
    container: str,
    checks: Sequence[dict[str, Any]],
    external_tools: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    fails = [c for c in checks if c["status"] == "fail"]
    warns = [c for c in checks if c["status"] == "warn"]
    passes = [c for c in checks if c["status"] == "pass"]
    failed_ids = {c["id"] for c in fails}
    ext_fails = [
        k
        for k, v in external_tools.items()
        if v.get("status") == "fail"
        and not (k == "ots-sanitize" and "ots_sanitize" in failed_ids)
    ]
    overall: Status = "fail" if (fails or ext_fails) else ("warn" if warns else "pass")
    return {
        "ok": overall != "fail",
        "status": overall,
        "format": container,
        "summary": {
            "pass": len(passes),
            "warn": len(warns),
            "fail": len(fails) + len(ext_fails),
        },
        "checks": list(checks),
        "external_tools": external_tools,
    }
