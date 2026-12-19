import { version } from "../package.json";
import {
  callHttpTool,
  McpAppClient,
  readSnapshot,
  type McpHostContext,
} from "./mcpClient";
import type { Family, ToolArguments, VerticalMetrics } from "./model.generated";

export interface ProjectSummary {
  id: string;
  name: string;
  revision: number;
  glyphs?: number;
  updated_at?: string;
}

export interface DeletedProjectSummary {
  id: string;
  name: string;
  revision: number;
  deleted_at: number;
}

export interface CritiqueIssue {
  severity: "high" | "medium" | "low";
  kind: string;
  glyph: string | null;
  char?: string | null;
  message: string;
  suggested_fix?: string;
}

export interface CritiqueReport {
  score: number;
  counts: Record<string, number>;
  stem_metrics: {
    uppercase_vertical_median: number | null;
    lowercase_vertical_median: number | null;
    horizontal_bar_median: number | null;
    contrast_ratio: number | null;
  };
  overshoot: {
    cap_top_overshoot: number | null;
    x_top_overshoot: number | null;
    baseline_overshoot: number | null;
  };
  top_issues: CritiqueIssue[];
}

export interface ActivityEntry {
  revision: number;
  label: string;
  author: string;
  at: number;
  glyphs: string[];
}

export interface StudioSnapshot {
  unchanged: false;
  project_id: string;
  revision: number;
  sequence: number;
  undo: string | null;
  redo: string | null;
  projects: ProjectSummary[];
  deleted_projects?: DeletedProjectSummary[];
  family: Family;
  bearings: Record<string, [number | null, number | null]>;
  font_otf_base64: string;
  font_build_error?: string | null;
  font_features?: string[];
  critique: CritiqueReport;
  // Missing when an older Fontcel server is still running.
  activity?: ActivityEntry[];
  // Set when family.glyphs holds only the glyphs that changed.
  glyph_order?: string[] | null;
}

export interface StudioUnchanged {
  unchanged: true;
  project_id: string;
  revision: number;
  sequence: number;
}

export interface ProjectPreview {
  project_id: string;
  name: string;
  revision: number;
  sequence: number;
  available: boolean;
  /** The font is still compiling on the server; ask again shortly. */
  pending?: boolean;
  error?: string | null;
  units_per_em?: number;
  vertical?: {
    ascender: number;
    cap_height: number;
    x_height: number;
    descender: number;
  };
  style?: string;
  weight_class?: number;
  is_monospace?: boolean;
  preview?: string;
  masters_count?: number;
  glyph_count: number;
  drawn_count: number;
  drawn_chars: string;
  placeholder_chars: string;
  font_otf_base64: string;
  font_build_error?: string | null;
  font_features: string[];
}

export interface StudioPreviewsResponse {
  unchanged: false;
  mode: "previews";
  projects: ProjectSummary[];
  previews: ProjectPreview[];
}

export interface ExportResult {
  path: string;
  filename: string;
  download_url?: string;
  data_base64?: string;
  revision: number;
  size: number;
  validation?: {
    ok: boolean;
    status: string;
    format?: string;
  };
}

export interface ValidationCheck {
  id: string;
  status: "pass" | "warn" | "fail";
  message: string;
  details?: Record<string, unknown>;
}

export interface StudioProof {
  unchanged: false;
  mode: "proof";
  project_id: string;
  revision: number;
  font_otf_base64: string;
  font_features: string[];
  vertical: VerticalMetrics;
}

export interface ValidationReport {
  project_id: string;
  revision: number;
  ok: boolean;
  status: "pass" | "warn" | "fail";
  format: string;
  summary: { pass: number; warn: number; fail: number };
  checks: ValidationCheck[];
  external_tools: Record<
    string,
    { status: string; message?: string; source?: string; path?: string }
  >;
}

export interface CreateProjectResult {
  project_id: string;
  name: string;
  revision: number;
}

export interface RevisionResult {
  revision: number;
  saved?: boolean;
  notes?: string[];
}

export interface DeleteProjectResult {
  deleted: true;
  project_id: string;
  name: string;
  revision: number;
  recoverable: boolean;
  restore_hint?: string;
}

