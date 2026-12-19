import type { Family, Glyph } from "./model.generated";

/**
 * Canonical repertoire presets mirrored from `fontcel/catalog.py` (verified in
 * tests) plus an explicit ASCII + Math target for math/worksheet typefaces.
 */
export const CATALOG_PRESET_IDS = [
  "ascii",
  "ascii-math",
  "latin-1",
  "latin-core",
  "latin-extended",
  "greek",
  "cyrillic",
  "arabic",
  "hebrew",
  "devanagari",
  "cjk-punct",
] as const;

export type CatalogPresetId = (typeof CATALOG_PRESET_IDS)[number];
export type CoveragePresetId = CatalogPresetId;
export type CoverageTargetId = "project" | "custom" | CoveragePresetId;

export interface RepertoirePreset {
  id: CoveragePresetId;
  label: string;
  chars: string;
}

const ASCII_CHARS =
  " !\"#$%&'()*+,-./0123456789:;<=>?@" +
  "ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`" +
  "abcdefghijklmnopqrstuvwxyz{|}~";

export const REPERTOIRE_PRESETS: Record<CoveragePresetId, RepertoirePreset> = {
  ascii: {
    id: "ascii",
    label: "Basic Latin (ASCII)",
    chars: ASCII_CHARS,
  },
  "ascii-math": {
    id: "ascii-math",
    label: "ASCII + Math",
    chars: ASCII_CHARS + "−×÷±≤≥≠°·½¼¾²³–—‘’“”…",
  },
  "latin-core": {
    id: "latin-core",
    label: "Latin Core",
    chars:
      ASCII_CHARS +
      "ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞß" +
      "àáâãäåæçèéêëìíîïðñòóôõöøùúûüýþÿ" +
      "ıȷŁłŒœŠšŸŽž€–—‘’‚“”„•…‹›™" +
      "\u0300\u0301\u0302\u0303\u0304\u0306\u0307\u0308\u030a\u030b\u030c\u0327",
  },
  "latin-extended": {
    id: "latin-extended",
    label: "Latin Extended (Pan-European)",
    chars:
      ASCII_CHARS +
      "ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞß" +
      "àáâãäåæçèéêëìíîïðñòóôõöøùúûüýþÿ" +
      "ĀāĂăĄąĆćČčĎďĐđĒēĘęĚěĞğĢģĪīİıȷĶķĹĺĻļĽľŁłŃńŅņŇňŌōŐőŒœŔŕŘřŚśŞşŠšȘșŤťŢţȚțŪūŮůŰűŲųŸŹźŻżŽž" +
      "€£¥¢§©®™°±×÷−–—‘’‚“”„«»‹›•…¡¿" +
      "\u0300\u0301\u0302\u0303\u0304\u0306\u0307\u0308\u030a\u030b\u030c\u0327\u0328",
  },
  "latin-1": {
    id: "latin-1",
    label: "Latin-1",
    chars:
      ASCII_CHARS +
      "\u00a0\u00a1\u00a2\u00a3\u00a4\u00a5\u00a6\u00a7\u00a8\u00a9\u00aa\u00ab\u00ac\u00ae\u00af" +
      "\u00b0\u00b1\u00b2\u00b3\u00b4\u00b5\u00b6\u00b7\u00b8\u00b9\u00ba\u00bb\u00bc\u00bd\u00be\u00bf" +
      "ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖ×ØÙÚÛÜÝÞß" +
      "àáâãäåæçèéêëìíîïðñòóôõö÷øùúûüýþÿ",
  },
  greek: {
    id: "greek",
    label: "Greek",
    chars:
      "ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩαβγδεζηθικλμνξοπρςστυφχψωΆΈΉΊΌΎΏάέήίόύώΐΰϊϋ",
  },
  cyrillic: {
    id: "cyrillic",
    label: "Cyrillic",
    chars:
      "АБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯЁЄІЇЎабвгдежзийклмнопрстуфхцчшщъыьэюяёєіїў",
  },
  arabic: {
    id: "arabic",
    label: "Arabic",
    chars:
      "ءآأؤإئابةتثجحخدذرزسشصضطظعغفقكلمنهوىي" +
      "\u064b\u064c\u064d\u064e\u064f\u0650\u0651\u0652" +
      "٠١٢٣٤٥٦٧٨٩،؛؟",
  },
  hebrew: {
    id: "hebrew",
    label: "Hebrew",
    chars:
      "אבגדהוזחטיךכלםמןנסעףפץצקרשת\u05b0\u05b4\u05b7\u05b8\u05bc\u05c1\u05c2",
  },
  devanagari: {
    id: "devanagari",
    label: "Devanagari",
    chars:
      "अआइईउऊऋएऐओऔकखगघङचछजझञटठडढणतथदधनपफबभमयरलवशषसह" +
      "\u093e\u093f\u0940\u0941\u0942\u0947\u0948\u094b\u094c\u094d\u0902\u0903" +
      "०१२३४५६७८९।॥",
  },
  "cjk-punct": {
    id: "cjk-punct",
    label: "CJK Punctuation",
    chars: "、。〈〉《》「」『』【】〔〕！？（）ー・々〇一二三四五六七八九十",
  },
};

