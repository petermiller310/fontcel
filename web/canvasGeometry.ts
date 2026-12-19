import type {
  Contour,
  Family,
  Glyph,
  Point,
  VerticalMetrics,
} from "./model.generated";
import {
  evalCubic,
  isCubicSegment,
  reverseContour,
  segmentControls,
  type XY,
} from "./outlineOps";

/** Half the area shown at a zoom of 1, in font units. */
export const HALF_W = 700;
export const HALF_H = 650;

/** How far round letters usually pass a guide, in font units. */
export const OVERSHOOT = 14;

export const clampZoom = (scale: number) => Math.max(0.25, Math.min(8, scale));

export interface GlyphViewBounds {
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
}

export interface GridInterval {
  minor: number;
  major: number;
}

const GRID_STEPS: ReadonlyArray<GridInterval> = [
  { minor: 5, major: 25 },
  { minor: 10, major: 50 },
  { minor: 20, major: 100 },
  { minor: 25, major: 100 },
  { minor: 50, major: 200 },
  { minor: 100, major: 500 },
  { minor: 200, major: 1000 },
];

/**
 * Pick a readable font-unit square grid interval for the current zoom scale.
 * `px` is font units per CSS pixel, so `minor / px` is CSS pixels per cell.
 */
export function chooseGridInterval(px: number): GridInterval {
  const safePx = Math.max(0.05, px);
  for (const step of GRID_STEPS) {
    if (step.minor / safePx >= 18) return step;
  }
  return GRID_STEPS[GRID_STEPS.length - 1];
}

export function glyphViewBounds(
  v: VerticalMetrics,
  glyph: Glyph,
): GlyphViewBounds {
  let minX = 0;
  let maxX = Math.max(glyph.advance, 500);
  let minY = v.descender;
  let maxY = v.ascender;
  for (const c of glyph.contours) {
    for (const p of c.points) {
      if (p.x < minX) minX = p.x;
      if (p.x > maxX) maxX = p.x;
      if (p.y < minY) minY = p.y;
      if (p.y > maxY) maxY = p.y;
    }
  }
  return { minX, maxX, minY, maxY };
}

export function defaultView(v: VerticalMetrics, glyph: Glyph) {
  const { minX, maxX, minY, maxY } = glyphViewBounds(v, glyph);
  const cx = (minX + maxX) / 2;
  const cy = -(maxY + minY) / 2;
  const scale = Math.min(
    HALF_H / ((maxY - minY) / 2 + 110),
    HALF_W / ((maxX - minX) / 2 + 160),
  );
  return { panX: cx, panY: cy, scale: clampZoom(scale) };
}

/**
 * Keep the camera within a generous neighborhood of the glyph work area so
 * panning or zooming can never launch the glyph permanently off into empty space.
 */
export function clampPan(
  panX: number,
  panY: number,
  scale: number,
  bounds: GlyphViewBounds,
): [number, number] {
  const halfW = HALF_W / scale;
  const halfH = HALF_H / scale;
  const padX = Math.max(220, halfW * 0.75);
  const padY = Math.max(220, halfH * 0.75);
  return [
    Math.max(bounds.minX - padX, Math.min(bounds.maxX + padX, panX)),
    Math.max(-bounds.maxY - padY, Math.min(-bounds.minY + padY, panY)),
  ];
}

/**
 * Check whether any meaningful slice of the glyph work area intersects the
 * visible SVG viewport (accounting for meet aspect-ratio letterboxing).
 */
export function isGlyphAreaVisible(
  panX: number,
  panY: number,
  scale: number,
  viewportW: number,
  viewportH: number,
  bounds: GlyphViewBounds,
): boolean {
  if (viewportW <= 0 || viewportH <= 0) return true;
  const baseHalfW = HALF_W / scale;
  const baseHalfH = HALF_H / scale;
  const aspect = viewportW / viewportH;
  const baseAspect = HALF_W / HALF_H;
  const visHalfW = aspect > baseAspect ? baseHalfH * aspect : baseHalfW;
  const visHalfH = aspect > baseAspect ? baseHalfH : baseHalfW / aspect;
  const visLeft = panX - visHalfW;
  const visRight = panX + visHalfW;
  const visTop = panY - visHalfH;
  const visBottom = panY + visHalfH;
  const gLeft = bounds.minX;
  const gRight = bounds.maxX;
  const gTop = -bounds.maxY;
  const gBottom = -bounds.minY;
  const margin = 24;
  return (
    visRight > gLeft + margin &&
    visLeft < gRight - margin &&
    visBottom > gTop + margin &&
    visTop < gBottom - margin
  );
}

export function snapValue(
  value: number,
  targets: number[],
  threshold: number,
): { value: number; snapped: number | null } {
  let best = value;
  let bestDist = threshold;
  let snapped: number | null = null;
  for (const t of targets) {
    const d = Math.abs(value - t);
    if (d <= bestDist) {
      bestDist = d;
      best = t;
      snapped = t;
    }
  }
  return { value: best, snapped };
}

