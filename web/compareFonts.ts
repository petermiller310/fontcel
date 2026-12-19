import type { ProjectPreview, ProjectSummary } from "./bridge";
import type { Family } from "./model.generated";

export const MAX_COMPARE_FONTS = 8;

const VARIANT_SUFFIX_RE =
  /(?:[\s\-_]+(?:[A-Z]|\d+|v\d+(?:\.\d+)?|draft\s*\d*|alt\s*\d*|test\s*\d*|regular|italic|bold|medium|light|thin|semibold|black|condensed|expanded))+$/i;

export function baseFamilyPrefix(name: string): string {
  const trimmed = name.trim();
  const stripped = trimmed.replace(VARIANT_SUFFIX_RE, "").trim();
  return stripped.length >= 3 ? stripped.toLowerCase() : "";
}

export function baseFamilyDisplayLabel(name: string): string {
  const trimmed = name.trim();
  const stripped = trimmed.replace(VARIANT_SUFFIX_RE, "").trim();
  return stripped.length >= 3 ? stripped : trimmed;
}

export function findSiblingGroupIds(
  activeId: string,
  projects: ProjectSummary[],
): string[] {
  const active = projects.find((p) => p.id === activeId);
  if (!active) return [];
  const prefix = baseFamilyPrefix(active.name);
  if (!prefix) return [];
  const matches = projects
    .filter((p) => baseFamilyPrefix(p.name) === prefix)
    .sort((a, b) =>
      a.name.localeCompare(b.name, undefined, {
        numeric: true,
        sensitivity: "base",
      }),
    );
  return matches.length >= 2 ? matches.map((p) => p.id) : [];
}

export function pickInitialCompareIds(
  activeId: string,
  projects: ProjectSummary[],
  maxInitial = 4,
): string[] {
  const siblings = findSiblingGroupIds(activeId, projects);
  if (siblings.length >= 2) {
    const picked = siblings.slice(0, maxInitial);
    if (!picked.includes(activeId)) {
      picked[picked.length - 1] = activeId;
    }
    return picked;
  }
  const out: string[] = [];
  if (projects.some((p) => p.id === activeId)) {
    out.push(activeId);
  }
  for (const p of projects) {
    if (!out.includes(p.id)) {
      out.push(p.id);
      if (out.length >= 2) break;
    }
  }
  return out;
}

export type SampleSegment =
  | { kind: "drawn"; text: string }
  | { kind: "placeholder"; char: string; codePoint: number }
  | { kind: "missing"; char: string; codePoint: number };

export interface SampleAnalysis {
  segments: SampleSegment[];
  missingChars: string[];
  placeholderChars: string[];
  coveredCount: number;
  totalNonSpaceCount: number;
}

function isLayoutWhitespace(ch: string): boolean {
  return (
    ch === " " || ch === "\u00a0" || ch === "\t" || ch === "\n" || ch === "\r"
  );
}

export function segmentSampleForFont(
  sampleText: string,
  drawnChars: string,
  placeholderChars: string,
): SampleAnalysis {
  const drawnSet = new Set(Array.from(drawnChars));
  const placeholderSet = new Set(Array.from(placeholderChars));
  const segments: SampleSegment[] = [];
  const missingSeen = new Set<string>();
  const placeholderSeen = new Set<string>();
  let coveredCount = 0;
  let totalNonSpaceCount = 0;
  let run = "";

  const flushRun = () => {
    if (run) {
      segments.push({ kind: "drawn", text: run });
      run = "";
    }
  };

  for (const ch of Array.from(sampleText)) {
    if (isLayoutWhitespace(ch)) {
      run += ch;
      continue;
    }
    totalNonSpaceCount += 1;
    if (drawnSet.has(ch)) {
      coveredCount += 1;
      run += ch;
      continue;
    }
    flushRun();
    const cp = ch.codePointAt(0) ?? 0;
    if (placeholderSet.has(ch)) {
      placeholderSeen.add(ch);
      segments.push({ kind: "placeholder", char: ch, codePoint: cp });
    } else {
      missingSeen.add(ch);
      segments.push({ kind: "missing", char: ch, codePoint: cp });
    }
  }
  flushRun();

  return {
    segments,
    missingChars: Array.from(missingSeen),
    placeholderChars: Array.from(placeholderSeen),
    coveredCount,
    totalNonSpaceCount,
  };
}

export function formatCodePoint(cp: number): string {
  return `U+${cp.toString(16).toUpperCase().padStart(4, "0")}`;
}

export function pickDefaultSampleText(
  activeFamily: Family,
  previews: ProjectPreview[],
): string {
  const drawnPool = new Set<string>();
  for (const p of previews) {
    for (const ch of Array.from(p.drawn_chars)) drawnPool.add(ch);
  }
  if (drawnPool.size === 0) {
    for (const g of activeFamily.glyphs) {
      if (g.char && g.contours.length + g.components.length > 0) {
        drawnPool.add(g.char);
      }
    }
  }

  const candidates = [
    activeFamily.preview,
    ...previews.map((p) => p.preview ?? ""),
  ]
    .map((s) => s.trim())
    .filter(Boolean);

  for (const cand of candidates) {
    const letters = Array.from(cand).filter((c) => !isLayoutWhitespace(c));
    if (letters.length === 0) continue;
    const covered = letters.filter((c) => drawnPool.has(c)).length;
    if (covered * 2 >= letters.length) {
      return cand;
    }
  }

  const shared = Array.from(drawnPool)
    .filter((c) => !isLayoutWhitespace(c))
    .slice(0, 20)
    .join("");
  return shared || activeFamily.preview || "Hamburgefontsiv 0123456789";
}