export interface RestoreProjectResult {
  restored: true;
  project_id: string;
  name: string;
  revision: number;
  glyph_count: number;
}

export interface DiffRevisionEntry {
  revision: number;
  step: number;
  label: string;
  author?: string | null;
  at?: number | null;
  current: boolean;
}

export interface DiffGlyphChange {
  glyph: string;
  glyph_before?: string;
  char: string;
  unicode: string;
  advance_before: number;
  advance_after: number;
  advance_delta: number;
  lsb_delta: number;
  rsb_delta: number;
  outline_changed: boolean;
  bbox_changed: boolean;
  differing_pixels: number;
}

export interface DiffKerningSummary {
  total_changes: number;
  added_count: number;
  removed_count: number;
  modified_count: number;
  modified: Array<{
    pair: string;
    before: number;
    after: number;
    delta: number;
  }>;
  added: Array<{ pair: string; value: number }>;
  removed: Array<{ pair: string; value: number }>;
}

export interface DiffWordChange {
  word: string;
  width_before: number;
  width_after: number;
  width_delta: number;
  buffer_changed: boolean;
  buffer_a: string;
  buffer_b?: string | null;
  differing_pixels: number;
}

export interface DiffLocationResult {
  location: string;
  coords: Record<string, number>;
  modified_glyph_count: number;
  identical_glyph_count: number;
  glyphs: DiffGlyphChange[];
  kerning: DiffKerningSummary;
  word_diff_count: number;
  words: DiffWordChange[];
}

export interface CompareRevisionsResult {
  project_id?: string;
  format?: string;
  before_revision?: number;
  after_revision?: number;
  engine: "diffenator3" | "builtin";
  diffenator3: {
    available: boolean;
    used: boolean;
    path?: string | null;
    version?: string | null;
    repo?: string;
    install_hint?: string;
    error?: string;
  };
  before: {
    label: string;
    revision?: number;
    format: string;
    outline: string;
    bytes: number;
    glyph_count: number;
    units_per_em: number;
    is_variable: boolean;
    axes?: Array<{ tag: string; min: number; default: number; max: number }>;
    instances?: Array<{ name: string; coordinates: Record<string, number> }>;
  };
  after: {
    label: string;
    revision?: number;
    format: string;
    outline: string;
    bytes: number;
    glyph_count: number;
    units_per_em: number;
    is_variable: boolean;
    axes?: Array<{ tag: string; min: number; default: number; max: number }>;
    instances?: Array<{ name: string; coordinates: Record<string, number> }>;
  };
  summary: {
    changed: boolean;
    overview: string;
    points: string[];
    counts: {
      added_glyphs: number;
      removed_glyphs: number;
      modified_glyphs: number;
      kerning_changes: number;
      metric_changes: number;
      table_changes: number;
      word_diffs: number;
      locations_checked: number;
    };
    changed_locations?: string[];
  };
  cmap: {
    added: Array<{
      char: string;
      unicode?: string;
      glyph?: string;
      name?: string | null;
    }>;
    removed: Array<{
      char: string;
      unicode?: string;
      glyph?: string;
      name?: string | null;
    }>;
  };
  metrics: Array<{ field: string; before: unknown; after: unknown }>;
  tables: Array<{
    table: string;
    change: string;
    bytes_before?: number;
    bytes_after?: number;
    bytes_delta?: number;
  }>;
  glyphs: DiffGlyphChange[];
  kerning: DiffKerningSummary;
  words: DiffWordChange[];
  locations: DiffLocationResult[];
  critique_delta?: {
    score_before: number;
    score_after: number;
    score_delta: number;
    issues_before: number;
    issues_after: number;
    resolved_issues: Array<{
      glyph: string | null;
      kind: string;
      message: string;
    }>;
    new_issues: Array<{ glyph: string | null; kind: string; message: string }>;
  };
  available_revisions?: DiffRevisionEntry[];
  html_report?: {
    path: string;
    filename: string;
    engine: string;
    download_url?: string;
  };
  preview_fonts?: {
    before_mime: string;
    before_base64: string;
    after_mime: string;
    after_base64: string;
  };
}

