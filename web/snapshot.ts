import type { StudioSnapshot } from "./bridge";
import type { Glyph } from "./model.generated";

/**
 * Reassemble an incremental `studio_state(only_changes=true)` snapshot on top
 * of the previously held snapshot, merging both glyphs and master drawings.
 * Returns `null` when a full refresh is required.
 */
export function mergeSnapshot(
  previous: StudioSnapshot | null,
  next: StudioSnapshot,
): StudioSnapshot | null {
  if (!next.glyph_order) return next;
  if (!previous || previous.project_id !== next.project_id) return null;
  const glyphs = new Map(previous.family.glyphs.map((g) => [g.id, g]));
  for (const glyph of next.family.glyphs) glyphs.set(glyph.id, glyph);
  const ordered = next.glyph_order.map((id) => glyphs.get(id));
  if (ordered.some((g) => !g)) return null;
  const keep = new Set(next.glyph_order);
  const prevMasters = new Map(previous.family.masters.map((m) => [m.id, m]));
  const masters = next.family.masters.map((master) => {
    const prior = prevMasters.get(master.id);
    if (!prior) return master;
    const drawings: typeof master.drawings = {};
    for (const [gid, d] of Object.entries(prior.drawings)) {
      if (keep.has(gid)) drawings[gid] = d;
    }
    for (const [gid, d] of Object.entries(master.drawings)) {
      if (keep.has(gid)) drawings[gid] = d;
    }
    return { ...master, drawings };
  });
  return {
    ...next,
    family: {
      ...next.family,
      kerning: next.family.kerning ?? previous.family.kerning,
      glyphs: ordered as Glyph[],
      masters,
    },
  };
}
