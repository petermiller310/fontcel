import type { Family } from "../model.generated";
import type { Action } from "./host";

// What each tool is called in the panel. Nothing else here knows about tools.

interface Phrase {
  doing: string;
  did: string;
  /** Follows "could not". */
  fail: string;
  /** What it is done to when no letters are named. */
  thing: string;
}

const phrase = (
  doing: string,
  did: string,
  fail: string,
  thing: string,
): Phrase => ({ doing, did, fail, thing });

const PHRASES: Record<string, Phrase> = {
  run_glyph_script: phrase("drawing", "drew", "draw", "letters"),
  apply_edit: phrase("editing", "edited", "edit", "the font"),
  history_step: phrase("going back over", "went back over", "undo", "a step"),
  import_specimen_sheet: phrase("tracing", "traced", "trace", "a sheet"),
  critique_family: phrase("checking", "checked", "check", "the letters"),
  render_critique: phrase(
    "looking closely at",
    "looked closely at",
    "look closely at",
    "the letters",
  ),
  render_specimen: phrase("looking at", "looked at", "look at", "a proof"),
  read_font: phrase("reading", "read", "read", "the font"),
  read_guide: phrase("reading", "read", "read", "the drawing guide"),
  export_font: phrase("exporting", "exported", "export", "the font"),
  manage_project: phrase(
    "looking through",
    "looked through",
    "open",
    "the projects",
  ),
  open_editor: phrase("opening", "opened", "open", "the editor"),
};

const TRIAL = phrase("testing", "tested", "test", "a drawing");
const SETUP = phrase("setting up", "set up", "set up", "a project");

/** Tools that change letters, so the panel goes to the letter they name. */
export const DRAWS = new Set([
  "run_glyph_script",
  "apply_edit",
  "history_step",
  "import_specimen_sheet",
]);

/** What is told to agents in code, told to people. */
const REASONS: ReadonlyArray<[start: string, words: string]> = [
  ["STALE_REVISION", "Another change came first, so nothing was saved."],
  ["BUSY", "Another save was still running, so nothing was saved."],
  ["NOT_YOURS", "Another agent made that change, so it was left alone."],
];

const indexes = new WeakMap<Family, Map<string, [name: string, at: number]>>();

/** The name and place of every glyph, worked out once for each snapshot. */
function indexOf(family: Family) {
  const known = indexes.get(family);
  if (known) return known;
  const index = new Map(
    family.glyphs.map(({ id, char }, i): [string, [string, number]] => [
      id,
      [char.trim() || id, i],
    ]),
  );
  indexes.set(family, index);
  return index;
}

export const nameOf = (family: Family | undefined, id: string): string =>
  (family && indexOf(family).get(id)?.[0]) ?? id;

const placeOf = (family: Family | undefined, id: string): number =>
  (family && indexOf(family).get(id)?.[1]) ?? Infinity;

/** Glyphs that were never saved have an id that means nothing to anybody. */
const NAMELESS = /^[0-9a-f]{32}$/;
const IDS = /[0-9a-f]{32}/g;

export const who = (action: Action) => action.author || "An agent";

function phraseOf(action: Action): Phrase {
  if (action.dry_run && action.status !== "failed") return TRIAL;
  if (action.tool === "manage_project" && action.project_id) return SETUP;
  const tool = action.tool.replaceAll("_", " ");
  return PHRASES[action.tool] ?? phrase("using", "used", "use", tool);
}

/** The words before the letters or things: "is drawing", "drew", "could not draw". */
export function verb(action: Action): string {
  const { doing, did, fail } = phraseOf(action);
  if (action.status === "running") return `is ${doing}`;
  return action.status === "failed" ? `could not ${fail}` : did;
}

/** The letters an action names, or nothing when it names none. */
export function letters(
  action: Action,
  family: Family | undefined,
  most: number,
): string {
  const names = action.glyphs
    .toSorted((a, b) => placeOf(family, a) - placeOf(family, b) || 0)
    .map((id) => nameOf(family, id))
    .filter((name) => !NAMELESS.test(name));
  // One more letter takes no more room than saying that there is one more.
  const shown = names.length <= most + 1 ? names : names.slice(0, most);
  const rest = names.length - shown.length;
  return shown.join(" ") + (rest ? ` and ${rest} more` : "");
}

/** What an action is about when it names no letters. */
export const thing = (action: Action) =>
  action.glyphs.length ? "a new letter" : phraseOf(action).thing;

/** Why an action failed. Agents get advice after the first sentence. */
export function reasonOf(action: Action, family: Family | undefined): string {
  const note = action.note ?? "";
  const known = REASONS.find(([start]) => note.startsWith(start));
  if (known) return known[1];
  const [first] = note.match(/^.*?[.!?](?=\s|$)/) ?? [note];
  return (
    first.replace(IDS, (id) => nameOf(family, id)) || "No reason was given."
  );
}

const STEPS: ReadonlyArray<[limit: number, size: number, unit: string]> = [
  [3600, 60, "min"],
  [86400, 3600, "h"],
  [Infinity, 86400, "d"],
];

/** An age in whole minutes or more, because seconds would never stand still. */
export function age(seconds: number): string {
  if (seconds < 60) return "just now";
  const [, size, unit] = STEPS.find(([limit]) => seconds < limit) ?? STEPS[2];
  return `${Math.floor(seconds / size)} ${unit} ago`;
}