export interface ToolResults {
  studio_state:
    StudioSnapshot | StudioUnchanged | StudioPreviewsResponse | StudioProof;
  apply_edit: RevisionResult;
  history_step: RevisionResult;
  manage_project:
    | CreateProjectResult
    | DeleteProjectResult
    | RestoreProjectResult
    | { projects: ProjectSummary[] }
    | { deleted_projects: DeletedProjectSummary[] };
  export_font: ExportResult;
  validate_font: ValidationReport;
  compare_revisions: CompareRevisionsResult;
}

export const embedded = window.parent !== window;
export const pollMs = 1200;
export const initialFollowLatest = false;

export function initialPanels(): { inspector?: boolean; proof?: boolean } {
  return {};
}

let app: McpAppClient | undefined;
let closed = false;

export function isClosed() {
  return closed;
}

function extractProjectId(data: unknown): string {
  if (data && typeof data === "object" && "project_id" in data) {
    const pid = (data as { project_id?: unknown }).project_id;
    if (typeof pid === "string" && pid) return pid;
  }
  return "forma";
}

interface HostInsets {
  top: number;
  right: number;
  bottom: number;
  left: number;
}

const INLINE_HEIGHT = 680;
const MIN_INLINE_HEIGHT = 480;
let lastDisplayMode: string | undefined;
let lastSizeRequestKey = "";

function computeHostInsets(ctx: McpHostContext | undefined): HostInsets {
  const insets: HostInsets = {
    top: Math.max(0, Number(ctx?.safeAreaInsets?.top ?? 0) || 0),
    right: Math.max(0, Number(ctx?.safeAreaInsets?.right ?? 0) || 0),
    bottom: Math.max(0, Number(ctx?.safeAreaInsets?.bottom ?? 0) || 0),
    left: Math.max(0, Number(ctx?.safeAreaInsets?.left ?? 0) || 0),
  };
  const rects = ctx?.["openai/occludingRects"];
  for (const rect of Array.isArray(rects) ? rects : []) {
    const { x, y, width, height } = rect as DOMRectInit;
    const sides: HostInsets = {
      top: Number(y) + Number(height),
      right: window.innerWidth - Number(x),
      bottom: window.innerHeight - Number(y),
      left: Number(x) + Number(width),
    };
    const outside = Object.values(sides).some((room) => !(room > 0));
    if (outside || !width || !height) continue;
    const [side, room] = (
      Object.entries(sides) as Array<[keyof HostInsets, number]>
    ).reduce((least, next) => (next[1] < least[1] ? next : least));
    insets[side] = Math.max(insets[side], room);
  }
  return insets;
}

function desiredInlineHeight(ctx: McpHostContext | undefined): number {
  const dims = ctx?.containerDimensions as
    { height?: number; maxHeight?: number } | undefined;
  if (typeof dims?.maxHeight === "number" && dims.maxHeight > 0) {
    return Math.min(INLINE_HEIGHT, Math.round(dims.maxHeight));
  }
  return INLINE_HEIGHT;
}

function maybeRequestInlineSize(
  ctx: McpHostContext | undefined,
  fromContextChange: boolean,
) {
  if (!app) return;
  const mode = ctx?.displayMode;
  if (mode === "fullscreen") {
    lastDisplayMode = mode;
    lastSizeRequestKey = "";
    return;
  }
  const dims = ctx?.containerDimensions as
    { height?: number; maxHeight?: number } | undefined;
  const fixedHeight =
    typeof dims?.height === "number" && dims.height > 0 ? dims.height : null;
  const target = desiredInlineHeight(ctx);
  const vh = window.innerHeight;
  const hostLockedAtTallFixed =
    fixedHeight !== null &&
    fixedHeight >= MIN_INLINE_HEIGHT &&
    Math.abs(vh - fixedHeight) <= 12;
  if (hostLockedAtTallFixed) {
    lastDisplayMode = mode;
    return;
  }
  const collapsed = vh > 0 && vh < Math.min(MIN_INLINE_HEIGHT, target - 40);
  const enteredInline = fromContextChange && lastDisplayMode !== mode;
  const flexibleContextUpdate = fromContextChange && fixedHeight === null;
  if (collapsed || enteredInline || flexibleContextUpdate) {
    const key = `${mode ?? "default"}:${target}:${collapsed ? vh : "ctx"}`;
    if (key !== lastSizeRequestKey) {
      lastSizeRequestKey = key;
      app.sendSizeChanged({ height: target });
    }
  }
  lastDisplayMode = mode;
}

