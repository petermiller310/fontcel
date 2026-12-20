import type {
  ActivityEntry,
  CritiqueReport,
  StudioSnapshot,
  StudioUnchanged,
} from "../bridge";
import type {
  Contour,
  FaceInfo,
  Family,
  Glyph,
  Point,
  ToolArguments,
  VerticalMetrics,
} from "../model.generated";
import { glyphHorizontalBounds } from "../outlineOps";
import familySession from "./family.json";
import wordSession from "./word.json";

// Two sessions, recorded with the real engine by scripts/record_site.py.

type PackedPoint =
  | [x: number, y: number, smooth: number]
  | [
      x: number,
      y: number,
      smooth: number,
      ix: number | null,
      iy: number | null,
      ox: number | null,
      oy: number | null,
    ];
type PackedContour = [role: number, points: PackedPoint[]];
export type PackedGlyph = [
  id: string,
  char: string,
  advance: number,
  contours: PackedContour[],
];

export interface Recording {
  project: string;
  units_per_em: number;
  vertical: VerticalMetrics;
  face_info: Partial<FaceInfo>;
  preview: string;
  critique: Pick<CritiqueReport, "stem_metrics" | "overshoot" | "counts">;
  exported: { filename: string; size: number };
  base_glyphs: PackedGlyph[];
  actions: Array<{ label: string; revision: number; glyphs: string[] }>;
  saves: Array<{
    revision: number;
    changed: PackedGlyph[];
    score: number;
    otf: string;
  }>;
}

interface Step {
  at: number;
  until: number;
  doing: string;
  did: string;
  /** Opening Fontcel, which the apps show with Fontcel's icon. */
  opens?: boolean;
}
type Beat = Step | { at: number; say: string };

/** The three things a session is made of, and when each of them starts. */
export type Chapters = [ask: number, draw: number, save: number];

export interface Story {
  recording: Recording;
  title: string;
  prompt: string;
  /** A font file that goes along with the request. */
  attached?: string;
  typing: [from: number, to: number];
  sent: number;
  /** When the assistant has opened Fontcel. */
  open: number;
  chapters: Chapters;
  beats: Beat[];
  /** When each recorded action is saved. */
  saves: number[];
  /** After the last words, and long enough to read them. */
  end: number;
}

const WORD = wordSession as unknown as Recording;
const FAMILY = familySession as unknown as Recording;
export const BEFORE_AND_AFTER = FAMILY;

const kilobytes = ({ exported }: Recording) =>
  `${(exported.size / 1000).toFixed(1)} KB`;

/** Seven letters from nothing: the points first, and then their handles. */
function wordStory(): Story {
  const opened = 2000;
  const beats: Beat[] = [
    {
      at: 1550,
      until: opened,
      doing: "Opening Fontcel",
      did: "Opened Fontcel",
      opens: true,
    },
  ];
  const saves: number[] = [];
  let at = opened + 150;
  for (const letter of "Fontcel") {
    const curved = letter !== "F" && letter !== "l";
    const from = at;
    if (curved) {
      saves.push(at + 180);
      at += 340;
    }
    saves.push(at + 200);
    at += 380;
    beats.push({
      at: from,
      until: at - 60,
      doing: `Drawing ${letter}`,
      did: `Drew ${letter}`,
    });
  }
  saves.push(at + 260);
  beats.push({
    at,
    until: at + 320,
    doing: "Kerning the word",
    did: "Kerned the word",
  });
  const exports = at + 900;
  beats.push(
    {
      at: exports,
      until: exports + 500,
      doing: "Exporting OTF",
      did: `Exported ${WORD.exported.filename}`,
    },
    {
      at: exports + 800,
      say: `Seven letters, 72 points. The font is ${kilobytes(WORD)}.`,
    },
  );
  return {
    title: "Walking letters",
    prompt:
      "Draw the letters of Fontcel. Bold grotesque, with as few points as you can.",
    typing: [150, 1200],
    sent: 1400,
    open: opened,
    chapters: [0, opened, exports],
    recording: WORD,
    beats,
    saves,
    end: exports + 3400,
  };
}

