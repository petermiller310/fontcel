import type { Contour, Family, Glyph, Point } from "./model.generated";

export type XY = [number, number];

export function makeId(prefix = "p"): string {
  const rand = Math.random().toString(36).slice(2, 10);
  const time = Date.now().toString(36).slice(-4);
  return `${prefix}_${time}${rand}`;
}

export function readableGlyphId(
  char: string,
  existingIds: Set<string>,
): string {
  let base: string;
  if (char === " ") {
    base = "space";
  } else if (/^[A-Za-z0-9]$/.test(char)) {
    base = char;
  } else {
    const code = char.codePointAt(0);
    base =
      code !== undefined
        ? `u${code.toString(16).padStart(4, "0")}`
        : makeId("g");
  }
  if (!existingIds.has(base)) return base;
  let n = 2;
  while (existingIds.has(`${base}_${n}`)) n += 1;
  return `${base}_${n}`;
}

export function clampCoord(v: number): number {
  return Math.max(-32768, Math.min(32768, Math.round(v)));
}

export function clampXY(x: number, y: number): XY {
  return [clampCoord(x), clampCoord(y)];
}

export function isCubicSegment(a: Point, b: Point): boolean {
  return Boolean(a.outgoing || b.incoming);
}

export function segmentControls(a: Point, b: Point): [XY, XY, XY, XY] {
  return [
    [a.x, a.y],
    a.outgoing ?? [a.x, a.y],
    b.incoming ?? [b.x, b.y],
    [b.x, b.y],
  ];
}

export function evalCubic(p0: XY, p1: XY, p2: XY, p3: XY, t: number): XY {
  const mt = 1 - t;
  const mt2 = mt * mt;
  const t2 = t * t;
  return [
    mt2 * mt * p0[0] +
      3 * mt2 * t * p1[0] +
      3 * mt * t2 * p2[0] +
      t2 * t * p3[0],
    mt2 * mt * p0[1] +
      3 * mt2 * t * p1[1] +
      3 * mt * t2 * p2[1] +
      t2 * t * p3[1],
  ];
}

export function segmentPathData(a: Point, b: Point): string {
  if (isCubicSegment(a, b)) {
    const c1 = a.outgoing ?? [a.x, a.y];
    const c2 = b.incoming ?? [b.x, b.y];
    return `M ${a.x} ${-a.y} C ${c1[0]} ${-c1[1]} ${c2[0]} ${-c2[1]} ${b.x} ${-b.y}`;
  }
  return `M ${a.x} ${-a.y} L ${b.x} ${-b.y}`;
}

/** Find parameter t in [0, 1] on segment a -> b closest to font-space point (fx, fy). */
export function closestParamOnSegment(
  a: Point,
  b: Point,
  fx: number,
  fy: number,
): { t: number; point: XY; dist: number } {
  if (!isCubicSegment(a, b)) {
    const vx = b.x - a.x;
    const vy = b.y - a.y;
    const len2 = vx * vx + vy * vy;
    const t =
      len2 > 1e-6
        ? Math.max(0, Math.min(1, ((fx - a.x) * vx + (fy - a.y) * vy) / len2))
        : 0.5;
    const px = a.x + vx * t;
    const py = a.y + vy * t;
    return { t, point: [px, py], dist: Math.hypot(fx - px, fy - py) };
  }
  const [p0, p1, p2, p3] = segmentControls(a, b);
  let bestT = 0.5;
  let bestD = Number.POSITIVE_INFINITY;
  const samples = 40;
  for (let i = 0; i <= samples; i += 1) {
    const t = i / samples;
    const [qx, qy] = evalCubic(p0, p1, p2, p3, t);
    const d = Math.hypot(fx - qx, fy - qy);
    if (d < bestD) {
      bestD = d;
      bestT = t;
    }
  }
  let lo = Math.max(0, bestT - 1 / samples);
  let hi = Math.min(1, bestT + 1 / samples);
  for (let step = 0; step < 8; step += 1) {
    const m1 = lo + (hi - lo) / 3;
    const m2 = hi - (hi - lo) / 3;
    const [x1, y1] = evalCubic(p0, p1, p2, p3, m1);
    const [x2, y2] = evalCubic(p0, p1, p2, p3, m2);
    if (Math.hypot(fx - x1, fy - y1) < Math.hypot(fx - x2, fy - y2)) {
      hi = m2;
    } else {
      lo = m1;
    }
  }
  const t = (lo + hi) / 2;
  const pt = evalCubic(p0, p1, p2, p3, t);
  return { t, point: pt, dist: Math.hypot(fx - pt[0], fy - pt[1]) };
}

