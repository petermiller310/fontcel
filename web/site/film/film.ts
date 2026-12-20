import data from "./film.json";

// "Fontcel walks in", drawn from the same points and handles as the Rive film.
// Everything is in font units with y pointing down and the baseline at 0.

export interface Theme {
  paper: string;
  ink: string;
  signal: string;
}

interface PackedLetter {
  contours: number[];
  corners: number[];
  track: string;
}
interface PackedActor extends PackedLetter {
  handles: Array<Array<[from: number, until: number, leg: number]>>;
  see: number;
  ink: number;
}
interface PackedWalker extends PackedLetter {
  legs: number[];
}

const WORD = [..."Fontcel"];
/** Front to back: the l passes in front of the F. */
const BACK_TO_FRONT = [..."Fontcel"];
const { fps: FPS, step: STEP } = data;

const FILM = data.film;
const CAST = FILM.cast as unknown as Record<string, PackedActor>;
const MARCH = data.march;
const WALKERS = MARCH.cast as unknown as Record<string, PackedWalker>;

/** Sizes on the film's own 1920-wide stage. */
const STAGE = 1920;
const LINE = 5.5;
const ARM = 3.6;
const SQUARE = [16.5, 4.5] as const;
const SQUARE_USED = [18.5, 6.5] as const;
const DOT = [15.5, 4.5] as const;

export const FILM_SECONDS = FILM.seconds;
export const MARCH_SECONDS = MARCH.seconds;
/**
 * How fast the film runs at each moment of it. The l is quickest to get up and
 * catch up, and the finished word keeps the time it needs to be read.
 */
const PACE: Key[] = [
  [0, 1.45],
  [5.3, 1.45],
  [5.7, 1.95],
  [7.5, 1.75],
  [7.9, 1.1],
  [9.3, 1.1],
  [9.6, 1.45],
];
export const filmPace = (t: number) => keyed(t, PACE);
/** The word is finished and filled. */
export const FILM_STILL = 9;
export const STARTLE_SECONDS = 1.1;
export const FILL_SECONDS = 2.6;

const clamp = (u: number) => Math.min(1, Math.max(0, u));
const easeIn = (u: number) => clamp(u) ** 3;
const easeIn2 = (u: number) => clamp(u) ** 2;
const easeOut = (u: number) => 1 - (1 - clamp(u)) ** 3;
const easeBoth = (u: number) => clamp(u) ** 2 * (3 - 2 * clamp(u));
const over = (u: number) =>
  1 + 4.2 * (clamp(u) - 1) ** 3 + 3.2 * (clamp(u) - 1) ** 2;

type Ease = (u: number) => number;
type Key = [time: number, value: number, ease?: Ease];

function keyed(t: number, keys: Key[]): number {
  if (t <= keys[0][0]) return keys[0][1];
  for (let i = 1; i < keys.length; i += 1) {
    const [end, to] = keys[i];
    if (t < end) {
      const [start, from, ease = easeBoth] = keys[i - 1];
      return from + (to - from) * ease((t - start) / (end - start));
    }
  }
  return keys[keys.length - 1][1];
}

/** Six numbers per point and frame: x, y, and both handles relative to it. */
type Track = Float32Array;

function unpack(packed: string, points: number): Track {
  const bytes = Uint8Array.from(atob(packed), (c) => c.charCodeAt(0));
  let at = 0;
  const read = () => {
    let value = 0;
    let shift = 0;
    for (;;) {
      const byte = bytes[at];
      at += 1;
      value += (byte & 127) * 2 ** shift;
      if (byte < 128) return value;
      shift += 7;
    }
  };
  const values: number[] = [];
  while (at < bytes.length) {
    const n = read();
    if (n === 0) for (let run = read(); run > 0; run -= 1) values.push(0);
    else values.push(n % 2 ? -(n + 1) / 2 : n / 2);
  }
  const width = points * 6;
  const frames = values.length / width;
  const track = new Float32Array(values.length);
  for (let k = 0; k < width; k += 1) {
    let a = 0;
    let b = 0;
    for (let f = 0; f < frames; f += 1) {
      const value = values[k * frames + f] + 2 * a - b;
      b = a;
      a = value;
      track[f * width + k] = value * STEP;
    }
  }
  return track;
}

