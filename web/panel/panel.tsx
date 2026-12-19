import { Maximize2, PinOff } from "lucide-react";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from "react";
import { createRoot } from "react-dom/client";
import brandFont from "../brand/fonts/LibreFranklin.woff";
import { ICON } from "../brand/identity";
import { Wordmark } from "../brand/Wordmark";
import { Activity } from "./Activity";
import { latestGlyph, START, startFeed, type Feed } from "./feed";
import { expand, shareSelection } from "./host";
import { Letters } from "./Letters";
import { Proof } from "./Proof";
import { Stage, type Scene } from "./Stage";
import { Status } from "./Status";
import { DRAWS, nameOf } from "./words";

const FRESH_SECONDS = 90;
const AGES_SECONDS = 60;
/** One changed letter plays in this time, and several share the longer one. */
const PLAY_MS = 400;
const DRAW_MS = 700;
const STEPS_MS = 3600;
const QUICKEST_MS = 90;

/** The time by the server's clock, in seconds. */
function useNow(ahead: number, stopped: boolean) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (stopped) return;
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(timer);
  }, [stopped]);
  return now + ahead;
}

/** The time that ages count from. It moves on with new work, or once a minute. */
function useAsOf(now: number, work: unknown) {
  const [held, setHeld] = useState({ now, work });
  if (held.work !== work || Math.abs(now - held.now) >= AGES_SECONDS)
    setHeld({ now, work });
  return held.now;
}

