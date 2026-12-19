import { useEffect, useMemo, useRef, type PointerEvent } from "react";
import { CAP } from "./axis";
import { DISPLAY, letterPaths, pose, WORD, type Place } from "./identity";

const BLOW_MS = 260;
const HOLD_MS = 620;
const REST_MS = 1500;
/** Wait this long before moving, so a quick load shows a still logo. */
const PATIENCE_MS = 500;

// Who takes the wall and who pays for it. The word is the state where this stops.
const ROUNDS = (["lF", "ol", "eo", "ne", "cn", "tc", "Ft"] as const).map(
  ([wall, hair]) => [WORD.indexOf(wall as never), WORD.indexOf(hair as never)],
);

/** Nearly everything at once, a little too far, and back. */
function blow(x: number): number {
  if (x >= 1) return 1;
  if (x < 0.42) {
    const u = x / 0.42;
    return 1.04 * (u * u * (3 - 2 * u) * 0.35 + (1 - (1 - u) ** 3) * 0.65);
  }
  const u = (x - 0.42) / 0.58;
  return 1 + 0.04 * Math.cos(u * Math.PI * 1.5) * (1 - u) ** 1.6;
}

const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

interface WordmarkProps {
  /** Cap height in pixels. Below 72 the word is redrawn to land on the grid. */
  height: number;
  /** Keep handing the wall from letter to letter. */
  working?: boolean;
  /** Give the wall to the letter under the pointer. */
  reactive?: boolean;
  /** Scale to the width of the container instead of using a fixed size. */
  fluid?: boolean;
}

export function Wordmark({
  height,
  working = false,
  reactive = false,
  fluid = false,
}: WordmarkProps) {
  const rest = useMemo(() => pose(height), [height]);
  const paths = useMemo(() => letterPaths(rest.places), [rest]);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const shown = useRef({ places: rest.places, wall: rest.wall });
  const frame = useRef(0);

  const strike = useMemo(() => {
    return (wall: number, hair: number) => {
      const from = shown.current.places;
      const to = pose(height, wall, hair);
      const started = performance.now();
      shown.current.wall = wall;
      cancelAnimationFrame(frame.current);
      const draw = (now: number) => {
        const x = calm() ? 1 : (now - started) / BLOW_MS;
        const t = blow(Math.max(0, x));
        const weigh = Math.min(1, t);
        const places: Place[] = from.map((a, i) => {
          const b = to.places[i];
          return {
            width: a.width + (b.width - a.width) * t,
            wght: a.wght + (b.wght - a.wght) * weigh,
            gap: a.gap + (b.gap - a.gap) * t,
          };
        });
        shown.current.places = places;
        const letters = svgRef.current?.querySelectorAll("path");
        letterPaths(places).forEach((d, i) => {
          letters?.[i].setAttribute("d", d);
          // Color comes last, once the letter is down to a hairline.
          if (x > 0.5 || i !== hair)
            letters?.[i].classList.toggle("hairline-letter", i === hair);
        });
        if (x < 1) frame.current = requestAnimationFrame(draw);
      };
      frame.current = requestAnimationFrame(draw);
    };
  }, [height]);

  useEffect(() => () => cancelAnimationFrame(frame.current), []);

  useEffect(() => {
    if (!working || calm()) return;
    let round = 0;
    let timer = window.setTimeout(function next() {
      const [wall, hair] = ROUNDS[round];
      strike(wall, hair);
      round = (round + 1) % ROUNDS.length;
      timer = window.setTimeout(next, round === 0 ? REST_MS : HOLD_MS);
    }, PATIENCE_MS);
    return () => window.clearTimeout(timer);
  }, [working, strike]);

  function onPointerMove(e: PointerEvent<SVGSVGElement>) {
    if (calm()) return;
    const box = e.currentTarget.getBoundingClientRect();
    const x = ((e.clientX - box.left) / box.width) * rest.measure;
    let end = 0;
    const { places, wall } = shown.current;
    const over = places.findIndex((place) => {
      end += place.width + place.gap;
      return x < end;
    });
    if (over < 0 || over === wall) return;
    strike(over, wall);
  }

  const pixels = (units: number) => (units * height) / CAP;
  return (
    <svg
      ref={svgRef}
      className="wordmark"
      role="img"
      aria-label="Fontcel"
      viewBox={`0 0 ${rest.measure} ${CAP}`}
      width={fluid ? "100%" : pixels(rest.measure)}
      height={fluid ? undefined : height}
      data-cut={height < DISPLAY ? "small" : "display"}
      onPointerMove={reactive ? onPointerMove : undefined}
      onPointerLeave={reactive ? () => strike(rest.wall, rest.hair) : undefined}
    >
      {paths.map((d, i) => (
        <path
          key={WORD[i] + i}
          className={i === rest.hair ? "hairline-letter" : undefined}
          fillRule="evenodd"
          d={d}
        />
      ))}
    </svg>
  );
}
