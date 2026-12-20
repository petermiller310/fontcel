import { useEffect, useRef } from "react";
import { calm } from "./calm";
import {
  drawFilm,
  drawMarch,
  FILL_SECONDS,
  FILM_SECONDS,
  FILM_STILL,
  filmPace,
  MARCH_SECONDS,
  STARTLE_SECONDS,
  type Theme,
} from "./film/film";

const PAPER: Theme = { paper: "#fff", ink: "#000", signal: "#f04" };
const NIGHT: Theme = { paper: "#000", ink: "#fff", signal: "#f04" };

const REELS = {
  film: {
    draw: drawFilm,
    theme: PAPER,
    seconds: FILM_SECONDS,
    pace: filmPace,
    still: FILM_STILL,
    reaction: STARTLE_SECONDS,
    label:
      "The letters of Fontcel walk in on their own Bézier handles and spell the word. Press to make them jump.",
  },
  march: {
    draw: drawMarch,
    theme: NIGHT,
    seconds: MARCH_SECONDS,
    pace: () => 1,
    still: 0,
    reaction: FILL_SECONDS,
    label:
      "The word Fontcel walks on the spot on its Bézier handles. Press to fill the letters.",
  },
} as const;

interface FilmProps {
  reel: keyof typeof REELS;
  playing: boolean;
}

/** One of the two films, running while it is on screen. */
export function Film({ reel, playing }: FilmProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const clock = useRef({ t: -1, pressed: -1 });
  const wake = useRef(() => {});
  const { draw, theme, seconds, pace, still, reaction, label } = REELS[reel];

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d", { alpha: false });
    if (!canvas || !ctx) return;
    const now = clock.current;
    if (now.t < 0) now.t = calm() ? still : 0;
    const runs = playing && !calm();
    let onScreen = false;
    let frame = 0;
    let last = 0;

    const paint = () => {
      const ratio = Math.min(2, devicePixelRatio || 1);
      draw(ctx, now.t, ratio, theme, now.pressed);
    };
    const next = (time: number) => {
      // A frame can be stamped a moment before the click that asked for it.
      const step = Math.min(0.1, Math.max(0, time - last) / 1000);
      last = time;
      if (runs) now.t = (now.t + step * pace(now.t)) % seconds;
      if (now.pressed >= 0) {
        now.pressed += step;
        if (now.pressed > reaction + 0.4) now.pressed = -1;
      }
      paint();
      frame =
        onScreen && (runs || now.pressed >= 0)
          ? requestAnimationFrame(next)
          : 0;
    };
    wake.current = () => {
      if (frame || !onScreen) return;
      last = performance.now();
      frame = requestAnimationFrame(next);
    };

    const fit = new ResizeObserver(() => {
      const ratio = Math.min(2, devicePixelRatio || 1);
      canvas.width = Math.round(canvas.clientWidth * ratio);
      canvas.height = Math.round(canvas.clientHeight * ratio);
      paint();
    });
    fit.observe(canvas);
    const seen = new IntersectionObserver(([entry]) => {
      onScreen = entry.isIntersecting;
      if (onScreen) wake.current();
    });
    seen.observe(canvas);
    void document.fonts?.ready.then(paint);
    return () => {
      cancelAnimationFrame(frame);
      fit.disconnect();
      seen.disconnect();
    };
  }, [draw, theme, seconds, pace, still, reaction, playing]);

  return (
    <button
      type="button"
      className={`reel reel-${reel}`}
      aria-label={label}
      onClick={() => {
        clock.current.pressed = 0;
        wake.current();
      }}
    >
      <canvas ref={canvasRef} />
    </button>
  );
}
