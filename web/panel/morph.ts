import { contourPathData } from "../GlyphCanvas";
import type { Contour, Family, Glyph, Point } from "../model.generated";

/** One drawing on its own, with its linked parts put in place. */
export interface Drawing {
  advance: number;
  contours: Contour[];
}

type Pair = [number, number];

/**
 * The way a contour runs is not part of a saved drawing, only its role is. Ink
 * is filled by direction, so counters are turned against the outlines here.
 */
function directed(contour: Contour): Contour {
  const line = contour.points.flatMap((p): Pair[] => [
    p.incoming ?? [p.x, p.y],
    [p.x, p.y],
    p.outgoing ?? [p.x, p.y],
  ]);
  const area = line.reduce((sum, [x, y], i) => {
    const [nextX, nextY] = line[(i + 1) % line.length];
    return sum + x * nextY - nextX * y;
  }, 0);
  if (area > 0 === (contour.role === "outline")) return contour;
  const points = contour.points
    .toReversed()
    .map((p) => ({ ...p, incoming: p.outgoing, outgoing: p.incoming }));
  return { ...contour, points };
}

export function drawingOf(family: Family, glyph: Glyph): Drawing {
  const linked = glyph.components.flatMap(({ source, x: dx, y: dy }) => {
    const move = (p?: Pair | null): Pair | null =>
      p ? [p[0] + dx, p[1] + dy] : null;
    const contours = family.glyphs.find((g) => g.id === source)?.contours ?? [];
    return contours.map((contour) => ({
      ...contour,
      points: contour.points.map((p) => ({
        ...p,
        x: p.x + dx,
        y: p.y + dy,
        incoming: move(p.incoming),
        outgoing: move(p.outgoing),
      })),
    }));
  });
  return {
    advance: glyph.advance,
    contours: [...glyph.contours, ...linked].map(directed),
  };
}

export const pathOf = (contours: Contour[]) =>
  contours.map((c) => contourPathData(c)).join(" ");

/** Longer outlines keep their first point, so that matching stays instant. */
const MOST_TURNS = 200;

/** Start the old contour at the point that has the shortest way to go. */
function turned(from: Point[], to: Point[]) {
  let best = { cost: Infinity, points: from };
  for (let turn = 0; turn < from.length; turn += 1) {
    const points = [...from.slice(turn), ...from.slice(0, turn)];
    const cost = points.reduce(
      (sum, p, i) => sum + (p.x - to[i].x) ** 2 + (p.y - to[i].y) ** 2,
      0,
    );
    if (cost < best.cost) best = { cost, points };
    if (from.length > MOST_TURNS) break;
  }
  return best;
}

/**
 * The old contours in the order of the new ones, point for point, or null when
 * the two drawings do not match. Redrawing a letter gives its points new ids,
 * so this goes by shape.
 */
export function matched(from: Drawing, to: Drawing): Contour[] | null {
  const left = [...from.contours];
  if (left.length !== to.contours.length) return null;
  const pairs: Contour[] = [];
  for (const contour of to.contours) {
    const [nearest] = left
      .filter(
        (c) =>
          c.points.length === contour.points.length && c.role === contour.role,
      )
      .map((c) => ({ contour: c, ...turned(c.points, contour.points) }))
      .sort((a, b) => a.cost - b.cost);
    if (!nearest) return null;
    left.splice(left.indexOf(nearest.contour), 1);
    pairs.push({ ...contour, points: nearest.points });
  }
  return pairs;
}

export const mix = (a: number, b: number, t: number) => a + (b - a) * t;

/** The contours on their way from one drawing to the next. */
export function between(from: Contour[], to: Contour[], t: number): Contour[] {
  return to.map((contour, c) => ({
    ...contour,
    points: contour.points.map((b, i) => {
      const a = from[c].points[i];
      const handle = (p?: Pair | null, q?: Pair | null): Pair | null =>
        p || q
          ? [
              mix(p?.[0] ?? a.x, q?.[0] ?? b.x, t),
              mix(p?.[1] ?? a.y, q?.[1] ?? b.y, t),
            ]
          : null;
      return {
        ...b,
        x: mix(a.x, b.x, t),
        y: mix(a.y, b.y, t),
        incoming: handle(a.incoming, b.incoming),
        outgoing: handle(a.outgoing, b.outgoing),
      };
    }),
  }));
}
