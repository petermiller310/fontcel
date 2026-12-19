import source from "./masters.json";

// The logo is a small variable typeface. Every letter has the same points in
// each of its masters, so we can interpolate width and weight.

export type Letter = keyof typeof source.glyphs;
type PointType = "line" | "off" | "curve";
type MasterPoint = [x: number, y: number, type: PointType];

interface Drawing {
  width: number;
  lsb: number;
  rsb: number;
  contours: MasterPoint[][];
}

interface CompactGlyph {
  t: string[];
  m: Record<string, [width: number, lsb: number, rsb: number, ...number[][]]>;
}

const TYPE_MAP: Record<string, PointType> = {
  l: "line",
  o: "off",
  c: "curve",
};

function expandGlyphs(
  raw: Record<string, unknown>,
): Record<Letter, { masters: Record<string, Drawing> }> {
  const out: Record<string, { masters: Record<string, Drawing> }> = {};
  for (const [letter, value] of Object.entries(raw)) {
    const entry = value as { masters: Record<string, Drawing> } | CompactGlyph;
    if ("masters" in entry) {
      out[letter] = entry;
      continue;
    }
    const types = entry.t.map((code) =>
      [...code].map((ch) => TYPE_MAP[ch] ?? "line"),
    );
    const masters: Record<string, Drawing> = {};
    for (const [name, packed] of Object.entries(entry.m)) {
      const [width, lsb, rsb, ...flatContours] = packed;
      const contours: MasterPoint[][] = flatContours.map((coords, ci) => {
        const pts: MasterPoint[] = [];
        const cTypes = types[ci];
        for (let i = 0; i < cTypes.length; i += 1) {
          pts.push([coords[i * 2], coords[i * 2 + 1], cTypes[i]]);
        }
        return pts;
      });
      masters[name] = { width, lsb, rsb, contours };
    }
    out[letter] = { masters };
  }
  return out as Record<Letter, { masters: Record<string, Drawing> }>;
}

export interface Instance {
  letter: Letter;
  contours: MasterPoint[][];
  width: number;
  lsb: number;
  rsb: number;
}

const WIDTHS = ["Narrow", "Medium", "Wide"];
const WEIGHTS = ["Hairline", "Black"];

export const BLACK = 1000;
export const WIDTH_MEDIUM = 500;
export const CAP = 1000;

const glyphs = expandGlyphs(
  source.glyphs as unknown as Record<string, unknown>,
);

/** One letter at any setting: width and weight 0–1000. */
export function instance(letter: Letter, wdth: number, wght: number): Instance {
  const { masters } = glyphs[letter];
  const side = wdth >= WIDTH_MEDIUM ? 1 : 0;
  const across = wdth / WIDTH_MEDIUM - side;
  const heavy = wght / BLACK;
  const parts: Array<[Drawing, number]> = [];
  for (const b of [0, 1]) {
    for (const w of [0, 1]) {
      const share = (b ? heavy : 1 - heavy) * (w ? across : 1 - across);
      if (share) parts.push([masters[WIDTHS[side + w] + WEIGHTS[b]], share]);
    }
  }
  const blend = (read: (drawing: Drawing) => number) =>
    parts.reduce((sum, [drawing, share]) => sum + read(drawing) * share, 0);
  return {
    letter,
    width: blend((d) => d.width),
    lsb: blend((d) => d.lsb),
    rsb: blend((d) => d.rsb),
    contours: parts[0][0].contours.map((contour, c) =>
      contour.map(([, , type], p) => [
        blend((d) => d.contours[c][p][0]),
        blend((d) => d.contours[c][p][1]),
        type,
      ]),
    ),
  };
}

/** The width setting at which a letter is exactly `width` units wide. */
export function widthSetting(letter: Letter, width: number, wght: number) {
  const [narrow, medium, wide] = WIDTHS.map((name) => {
    const at = (weight: string) => glyphs[letter].masters[name + weight].width;
    return at("Hairline") + ((at("Black") - at("Hairline")) * wght) / BLACK;
  });
  return width < medium
    ? (WIDTH_MEDIUM * (width - narrow)) / (medium - narrow)
    : WIDTH_MEDIUM * (1 + (width - medium) / (wide - medium));
}

/** SVG path data with the baseline at cap height. */
export function outline(shape: Instance, x: number): string {
  const round = (value: number) => Math.round(value * 100) / 100;
  const at = ([px, py]: MasterPoint) => `${round(x + px)} ${round(CAP - py)}`;
  return shape.contours
    .map((contour) => {
      let d = `M${at(contour[0])}`;
      for (let i = 1; i < contour.length; i += 1) {
        if (contour[i][2] === "off") {
          d += `C${at(contour[i])} ${at(contour[i + 1])} ${at(contour[i + 2])}`;
          i += 2;
        } else d += `L${at(contour[i])}`;
      }
      return `${d}Z`;
    })
    .join("");
}