/** A whole font from Regular to Black. */
function familyStory(): Story {
  const opened = 2000;
  const beats: Beat[] = [
    {
      at: 1550,
      until: opened,
      doing: "Opening Fontcel",
      did: "Opened Fontcel",
      opens: true,
    },
  ];
  const saves: number[] = [];
  let at = opened + 500;
  for (const [what, time] of [
    ["R", 620],
    ["a", 620],
    ["g", 620],
    ["S", 620],
    ["the capitals", 900],
    ["the lowercase", 900],
    ["the figures", 800],
  ] as const) {
    saves.push(at + time - 220);
    beats.push({
      at,
      until: at + time - 80,
      doing: `Redrawing ${what}`,
      did: `Redrew ${what}`,
    });
    at += time;
  }
  const exports = at + 500;
  beats.push(
    {
      at: exports,
      until: exports + 500,
      doing: "Exporting OTF",
      did: `Exported ${FAMILY.exported.filename}`,
    },
    {
      at: exports + 800,
      say: `All 62 characters are in Black. Compare r${FAMILY.saves[0].revision} with r${FAMILY.saves.at(-1)?.revision} to see every change.`,
    },
  );
  return {
    title: "Franklin Sans",
    prompt:
      "Take this from Regular to Black. Start with R, a, g and S, then do the rest.",
    attached: "FranklinSans-Regular.otf",
    typing: [150, 1200],
    sent: 1400,
    open: opened,
    chapters: [0, opened, exports],
    recording: FAMILY,
    beats,
    saves,
    end: exports + 3400,
  };
}

export const STORIES = {
  claude: wordStory(),
  codex: familyStory(),
} satisfies Record<string, Story>;

export type AppName = keyof typeof STORIES;

export interface Message {
  key: number;
  text: string;
  /** Missing for words, and set for something the assistant did. */
  step?: "running" | "done";
  opens?: boolean;
}

export interface Scene {
  typed: string;
  sent: boolean;
  open: boolean;
  messages: Message[];
}

/** The app at one moment. The embedded Studio reads the same moment via `studioAt`. */
export function sceneAt(story: Story, ms: number): Scene {
  const { prompt, typing } = story;
  const share = (ms - typing[0]) / (typing[1] - typing[0]);
  const letters = Math.round(Math.min(1, Math.max(0, share)) * prompt.length);
  const sent = ms >= story.sent;
  return {
    typed: sent ? "" : prompt.slice(0, letters),
    sent,
    open: ms >= story.open,
    messages: story.beats
      .filter(({ at }) => ms >= at)
      .map((beat) => {
        const key = beat.at;
        if ("say" in beat) return { key, text: beat.say };
        const running = ms < beat.until;
        return {
          key,
          text: running ? beat.doing : beat.did,
          step: running ? "running" : "done",
          opens: beat.opens,
        };
      }),
  };
}

const PROJECT_ID = "replay";

function unpackGlyph([id, char, advance, packedContours]: PackedGlyph): Glyph {
  const code = char.codePointAt(0);
  const contours: Contour[] = packedContours.map(([role, pts], ci) => ({
    id: `${id}_c${ci}`,
    role: role === 1 ? "counter" : "outline",
    open: false,
    curve_type: "cubic",
    points: pts.map((pt, pi): Point => {
      const point: Point = {
        id: `${id}_p${ci}_${pi}`,
        x: pt[0],
        y: pt[1],
        smooth: pt[2] === 1,
      };
      if (pt.length === 7) {
        const [, , , ix, iy, ox, oy] = pt;
        if (ix !== null && iy !== null) point.incoming = [ix, iy];
        if (ox !== null && oy !== null) point.outgoing = [ox, oy];
      }
      return point;
    }),
  }));
  return {
    id,
    char,
    name: id,
    unicodes: code !== undefined ? [code] : [],
    advance,
    contours,
    anchors: [],
    components: [],
    layers: [],
    guidelines: [],
    color_layers: [],
  };
}

interface CachedRevision {
  family: Family;
  bearings: Record<string, [number | null, number | null]>;
  otf: string;
}

