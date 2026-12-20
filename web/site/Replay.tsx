import { Pause, Play, RotateCcw } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { StudioSnapshot, StudioUnchanged } from "../bridge";
import type { ToolArguments } from "../model.generated";
import { APPS, AppWindow } from "./AppWindow";
import { calm } from "./calm";
import { sceneAt, STORIES, studioAt, type AppName, type Scene } from "./story";

/** A slow frame or a sleeping tab must not skip a part of the story. */
const LONGEST_FRAME = 100;

const NAMES = Object.keys(STORIES) as AppName[];
const other = (app: AppName): AppName =>
  app === "claude" ? "codex" : "claude";

const CHAPTERS = [
  ["Ask in chat", "Describe the letters, or start from a font file or image."],
  [
    "Watch and refine",
    "Every save appears live with automated checks and full undo.",
  ],
  ["Export", "Installable OTF or TTF, or editable UFO source."],
] as const;

type Playback = "waiting" | "playing" | "paused" | "done";

const looksLike = ({ typed, messages, ...rest }: Scene) =>
  JSON.stringify([typed.length, rest, messages.map((m) => m.text)]);

function chapterAt(app: AppName, ms: number): number {
  return STORIES[app].chapters.filter((from) => ms >= from).length - 1;
}

type Both<T> = Record<AppName, T>;
const both = <T,>(value: (app: AppName) => T): Both<T> => ({
  claude: value("claude"),
  codex: value("codex"),
});

function useReplay() {
  // With less motion asked for, the page shows how each session ended.
  const [still] = useState(calm);
  const opening = (app: AppName) => (still ? STORIES[app].end : 0);
  const [playback, setPlayback] = useState<Playback>(
    still ? "done" : "waiting",
  );
  const [app, setApp] = useState<AppName>("claude");
  const [scenes, setScenes] = useState(() =>
    both((one) => sceneAt(STORIES[one], opening(one))),
  );
  const [runs, setRuns] = useState<Both<number>>({ claude: 0, codex: 0 });
  const [chapter, setChapter] = useState(() => chapterAt(app, opening(app)));
  const [onScreen, setOnScreen] = useState(false);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const barsRef = useRef<HTMLOListElement | null>(null);
  const clocks = useRef(both((one) => ({ ms: opening(one), began: 0 })));
  /** The sessions take turns until somebody picks one. */
  const turns = useRef(true);

  const answers = useMemo(
    () =>
      both((one) => (args: ToolArguments["studio_state"]) => {
        const now = clocks.current[one];
        now.began ||= Date.now() - now.ms;
        return studioAt(STORIES[one], now.ms, now.began, args) as
          StudioSnapshot | StudioUnchanged;
      }),
    [],
  );

  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        setOnScreen(entry.isIntersecting);
        if (entry.isIntersecting)
          setPlayback((now) => (now === "waiting" ? "playing" : now));
      },
      { threshold: 0.35 },
    );
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  /** How far each of the three bars is, without a render per frame. */
  function drawBars(one: AppName, ms: number) {
    const { chapters, end } = STORIES[one];
    barsRef.current?.querySelectorAll("li").forEach((li, i) => {
      const from = chapters[i];
      const share = (ms - from) / ((chapters[i + 1] ?? end - 1600) - from);
      li.style.setProperty("--done", `${Math.min(1, Math.max(0, share))}`);
    });
  }

  function start(next: AppName, ms: number) {
    clocks.current[next] = { ms, began: 0 };
    setApp(next);
    setScenes((all) => ({ ...all, [next]: sceneAt(STORIES[next], ms) }));
    setRuns((all) => ({ ...all, [next]: all[next] + 1 }));
    setChapter(chapterAt(next, ms));
    setPlayback(ms === STORIES[next].end ? "done" : "playing");
    drawBars(next, ms);
  }
  const startRef = useRef(start);
  useEffect(() => {
    startRef.current = start;
  });

  const moving = playback === "playing" && onScreen;
  useEffect(() => {
    drawBars(app, clocks.current[app].ms);
    if (!moving) return;
    const story = STORIES[app];
    let last = performance.now();
    let frame = requestAnimationFrame(function next(now) {
      const clock = clocks.current[app];
      const before = clock.ms;
      clock.ms = Math.min(
        story.end,
        before + Math.min(Math.max(0, now - last), LONGEST_FRAME),
      );
      last = now;
      const scene = sceneAt(story, clock.ms);
      if (looksLike(scene) !== looksLike(sceneAt(story, before)))
        setScenes((all) => ({ ...all, [app]: scene }));
      setChapter(chapterAt(app, clock.ms));
      drawBars(app, clock.ms);
      if (clock.ms >= story.end) {
        // Somebody who is trying the Studio keeps it.
        const busy = boxRef.current?.matches(":hover, :focus-within");
        if (turns.current && !busy) startRef.current(other(app), 0);
        else setPlayback("done");
        return;
      }
      frame = requestAnimationFrame(next);
    });
    return () => cancelAnimationFrame(frame);
  }, [moving, app]);

  return {
    playback,
    app,
    scenes,
    runs,
    chapter,
    boxRef,
    barsRef,
    answers,
    loaded: both((one) => onScreen || runs[one] > 0 || playback !== "waiting"),
    press() {
      if (playback === "done") start(app, 0);
      else setPlayback(playback === "playing" ? "paused" : "playing");
    },
    choose(next: AppName) {
      turns.current = false;
      if (next !== app) start(next, still ? STORIES[next].end : 0);
    },
    jump(to: number) {
      turns.current = false;
      start(app, STORIES[app].chapters[to]);
    },
  };
}