/**
 * Align the opposite handle on a smooth node so tangents remain collinear while
 * keeping the opposite handle's original length.
 */
export function alignOppositeHandle(
  node: Point,
  movedKind: "in" | "out",
  movedPos: XY,
  preserveLengthOf: XY | null | undefined,
): XY | null {
  if (!preserveLengthOf) return null;
  const vx = movedPos[0] - node.x;
  const vy = movedPos[1] - node.y;
  const movedLen = Math.hypot(vx, vy);
  if (movedLen < 0.5) return preserveLengthOf;
  const oppLen = Math.hypot(
    preserveLengthOf[0] - node.x,
    preserveLengthOf[1] - node.y,
  );
  if (oppLen < 0.5) return preserveLengthOf;
  const ux = vx / movedLen;
  const uy = vy / movedLen;
  void movedKind;
  return clampXY(node.x - ux * oppLen, node.y - uy * oppLen);
}

/** Move one handle with optional smooth-lock coupling and Shift angle snap. */
export function moveHandle(
  origin: Point,
  kind: "in" | "out",
  dx: number,
  dy: number,
  options: { breakSmooth: boolean; constrainAngle: boolean },
): Point {
  const base = kind === "in" ? origin.incoming : origin.outgoing;
  if (!base) return origin;
  let tx = base[0] + dx;
  let ty = base[1] + dy;
  if (options.constrainAngle) {
    const rx = tx - origin.x;
    const ry = ty - origin.y;
    const angle = Math.atan2(ry, rx);
    const snapped = Math.round(angle / (Math.PI / 4)) * (Math.PI / 4);
    const len = Math.hypot(rx, ry);
    tx = origin.x + Math.cos(snapped) * len;
    ty = origin.y + Math.sin(snapped) * len;
  }
  const nextPos = clampXY(tx, ty);
  const keepSmooth = origin.smooth && !options.breakSmooth;
  if (kind === "in") {
    return {
      ...origin,
      smooth: keepSmooth,
      incoming: nextPos,
      outgoing: keepSmooth
        ? alignOppositeHandle(origin, "in", nextPos, origin.outgoing)
        : (origin.outgoing ?? null),
    };
  }
  return {
    ...origin,
    smooth: keepSmooth,
    outgoing: nextPos,
    incoming: keepSmooth
      ? alignOppositeHandle(origin, "out", nextPos, origin.incoming)
      : (origin.incoming ?? null),
  };
}

/**
 * Bend a segment (cubic or straight line) by dragging its point at parameter t
 * by (dx, dy). Uses minimum-norm handle displacement so the curve follows the
 * pointer 1-to-1 and preserves smooth tangents on neighboring smooth points.
 */
export function dragSegment(
  contour: Contour,
  segIndex: number,
  t: number,
  dx: number,
  dy: number,
  breakSmooth: boolean,
): Contour {
  const pts = contour.points;
  const n = pts.length;
  if (n < 2) return contour;
  const i = ((segIndex % n) + n) % n;
  const j = (i + 1) % n;
  const a = pts[i];
  const b = pts[j];
  const tc = Math.max(0.15, Math.min(0.85, t));
  const mt = 1 - tc;
  const b1 = 3 * mt * mt * tc;
  const b2 = 3 * mt * tc * tc;
  const denom = b1 * b1 + b2 * b2;
  const k1 = b1 / denom;
  const k2 = b2 / denom;

  const wasCubic = isCubicSegment(a, b);
  const startC1: XY = wasCubic
    ? (a.outgoing ?? [a.x, a.y])
    : [a.x + (b.x - a.x) / 3, a.y + (b.y - a.y) / 3];
  const startC2: XY = wasCubic
    ? (b.incoming ?? [b.x, b.y])
    : [a.x + (2 * (b.x - a.x)) / 3, a.y + (2 * (b.y - a.y)) / 3];

  const nextOut = clampXY(startC1[0] + dx * k1, startC1[1] + dy * k1);
  const nextIn = clampXY(startC2[0] + dx * k2, startC2[1] + dy * k2);

  const nextA: Point = {
    ...a,
    smooth: breakSmooth ? false : a.smooth,
    outgoing: nextOut,
    incoming:
      !breakSmooth && a.smooth && a.incoming
        ? alignOppositeHandle(a, "out", nextOut, a.incoming)
        : (a.incoming ?? null),
  };
  const nextB: Point = {
    ...b,
    smooth: breakSmooth ? false : b.smooth,
    incoming: nextIn,
    outgoing:
      !breakSmooth && b.smooth && b.outgoing
        ? alignOppositeHandle(b, "in", nextIn, b.outgoing)
        : (b.outgoing ?? null),
  };

  const nextPoints = pts.slice();
  nextPoints[i] = nextA;
  nextPoints[j] = nextB;
  return { ...contour, points: nextPoints };
}

