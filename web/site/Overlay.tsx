import { useEffect, useRef } from "react";
import { calm } from "./calm";
import { BEFORE_AND_AFTER, type PackedGlyph } from "./story";

// Two revisions of one word over each other, from the recorded session: the
// first as imported, the last in Black. The edge shows which one is filled.

const WORD = [..."Rags"];
const MARGIN = 150;
const TOP = 742 + 96;
const BOTTOM = 236;
const SWEEP_MS = 5200;
const SWING = 0.44;
const TURN = Math.PI * 2;

function outline([, , , contours]: PackedGlyph, dx: number): string {
  return contours
    .map(([, points]) => {
      const at = (x: number, y: number) =>
        `${Math.round((x + dx) * 10) / 10} ${-y}`;
      let d = `M${at(points[0][0], points[0][1])}`;
      points.forEach((a, i) => {
        const b = points[(i + 1) % points.length];
        const [x, y] = b;
        const out = a.length === 7 && a[5] !== null && a[6] !== null;
        const into = b.length === 7 && b[3] !== null && b[4] !== null;
        if (!out && !into) {
          d += `L${at(x, y)}`;
          return;
        }
        const c1 = out ? at(a[5] as number, a[6] as number) : at(a[0], a[1]);
        const c2 = into ? at(b[3] as number, b[4] as number) : at(x, y);
        d += `C${c1} ${c2} ${at(x, y)}`;
      });
      return `${d}Z`;
    })
    .join("");
}

function middle([, , , contours]: PackedGlyph): number {
  const xs = contours.flatMap(([, points]) => points.map(([x]) => x));
  return (Math.min(...xs) + Math.max(...xs)) / 2;
}

function word() {
  const { base_glyphs, saves } = BEFORE_AND_AFTER;
  const first = new Map(base_glyphs.map((g) => [g[1], g]));
  const last = new Map(
    saves.flatMap(({ changed }) => changed).map((g) => [g[1], g]),
  );
  let x = 0;
  let before = "";
  let after = "";
  const cells = [0];
  for (const char of WORD) {
    const a = first.get(char);
    const b = last.get(char);
    if (!a || !b) continue;
    after += outline(b, x);
    before += outline(a, x + middle(b) - middle(a));
    x += b[2];
    cells.push(x);
  }
  return { before, after, cells, width: x };
}

const { before, after, cells, width } = word();
const { saves } = BEFORE_AND_AFTER;
const OLD = `r${saves[0].revision}`;
const NOW = `r${saves.at(-1)?.revision}`;

/** Put the edge at a share of the width, and fill each side with its revision. */
function show(root: HTMLElement | null, share: number) {
  if (!root) return;
  const x = share * (width + 2 * MARGIN);
  root.style.setProperty("--edge-at", `${share * 100}%`);
  root.querySelector("#after-side rect")?.setAttribute("width", `${x}`);
  root.querySelector("#before-side rect")?.setAttribute("x", `${x - MARGIN}`);
  const input = root.querySelector("input");
  if (input) input.value = `${share * 100}`;
}

export function Overlay({ playing }: { playing: boolean }) {
  const rootRef = useRef<HTMLDivElement | null>(null);
  const held = useRef(false);
  const ms = useRef(0);

  useEffect(() => show(rootRef.current, 0.5), []);

  useEffect(() => {
    const root = rootRef.current;
    if (!root || !playing || calm()) return;
    let frame = 0;
    let last = 0;
    const next = (time: number) => {
      if (!held.current) {
        ms.current += Math.min(100, Math.max(0, time - last));
        show(root, 0.5 + SWING * Math.sin((ms.current / SWEEP_MS) * TURN));
      }
      last = time;
      frame = requestAnimationFrame(next);
    };
    const observer = new IntersectionObserver(([entry]) => {
      cancelAnimationFrame(frame);
      if (!entry.isIntersecting) return;
      last = performance.now();
      frame = requestAnimationFrame(next);
    });
    observer.observe(root);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [playing]);

  /** Let go, and the edge goes on from where it is. */
  const release = () => {
    const at = Number(rootRef.current?.querySelector("input")?.value) / 100;
    const swing = Math.min(1, Math.max(-1, (at - 0.5) / SWING));
    ms.current = (Math.asin(swing) / TURN) * SWEEP_MS;
    held.current = false;
  };

  const box = `${-MARGIN} ${-TOP} ${width + 2 * MARGIN} ${TOP + BOTTOM}`;
  return (
    <div
      className="overlay"
      ref={rootRef}
      onPointerMove={(e) => {
        const box = e.currentTarget.getBoundingClientRect();
        const share = (e.clientX - box.left) / box.width;
        held.current = true;
        show(e.currentTarget, Math.min(1, Math.max(0, share)));
      }}
      onPointerLeave={release}
    >
      <svg viewBox={box} role="img" aria-label="The word Rags in two revisions">
        <defs>
          <clipPath id="after-side">
            <rect x={-MARGIN} y={-TOP} width="0" height={TOP + BOTTOM} />
          </clipPath>
          <clipPath id="before-side">
            <rect
              x="0"
              y={-TOP}
              width={width + 3 * MARGIN}
              height={TOP + BOTTOM}
            />
          </clipPath>
        </defs>
        <g className="overlay-rules">
          {cells.map((x) => (
            <path key={x} d={`M${x} ${-TOP}V${BOTTOM}`} />
          ))}
          <path d={`M${-MARGIN} -530H${width + MARGIN}`} />
          <path
            className="overlay-base"
            d={`M${-MARGIN} 0H${width + MARGIN}`}
          />
        </g>
        <g clipPath="url(#after-side)">
          <path d={after} fillRule="evenodd" />
          <path className="overlay-line" d={before} />
        </g>
        <g clipPath="url(#before-side)">
          <path d={before} fillRule="evenodd" />
          <path className="overlay-line" d={after} />
        </g>
      </svg>
      <div className="overlay-edge" aria-hidden="true">
        <b>{NOW}</b>
        <i />
        <b>{OLD}</b>
      </div>
      <input
        type="range"
        min="0"
        max="100"
        step="1"
        defaultValue="50"
        aria-label={`Show more of ${NOW} or ${OLD}`}
        onFocus={() => {
          held.current = true;
        }}
        onBlur={release}
        onInput={(e) =>
          show(rootRef.current, Number(e.currentTarget.value) / 100)
        }
      />
    </div>
  );
}
