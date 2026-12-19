import { glyphPathData } from "../canvasGeometry";
import type { StudioSnapshot } from "../bridge";
import { mergeSnapshot } from "../snapshot";
import {
  connect,
  panelState,
  type Action,
  type Focus,
  type Insets,
  type PanelState,
} from "./host";
import { drawingOf, pathOf, type Drawing } from "./morph";

const FAST_MS = 500;
const SLOW_MS = 2000;
const SLOWEST_MS = 15000;
/** Stay quick this long after the last action, in seconds. */
const LIVELY = 20;
const REMEMBERED = 120;
/** The most letters of one save to step through. */
const MOST_STEPS = 30;

/** A letter that a save touched, and how it looked before. */
export interface Step {
  id: string;
  /** Null when it was not drawn before. Left out when it looks the same. */
  before?: Drawing | null;
}

/** What arrived last. Every new `serial` is worth showing once. */
export interface Change {
  serial: number;
  /** Oldest first. Empty when another project was opened. */
  steps: Step[];
}

export interface Live {
  insets: Insets;
  canExpand: boolean;
  /** The panel knows what to show, even when that is nothing yet. */
  ready: boolean;
  closed: boolean;
  trouble: boolean;
  pin: string | null;
  focus: Focus | null;
  projects: PanelState["projects"];
  /** Newest first. */
  actions: Action[];
  snapshot: StudioSnapshot | null;
  change: Change;
  /** Seconds the server's clock is ahead of this one. */
  ahead: number;
}

export const START: Live = {
  insets: { top: 0, right: 0, bottom: 0, left: 0 },
  canExpand: false,
  ready: false,
  closed: false,
  trouble: false,
  pin: null,
  focus: null,
  projects: [],
  actions: [],
  snapshot: null,
  change: { serial: 0, steps: [] },
  ahead: 0,
};

/** The letters that newer saves touched or changed, oldest save first. */
function stepsBetween(before: StudioSnapshot, after: StudioSnapshot): Step[] {
  const old = new Map(before.family.glyphs.map((g) => [g.id, g]));
  const drawn = new Set<string>();
  const steps = new Map<string, Step>();
  for (const glyph of after.family.glyphs) {
    const was = old.get(glyph.id);
    const path = glyphPathData(after.family, glyph);
    if (path) drawn.add(glyph.id);
    if (was === glyph && glyph.components.length === 0) continue;
    const oldPath = was && glyphPathData(before.family, was);
    const same = oldPath === path && was?.advance === glyph.advance;
    if (same || !(path || oldPath)) continue;
    steps.set(glyph.id, {
      id: glyph.id,
      before: was && oldPath ? drawingOf(before.family, was) : null,
    });
  }
  // The newest save comes last, with its letters in the order of the font.
  for (const save of (after.activity ?? []).toReversed()) {
    if (save.revision <= before.revision) continue;
    const touched = new Set(save.glyphs);
    for (const { id } of after.family.glyphs) {
      const step = steps.get(id) ?? (drawn.has(id) && { id });
      if (!step || !touched.has(id)) continue;
      steps.delete(id);
      steps.set(id, step);
    }
  }
  return [...steps.values()].slice(-MOST_STEPS);
}

/** The letter that was worked on last. */
export function latestGlyph(snapshot: StudioSnapshot): string {
  for (const save of snapshot.activity ?? []) {
    const touched = new Set(save.glyphs);
    const glyph = snapshot.family.glyphs.findLast((g) => touched.has(g.id));
    if (glyph) return glyph.id;
  }
  return snapshot.family.glyphs[0]?.id ?? "";
}

export interface Feed {
  pin: (projectId: string | null) => void;
  stop: () => void;
}