/** Insert a point on segment segIndex at parameter t using exact de Casteljau subdivision. */
export function splitSegment(
  contour: Contour,
  segIndex: number,
  t = 0.5,
): { contour: Contour; insertedId: string } {
  const pts = contour.points;
  const n = pts.length;
  const i = ((segIndex % n) + n) % n;
  const j = (i + 1) % n;
  const a = pts[i];
  const b = pts[j];
  const tc = Math.max(0.05, Math.min(0.95, t));
  const insertedId = makeId("pt");

  if (!isCubicSegment(a, b)) {
    const mx = clampCoord(a.x + (b.x - a.x) * tc);
    const my = clampCoord(a.y + (b.y - a.y) * tc);
    const mid: Point = {
      id: insertedId,
      x: mx,
      y: my,
      smooth: false,
      incoming: null,
      outgoing: null,
    };
    const nextPoints = pts.slice();
    nextPoints.splice(i + 1, 0, mid);
    return { contour: { ...contour, points: nextPoints }, insertedId };
  }

  const [p0, p1, p2, p3] = segmentControls(a, b);
  const lerp = (u: XY, v: XY): XY => [
    u[0] + (v[0] - u[0]) * tc,
    u[1] + (v[1] - u[1]) * tc,
  ];
  const q0 = lerp(p0, p1);
  const q1 = lerp(p1, p2);
  const q2 = lerp(p2, p3);
  const r0 = lerp(q0, q1);
  const r1 = lerp(q1, q2);
  const s = lerp(r0, r1);

  const nextA: Point = { ...a, outgoing: clampXY(q0[0], q0[1]) };
  const nextB: Point = { ...b, incoming: clampXY(q2[0], q2[1]) };
  const mid: Point = {
    id: insertedId,
    x: clampCoord(s[0]),
    y: clampCoord(s[1]),
    smooth: true,
    incoming: clampXY(r0[0], r0[1]),
    outgoing: clampXY(r1[0], r1[1]),
  };
  const nextPoints = pts.slice();
  nextPoints[i] = nextA;
  nextPoints[j] = nextB;
  nextPoints.splice(i + 1, 0, mid);
  return { contour: { ...contour, points: nextPoints }, insertedId };
}

/** Convert segment i -> i+1 between straight line and cubic Bézier curve. */
export function convertSegmentKind(
  contour: Contour,
  segIndex: number,
  toCurve: boolean,
): Contour {
  const pts = contour.points;
  const n = pts.length;
  const i = ((segIndex % n) + n) % n;
  const j = (i + 1) % n;
  const a = pts[i];
  const b = pts[j];
  const nextPoints = pts.slice();
  if (toCurve) {
    if (isCubicSegment(a, b)) return contour;
    nextPoints[i] = {
      ...a,
      outgoing: clampXY(a.x + (b.x - a.x) / 3, a.y + (b.y - a.y) / 3),
    };
    nextPoints[j] = {
      ...b,
      incoming: clampXY(
        a.x + (2 * (b.x - a.x)) / 3,
        a.y + (2 * (b.y - a.y)) / 3,
      ),
    };
  } else {
    if (!isCubicSegment(a, b)) return contour;
    nextPoints[i] = { ...a, outgoing: null, smooth: false };
    nextPoints[j] = { ...b, incoming: null, smooth: false };
  }
  return { ...contour, points: nextPoints };
}

