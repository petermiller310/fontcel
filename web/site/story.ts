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
import franklinSession from "./franklin.json";

interface RecordedAction {
  tool: string;
  label: string | null;
  author: string;
  revision: number;
  glyphs: string[];
}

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
type PackedGlyph = [
  id: string,
  char: string,
  advance: number,
  contours: PackedContour[],
];

interface Recording {
  project: string;
  units_per_em: number;
  vertical: VerticalMetrics;
  face_info: Partial<FaceInfo>;
  preview: string;
  base_glyphs: PackedGlyph[];
  actions: RecordedAction[];
  saves: Array<{ revision: number; changed: PackedGlyph[]; otf: string }>;
}

interface Step {
  at: number;
  until: number;
  /** Which recorded action this is. Opening the studio is not one of them. */
  action?: number;
  doing: string;
  did: string;
}
type Beat = Step | { at: number; say: string };

export interface Story {
  recording: Recording;
  title: string;
  prompt: string;
  typing: [from: number, to: number];
  sent: number;
  /** When the project is there, so the studio has something to show. */
  ready: number;
  /** When the assistant has opened Fontcel. */
  open: number;
  initialPanels?: { inspector?: boolean; proof?: boolean };
  beats: Beat[];
  /** After the last words, and long enough for the studio to come to rest. */
  end: number;
}

const FRANKLIN_STORY: Story = {
  title: "Franklin Sans",
  prompt:
    "Review Franklin Sans and refine the trickiest glyphs — balance R, open a, tune the g loop, and smooth S across the 67-glyph set.",
  typing: [0, 0] as [number, number],
  sent: 0,
  ready: 0,
  open: 0,
  initialPanels: { inspector: false, proof: false },
  recording: franklinSession as unknown as Recording,
  beats: [
    {
      at: -3,
      until: -2,
      action: 0,
      doing: "Setting up Franklin Sans",
      did: "Set up Franklin Sans (67 glyphs)",
    },
    {
      at: -2,
      until: -1,
      doing: "Opening Fontcel",
      did: "Opened Fontcel",
    },
    {
      at: -1,
      until: 0,
      action: 1,
      doing: "Drawing A–Z, a–z, 0–9",
      did: "Drew A–Z, a–z, 0–9",
    },
    {
      at: 0,
      until: 1300,
      action: 2,
      doing: "Balancing R proportions and leg",
      did: "Balanced R proportions and leg",
    },
    {
      at: 2000,
      until: 3400,
      action: 3,
      doing: "Opening a counter and bowl",
      did: "Opened a counter and bowl",
    },
    {
      at: 4000,
      say: "R and a feel balanced. Next I’ll open the lower loop of g and smooth S.",
    },
    {
      at: 4700,
      until: 6300,
      action: 4,
      doing: "Rebalancing g lower loop",
      did: "Rebalanced g lower loop",
    },
    {
      at: 7000,
      until: 8500,
      action: 5,
      doing: "Smoothing S spine and terminals",
      did: "Smoothed S spine and terminals",
    },
    {
      at: 9200,
      until: 10800,
      action: 6,
      doing: "Polishing g loop and sidebearings",
      did: "Polished g loop and sidebearings",
    },
    {
      at: 11400,
      say: "Refined R, a, g, and S across the 67-glyph set and balanced spacing.",
    },
  ],
  end: 13500,
};

export const STORIES = {
  claude: FRANKLIN_STORY,
  chatgpt: FRANKLIN_STORY,
} satisfies Record<string, Story>;

export type AppName = keyof typeof STORIES;

export interface Message {
  key: number;
  text: string;
  /** Missing for words, and set for something the assistant did. */
  step?: "running" | "done";
  /** Set for opening Fontcel, which the apps show with Fontcel's icon. */
  opens?: boolean;
}

export interface Scene {
  typed: string;
  sent: boolean;
  ready: boolean;
  open: boolean;
  messages: Message[];
}

/** The app at one moment. The embedded Studio reads the same moment via `studioAt`. */
export function sceneAt(story: Story, ms: number): Scene {
  const { prompt, typing } = story;
  const span = typing[1] - typing[0];
  const share = span > 0 ? (ms - typing[0]) / span : 1;
  const letters = Math.round(Math.min(1, Math.max(0, share)) * prompt.length);
  const sent = ms >= story.sent;
  return {
    typed: sent ? "" : prompt.slice(0, letters),
    sent,
    ready: ms >= story.ready,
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
          opens: beat.action === undefined,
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

function proofTextFor(glyphs: Glyph[], preferred: string): string {
  const drawn = new Set(
    glyphs
      .filter((g) => g.contours.length + g.components.length > 0 && g.char)
      .map((g) => g.char),
  );
  if (preferred && [...preferred].every((ch) => ch === " " || drawn.has(ch))) {
    return preferred;
  }
  if (drawn.has("H") && drawn.has("O") && drawn.has("n") && drawn.has("o")) {
    return "HOno noon HnOn";
  }
  if (drawn.has("H") && drawn.has("O") && drawn.has("n")) return "HOn HnOn";
  if (drawn.has("H") && drawn.has("O")) return "HOHO OH";
  if (drawn.has("H")) return "HHH";
  return "HOno";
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

  const glyphs = recording.base_glyphs.map(unpackGlyph);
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
    preview: proofTextFor(glyphs, recording.preview),
  };
  const built: CachedRevision = {
    family,
    bearings: bearingsFor(family),
    otf,
  };
  byRev.set(revision, built);
  return built;
}

function critiqueFor(family: Family, revision: number): CritiqueReport {
  const drawnCount = family.glyphs.filter(
    (g) => g.contours.length + g.components.length > 0,
  ).length;
  const score = drawnCount === 0 ? 100 : revision >= 5 ? 96 : 89;
  return {
    score,
    counts: { high: 0, medium: 0, low: 0 },
    stem_metrics: {
      uppercase_vertical_median: drawnCount > 0 ? 148 : null,
      lowercase_vertical_median: drawnCount >= 3 ? 130 : null,
      horizontal_bar_median: drawnCount > 0 ? 108 : null,
      contrast_ratio: drawnCount > 0 ? 0.74 : null,
    },
    overshoot: {
      cap_top_overshoot: drawnCount >= 2 ? 10 : null,
      x_top_overshoot: drawnCount >= 4 ? 10 : null,
      baseline_overshoot: drawnCount >= 2 ? 10 : null,
    },
    top_issues: [],
  };
}

/** What Fontcel's studio_state would return at this moment of the replay. */
export function studioAt(
  story: Story,
  ms: number,
  began: number,
  args: ToolArguments["studio_state"],
): StudioSnapshot | StudioUnchanged {
  const { project, actions } = story.recording;
  const seconds = (at: number) => (began + Math.max(0, at)) / 1000;
  const completed: ActivityEntry[] = [];
  for (const beat of story.beats) {
    if (!("until" in beat) || beat.action === undefined || ms < beat.until) {
      continue;
    }
    const recorded = actions[beat.action];
    if (!recorded.label) continue;
    completed.push({
      revision: recorded.revision,
      label: recorded.label,
      author: recorded.author,
      at: seconds(beat.until),
      glyphs: recorded.glyphs,
    });
  }

  const revision = completed.at(-1)?.revision ?? 0;
  if (args.since_sequence === revision) {
    return {
      unchanged: true,
      project_id: PROJECT_ID,
      revision,
      sequence: revision,
    };
  }

  const resolved = resolveRevision(story.recording, revision);
  const activity = completed.toReversed();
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
    critique: critiqueFor(resolved.family, revision),
    activity,
  };
}