const revisionCache = new WeakMap<Recording, Map<number, CachedRevision>>();

function bearingsFor(
  family: Family,
): Record<string, [number | null, number | null]> {
  const result: Record<string, [number | null, number | null]> = {};
  for (const glyph of family.glyphs) {
    const bounds = glyphHorizontalBounds(glyph, family);
    result[glyph.id] = bounds
      ? [Math.round(bounds[0]), Math.round(glyph.advance - bounds[1])]
      : [null, null];
  }
  return result;
}

function resolveRevision(
  recording: Recording,
  revision: number,
): CachedRevision {
  let byRev = revisionCache.get(recording);
  if (!byRev) {
    byRev = new Map();
    revisionCache.set(recording, byRev);
  }
  const hit = byRev.get(revision);
  if (hit) return hit;

  const glyphs = recording.base_glyphs
    .filter(([, char]) => char.trim())
    .map(unpackGlyph);
  const indexById = new Map(glyphs.map((g, i) => [g.id, i]));
  let otf = recording.saves[0]?.otf ?? "";
  for (const save of recording.saves) {
    if (save.revision > revision) break;
    for (const packed of save.changed) {
      const g = unpackGlyph(packed);
      const idx = indexById.get(g.id);
      if (idx !== undefined) glyphs[idx] = g;
      else {
        indexById.set(g.id, glyphs.length);
        glyphs.push(g);
      }
    }
    otf = save.otf;
  }
  const family: Family = {
    name: recording.project,
    units_per_em: recording.units_per_em,
    face_info: {
      style: recording.face_info.style ?? "Regular",
      version: recording.face_info.version ?? "1.000",
      postscript_name: "",
      designer: "",
      manufacturer: "",
      copyright: "",
      license_text: "",
      weight_class: recording.face_info.weight_class ?? 400,
      italic_angle: 0,
      is_monospace: false,
      line_gap: 0,
    },
    vertical: recording.vertical,
    glyphs,
    axes: [],
    masters: [],
    instances: [],
    variation_rules: [],
    kern_groups: [],
    kerning: {},
    ligatures: {},
    features_fea: "",
    guidelines: [],
    color_palettes: [],
    repertoire: [],
    proof_features: { kern: true, liga: true, mark: true, mkmk: true },
    preview: recording.preview,
  };
  const built: CachedRevision = {
    family,
    bearings: bearingsFor(family),
    otf,
  };
  byRev.set(revision, built);
  return built;
}

/** What Fontcel's studio_state would return at this moment of the replay. */
export function studioAt(
  story: Story,
  ms: number,
  began: number,
  args: ToolArguments["studio_state"],
): StudioSnapshot | StudioUnchanged {
  const { recording } = story;
  const { project, actions, saves } = recording;
  const completed: ActivityEntry[] = actions
    .slice(0, story.saves.filter((at) => ms >= at).length)
    .map(({ revision, label, glyphs }, i) => ({
      revision,
      label,
      author: "Assistant",
      at: (began + story.saves[i]) / 1000,
      glyphs,
    }));

  const revision = completed.at(-1)?.revision ?? saves[0].revision;
  if (args.since_sequence === revision) {
    return {
      unchanged: true,
      project_id: PROJECT_ID,
      revision,
      sequence: revision,
    };
  }

  const resolved = resolveRevision(recording, revision);
  const activity = completed.toReversed();
  const saved = saves.find((save) => save.revision === revision) ?? saves[0];
  return {
    unchanged: false,
    project_id: PROJECT_ID,
    revision,
    sequence: revision,
    undo: activity[0]?.label ?? null,
    redo: null,
    projects: [
      {
        id: PROJECT_ID,
        name: project,
        revision,
        glyphs: resolved.family.glyphs.length,
      },
    ],
    deleted_projects: [],
    family: resolved.family,
    bearings: resolved.bearings,
    font_otf_base64: resolved.otf,
    font_build_error: null,
    font_features: [],
    critique: { ...recording.critique, score: saved.score, top_issues: [] },
    activity,
  };
}