/** Toggle a point between smooth (collinear tangents) and corner. */
export function togglePointSmooth(contour: Contour, pointId: string): Contour {
  const pts = contour.points;
  const idx = pts.findIndex((p) => p.id === pointId);
  if (idx < 0) return contour;
  const p = pts[idx];
  const prev = pts[(idx - 1 + pts.length) % pts.length];
  const next = pts[(idx + 1) % pts.length];
  const nextPoints = pts.slice();

  if (p.smooth) {
    nextPoints[idx] = { ...p, smooth: false };
    return { ...contour, points: nextPoints };
  }

  // Convert corner -> smooth with sensible aligned handles.
  const hasIn = Boolean(p.incoming);
  const hasOut = Boolean(p.outgoing);
  if (hasIn && hasOut && p.incoming && p.outgoing) {
    const inLen = Math.hypot(p.x - p.incoming[0], p.y - p.incoming[1]);
    const outLen = Math.hypot(p.outgoing[0] - p.x, p.outgoing[1] - p.y);
    const tx = p.outgoing[0] - p.incoming[0];
    const ty = p.outgoing[1] - p.incoming[1];
    const tLen = Math.hypot(tx, ty);
    if (tLen > 1e-3) {
      const ux = tx / tLen;
      const uy = ty / tLen;
      nextPoints[idx] = {
        ...p,
        smooth: true,
        incoming: clampXY(p.x - ux * inLen, p.y - uy * inLen),
        outgoing: clampXY(p.x + ux * outLen, p.y + uy * outLen),
      };
      return { ...contour, points: nextPoints };
    }
  } else if (hasIn && p.incoming && !hasOut) {
    // Align incoming handle with outgoing straight line (p -> next)
    const vx = next.x - p.x;
    const vy = next.y - p.y;
    const vLen = Math.hypot(vx, vy);
    const inLen = Math.hypot(p.x - p.incoming[0], p.y - p.incoming[1]);
    if (vLen > 1e-3 && inLen > 0.5) {
      nextPoints[idx] = {
        ...p,
        smooth: true,
        incoming: clampXY(p.x - (vx / vLen) * inLen, p.y - (vy / vLen) * inLen),
      };
      return { ...contour, points: nextPoints };
    }
  } else if (hasOut && p.outgoing && !hasIn) {
    // Align outgoing handle with incoming straight line (prev -> p)
    const vx = p.x - prev.x;
    const vy = p.y - prev.y;
    const vLen = Math.hypot(vx, vy);
    const outLen = Math.hypot(p.outgoing[0] - p.x, p.outgoing[1] - p.y);
    if (vLen > 1e-3 && outLen > 0.5) {
      nextPoints[idx] = {
        ...p,
        smooth: true,
        outgoing: clampXY(
          p.x + (vx / vLen) * outLen,
          p.y + (vy / vLen) * outLen,
        ),
      };
      return { ...contour, points: nextPoints };
    }
  } else {
    // Straight corner with no handles: pull balanced tangent handles from neighbor chord.
    const tx = next.x - prev.x;
    const ty = next.y - prev.y;
    const tLen = Math.hypot(tx, ty);
    if (tLen > 1e-3) {
      const ux = tx / tLen;
      const uy = ty / tLen;
      const dPrev = Math.hypot(p.x - prev.x, p.y - prev.y) * 0.28;
      const dNext = Math.hypot(next.x - p.x, next.y - p.y) * 0.28;
      nextPoints[idx] = {
        ...p,
        smooth: true,
        incoming: clampXY(p.x - ux * dPrev, p.y - uy * dPrev),
        outgoing: clampXY(p.x + ux * dNext, p.y + uy * dNext),
      };
      return { ...contour, points: nextPoints };
    }
  }
  nextPoints[idx] = { ...p, smooth: true };
  return { ...contour, points: nextPoints };
}

/** Retract both handles of a point, turning adjacent curves into straighter joins. */
export function retractPointHandles(
  contour: Contour,
  pointId: string,
): Contour {
  return {
    ...contour,
    points: contour.points.map((p) =>
      p.id === pointId
        ? { ...p, smooth: false, incoming: null, outgoing: null }
        : p,
    ),
  };
}

