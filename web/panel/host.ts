import { version } from "../../package.json";
import { embedded, type StudioSnapshot, type StudioUnchanged } from "../bridge";
import { callHttpTool, McpAppClient, readSnapshot } from "../mcpClient";

export interface Focus {
  project_id: string | null;
  name: string | null;
  matched_by: "pinned" | "conversation" | "recent" | "none";
}

export interface Action {
  /** Stays the same while `seq` grows, when the action starts and ends. */
  id: number;
  seq: number;
  tool: string;
  status: "running" | "done" | "failed";
  project_id: string | null;
  author: string | null;
  label: string | null;
  glyphs: string[];
  revision: number | null;
  dry_run: boolean;
  note: string | null;
  started: number;
  ended: number | null;
}

export interface PanelState {
  focus: Focus;
  projects: Array<{ id: string; name: string; revision: number }>;
  actions: Action[];
  last_action: number;
  now: number;
  snapshot: StudioSnapshot | StudioUnchanged | null;
}

export interface PanelArguments {
  pin: string | null;
  known_project: string | null;
  since_sequence: number | null;
  since_action: number;
}

/** Room to keep free on each side, in CSS pixels. */
export interface Insets {
  top: number;
  right: number;
  bottom: number;
  left: number;
}

interface Listeners {
  /** The tool that opened the panel has answered, so the project is known. */
  onOpen: (focus: Focus | null) => void;
  onInsets: (insets: Insets) => void;
  /** Whether the host can show the panel larger than it is now. */
  onRoom: (canExpand: boolean) => void;
  onClose: () => void;
}

const ANSWER_MS = 15000;
/** A host may open the panel again without sending the first answer. */
const OPENING_MS = 3000;
const INLINE_HEIGHT = 720;

let app: McpAppClient | undefined;

function readFocus(data: unknown): Focus | null {
  return data && typeof data === "object" && "matched_by" in data
    ? (data as Focus)
    : null;
}

/** Keep clear of the edges of the screen and of a composer floating on top. */
function insetsOf(context: Record<string, unknown>): Insets {
  const insets: Insets = {
    top: 0,
    right: 0,
    bottom: 0,
    left: 0,
    ...(context.safeAreaInsets as Partial<Insets> | undefined),
  };
  const rects = context["openai/occludingRects"];
  for (const rect of Array.isArray(rects) ? rects : []) {
    const { x, y, width, height } = rect as DOMRectInit;
    const sides: Insets = {
      top: Number(y) + Number(height),
      right: innerWidth - Number(x),
      bottom: innerHeight - Number(y),
      left: Number(x) + Number(width),
    };
    const outside = Object.values(sides).some((room) => !(room > 0));
    if (outside || !width || !height) continue;
    // Give up the side that costs the least.
    const [side, room] = (
      Object.entries(sides) as Array<[keyof Insets, number]>
    ).reduce((least, next) => (next[1] < least[1] ? next : least));
    insets[side] = Math.max(insets[side], room);
  }
  return insets;
}

async function call(name: string, args: object): Promise<unknown> {
  const payload = { ...args };
  if (embedded) {
    if (!app) throw new Error("The panel is not connected.");
    return app.callTool<unknown>(name, payload, ANSWER_MS);
  }
  return callHttpTool<unknown>(name, payload, ANSWER_MS);
}

export const panelState = (args: PanelArguments) =>
  readSnapshot<PanelState>((payload) => call("panel_state", payload), {
    ...args,
  });

export async function connect(listeners: Listeners): Promise<void> {
  const { onOpen, onInsets, onRoom, onClose } = listeners;
  if (!embedded) {
    onOpen(readFocus(await call("live_panel", {})));
    return;
  }
  let inline = false;
  let host: McpAppClient;
  const makeRoom = () => {
    const context = host.getHostContext();
    const expanded = context.displayMode === "fullscreen";
    onInsets(insetsOf(context));
    onRoom(
      !expanded && !!context.availableDisplayModes?.includes("fullscreen"),
    );
    if (!expanded && !inline) host.sendSizeChanged({ height: INLINE_HEIGHT });
    inline = !expanded;
  };
  host = new McpAppClient({
    onToolResult: (result) => onOpen(readFocus(result.structuredContent)),
    onHostContextChanged: makeRoom,
    onTeardown: onClose,
  });
  app = host;
  await host.connect(
    { name: "Fontcel live", version },
    { availableDisplayModes: ["inline", "fullscreen"] },
  );
  makeRoom();
  addEventListener("resize", makeRoom);
  window.setTimeout(() => onOpen(null), OPENING_MS);
}

/** Hosts allow this only right after a click. */
export const expand = () => app?.requestDisplayMode("fullscreen");

/** Tell the conversation which letter the user picked by hand. */
export function shareSelection(
  projectId: string,
  revision: number,
  glyphId: string,
) {
  if (!app?.getHostCapabilities().updateModelContext) return;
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