const tracks = new Map<PackedLetter, Track>();
function trackOf(letter: PackedLetter): Track {
  let track = tracks.get(letter);
  if (!track) {
    track = unpack(letter.track, letter.corners.length);
    tracks.set(letter, track);
  }
  return track;
}

const pose = new Float32Array(16 * 6);

/** One letter between two frames, written to `pose`. */
function take(letter: PackedLetter, frame: number, loops: boolean) {
  const track = trackOf(letter);
  const width = letter.corners.length * 6;
  const frames = track.length / width;
  const first = Math.min(Math.floor(frame), frames - 1);
  const next = loops ? (first + 1) % frames : Math.min(first + 1, frames - 1);
  const share = frame - first;
  for (let k = 0; k < width; k += 1) {
    const a = track[first * width + k];
    pose[k] = a + (track[next * width + k] - a) * share;
  }
}

interface Look {
  theme: Theme;
  /** Pixels per font unit, and where the world's origin is. */
  scale: number;
  x: number;
  y: number;
  /** Size of the marks, in pixels per stage pixel. */
  unit: number;
  line: number;
  lineColor: string;
  fill: string;
  /** The fill covers the letter between these two heights in pixels. */
  ink: [top: number, bottom: number] | null;
  squares: number;
  /** How far the handles of a point are out, and whether it stands on them. */
  reach: (point: number) => { arm: number; dot: number; used: boolean };
  marks: boolean;
}

function drawLetter(
  ctx: CanvasRenderingContext2D,
  letter: PackedLetter,
  look: Look,
) {
  const { theme, scale, unit } = look;
  const X = (k: number) => look.x + pose[k] * scale;
  const Y = (k: number) => look.y + pose[k + 1] * scale;
  const path = new Path2D();
  let start = 0;
  for (const count of letter.contours) {
    path.moveTo(X(start * 6), Y(start * 6));
    for (let i = 0; i < count; i += 1) {
      const a = (start + i) * 6;
      const b = (start + ((i + 1) % count)) * 6;
      path.bezierCurveTo(
        X(a) + pose[a + 4] * scale,
        Y(a) + pose[a + 5] * scale,
        X(b) + pose[b + 2] * scale,
        Y(b) + pose[b + 3] * scale,
        X(b),
        Y(b),
      );
    }
    path.closePath();
    start += count;
  }
  ctx.fillStyle = theme.paper;
  ctx.fill(path, "evenodd");
  if (look.ink) {
    const [top, bottom] = look.ink;
    ctx.save();
    ctx.clip(path, "evenodd");
    ctx.fillStyle = look.fill;
    ctx.fillRect(0, top, ctx.canvas.width, bottom - top);
    ctx.restore();
  }

  const points = letter.corners.length;
  const arms = (used: boolean, width: number, color: string) => {
    ctx.beginPath();
    for (let p = 0; p < points; p += 1) {
      const r = look.reach(p);
      if (r.arm <= 0 || (used && !r.used)) continue;
      const k = p * 6;
      for (const h of [2, 4]) {
        if (Math.hypot(pose[k + h], pose[k + h + 1]) * scale < 1) continue;
        ctx.moveTo(X(k), Y(k));
        ctx.lineTo(
          X(k) + pose[k + h] * scale * r.arm,
          Y(k) + pose[k + h + 1] * scale * r.arm,
        );
      }
    }
    ctx.lineWidth = width;
    ctx.strokeStyle = color;
    ctx.stroke();
  };
  if (look.marks) {
    arms(false, (ARM + 5) * unit, theme.paper);
    arms(false, ARM * unit, theme.ink);
  }
  if (look.line > 0) {
    ctx.lineWidth = look.line * unit;
    ctx.lineJoin = "round";
    ctx.strokeStyle = look.lineColor;
    ctx.stroke(path);
  }
  if (!look.marks) return;
  arms(true, (ARM + 1) * unit, theme.signal);
  ctx.lineJoin = "miter";
  for (const used of [false, true]) {
    for (let p = 0; p < points; p += 1) {
      const r = look.reach(p);
      if (r.used !== used) continue;
      const k = p * 6;
      ctx.fillStyle = theme.paper;
      ctx.strokeStyle = used ? theme.signal : theme.ink;
      const [size, weight] = used ? SQUARE_USED : SQUARE;
      const side = size * unit * look.squares;
      if (side > 0.5) {
        ctx.lineWidth = weight * unit * look.squares;
        ctx.beginPath();
        ctx.rect(X(k) - side / 2, Y(k) - side / 2, side, side);
        ctx.fill();
        ctx.stroke();
      }
      if (r.dot <= 0.02) continue;
      ctx.lineWidth = DOT[1] * unit * r.dot;
      for (const h of [2, 4]) {
        if (Math.hypot(pose[k + h], pose[k + h + 1]) * scale < 1) continue;
        ctx.beginPath();
        ctx.arc(
          X(k) + pose[k + h] * scale,
          Y(k) + pose[k + h + 1] * scale,
          (DOT[0] / 2) * unit * r.dot,
          0,
          Math.PI * 2,
        );
        ctx.fill();
        ctx.stroke();
      }
    }
  }
}