/**
 * Delete selected points from a glyph. When `preserveCurve` is true (default),
 * removing an isolated on-curve point between two cubic segments refits the
 * remaining neighbors' handles via the inverse de Casteljau formula so smooth
 * curves keep their shape instead of collapsing.
 */
export function deletePointsFromGlyph(
  glyph: Glyph,
  selectedIds: Set<string>,
  preserveCurve = true,
): Glyph {
  const nextContours: Contour[] = [];
  for (const contour of glyph.contours) {
    let pts = contour.points.slice();
    if (preserveCurve) {
      // Refit handles for each isolated deleted smooth/cubic point one at a time.
      const toRemove = pts.map((p) => p.id).filter((id) => selectedIds.has(id));
      for (const removeId of toRemove) {
        if (pts.length <= 2) {
          pts = pts.filter((p) => p.id !== removeId);
          continue;
        }
        const idx = pts.findIndex((p) => p.id === removeId);
        if (idx < 0) continue;
        const n = pts.length;
        const prevIdx = (idx - 1 + n) % n;
        const nextIdx = (idx + 1) % n;
        const prev = pts[prevIdx];
        const cur = pts[idx];
        const next = pts[nextIdx];
        if (
          !selectedIds.has(prev.id) &&
          !selectedIds.has(next.id) &&
          prev.outgoing &&
          cur.incoming &&
          cur.outgoing &&
          next.incoming
        ) {
          const dIn = Math.hypot(
            cur.x - cur.incoming[0],
            cur.y - cur.incoming[1],
          );
          const dOut = Math.hypot(
            cur.outgoing[0] - cur.x,
            cur.outgoing[1] - cur.y,
          );
          const tRaw =
            dIn + dOut > 1e-3
              ? dIn / (dIn + dOut)
              : Math.hypot(cur.x - prev.x, cur.y - prev.y) /
                Math.max(
                  1e-3,
                  Math.hypot(cur.x - prev.x, cur.y - prev.y) +
                    Math.hypot(next.x - cur.x, next.y - cur.y),
                );
          const t = Math.max(0.15, Math.min(0.85, tRaw));
          const chord = Math.max(
            1,
            Math.hypot(next.x - prev.x, next.y - prev.y),
          );
          const fitHandle = (anchor: XY, q: XY, denom: number): XY => {
            const vx = (q[0] - anchor[0]) / denom;
            const vy = (q[1] - anchor[1]) / denom;
            const len = Math.hypot(vx, vy);
            const maxLen = chord * 1.45;
            const s = len > maxLen ? maxLen / len : 1;
            return clampXY(anchor[0] + vx * s, anchor[1] + vy * s);
          };
          pts[prevIdx] = {
            ...prev,
            outgoing: fitHandle([prev.x, prev.y], prev.outgoing, t),
          };
          pts[nextIdx] = {
            ...next,
            incoming: fitHandle([next.x, next.y], next.incoming, 1 - t),
          };
        }
        pts.splice(idx, 1);
      }
    } else {
      pts = pts.filter((p) => !selectedIds.has(p.id));
    }
    if (pts.length >= 2) {
      nextContours.push({ ...contour, points: pts });
    }
  }
  return { ...glyph, contours: nextContours };
}

/** Shift a glyph's outlines/components/anchors horizontally to hit a target LSB, keeping RSB constant. */
export function setGlyphLeftBearing(
  glyph: Glyph,
  currentLsb: number,
  targetLsb: number,
): Glyph {
  const dx = Math.round(targetLsb - currentLsb);
  if (dx === 0) return glyph;
  return {
    ...glyph,
    advance: Math.max(0, Math.min(12000, glyph.advance + dx)),
    contours: glyph.contours.map((c) => ({
      ...c,
      points: c.points.map((p) => ({
        ...p,
        x: clampCoord(p.x + dx),
        incoming: p.incoming
          ? clampXY(p.incoming[0] + dx, p.incoming[1])
          : null,
        outgoing: p.outgoing
          ? clampXY(p.outgoing[0] + dx, p.outgoing[1])
          : null,
      })),
    })),
    components: glyph.components.map((comp) => ({
      ...comp,
      x: clampCoord(comp.x + dx),
    })),
    anchors: glyph.anchors.map((a) => ({ ...a, x: clampCoord(a.x + dx) })),
  };
}

