import { glyphPathData } from "./canvasGeometry";
import type { Contour, Family, Glyph, Point } from "./model.generated";

/** The weight of the family's own drawing. Masters sit on either side of it. */
export const DEFAULT_WEIGHT = 400;

export interface Stop {
  weight: number;
  name: string;
  sourceId: string | null;
  glyph: Glyph;
}

/** The drawings of one glyph along the weight axis, lightest first. */
export function weightStops(family: Family, glyph: Glyph): Stop[] {
  const stops: Stop[] = [
    {
      weight: DEFAULT_WEIGHT,
      name: family.face_info.style,
      sourceId: null,
      glyph,
    },
  ];
  for (const master of family.masters) {
    const drawing = master.drawings[glyph.id];
    if (drawing)
      stops.push({
        weight: master.weight,
        name: master.name,
        sourceId: master.id,
        glyph: { ...glyph, ...drawing },
      });
  }
  return stops.sort((a, b) => a.weight - b.weight);
}

function sameStructure(a: Glyph, b: Glyph): boolean {
  const shape = (glyph: Glyph) =>
    JSON.stringify([
      glyph.contours.map((c) => [
        c.id,
        c.role,
        c.points.map((p) => [p.id, !!p.incoming, !!p.outgoing]),
      ]),
      glyph.components.map((c) => [c.id, c.source]),
    ]);
  return shape(a) === shape(b);
}

export function compatible(stops: Stop[]): boolean {
  return stops.every((stop) => sameStructure(stops[0].glyph, stop.glyph));
}

/** Python rounds a half to the even number, and the server runs on Python. */
function roundHalfEven(value: number): number {
  const down = Math.floor(value);
  if (value - down === 0.5) return down % 2 === 0 ? down : down + 1;
  return Math.round(value);
}

/** One glyph at any weight between its masters. */
export function atWeight(stops: Stop[], weight: number): Glyph {
  const exact = stops.find((stop) => stop.weight === weight);
  if (exact) return exact.glyph;
  if (weight <= stops[0].weight) return stops[0].glyph;
  const last = stops[stops.length - 1];
  if (weight >= last.weight) return last.glyph;
  const next = stops.findIndex((stop) => stop.weight > weight);
  if (next <= 0) return stops[0].glyph;
  const a = stops[next - 1];
  const b = stops[next];
  const t = (weight - a.weight) / (b.weight - a.weight);
  const mix = (x: number, y: number) => roundHalfEven(x + (y - x) * t);
  const pair = (p?: [number, number] | null, q?: [number, number] | null) =>
    p && q ? ([mix(p[0], q[0]), mix(p[1], q[1])] as [number, number]) : null;
  const point = (p: Point, q: Point): Point => ({
    ...p,
    x: mix(p.x, q.x),
    y: mix(p.y, q.y),
    incoming: pair(p.incoming, q.incoming),
    outgoing: pair(p.outgoing, q.outgoing),
  });
  const contour = (c: Contour, d: Contour): Contour => ({
    ...c,
    points: c.points.map((p, i) => point(p, d.points[i])),
  });
  return {
    ...a.glyph,
    advance: mix(a.glyph.advance, b.glyph.advance),
    contours: a.glyph.contours.map((c, i) => contour(c, b.glyph.contours[i])),
    components: a.glyph.components.map((c, i) => ({
      ...c,
      x: mix(c.x, b.glyph.components[i].x),
      y: mix(c.y, b.glyph.components[i].y),
    })),
  };
}

/** The outline at a weight, with linked components at that weight too. */
export function pathAt(family: Family, stops: Stop[], weight: number): string {
  const glyph = atWeight(stops, weight);
  const linked = new Set(glyph.components.map((c) => c.source));
  if (linked.size === 0) return glyphPathData(family, glyph);
  const glyphs = family.glyphs.map((source) => {
    if (!linked.has(source.id)) return source;
    const sourceStops = weightStops(family, source);
    return compatible(sourceStops) ? atWeight(sourceStops, weight) : source;
  });
  return glyphPathData({ ...family, glyphs }, glyph);
}