/** Marks keep a readable size when the stage is small. */
const unitFor = (k: number, ratio: number) => Math.max(k, 0.4 * ratio);

function clear(ctx: CanvasRenderingContext2D, theme: Theme) {
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = theme.paper;
  ctx.fillRect(0, 0, ctx.canvas.width, ctx.canvas.height);
}

/** Where the baseline sits in the picture, whatever shape that has. */
const FILM_BASE = 0.875;
/** The ground below it has room for the pause button, also on a phone. */
const FILM_GROUND = 47;
const CELLS_OUT = CAST.l.ink + 0.2;

/**
 * The film at `t` seconds. `startled` is the time since a click, which makes
 * the letters jump.
 */
export function drawFilm(
  ctx: CanvasRenderingContext2D,
  t: number,
  ratio: number,
  theme: Theme,
  startled = -1,
) {
  const { width, height } = ctx.canvas;
  const k = width / STAGE;
  const unit = unitFor(k, ratio);
  const frame = clamp(t / FILM.seconds) * (FILM.camera[0].length - 1);
  const first = Math.min(Math.floor(frame), FILM.camera[0].length - 2);
  const [scale, ox, base] = FILM.camera.map(
    (v) => v[first] + (v[first + 1] - v[first]) * (frame - first),
  );
  const s = scale * k;
  const x = ox * k;
  const ground = Math.min(height * FILM_BASE, height - FILM_GROUND * ratio);
  const y = ground + (base - 800) * k;
  clear(ctx, theme);

  // The empty cells wait for their letters, and go when the word is finished.
  ctx.fillStyle = theme.ink;
  const hair = Math.max(ratio, 2 * k);
  const floor = height;
  FILM.slots.forEach((slot, i) => {
    const gone = easeIn((t - CELLS_OUT - 0.03 * i) / 0.3);
    const tall = height * (1 - gone);
    ctx.fillRect(x + slot * s - hair / 2, floor - tall, hair, tall);
    const back = easeOut((t - FILM.next - 0.3 - 0.05 * i) / 0.48);
    if (back > 0)
      ctx.fillRect(
        x + (slot + FILM.period) * s - hair / 2,
        floor - height * back,
        hair,
        height * back,
      );
  });
  const reach =
    t < FILM.next
      ? 1 - easeIn((t - CELLS_OUT) / 0.4)
      : easeOut((t - FILM.next - 0.4) / 0.7);
  const xHeight = y - 530 * s;
  ctx.fillRect(0, xHeight - hair / 2, width * reach, hair);
  ctx.fillRect(0, y - 2.25 * unit, width, 4.5 * unit);
  const size = Math.max(11 * ratio, 24 * k);
  ctx.font = `600 ${size}px "Libre Franklin", sans-serif`;
  ctx.textBaseline = "top";
  if (reach > 0.2) ctx.fillText("x", 22 * k, xHeight + 9 * k);
  ctx.fillText("Base", 22 * k, y + Math.max(11 * k, 6 * ratio));

  // The F of the next line: the same still capital, one period further on.
  if (t >= FILM.next) {
    take(CAST.F, 0, false);
    drawLetter(ctx, CAST.F, {
      theme,
      scale: s,
      x: x + FILM.period * s,
      y,
      unit,
      line: LINE,
      lineColor: theme.ink,
      fill: theme.ink,
      ink: null,
      squares: 1,
      reach: () => ({ arm: 0, dot: 0, used: false }),
      marks: true,
    });
  }

  for (const char of BACK_TO_FRONT) {
    const actor = CAST[char];
    // The o sets off for the next round while the last word scrolls away.
    const again = char === "o" && t > FILM.seconds + FILM.seam;
    const own = again ? t - FILM.seconds : t;
    if (own < actor.see) continue;
    take(actor, frame, false);
    const inked = again ? -1 : own - actor.ink;
    const index = WORD.indexOf(char);
    const color = char === "t" ? theme.signal : theme.ink;

    let hop = 0;
    let flash: [number, number] | null = null;
    let bristle = 1;
    const jump = startled - 0.035 * index;
    if (startled >= 0 && jump > 0) {
      const high = -70 - 12 * (index % 3);
      hop = keyed(jump, [
        [0, 0],
        [0.03, 6, easeOut],
        [0.22, high, easeIn],
        [0.4, 0, easeOut],
        [0.5, high * 0.2, easeIn],
        [0.6, 0],
      ]);
      bristle = keyed(jump, [
        [0.03, 1],
        [0.08, 1.4, easeOut],
        [0.4, 1.2],
        [0.75, 1],
      ]);
      if (jump > 0.04 && jump < 0.74)
        flash = [height * easeIn((jump - 0.34) / 0.4), height];
    }
    const risen =
      inked < 0
        ? null
        : ([y + 20 * k - easeBoth(inked / FILM.inkUp) * 850 * s, height] as [
            number,
            number,
          ]);
    const squares = inked < 0 ? 1 : 1 - easeIn2((inked - 0.16) / 0.18);
    drawLetter(ctx, actor, {
      theme,
      scale: s,
      x,
      y: y + hop * k,
      unit,
      line: inked < 0.3 ? LINE : LINE * (1 - clamp((inked - 0.3) / 0.22)),
      lineColor: inked > 0.12 ? color : theme.ink,
      fill: flash && !risen ? theme.ink : color,
      ink: risen ?? flash,
      squares: squares * bristle,
      marks: inked < 0.36,
      reach: (point) => {
        let arm = 0;
        let dot = 0;
        let leg = false;
        for (const [from, until, isLeg] of actor.handles[point]) {
          arm = Math.max(
            arm,
            Math.min(
              easeOut((own - from) / 0.12),
              1 - easeIn((own - until) / 0.12),
            ),
          );
          dot = Math.max(
            dot,
            own < from + 0.06
              ? 0
              : Math.min(
                  over((own - from - 0.06) / 0.2),
                  1 - easeIn((own - until + 0.06) / 0.1),
                ),
          );
          leg ||= isLeg === 1;
        }
        return { arm, dot, used: leg && arm > 0.5 };
      },
    });
  }
}