export const COVERAGE_PRESET_ORDER: readonly CoveragePresetId[] = [
  "ascii",
  "ascii-math",
  "latin-core",
  "latin-extended",
  "latin-1",
  "greek",
  "cyrillic",
  "arabic",
  "hebrew",
  "devanagari",
  "cjk-punct",
];

export type GlyphCoverageState = "drawn" | "placeholder" | "missing";

export interface CoverageItem {
  key: string;
  char: string;
  codePoint: number | null;
  codeLabel: string;
  displayLabel: string;
  state: GlyphCoverageState;
  intentionallyBlank: boolean;
  glyph: Glyph | null;
}

export interface CoverageGroup {
  id: string;
  title: string;
  items: CoverageItem[];
  drawnCount: number;
  placeholderCount: number;
  missingCount: number;
}

export interface CoverageSummary {
  targetId: CoverageTargetId;
  targetLabel: string;
  hasProjectTarget: boolean;
  total: number;
  drawnCount: number;
  placeholderCount: number;
  missingCount: number;
  groups: CoverageGroup[];
  extraItems: CoverageItem[];
}

const MATH_EXTRAS = new Set([..."+−×÷=<>≤≥≠±°·½¼¾²³"]);
const COMBINING_RE = /\p{M}/u;
const SCRIPT_PRESET_ORDER: readonly CoveragePresetId[] = [
  "greek",
  "cyrillic",
  "arabic",
  "hebrew",
  "devanagari",
  "cjk-punct",
];

export function formatCodePoint(cp: number): string {
  return `U+${cp.toString(16).toUpperCase().padStart(4, "0")}`;
}

export function isIntentionallyBlankChar(ch: string): boolean {
  return ch === " " || ch === "\u00a0";
}

export function isIntentionallyBlankGlyph(glyph: Glyph): boolean {
  return (
    isIntentionallyBlankChar(glyph.char) ||
    glyph.name === "space" ||
    glyph.name === "nbspace" ||
    glyph.name === "uni00A0" ||
    Boolean(glyph.unicodes?.some((cp) => cp === 0x20 || cp === 0xa0))
  );
}

export function glyphHasDrawing(glyph: Glyph): boolean {
  return glyph.contours.length > 0 || glyph.components.length > 0;
}

export function glyphState(glyph: Glyph): "drawn" | "placeholder" {
  return glyphHasDrawing(glyph) || isIntentionallyBlankGlyph(glyph)
    ? "drawn"
    : "placeholder";
}

function charDisplayLabel(ch: string, fallback = ""): string {
  if (ch === " ") return "sp";
  if (ch === "\u00a0") return "nb";
  return ch || fallback;
}

function codePointsOf(glyph: Glyph): number[] {
  const out: number[] = [];
  if (glyph.char) {
    const cp = glyph.char.codePointAt(0);
    if (cp !== undefined) out.push(cp);
  }
  if (glyph.unicodes) {
    for (const cp of glyph.unicodes) {
      if (!out.includes(cp)) out.push(cp);
    }
  }
  return out;
}