/** Measure horizontal ink bounds [left, right] for a glyph (including linked components). */
export function glyphHorizontalBounds(
  glyph: Glyph,
  family?: Family,
  sourceId?: string | null,
): [number, number] | null {
  let minX = Number.POSITIVE_INFINITY;
  let maxX = Number.NEGATIVE_INFINITY;
  const includeContours = (contours: Contour[], dx: number) => {
    for (const c of contours) {
      const pts = c.points;
      for (let i = 0; i < pts.length; i += 1) {
        const a = pts[i];
        const b = pts[(i + 1) % pts.length];
        if (isCubicSegment(a, b)) {
          const [p0, p1, p2, p3] = segmentControls(a, b);
          for (let s = 0; s <= 16; s += 1) {
            const x = evalCubic(p0, p1, p2, p3, s / 16)[0] + dx;
            if (x < minX) minX = x;
            if (x > maxX) maxX = x;
          }
        } else {
          const x = a.x + dx;
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
        }
      }
    }
  };
  includeContours(glyph.contours, 0);
  if (family && glyph.components.length > 0) {
    const master = sourceId
      ? family.masters.find((m) => m.id === sourceId)
      : null;
    const byId = new Map(family.glyphs.map((g) => [g.id, g]));
    for (const comp of glyph.components) {
      const drawing = master?.drawings[comp.source];
      const contours = drawing?.contours ?? byId.get(comp.source)?.contours;
      if (contours) includeContours(contours, comp.x);
    }
  }
  if (!Number.isFinite(minX)) return null;
  return [Math.floor(minX), Math.ceil(maxX)];
}

/** Convert a Glyph into a SourceDrawing payload for edit_source (master edits). */
export function glyphToSourceDrawing(glyph: Glyph) {
  const put = glyphToPutPayload(glyph);
  return {
    advance: put.advance,
    ...(glyph.vertical_advance !== undefined
      ? { vertical_advance: glyph.vertical_advance }
      : {}),
    ...(glyph.vertical_origin !== undefined
      ? { vertical_origin: glyph.vertical_origin }
      : {}),
    contours: put.contours,
    components: put.components,
    anchors: put.anchors,
    ...(glyph.guidelines ? { guidelines: glyph.guidelines } : {}),
  };
}

/** Translate every selected point (and its handles) by (dx, dy). */
export function translateSelectedPoints(
  glyph: Glyph,
  selectedIds: Set<string>,
  dx: number,
  dy: number,
): Glyph {
  if (dx === 0 && dy === 0) return glyph;
  return {
    ...glyph,
    contours: glyph.contours.map((c) => ({
      ...c,
      points: c.points.map((p) =>
        selectedIds.has(p.id)
          ? {
              ...p,
              x: clampCoord(p.x + dx),
              y: clampCoord(p.y + dy),
              incoming: p.incoming
                ? clampXY(p.incoming[0] + dx, p.incoming[1] + dy)
                : null,
              outgoing: p.outgoing
                ? clampXY(p.outgoing[0] + dx, p.outgoing[1] + dy)
                : null,
            }
          : p,
      ),
    })),
  };
}

/** Align all selected points to the average X or Y coordinate (carrying handles). */
export function alignSelectedPoints(
  glyph: Glyph,
  selectedIds: Set<string>,
  axis: "x" | "y",
): Glyph {
  const chosen = glyph.contours
    .flatMap((c) => c.points)
    .filter((p) => selectedIds.has(p.id));
  if (chosen.length < 2) return glyph;
  const target = clampCoord(
    chosen.reduce((acc, p) => acc + p[axis], 0) / chosen.length,
  );
  return {
    ...glyph,
    contours: glyph.contours.map((c) => ({
      ...c,
      points: c.points.map((p) => {
        if (!selectedIds.has(p.id)) return p;
        const dx = axis === "x" ? target - p.x : 0;
        const dy = axis === "y" ? target - p.y : 0;
        return {
          ...p,
          x: clampCoord(p.x + dx),
          y: clampCoord(p.y + dy),
          incoming: p.incoming
            ? clampXY(p.incoming[0] + dx, p.incoming[1] + dy)
            : null,
          outgoing: p.outgoing
            ? clampXY(p.outgoing[0] + dx, p.outgoing[1] + dy)
            : null,
        };
      }),
    })),
  };
}

