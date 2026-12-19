import {
  BLACK,
  CAP,
  instance,
  outline,
  widthSetting,
  type Letter,
} from "./axis";

// The fixed decisions of the identity. Everything else is the design space.

export const INK = "#000000";
export const PAPER = "#ffffff";
/** Only ever a hairline: the letter that gave its space away. */
export const SIGNAL = "#ff0044";

export const WORD = [..."Fontcel"] as Letter[];
const F = WORD.indexOf("F");
const T = WORD.indexOf("t");
const L = WORD.indexOf("l");

/** From this height the wordmark is the display drawing, freely scaled. */
export const DISPLAY = 72;

const MEASURE = 3000;
const CLAIMS = [20, 1, 1, 0, 1, 1.4, 0.3];
const HAIRLINE = 110;

/** A letter's place in the word, in units of a 1000-unit cap height. */
export interface Place {
  width: number;
  wght: number;
  /** Space after the letter. */
  gap: number;
}

export interface Pose {
  /** Index of the letter that holds the wall. */
  wall: number;
  /** Index of the letter that paid for it. */
  hair: number;
  measure: number;
  places: Place[];
}

/** Share a fixed measure between the letters by their claims on it. */
function displayPose(wall: number, hair: number): Pose {
  const claims = CLAIMS.map((claim, i) => {
    if (i === wall) return CLAIMS[F];
    if (i === hair) return 0;
    return i === F || i === T ? 1 : claim;
  });
  const weights = WORD.map((_, i) => (i === hair ? HAIRLINE : BLACK));
  const narrow = WORD.map((g, i) => instance(g, 0, weights[i]));
  const widest = WORD.map((g, i) => instance(g, 1000, weights[i]).width);
  const gaps = narrow.map((shape, i) =>
    i < narrow.length - 1 ? shape.rsb + narrow[i + 1].lsb : 0,
  );
  const widths = narrow.map((shape) => shape.width);
  const sum = (values: number[]) => values.reduce((a, b) => a + b, 0);
  let room = MEASURE - sum(gaps) - sum(widths);
  let open = WORD.map((_, i) => i).filter((i) => claims[i] > 0);
  while (room > 1e-6 && open.length) {
    const total = sum(open.map((i) => claims[i]));
    let used = 0;
    for (const i of open) {
      const added = Math.min(widest[i] - widths[i], (room * claims[i]) / total);
      widths[i] += added;
      used += added;
    }
    room -= used;
    open = open.filter((i) => widest[i] - widths[i] > 1e-6);
  }
  return {
    wall,
    hair,
    measure: MEASURE,
    places: widths.map((width, i) => ({
      width,
      wght: weights[i],
      gap: gaps[i],
    })),
  };
}

// The point whose x is the width of the main stem, and the point it starts from.
const STEMS: Partial<Record<Letter, [contour: number, point: number]>> = {
  o: [1, 3],
  e: [1, 0],
  c: [0, 26],
};

function stemWidth(letter: Letter, width: number, wght: number): number {
  const { contours } = instance(
    letter,
    widthSetting(letter, width, wght),
    wght,
  );
  const [contour, point] = STEMS[letter] ?? [0, 1];
  const left = letter === "t" ? contours[0][0][0] : 0;
  return contours[contour][point][0] - left;
}

/** The weight at which a letter of this width has a stem of this width. */
function weightFor(letter: Letter, width: number, stem: number): number {
  let low = 0;
  let high = BLACK;
  for (let i = 0; i < 24; i += 1) {
    const wght = (low + high) / 2;
    if (stemWidth(letter, width, wght) < stem) low = wght;
    else high = wght;
  }
  return (low + high) / 2;
}

/**
 * Below display size the word is drawn again for its height in pixels. Widths,
 * stems and gaps land on whole pixels, the counters stay open, and the hairline
 * is heavy enough to read as a letter.
 */
function smallPose(height: number, wall: number, hair: number): Pose {
  const px = CAP / height;
  const stem = Math.max(2, Math.round(height * 0.13));
  const column = 2 * stem + Math.max(2, Math.round(height * 0.07));
  const hairStem = height < 20 ? 1.5 : 2;
  const hairWidth = Math.round(height * 0.13 + 3);
  const measure = Math.round(height * 1.25) + 4 * column + hairWidth + stem + 6;

  const widths = WORD.map((_, i) => {
    if (i === hair) return i === L ? hairStem : hairWidth;
    return i === L ? stem : column;
  });
  widths[wall] = 0;
  widths[wall] = measure - 6 - widths.reduce((a, b) => a + b, 0);
  const places = WORD.map((letter, i): Place => {
    const width = widths[i] * px;
    const target = (i === hair ? hairStem : stem) * px;
    return {
      width,
      wght: i === wall ? BLACK : weightFor(letter, width, target),
      gap: i < WORD.length - 1 ? px : 0,
    };
  });
  // The stem of t stands inside the letter, so the letter moves to put it on
  // the grid and its neighbors stay where they are.
  const { width, wght } = places[T];
  const inset = instance("t", widthSetting("t", width, wght), wght)
    .contours[0][0][0];
  const shift = Math.round(inset / px) * px - inset;
  places[T - 1].gap += shift;
  places[T].gap -= shift;
  return { wall, hair, measure: measure * px, places };
}

/** The word at rest: F holds the wall and t has paid for it. */
export function pose(height: number, wall = F, hair = T): Pose {
  return height >= DISPLAY
    ? displayPose(wall, hair)
    : smallPose(height, wall, hair);
}

/** Outlines of the seven letters, on a cap height of 1000 units. */
export function letterPaths(places: Place[]): string[] {
  let x = 0;
  return places.map(({ width, wght, gap }, i) => {
    const letter = WORD[i];
    const shape = instance(letter, widthSetting(letter, width, wght), wght);
    const d = outline(shape, x);
    x += width + gap;
    return d;
  });
}

/** Round letters reach this far past the cap height and the baseline. */
export const OVERSHOOT = 8;

/** The app icon has its cut and its stem on a 16-pixel grid. */
export const ICON =
  "M64 448L128 448L128 416C128 360 168 320 224 320L384 320L384 256L128 256L128 224L448 172L448 64L64 64Z";

const svg = (viewBox: string, width: number, height: number, body: string) =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${viewBox}" width="${width}" height="${height}">${body}</svg>\n`;

/** The logo as files, for use outside the editor. */
export function wordmarkFile(height: number, ink = INK, signal = SIGNAL) {
  const { hair, measure, places } = pose(height);
  const body = letterPaths(places)
    .map(
      (d, i) =>
        `<path id="${WORD[i]}" fill="${i === hair ? signal : ink}" fill-rule="evenodd" d="${d}"/>`,
    )
    .join("");
  const bleed = height >= DISPLAY ? OVERSHOOT : 0;
  return svg(
    `0 ${-bleed} ${Math.round(measure * 100) / 100} ${CAP + 2 * bleed}`,
    Math.round((measure * height) / CAP),
    Math.round((height * (CAP + 2 * bleed)) / CAP),
    body,
  );
}

export const iconFile = () =>
  svg(
    "0 0 512 512",
    512,
    512,
    `<path fill="${INK}" d="M0 0H512V512H0Z"/><path fill="${PAPER}" d="${ICON}"/>`,
  );