function uniqueChars(input: Iterable<string>): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const ch of input) {
    if (!ch || seen.has(ch)) continue;
    seen.add(ch);
    out.push(ch);
  }
  return out;
}

/** Pick the most relevant explicit repertoire target for a project by default. */
export function defaultTargetForFamily(family: Family): CoverageTargetId {
  if (family.repertoire && family.repertoire.length > 0) return "project";
  const chars = family.glyphs.map((g) => g.char).filter(Boolean);
  if (chars.length === 0) return "ascii";

  let bestScript: CoveragePresetId | null = null;
  let bestCount = 0;
  for (const id of SCRIPT_PRESET_ORDER) {
    const set = new Set(Array.from(REPERTOIRE_PRESETS[id].chars));
    let hits = 0;
    for (const ch of chars) {
      if (set.has(ch)) hits += 1;
    }
    if (hits > bestCount) {
      bestCount = hits;
      bestScript = id;
    }
  }
  if (bestScript && bestCount >= Math.max(2, Math.ceil(chars.length * 0.4))) {
    return bestScript;
  }

  let hasNonAsciiMath = false;
  let hasExtendedLatin = false;
  for (const ch of chars) {
    const cp = ch.codePointAt(0) ?? 0;
    if (cp > 0x7e) {
      if (MATH_EXTRAS.has(ch)) hasNonAsciiMath = true;
      else hasExtendedLatin = true;
    }
  }
  if (hasNonAsciiMath && !hasExtendedLatin) return "ascii-math";
  if (hasExtendedLatin) return "latin-core";
  return "ascii";
}

function classifyLatinGroup(ch: string, includeMathGroup: boolean): string {
  const cp = ch.codePointAt(0) ?? 0;
  if (cp >= 0x41 && cp <= 0x5a) return "Uppercase";
  if (cp >= 0x61 && cp <= 0x7a) return "Lowercase";
  if (cp >= 0x30 && cp <= 0x39) return "Numbers";
  if (COMBINING_RE.test(ch)) return "Combining marks";
  if (includeMathGroup && MATH_EXTRAS.has(ch)) return "Math & operators";
  if (cp >= 0x20 && cp <= 0x7e) return "Punctuation & symbols";
  if (
    (cp >= 0xc0 && cp <= 0x24f && cp !== 0xd7 && cp !== 0xf7) ||
    cp === 0x131 ||
    cp === 0x237
  ) {
    return "Accented & extended";
  }
  if (cp > 0x7e && (cp < 0x300 || (cp >= 0x2000 && cp <= 0x26ff))) {
    return "Punctuation & symbols";
  }
  return "Other characters";
}

function classifyScriptGroup(ch: string, targetId: CoveragePresetId): string {
  if (COMBINING_RE.test(ch)) return "Marks & vowels";
  if (targetId === "cjk-punct") {
    return /[〇一二三四五六七八九十]/u.test(ch)
      ? "Numerals"
      : "Punctuation & symbols";
  }
  if (/\p{N}/u.test(ch)) return "Digits";
  if (/\p{P}|\p{S}/u.test(ch)) return "Punctuation";
  return "Letters";
}

const GROUP_ORDER = [
  "Uppercase",
  "Lowercase",
  "Letters",
  "Numbers",
  "Digits",
  "Numerals",
  "Math & operators",
  "Punctuation & symbols",
  "Punctuation",
  "Accented & extended",
  "Combining marks",
  "Marks & vowels",
  "Other characters",
];

function summarizeGroup(
  id: string,
  title: string,
  items: CoverageItem[],
): CoverageGroup {
  let drawnCount = 0;
  let placeholderCount = 0;
  let missingCount = 0;
  for (const item of items) {
    if (item.state === "drawn") drawnCount += 1;
    else if (item.state === "placeholder") placeholderCount += 1;
    else missingCount += 1;
  }
  return { id, title, items, drawnCount, placeholderCount, missingCount };
}