const CONTROL = {
  waiting: [Play, "Play"],
  playing: [Pause, "Pause"],
  paused: [Play, "Play"],
  done: [RotateCcw, "Play again"],
} as const;

/**
 * Two plates that share one width, like the letters in the wordmark: the app
 * that is on holds the wall, and the other one is down to its name.
 */
export function Replay() {
  const {
    playback,
    app,
    scenes,
    runs,
    chapter,
    boxRef,
    barsRef,
    answers,
    loaded,
    press,
    choose,
    jump,
  } = useReplay();
  const [Icon, label] = CONTROL[playback];

  return (
    <section className="demo" id="demo" aria-label="Demo">
      <div className="head">
        <div>
          <h2>From prompt to font</h2>
          <p>
            A scripted replay, not a live chat. The editor in it is the real
            one, read-only here.
          </p>
        </div>
        <div className="demo-controls">
          <div className="switch" role="group" aria-label="Show it in">
            {NAMES.map((one) => (
              <button
                key={one}
                type="button"
                aria-pressed={one === app}
                onClick={() => choose(one)}
              >
                {APPS[one].name}
              </button>
            ))}
          </div>
          <button type="button" className="button demo-play" onClick={press}>
            <Icon size={16} strokeWidth={2.5} aria-hidden="true" />
            {label}
          </button>
        </div>
      </div>
      <div className="wall" ref={boxRef}>
        {NAMES.map((one) => (
          <div
            key={one}
            className={`bay bay-${one}`}
            data-wide={one === app || undefined}
          >
            <div className="bay-app" inert={one !== app}>
              <AppWindow
                app={one}
                story={STORIES[one]}
                scene={scenes[one]}
                loaded={loaded[one] && (one === app || runs[one] > 0)}
                run={runs[one]}
                answer={answers[one]}
              />
            </div>
            {/* The switch above does the same for the keyboard. */}
            <button
              type="button"
              className="bay-name"
              tabIndex={-1}
              aria-hidden="true"
              onClick={() => choose(one)}
            >
              <span>{APPS[one].name}</span>
            </button>
          </div>
        ))}
      </div>
      <ol className="chapters" ref={barsRef}>
        {CHAPTERS.map(([title, text], i) => (
          <li key={title} aria-current={i === chapter ? "step" : undefined}>
            <button type="button" onClick={() => jump(i)}>
              <strong>{title}</strong>
              <span>{text}</span>
            </button>
          </li>
        ))}
      </ol>
    </section>
  );
}