function Panel() {
  const [live, setLive] = useState(START);
  const [follow, setFollow] = useState(true);
  const [scene, setScene] = useState<Scene>({ key: 0, id: "", ms: 0 });
  const [playing, setPlaying] = useState(false);
  const feedRef = useRef<Feed | null>(null);
  const { snapshot, focus, projects, pin, insets, change } = live;
  const family = snapshot?.family;
  const projectId = snapshot?.project_id;
  const now = useNow(live.ahead, live.closed);
  const asOf = useAsOf(now, live.actions);

  useEffect(() => {
    const feed = startFeed(setLive);
    feedRef.current = feed;
    return feed.stop;
  }, []);

  const name = focus?.name ?? "Fontcel";
  useEffect(() => {
    document.title = name;
  }, [name]);

  const show = useCallback((next: Omit<Scene, "key">) => {
    setScene((last) => ({ ...next, key: last.key + 1 }));
  }, []);

  // Another project starts at its latest letter, and is followed again.
  const [shownProject, setShownProject] = useState(projectId);
  if (snapshot && projectId !== shownProject) {
    setShownProject(projectId);
    setFollow(true);
    setScene({ key: scene.key + 1, id: latestGlyph(snapshot), ms: 0 });
  }

  // Play what the last save changed, letter by letter. The next save cuts in.
  const playRef = useRef({ follow, id: scene.id });
  useLayoutEffect(() => {
    playRef.current = { follow, id: scene.id };
  }, [follow, scene.id]);
  useLayoutEffect(() => {
    const steps = change.steps.filter(
      ({ id }) => playRef.current.follow || id === playRef.current.id,
    );
    if (steps.length === 0) return;
    const each = Math.max(QUICKEST_MS, STEPS_MS / steps.length);
    let timer = 0;
    const play = (i: number) => {
      const step = steps[i];
      const stopped = i > 0 && !playRef.current.follow;
      if (!step || stopped) return setPlaying(false);
      const full = step.before === null ? DRAW_MS : PLAY_MS;
      show({ ...step, ms: Math.min(full, each * 0.7) });
      timer = window.setTimeout(() => play(i + 1), Math.min(full * 1.6, each));
    };
    setPlaying(true);
    play(0);
    return () => window.clearTimeout(timer);
  }, [change, show]);

  const deeds = useMemo(
    () =>
      live.actions.filter(
        (a) => !a.project_id || !projectId || a.project_id === projectId,
      ),
    [live.actions, projectId],
  );
  const running = deeds.some((a) => a.status === "running");

  // Go to a letter as soon as an agent starts on it.
  const next = useMemo(() => {
    const known = new Set(family?.glyphs.map((g) => g.id));
    return deeds
      .find((a) => a.status === "running" && !a.dry_run && DRAWS.has(a.tool))
      ?.glyphs.find((id) => known.has(id));
  }, [deeds, family]);
  useEffect(() => {
    if (follow && !playing && next && next !== playRef.current.id)
      show({ id: next, ms: 0 });
  }, [follow, playing, next, show]);

  const pickLetter = useCallback(
    (id: string) => {
      setFollow(false);
      show({ id, ms: 0 });
      if (snapshot) shareSelection(snapshot.project_id, snapshot.revision, id);
    },
    [snapshot, show],
  );

  function changeFollow(on: boolean) {
    setFollow(on);
    if (on && snapshot) show({ id: latestGlyph(snapshot), ms: 0 });
  }

  // A snapshot lists only the last few saves, and the actions go back further.
  const newest = now - FRESH_SECONDS;
  const freshIds = [
    ...(snapshot?.activity ?? []).filter((save) => save.at > newest),
    ...deeds.filter(
      (a) =>
        a.status === "done" &&
        !a.dry_run &&
        DRAWS.has(a.tool) &&
        (a.ended ?? a.started) > newest,
    ),
  ]
    .flatMap(({ glyphs }) => glyphs)
    .join(" ");
  const fresh = useMemo(() => new Set(freshIds.split(" ")), [freshIds]);

  const glyph =
    family?.glyphs.find((g) => g.id === scene.id) ?? family?.glyphs[0];

  const room = Object.fromEntries(
    Object.entries(insets).map(([side, size]) => [`--${side}`, `${size}px`]),
  ) as CSSProperties;

  return (
    <main
      className={family ? "live" : "live live-waiting"}
      aria-label="Fontcel live panel"
      style={room}
    >
      {family && projectId ? (
        <header className="live-head">
          <Wordmark
            // Starting over puts the word back to how it rests.
            key={running ? "working" : "resting"}
            height={24}
            working={running}
          />
          <svg
            className="live-icon"
            viewBox="0 0 512 512"
            role="img"
            aria-label="Fontcel"
          >
            <path className="icon-ground" d="M0 0H512V512H0Z" />
            <path className="icon-letter" d={ICON} />
          </svg>
          {projects.length > 1 ? (
            <select
              className="project-select"
              aria-label="Active project"
              value={pin ?? projectId}
              onChange={(e) => feedRef.current?.pin(e.target.value)}
            >
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          ) : (
            <strong className="live-project">{name}</strong>
          )}
          {pin && projects.length > 1 && (
            <button
              type="button"
              className="icon-btn"
              aria-label="Unpin project"
              title="Go back to the project agents are working on"
              onClick={() => feedRef.current?.pin(null)}
            >
              <PinOff size={15} />
            </button>
          )}
          <label className="follow-toggle">
            <input
              type="checkbox"
              checked={follow}
              onChange={(e) => changeFollow(e.target.checked)}
            />
            Follow
          </label>
          {live.canExpand && (
            <button
              type="button"
              className="icon-btn"
              aria-label="Expand panel"
              onClick={() => void expand()?.catch(() => {})}
            >
              <Maximize2 size={14} />
            </button>
          )}
        </header>
      ) : (
        <div className="live-welcome">
          <Wordmark height={240} fluid reactive />
        </div>
      )}
      <Status live={live} actions={deeds} now={now} asOf={asOf} />
      {family && glyph && (
        <>
          <Stage
            family={family}
            glyph={glyph}
            name={nameOf(family, glyph.id)}
            scene={scene}
          />
          <Letters
            family={family}
            current={glyph.id}
            fresh={fresh}
            onPick={pickLetter}
          />
          <Proof family={family} otf={snapshot.font_otf_base64} />
        </>
      )}
      <Activity actions={deeds} family={family} asOf={asOf} />
    </main>
  );
}

const face = new FontFace("Libre Franklin", brandFont, { weight: "100 900" });
document.fonts.add(face);
const root = document.getElementById("root");
// The first frame is already set in the brand's own type.
void face.load().finally(() => root && createRoot(root).render(<Panel />));