export function contourSignedArea(contour: Contour): number {
  const pts = contour.points;
  if (pts.length < 2) return 0;
  const poly: XY[] = [];
  for (let i = 0; i < pts.length; i += 1) {
    const a = pts[i];
    const b = pts[(i + 1) % pts.length];
    if (isCubicSegment(a, b)) {
      const [p0, p1, p2, p3] = segmentControls(a, b);
      for (let s = 0; s < 6; s += 1) {
        poly.push(evalCubic(p0, p1, p2, p3, s / 6));
      }
    } else {
      poly.push([a.x, a.y]);
    }
  }
  let area = 0;
  for (let i = 0; i < poly.length; i += 1) {
    const a = poly[i];
    const b = poly[(i + 1) % poly.length];
    area += a[0] * b[1] - b[0] * a[1];
  }
  return area * 0.5;
}

/**
 * Emit an SVG path oriented consistently with `contour.role` (CCW for outlines,
 * CW for counters in font coordinates) so SVG `fillRule="nonzero"` always keeps
 * counters hollow regardless of raw point order.
 */
export function contourPathData(
  contour: Contour,
  dx = 0,
  dy = 0,
  matrix?: [number, number, number, number],
): string {
  const raw = contour.points;
  if (raw.length === 0) return "";
  const [xx, xy, yx, yy] = matrix ?? [1, 0, 0, 1];
  const det = xx * yy - xy * yx;
  const tx = (x: number, y: number) => xx * x + xy * y + dx;
  const ty = (x: number, y: number) => -(yx * x + yy * y + dy);

  let pts = raw;
  if (!contour.open) {
    const area = contourSignedArea(contour) * (det < 0 ? -1 : 1);
    const flip =
      (contour.role === "outline" && area < 0) ||
      (contour.role === "counter" && area > 0);
    if (flip) pts = reverseContour(contour).points;
  }
  const first = pts[0];
  let d = `M ${tx(first.x, first.y)} ${ty(first.x, first.y)}`;
  const segments = contour.open ? pts.length - 1 : pts.length;
  for (let i = 0; i < segments; i += 1) {
    const a = pts[i];
    const b = pts[(i + 1) % pts.length];
    if (contour.curve_type === "quadratic" && b.offcurves?.length) {
      const offs = b.offcurves;
      for (let k = 0; k < offs.length; k += 1) {
        const [cx, cy] = offs[k];
        const [ex, ey] =
          k === offs.length - 1
            ? [b.x, b.y]
            : [(cx + offs[k + 1][0]) / 2, (cy + offs[k + 1][1]) / 2];
        d += ` Q ${tx(cx, cy)} ${ty(cx, cy)} ${tx(ex, ey)} ${ty(ex, ey)}`;
      }
    } else if (a.outgoing || b.incoming) {
      const c1 = a.outgoing ?? [a.x, a.y];
      const c2 = b.incoming ?? [b.x, b.y];
      d += ` C ${tx(c1[0], c1[1])} ${ty(c1[0], c1[1])} ${tx(c2[0], c2[1])} ${ty(c2[0], c2[1])} ${tx(b.x, b.y)} ${ty(b.x, b.y)}`;
    } else {
      d += ` L ${tx(b.x, b.y)} ${ty(b.x, b.y)}`;
    }
  }
  return contour.open ? d : d + " Z";
}

export function openPathData(points: Point[]): string {
  if (points.length === 0) return "";
  let d = `M ${points[0].x} ${-points[0].y}`;
  for (let i = 0; i + 1 < points.length; i += 1) {
    const a = points[i];
    const b = points[i + 1];
    if (a.outgoing || b.incoming) {
      const c1 = a.outgoing ?? [a.x, a.y];
      const c2 = b.incoming ?? [b.x, b.y];
      d += ` C ${c1[0]} ${-c1[1]} ${c2[0]} ${-c2[1]} ${b.x} ${-b.y}`;
    } else {
      d += ` L ${b.x} ${-b.y}`;
    }
  }
  return d;
}

// A snapshot replaces its glyph array on each edit. Share its index across
// thumbnails, coverage tiles and the canvas without retaining old snapshots.
const glyphIndexes = new WeakMap<Glyph[], Map<string, Glyph>>();

export function glyphPathData(family: Family, glyph: Glyph): string {
  const parts = glyph.contours.map((c) => contourPathData(c));
  if (glyph.components.length > 0) {
    let byId = glyphIndexes.get(family.glyphs);
    if (!byId) {
      byId = new Map(family.glyphs.map((g) => [g.id, g]));
      glyphIndexes.set(family.glyphs, byId);
    }
    for (const comp of glyph.components) {
      const src = byId.get(comp.source);
      if (!src) continue;
      const mat: [number, number, number, number] = [
        comp.xx ?? 1,
        comp.xy ?? 0,
        comp.yx ?? 0,
        comp.yy ?? 1,
      ];
      for (const c of src.contours) {
        parts.push(contourPathData(c, comp.x, comp.y, mat));
      }
    }
  }
  return parts.join(" ");
}