/** Reverse traversal order of a contour while keeping point 0 as start and preserving curves. */
export function reverseContour(contour: Contour): Contour {
  const pts = contour.points;
  if (pts.length < 2) return contour;
  const ordered = [pts[0], ...pts.slice(1).reverse()];
  return {
    ...contour,
    points: ordered.map((p) => ({
      ...p,
      incoming: p.outgoing ?? null,
      outgoing: p.incoming ?? null,
    })),
  };
}

/** Replace one contour in a glyph cleanly. */
export function replaceContour(glyph: Glyph, next: Contour): Glyph {
  return {
    ...glyph,
    contours: glyph.contours.map((c) => (c.id === next.id ? next : c)),
  };
}

/** Remove a whole contour from a glyph. */
export function removeContour(glyph: Glyph, contourId: string): Glyph {
  return {
    ...glyph,
    contours: glyph.contours.filter((c) => c.id !== contourId),
  };
}

/** Toggle a contour between outline and counter. */
export function toggleContourRole(glyph: Glyph, contourId: string): Glyph {
  return {
    ...glyph,
    contours: glyph.contours.map((c) =>
      c.id === contourId
        ? { ...c, role: c.role === "outline" ? "counter" : "outline" }
        : c,
    ),
  };
}

/** Convert a Glyph into a PutGlyph payload cleanly, preserving all metadata. */
export function glyphToPutPayload(glyph: Glyph) {
  return {
    id: glyph.id,
    char: glyph.char,
    name: glyph.name ?? null,
    ...(glyph.production_name !== undefined
      ? { production_name: glyph.production_name }
      : {}),
    ...(glyph.unicodes ? { unicodes: glyph.unicodes } : {}),
    advance: glyph.advance,
    ...(glyph.vertical_advance !== undefined
      ? { vertical_advance: glyph.vertical_advance }
      : {}),
    ...(glyph.vertical_origin !== undefined
      ? { vertical_origin: glyph.vertical_origin }
      : {}),
    contours: glyph.contours.map((c) => ({
      id: c.id,
      role: c.role,
      ...(c.open !== undefined ? { open: c.open } : {}),
      ...(c.curve_type !== undefined ? { curve_type: c.curve_type } : {}),
      points: c.points.map((p) => ({
        id: p.id,
        x: p.x,
        y: p.y,
        smooth: p.smooth,
        incoming: p.incoming ?? null,
        outgoing: p.outgoing ?? null,
        ...(p.offcurves !== undefined ? { offcurves: p.offcurves } : {}),
      })),
    })),
    components: glyph.components.map((comp) => ({
      id: comp.id,
      source: comp.source,
      x: comp.x,
      y: comp.y,
      ...(comp.xx !== undefined ? { xx: comp.xx } : {}),
      ...(comp.xy !== undefined ? { xy: comp.xy } : {}),
      ...(comp.yx !== undefined ? { yx: comp.yx } : {}),
      ...(comp.yy !== undefined ? { yy: comp.yy } : {}),
      attach_to: comp.attach_to ?? null,
      anchor: comp.anchor ?? null,
    })),
    anchors: glyph.anchors.map((a) => ({
      id: a.id,
      name: a.name,
      x: a.x,
      y: a.y,
    })),
    ...(glyph.category !== undefined ? { category: glyph.category } : {}),
    ...(glyph.export !== undefined ? { export: glyph.export } : {}),
    ...(glyph.note !== undefined ? { note: glyph.note } : {}),
    ...(glyph.mark_color !== undefined ? { mark_color: glyph.mark_color } : {}),
    ...(glyph.status !== undefined ? { status: glyph.status } : {}),
    ...(glyph.left_metric_key !== undefined
      ? { left_metric_key: glyph.left_metric_key }
      : {}),
    ...(glyph.right_metric_key !== undefined
      ? { right_metric_key: glyph.right_metric_key }
      : {}),
    ...(glyph.width_metric_key !== undefined
      ? { width_metric_key: glyph.width_metric_key }
      : {}),
    ...(glyph.layers ? { layers: glyph.layers } : {}),
    ...(glyph.guidelines ? { guidelines: glyph.guidelines } : {}),
    ...(glyph.color_layers ? { color_layers: glyph.color_layers } : {}),
    ...(glyph.lib ? { lib: glyph.lib } : {}),
  };
}
