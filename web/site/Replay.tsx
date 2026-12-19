import { Pause, Play, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { ToolArguments } from "../model.generated";
import { AppWindow } from "./AppWindow";
import {
  sceneAt,
  STORIES,
  studioAt,
  type AppName,
  type Scene,
  type Story,
} from "./story";

const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

/** A slow frame or a sleeping tab must not skip a part of the story. */
const LONGEST_FRAME = 100;

type Playback = "waiting" | "playing" | "paused" | "done";

const looksLike = ({ typed, messages, ...rest }: Scene) =>
  JSON.stringify([typed.length, rest, messages.map((m) => m.text)]);

function useReplay() {
  // With less motion asked for, the page shows how each session ended.
  const [playback, setPlayback] = useState<Playback>(() =>
    calm() ? "done" : "waiting",
  );
  const [app, setApp] = useState<AppName>("claude");
  const [run, setRun] = useState(0);
  const story: Story = STORIES[app];
  const [first] = useState(() => (calm() ? story.end : 0));
  const [scene, setScene] = useState(() => sceneAt(story, first));
  const [onScreen, setOnScreen] = useState(false);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const clock = useRef({ ms: first, began: 0 });

  const answer = useCallback(
    (args: ToolArguments["studio_state"]) => {
      const now = clock.current;
      now.began ||= Date.now() - now.ms;
      return studioAt(story, now.ms, now.began, args);
    },
    [story],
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
      { threshold: 0.4 },
    );
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  const moving = playback === "playing" && onScreen;
  useEffect(() => {
    if (!moving) return;
    let last = performance.now();
    let frame = requestAnimationFrame(function next(now) {
      const before = clock.current.ms;
      const step = Math.min(now - last, LONGEST_FRAME);
      const ms = Math.min(story.end, before + step);
      last = now;
      clock.current.ms = ms;
      const scene = sceneAt(story, ms);
      if (looksLike(scene) !== looksLike(sceneAt(story, before)))
        setScene(scene);
      if (ms >= story.end) return setPlayback("done");
      frame = requestAnimationFrame(next);
    });
    return () => cancelAnimationFrame(frame);
  }, [moving, story]);

  function start(next: AppName, ms: number) {
    const story: Story = STORIES[next];
    clock.current = { ms, began: 0 };
    setApp(next);
    setScene(sceneAt(story, ms));
    setRun((n) => n + 1);
    setPlayback(ms === story.end ? "done" : "playing");
  }

  function press() {
    if (playback === "done") start(app, 0);
    else setPlayback(playback === "playing" ? "paused" : "playing");
  }

  /** The other app gets the same request, so there is no need to type it again. */
  function choose(next: AppName) {
    const { sent, end } = STORIES[next];
    if (next !== app) start(next, calm() ? end : sent);
  }

  return { playback, app, story, run, scene, boxRef, answer, press, choose };
}

const CONTROL = {
  waiting: [Play, "Play"],
  playing: [Pause, "Pause"],
  paused: [Play, "Play"],
  done: [RotateCcw, "Play again"],
} as const;

const APPS: Array<{ app: AppName; name: string; about: string }> = [
  {
    app: "claude",
    name: "Claude",
    about: "Claude Desktop — studio beside the chat",
  },
  {
    app: "chatgpt",
    name: "Codex",
    about: "ChatGPT Desktop — local Codex chat",
  },
];

/** One window, which shows a session from either desktop app. */
export function Replay() {
  const { playback, app, story, run, scene, boxRef, answer, press, choose } =
    useReplay();
  const [Icon, label] = CONTROL[playback];

  return (
    <section className="replay" aria-label="Demo">
      <div className="replay-bar">
        <div className="replay-apps" role="group" aria-label="Show it in">
          {APPS.map((one) => (
            <button
              key={one.app}
              type="button"
              aria-pressed={one.app === app}
              onClick={() => choose(one.app)}
            >
              {one.name}
            </button>
          ))}
        </div>
        <p>{APPS.find((one) => one.app === app)?.about}</p>
        <button type="button" className="replay-play" onClick={press}>
          <Icon size={16} aria-hidden="true" />
          {label}
        </button>
      </div>
      <div className="replay-window" ref={boxRef}>
        <AppWindow
          // Another app is another window, not a change in this one.
          key={app}
          app={app}
          title={story.title}
          prompt={story.prompt}
          scene={scene}
          initialPanels={story.initialPanels}
          run={run}
          answer={answer}
        />
      </div>
      <p className="replay-note">
        The studio is live — pick any letter, open Characters, or toggle Live
        proof, Activity, Nodes, and Grid.
      </p>
    </section>
  );
}