/** Asks the server what is new, for as long as somebody can see the panel. */
export function startFeed(show: (live: Live) => void): Feed {
  const asked = new URLSearchParams(location.search).get("project");
  let live: Live = {
    ...START,
    pin: asked && /^[\w-]{1,64}$/.test(asked) ? asked : null,
  };
  const actions = new Map<number, Action>();
  let sinceAction = 0;
  let wait = FAST_MS;
  let timer = 0;
  let busy = false;
  let again = false;
  let onScreen = true;
  let opened = false;

  function update(change: Partial<Live>) {
    live = { ...live, ...change };
    if (!live.closed) show(live);
  }

  function readActions(state: PanelState): Action[] {
    // A lower number means that the server started a new list.
    if (state.last_action < sinceAction) actions.clear();
    sinceAction = state.last_action;
    if (state.actions.length === 0 && actions.size === live.actions.length)
      return live.actions;
    for (const action of state.actions) {
      const known = actions.get(action.id);
      if (!known || known.seq < action.seq) actions.set(action.id, action);
    }
    const newest = [...actions.values()].sort((a, b) => b.id - a.id);
    for (const old of newest.splice(REMEMBERED)) actions.delete(old.id);
    return newest;
  }

  function changeTo(next: StudioSnapshot | null): Change {
    const { snapshot, focus, change } = live;
    const serial = change.serial + 1;
    if (!next || next === snapshot) return change;
    if (snapshot?.project_id === next.project_id) {
      const steps = stepsBetween(snapshot, next);
      return steps.length ? { serial, steps } : change;
    }
    // The first letter of all, drawn while the panel was waiting for it.
    const id = latestGlyph(next);
    const glyph = next.family.glyphs.find((g) => g.id === id);
    const drawn = glyph && pathOf(drawingOf(next.family, glyph).contours);
    const waited = focus?.matched_by === "none" && drawn;
    return { serial, steps: waited ? [{ id, before: null }] : [] };
  }

  async function load() {
    const { pin, snapshot: held } = live;
    const ask = (known: StudioSnapshot | null) =>
      panelState({
        pin,
        known_project: known?.project_id ?? null,
        since_sequence: known?.sequence ?? null,
        since_action: sinceAction,
      });
    const read = (state: PanelState) =>
      state.snapshot?.unchanged ? held : state.snapshot;
    let state = await ask(held);
    if (pin !== live.pin || live.closed) return;
    let seen = readActions(state);
    let next = read(state);
    if (next && next !== held) {
      next = mergeSnapshot(held, next);
      if (!next) {
        state = await ask(null);
        if (pin !== live.pin || live.closed) return;
        seen = readActions(state);
        next = read(state);
      }
    }
    const { focus, projects, now } = state;
    const ahead = now - Date.now() / 1000;
    const calm =
      live.ready &&
      !live.trouble &&
      next === held &&
      seen === live.actions &&
      Math.abs(ahead - live.ahead) < 1 &&
      JSON.stringify([focus, projects]) ===
        JSON.stringify([live.focus, live.projects]);
    if (!calm)
      update({
        ready: true,
        trouble: false,
        // A pinned project that is gone gives way to the latest work.
        pin: focus.matched_by === "pinned" ? pin : null,
        focus,
        projects,
        actions: seen,
        snapshot: next,
        change: changeTo(next),
        ahead,
      });
  }

  function lively(): boolean {
    const now = Date.now() / 1000 + live.ahead;
    return live.actions.some(
      (a) => a.status === "running" || (a.ended ?? a.started) > now - LIVELY,
    );
  }

  async function tick() {
    window.clearTimeout(timer);
    if (live.closed || document.hidden || !onScreen) return;
    if (busy) {
      again = true;
      return;
    }
    busy = true;
    again = false;
    try {
      await load();
      wait = lively() ? FAST_MS : SLOW_MS;
    } catch {
      wait = live.trouble ? Math.min(wait * 2, SLOWEST_MS) : 2 * FAST_MS;
      update({ trouble: true });
    }
    busy = false;
    if (!live.closed) timer = window.setTimeout(tick, again ? 0 : wait);
  }

  const observer = new IntersectionObserver((seen) => {
    const before = onScreen;
    onScreen = seen.at(-1)?.isIntersecting ?? true;
    if (onScreen && !before && opened) void tick();
  });
  const onVisible = () => {
    if (opened) void tick();
  };

  function open(focus: Focus | null) {
    if (opened || live.closed) return;
    opened = true;
    if (focus?.name) update({ focus });
    observer.observe(document.documentElement);
    document.addEventListener("visibilitychange", onVisible);
    void tick();
  }

  function stop() {
    live = { ...live, closed: true };
    window.clearTimeout(timer);
    observer.disconnect();
    document.removeEventListener("visibilitychange", onVisible);
  }

  connect({
    onOpen: open,
    onInsets: (insets) => update({ insets }),
    onRoom: (canExpand) => update({ canExpand }),
    onClose: () => {
      update({ trouble: false });
      stop();
      show(live);
    },
  }).catch(() => {
    update({ trouble: true });
    // Keep asking, because the server may still come back.
    open(null);
  });

  return {
    pin(projectId) {
      if (projectId === live.pin) return;
      update({ pin: projectId });
      if (opened) void tick();
    },
    stop,
  };
}
