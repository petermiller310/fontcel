import type * as Bridge from "../bridge";
import type {
  CallOptions,
  CreateProjectResult,
  ExportResult,
  StudioSnapshot,
  StudioUnchanged,
  ToolResults,
} from "../bridge";
import type { ToolArguments } from "../model.generated";

export type {
  ActivityEntry,
  CallOptions,
  CompareRevisionsResult,
  CreateProjectResult,
  CritiqueIssue,
  CritiqueReport,
  DeleteProjectResult,
  DeletedProjectSummary,
  DiffGlyphChange,
  DiffKerningSummary,
  DiffLocationResult,
  DiffRevisionEntry,
  DiffWordChange,
  ExportResult,
  ProjectPreview,
  ProjectSummary,
  RestoreProjectResult,
  RevisionResult,
  StudioPreviewsResponse,
  StudioSnapshot,
  StudioUnchanged,
  ToolResults,
  ValidationCheck,
  ValidationReport,
} from "../bridge";

// Takes the place of web/bridge.ts inside the marketing site's embedded Studio
// replay. The Studio bundle itself is the real app; only its transport reads
// from the surrounding Replay frame instead of a local MCP/HTTP server.

export interface ReplayFrame extends HTMLIFrameElement {
  replayStudioState?: (
    args: ToolArguments["studio_state"],
  ) => StudioSnapshot | StudioUnchanged;
  replayInitialPanels?: { inspector?: boolean; proof?: boolean };
}

export const embedded = true;
export const pollMs = 200;
export const initialFollowLatest = true;

export function initialPanels(): { inspector?: boolean; proof?: boolean } {
  const frame = window.frameElement as ReplayFrame | null;
  return frame?.replayInitialPanels ?? {};
}

export function isClosed() {
  return false;
}

export const connect: typeof Bridge.connect = async (onProject) => {
  onProject("replay");
};

function readFrameState(
  args: ToolArguments["studio_state"],
): StudioSnapshot | StudioUnchanged {
  const frame = window.frameElement as ReplayFrame | null;
  if (!frame?.replayStudioState) {
    throw new Error("There is no replay around this.");
  }
  return frame.replayStudioState(args);
}

export async function call<K extends keyof ToolResults>(
  name: K,
  args: ToolArguments[K],
  _options: CallOptions = {},
): Promise<ToolResults[K]> {
  if (name === "studio_state") {
    const req = args as ToolArguments["studio_state"];
    if (req.preview_projects && req.preview_projects.length > 0) {
      const state = readFrameState({ project_id: req.project_id ?? "replay" });
      if (!state.unchanged) {
        const fam = state.family;
        const drawn: string[] = [];
        const placeholders: string[] = [];
        let drawnCount = 0;
        for (const g of fam.glyphs) {
          const isBlank = g.char === " " || g.char === "\u00a0";
          const isDrawn =
            g.contours.length + g.components.length > 0 || isBlank;
          if (isDrawn) drawnCount += 1;
          if (g.char) {
            if (isDrawn) drawn.push(g.char);
            else placeholders.push(g.char);
          }
        }
        return {
          unchanged: false,
          mode: "previews",
          projects: state.projects,
          previews: [
            {
              project_id: state.project_id,
              name: fam.name,
              revision: state.revision,
              sequence: state.sequence,
              available: state.font_otf_base64.length > 0,
              units_per_em: fam.units_per_em ?? 1000,
              vertical: fam.vertical,
              style: fam.face_info.style,
              weight_class: fam.face_info.weight_class,
              is_monospace: fam.face_info.is_monospace,
              preview: fam.preview,
              masters_count: fam.masters.length,
              glyph_count: fam.glyphs.length,
              drawn_count: drawnCount,
              drawn_chars: Array.from(new Set(drawn)).join(""),
              placeholder_chars: Array.from(
                new Set(placeholders.filter((c) => !drawn.includes(c))),
              ).join(""),
              font_otf_base64: state.font_otf_base64,
              font_build_error: state.font_build_error ?? null,
              font_features: state.font_features ?? [],
            },
          ],
        } as ToolResults[K];
      }
    }
    return readFrameState(req) as ToolResults[K];
  }
  if (name === "export_font") {
    const req = args as ToolArguments["export_font"];
    const state = readFrameState({ project_id: req.project_id });
    if (
      !state.unchanged &&
      req.format === "otf" &&
      state.font_otf_base64.length > 0
    ) {
      const slug =
        state.family.name
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, "-")
          .replace(/^-|-$/g, "") || "fontcel-demo";
      const result: ExportResult = {
        path: `${slug}.otf`,
        filename: `${slug}.otf`,
        data_base64: state.font_otf_base64,
        revision: state.revision,
        size: Math.floor((state.font_otf_base64.length * 3) / 4),
      };
      return result as ToolResults[K];
    }
    throw new Error("Run Fontcel locally to export this format.");
  }
  throw new Error(
    "Demo preview is read-only — run Fontcel locally to edit and save.",
  );
}

export function syncModelContext() {}

export async function toggleFullscreen() {
  throw new Error("Run Fontcel locally in your host app for fullscreen view.");
}

export async function uploadImport(): Promise<
  CreateProjectResult & { warnings?: string[] }
> {
  throw new Error(
    "Demo preview is read-only — run Fontcel locally to import fonts.",
  );
}