function applyHostContext(
  ctx: McpHostContext | undefined,
  fromContextChange = true,
) {
  const insets = computeHostInsets(ctx);
  const root = document.documentElement;
  root.style.setProperty("--host-top", `${insets.top}px`);
  root.style.setProperty("--host-right", `${insets.right}px`);
  root.style.setProperty("--host-bottom", `${insets.bottom}px`);
  root.style.setProperty("--host-left", `${insets.left}px`);
  if (insets.bottom > 0) root.dataset.hostBottom = "true";
  else delete root.dataset.hostBottom;
  maybeRequestInlineSize(ctx, fromContextChange);
}

export async function connect(onProject: (projectId: string) => void) {
  if (embedded) {
    lastDisplayMode = undefined;
    lastSizeRequestKey = "";
    app = new McpAppClient({
      onToolInput: ({ arguments: args }) => onProject(extractProjectId(args)),
      onToolResult: (result) => {
        if (result.structuredContent) {
          onProject(extractProjectId(result.structuredContent));
        }
      },
      onHostContextChanged: (ctx) => applyHostContext(ctx, true),
      onTeardown: () => {
        closed = true;
      },
    });
    await app.connect(
      { name: "Fontcel", version },
      { availableDisplayModes: ["inline", "fullscreen"] },
    );
    applyHostContext(app.getHostContext(), true);
    window.addEventListener("resize", () => {
      if (app) applyHostContext(app.getHostContext(), false);
    });
  } else {
    const query = new URLSearchParams(location.search);
    onProject(query.get("project") || "forma");
  }
}

export interface CallOptions {
  /** Override the default request timeout (15s over HTTP, 30s embedded). */
  timeoutMs?: number;
}

export async function call<K extends keyof ToolResults>(
  name: K,
  args: ToolArguments[K],
  options: CallOptions = {},
): Promise<ToolResults[K]> {
  const payload = args as unknown as Record<string, unknown>;
  const send = (data: Record<string, unknown>) => {
    if (embedded) {
      if (!app) throw new Error("Editor is not connected.");
      return app.callTool<ToolResults[K]>(name, data, options.timeoutMs);
    }
    return callHttpTool<ToolResults[K]>(name, data, options.timeoutMs);
  };
  return name === "studio_state"
    ? readSnapshot<ToolResults[K]>(send, payload)
    : send(payload);
}

export function syncModelContext(
  projectId: string,
  revision: number,
  glyphId: string,
) {
  if (!app) return;
  app
    .updateModelContext(
      JSON.stringify({
        project_id: projectId,
        revision,
        selected_glyph: glyphId,
      }),
    )
    .catch(() => {});
}

export async function toggleFullscreen() {
  if (app) {
    const context = app.getHostContext();
    const mode = context.displayMode === "fullscreen" ? "inline" : "fullscreen";
    if (
      context.availableDisplayModes &&
      !context.availableDisplayModes.includes(mode)
    ) {
      throw new Error(`This app does not offer ${mode} view.`);
    }
    await app.requestDisplayMode(mode);
    return;
  }
  if (document.fullscreenElement) await document.exitFullscreen();
  else await document.documentElement.requestFullscreen();
}

export async function uploadImport(
  file: File,
  options?: { name?: string; preserveUpm?: boolean },
): Promise<CreateProjectResult & { warnings?: string[] }> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  const res = await fetch("/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      filename: file.name,
      content_base64: btoa(binary),
      name: options?.name,
      preserve_upm: options?.preserveUpm ?? true,
    }),
  });
  const data = (await res.json()) as Record<string, unknown>;
  if (!res.ok) {
    throw new Error(String(data.error ?? `Import failed (${res.status})`));
  }
  return data as unknown as CreateProjectResult & { warnings?: string[] };
}
