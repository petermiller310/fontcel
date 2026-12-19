import {
  useEffectEvent,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { contourPathData } from "../GlyphCanvas";
import type { Family, Glyph } from "../model.generated";
import {
  between,
  drawingOf,
  matched,
  mix,
  pathOf,
  type Drawing,
} from "./morph";

/** One letter on the stage, and the change that brought it there. */
export interface Scene {
  key: number;
  id: string;
  /** Left out when nothing changed. Null when the letter is new. */
  before?: Drawing | null;
  /** How long the change takes to play. */
  ms: number;
}

/** Space around the letter, in font units. */
const AROUND = 60;

const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const ease = (x: number) => 1 - (1 - x) ** 3;
const share = (x: number, from: number, to: number) =>
  Math.min(1, Math.max(0, (x - from) / (to - from)));

function unicodeOf({ char, id }: Glyph) {
  const code = char.codePointAt(0);
  if (code === undefined) return id;
  return `U+${code.toString(16).toUpperCase().padStart(4, "0")}`;
}

interface StageProps {
  family: Family;
  glyph: Glyph;
  name: string;
  scene: Scene;
}

/** Shows saved drawings only. A change plays from the last save to this one. */
export function Stage({ family, glyph, name, scene }: StageProps) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const inkRef = useRef<SVGPathElement | null>(null);
  const wipeRef = useRef<SVGRectElement | null>(null);
  const traceRef = useRef<SVGGElement | null>(null);

  const drawing = useMemo(() => drawingOf(family, glyph), [family, glyph]);
  const d = useMemo(() => pathOf(drawing.contours), [drawing]);
  const before = scene.before;
  const oldPath = useMemo(
    () => (before ? pathOf(before.contours) : ""),
    [before],
  );

  const { ascender, cap_height, x_height, descender } = family.vertical;
  const heights = drawing.contours.flatMap((c) => c.points.map((p) => p.y));
  const top = Math.max(ascender, ...heights) + AROUND;
  const bottom = Math.min(descender, ...heights) - AROUND;
  const boxAt = (advance: number) =>
    `${-AROUND} ${-top} ${advance + 2 * AROUND} ${top - bottom}`;

  // Font units per pixel, so that labels keep their size on screen.
  const [size, setSize] = useState({ width: 400, height: 300 });
  useLayoutEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      if (width && height) setSize({ width, height });
    });
    observer.observe(svg);
    return () => observer.disconnect();
  }, []);
  const px = Math.max(
    (glyph.advance + 2 * AROUND) / size.width,
    (top - bottom) / size.height,
  );
  const edge = glyph.advance / 2 - (size.width / 2) * px;

  /** Leave everything as React drew it. */
  const settle = useEffectEvent(() => {
    svgRef.current?.setAttribute("viewBox", boxAt(glyph.advance));
    inkRef.current?.setAttribute("d", d);
    inkRef.current?.removeAttribute("clip-path");
    traceRef.current?.setAttribute("visibility", "hidden");
  });

  /** What to draw at each moment of the change, or null when there is none. */
  const changing = useEffectEvent((): ((x: number) => void) | null => {
    const svg = svgRef.current;
    const ink = inkRef.current;
    const wipe = wipeRef.current;
    if (before === undefined || calm() || !svg || !ink || !wipe) return null;
    const pairs = before && matched(before, drawing);
    if (before && pairs)
      return (x) => {
        const t = ease(x);
        svg.setAttribute(
          "viewBox",
          boxAt(mix(before.advance, glyph.advance, t)),
        );
        ink.setAttribute("d", pathOf(between(pairs, drawing.contours, t)));
      };

    const across = drawing.contours.flatMap((c) => c.points.map((p) => p.x));
    const left = Math.min(0, ...across) - 10;
    const width = Math.max(glyph.advance, ...across) + 10 - left;
    wipe.setAttribute("x", String(left));
    ink.setAttribute("clip-path", "url(#stage-wipe)");
    if (before)
      return (x) => wipe.setAttribute("width", String(width * ease(x)));

    // A new letter is traced first, then the ink follows.
    const traces = traceRef.current?.querySelectorAll("path") ?? [];
    traceRef.current?.setAttribute("visibility", "visible");
    return (x) => {
      wipe.setAttribute("width", String(width * share(x, 0.45, 1)));
      for (const trace of traces)
        trace.style.strokeDashoffset = String(1 - ease(share(x, 0, 0.75)));
    };
  });

  // Each scene plays once.
  const { key, ms } = scene;
  useLayoutEffect(() => {
    settle();
    const draw = changing();
    if (!draw) return;
    const started = performance.now();
    let frame = 0;
    const next = (now: number) => {
      const x = Math.max(0, (now - started) / ms);
      if (x >= 1) return settle();
      draw(x);
      frame = requestAnimationFrame(next);
    };
    draw(0);
    frame = requestAnimationFrame(next);
    return () => cancelAnimationFrame(frame);
  }, [key, ms]);

  const guides: Array<[label: string, y: number]> = [
    ["Cap", cap_height],
    ["x", x_height],
    ["Base", 0],
  ];
  const moved = before && before.advance !== glyph.advance;
  const redrawn = oldPath !== "" && oldPath !== d;

  return (
    <section className="live-stage" aria-label="Current letter">
      <div className="live-caption">
        <strong>{name}</strong>
        <span>{unicodeOf(glyph)}</span>
        {(redrawn || moved) && (
          <span className="live-before" key={scene.key}>
            Before this save
          </span>
        )}
      </div>
      <svg
        ref={svgRef}
        className="live-letter"
        role="img"
        aria-label={`Drawing of ${name}`}
        viewBox={boxAt(glyph.advance)}
      >
        <clipPath id="stage-wipe">
          <rect ref={wipeRef} y={-top} height={top - bottom} />
        </clipPath>
        {guides.map(([label, y]) => (
          <g key={label} aria-hidden="true">
            <line
              className={y === 0 ? "live-guide live-base" : "live-guide"}
              x1={edge - size.width * px}
              x2={edge + 2 * size.width * px}
              y1={-y}
              y2={-y}
            />
            <text x={edge + 12 * px} y={-y - 5 * px} fontSize={11 * px}>
              {label}
            </text>
          </g>
        ))}
        {[0, glyph.advance].map((x, i) => (
          <line
            key={i}
            className="live-guide"
            x1={x}
            x2={x}
            y1={-top + AROUND}
            y2={-bottom - AROUND}
          />
        ))}
        <path ref={inkRef} className="live-ink" d={d} />
        <g ref={traceRef} visibility="hidden">
          {before === null &&
            drawing.contours.map((contour) => (
              <path
                key={contour.id}
                className="live-trace"
                pathLength={1}
                d={contourPathData(contour)}
              />
            ))}
        </g>
        <g className="live-old" key={scene.key}>
          {redrawn && <path d={oldPath} />}
          {moved && (
            <line
              x1={before.advance}
              x2={before.advance}
              y1={-top + AROUND}
              y2={-bottom - AROUND}
            />
          )}
        </g>
      </svg>
      {!d && <p className="live-undrawn">Not drawn yet</p>}
    </section>
  );
}