export function cubicCombLines(contours: Contour[]): string {
  const lines: string[] = [];
  const steps = 10;
  for (const contour of contours) {
    const pts = contour.points;
    for (let i = 0; i < pts.length; i += 1) {
      const a = pts[i];
      const b = pts[(i + 1) % pts.length];
      if (!a.outgoing && !b.incoming) continue;
      const p0x = a.x;
      const p0y = a.y;
      const [p1x, p1y] = a.outgoing ?? [a.x, a.y];
      const [p2x, p2y] = b.incoming ?? [b.x, b.y];
      const p3x = b.x;
      const p3y = b.y;
      let prevTip: [number, number] | null = null;
      for (let s = 0; s <= steps; s += 1) {
        const t = s / steps;
        const mt = 1 - t;
        const x =
          mt ** 3 * p0x +
          3 * mt ** 2 * t * p1x +
          3 * mt * t ** 2 * p2x +
          t ** 3 * p3x;
        const y =
          mt ** 3 * p0y +
          3 * mt ** 2 * t * p1y +
          3 * mt * t ** 2 * p2y +
          t ** 3 * p3y;
        const dx =
          3 * mt ** 2 * (p1x - p0x) +
          6 * mt * t * (p2x - p1x) +
          3 * t ** 2 * (p3x - p2x);
        const dy =
          3 * mt ** 2 * (p1y - p0y) +
          6 * mt * t * (p2y - p1y) +
          3 * t ** 2 * (p3y - p2y);
        const ddx =
          6 * mt * (p2x - 2 * p1x + p0x) + 6 * t * (p3x - 2 * p2x + p1x);
        const ddy =
          6 * mt * (p2y - 2 * p1y + p0y) + 6 * t * (p3y - 2 * p2y + p1y);
        const speed = Math.hypot(dx, dy);
        if (speed < 1e-3) continue;
        const kappa = (dx * ddy - dy * ddx) / speed ** 3;
        const scale = Math.max(-70, Math.min(70, kappa * 6000));
        const nx = -dy / speed;
        const ny = dx / speed;
        const tx = x + nx * scale;
        const ty = y + ny * scale;
        lines.push(
          `M ${x.toFixed(1)} ${(-y).toFixed(1)} L ${tx.toFixed(1)} ${(-ty).toFixed(1)}`,
        );
        if (prevTip) {
          lines.push(
            `M ${prevTip[0].toFixed(1)} ${(-prevTip[1]).toFixed(1)} L ${tx.toFixed(1)} ${(-ty).toFixed(1)}`,
          );
        }
        prevTip = [tx, ty];
      }
    }
  }
  return lines.join(" ");
}

export function findKinkPoints(contours: Contour[]): Array<[number, number]> {
  const kinks: Array<[number, number]> = [];
  for (const contour of contours) {
    for (const p of contour.points) {
      if (!p.incoming || !p.outgoing) continue;
      const v1x = p.x - p.incoming[0];
      const v1y = p.y - p.incoming[1];
      const v2x = p.outgoing[0] - p.x;
      const v2y = p.outgoing[1] - p.y;
      const l1 = Math.hypot(v1x, v1y);
      const l2 = Math.hypot(v2x, v2y);
      if (l1 < 2 || l2 < 2) continue;
      const cos = Math.max(
        -1,
        Math.min(1, (v1x * v2x + v1y * v2y) / (l1 * l2)),
      );
      const deg = (Math.acos(cos) * 180) / Math.PI;
      if (deg > 5 && deg < 40) kinks.push([p.x, p.y]);
    }
  }
  return kinks;
}

/**
 * Compute an SVG polygon string for a tiny direction chevron just ahead of
 * contour.points[0] along its outgoing tangent.
 */
export function startDirectionPoints(
  contour: Contour,
  px: number,
): string | null {
  const pts = contour.points;
  if (pts.length < 2) return null;
  const p0 = pts[0];
  const p1 = pts[1];
  const target: XY = p0.outgoing ?? p1.incoming ?? [p1.x, p1.y];
  const vx = target[0] - p0.x;
  const vy = -(target[1] - p0.y); // SVG Y down
  const len = Math.hypot(vx, vy);
  if (len < 1e-3) return null;
  const ux = vx / len;
  const uy = vy / len;
  const nx = -uy;
  const ny = ux;
  const offset = 11 * px;
  const tipLen = 6 * px;
  const wing = 3.5 * px;
  const bx = p0.x + ux * offset;
  const by = -p0.y + uy * offset;
  const tipX = bx + ux * tipLen;
  const tipY = by + uy * tipLen;
  const lX = bx + nx * wing;
  const lY = by + ny * wing;
  const rX = bx - nx * wing;
  const rY = by - ny * wing;
  return `${tipX.toFixed(1)},${tipY.toFixed(1)} ${lX.toFixed(1)},${lY.toFixed(1)} ${rX.toFixed(1)},${rY.toFixed(1)}`;
}