/** Build the complete character-coverage breakdown for a family and target repertoire. */
export function buildCoverage(
  family: Family,
  requestedTarget: CoverageTargetId,
  customText = "",
): CoverageSummary {
  const projectChars = uniqueChars(family.repertoire ?? []);
  const hasProjectTarget = projectChars.length > 0;
  const targetId: CoverageTargetId =
    requestedTarget === "project" && !hasProjectTarget
      ? "ascii"
      : requestedTarget;

  const targetChars =
    targetId === "project"
      ? projectChars
      : targetId === "custom"
        ? uniqueChars(
            Array.from(customText).filter((ch) => ch !== "\n" && ch !== "\r"),
          )
        : uniqueChars(Array.from(REPERTOIRE_PRESETS[targetId].chars));
  const targetLabel =
    targetId === "project"
      ? "Project repertoire"
      : targetId === "custom"
        ? "Custom text"
        : REPERTOIRE_PRESETS[targetId].label;

  const byCodePoint = new Map<number, Glyph>();
  for (const glyph of family.glyphs) {
    for (const cp of codePointsOf(glyph)) {
      if (!byCodePoint.has(cp)) byCodePoint.set(cp, glyph);
    }
  }

  const coveredGlyphIds = new Set<string>();
  const isScriptPreset =
    targetId !== "project" &&
    targetId !== "custom" &&
    SCRIPT_PRESET_ORDER.includes(targetId);
  const includeMathGroup = targetId === "ascii-math" || targetId === "custom";

  const bucketed = new Map<string, CoverageItem[]>();
  for (const ch of targetChars) {
    const cp = ch.codePointAt(0) ?? null;
    const glyph = cp !== null ? (byCodePoint.get(cp) ?? null) : null;
    if (glyph) coveredGlyphIds.add(glyph.id);
    const intentionallyBlank = glyph
      ? isIntentionallyBlankGlyph(glyph)
      : isIntentionallyBlankChar(ch);
    const state: GlyphCoverageState = glyph ? glyphState(glyph) : "missing";
    const item: CoverageItem = {
      key: cp !== null ? `cp-${cp}` : `ch-${ch}`,
      char: ch,
      codePoint: cp,
      codeLabel: cp !== null ? formatCodePoint(cp) : "",
      displayLabel: charDisplayLabel(ch, glyph?.name || glyph?.id || ""),
      state,
      intentionallyBlank,
      glyph,
    };
    const groupTitle = isScriptPreset
      ? classifyScriptGroup(ch, targetId)
      : classifyLatinGroup(ch, includeMathGroup);
    const list = bucketed.get(groupTitle) ?? [];
    list.push(item);
    bucketed.set(groupTitle, list);
  }

  const sortedTitles = [...bucketed.keys()].sort((a, b) => {
    const ia = GROUP_ORDER.indexOf(a);
    const ib = GROUP_ORDER.indexOf(b);
    return (ia === -1 ? 999 : ia) - (ib === -1 ? 999 : ib);
  });

  const groups = sortedTitles.map((title) =>
    summarizeGroup(
      title.toLowerCase().replace(/[^a-z0-9]+/g, "-"),
      title,
      bucketed.get(title) ?? [],
    ),
  );

  let drawnCount = 0;
  let placeholderCount = 0;
  let missingCount = 0;
  for (const g of groups) {
    drawnCount += g.drawnCount;
    placeholderCount += g.placeholderCount;
    missingCount += g.missingCount;
  }

  const extraItems: CoverageItem[] = [];
  for (const glyph of family.glyphs) {
    if (coveredGlyphIds.has(glyph.id)) continue;
    const cp = glyph.char
      ? (glyph.char.codePointAt(0) ?? null)
      : (glyph.unicodes?.[0] ?? null);
    extraItems.push({
      key: `extra-${glyph.id}`,
      char: glyph.char,
      codePoint: cp,
      codeLabel: cp !== null ? formatCodePoint(cp) : glyph.name || glyph.id,
      displayLabel: charDisplayLabel(glyph.char, glyph.name || glyph.id),
      state: glyphState(glyph),
      intentionallyBlank: isIntentionallyBlankGlyph(glyph),
      glyph,
    });
  }

  return {
    targetId,
    targetLabel,
    hasProjectTarget,
    total: targetChars.length,
    drawnCount,
    placeholderCount,
    missingCount,
    groups,
    extraItems,
  };
}