const MARCH_BASE = 0.84;

/** The finished word, walking on the spot. `filled` is the time since a click. */
export function drawMarch(
  ctx: CanvasRenderingContext2D,
  t: number,
  ratio: number,
  theme: Theme,
  filled = -1,
) {
  const { width, height } = ctx.canvas;
  const k = width / STAGE;
  const unit = unitFor(k, ratio);
  const s = MARCH.scale * k;
  const y = height * MARCH_BASE;
  clear(ctx, theme);
  ctx.fillStyle = theme.ink;
  const step = (MARCH.tick * s) / 2;
  const shift = (t % MARCH.seconds) * MARCH.speed * s;
  for (let i = -2; i * step - shift < width + step; i += 1) {
    const left = i * step - shift;
    ctx.fillRect(left, y, 3 * unit, (i % 2 ? 18 : 34) * unit);
  }
  ctx.fillRect(0, y - 2.25 * unit, width, 4.5 * unit);
  const frame = (t % MARCH.seconds) * FPS;
  for (const char of BACK_TO_FRONT) {
    const walker = WALKERS[char];
    take(walker, frame, true);
    const own = filled - 0.04 * WORD.indexOf(char);
    let level = 0;
    if (filled >= 0)
      level = keyed(own, [
        [0.02, 0],
        [0.34, 1],
        [1.75, 1, easeIn],
        [2.15, 0],
      ]);
    drawLetter(ctx, walker, {
      theme,
      scale: s,
      x: width / 2,
      y,
      unit,
      line: LINE,
      lineColor: theme.ink,
      fill: char === "t" ? theme.signal : theme.ink,
      ink: level > 0 ? [y + 30 * k - level * 600 * k, height] : null,
      squares: 1,
      marks: true,
      reach: (point) => {
        const leg = walker.legs[point] === 1;
        return { arm: leg ? 1 : 0, dot: leg ? 1 : 0, used: leg };
      },
    });
  }
}
