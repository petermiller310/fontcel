import { ArrowUp, Check, FileType, Plus } from "lucide-react";
import { useLayoutEffect, useRef, useState } from "react";
import type { StudioSnapshot, StudioUnchanged } from "../bridge";
import { ICON } from "../brand/identity";
import type { ToolArguments } from "../model.generated";
import type { AppName, Scene, Story } from "./story";
import type { ReplayFrame } from "./studio-bridge";

// Simplified drawings of the two desktop apps. Only the Studio pane is the real app.

/** The Studio as it ships, put into the page by scripts/build.mjs. */
const STUDIO = JSON.parse(
  document.getElementById("studio-page")?.textContent ?? '""',
) as string;

/** Above 960px the Studio shows its whole wordmark and the list of letters. */
const STUDIO_WIDE = 980;
/** In a narrow pane the Studio stacks itself, and needs this much room for it. */
const STUDIO_NARROW = 560;
const COMPACT_WIDTH = 460;
const COMPACT_HEIGHT = 560;

export const APPS: Record<AppName, { name: string; place: string }> = {
  claude: { name: "Claude", place: "Claude Desktop" },
  codex: { name: "Codex", place: "Codex in ChatGPT Desktop" },
};

const FontcelIcon = () => (
  <svg className="app-fontcel" viewBox="0 0 512 512" aria-hidden="true">
    <path d="M0 0H512V512H0Z" />
    <path fill="#fff" d={ICON} />
  </svg>
);

interface AppWindowProps {
  app: AppName;
  story: Story;
  scene: Scene;
  /** Not before the app has been looked at, because each one loads a Studio. */
  loaded: boolean;
  /** Changes when the session starts over, so the Studio does too. */
  run: number;
  answer: (
    args: ToolArguments["studio_state"],
  ) => StudioSnapshot | StudioUnchanged;
}

/** A chat in one of the desktop apps, with the current Fontcel Studio beside it. */
export function AppWindow({
  app,
  story,
  scene,
  loaded,
  run,
  answer,
}: AppWindowProps) {
  const { typed, sent, open, messages } = scene;
  const { title, prompt, attached } = story;
  const logRef = useRef<HTMLDivElement | null>(null);
  const paneRef = useRef<HTMLDivElement | null>(null);
  const [scale, setScale] = useState(1);

  // Only the chat scrolls, never the page around it.
  useLayoutEffect(() => {
    const log = logRef.current;
    if (log) log.scrollTop = log.scrollHeight;
  }, [messages.length, sent]);

  useLayoutEffect(() => {
    const pane = paneRef.current;
    if (!pane) return;
    const fit = () => {
      const { clientWidth: width, clientHeight: height } = pane;
      if (!width || !height) return;
      setScale(
        width >= STUDIO_NARROW
          ? Math.min(1, width / STUDIO_WIDE)
          : Math.min(1, width / COMPACT_WIDTH, height / COMPACT_HEIGHT),
      );
    };
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(pane);
    return () => observer.disconnect();
  }, []);

  const file = attached && (
    <span className="chat-file">
      <FileType size={15} strokeWidth={1.75} aria-hidden="true" />
      {attached}
    </span>
  );

  return (
    <div
      className={`app app-${app}`}
      data-sent={sent || undefined}
      data-open={open || undefined}
    >
      <div className="app-bar">
        <span className="app-lights" aria-hidden="true">
          <i />
          <i />
          <i />
        </span>
        <span className="app-title">{sent ? title : "New chat"}</span>
        <span className="app-place">{APPS[app].place}</span>
      </div>
      <div className="app-body">
        <div className="chat">
          <div
            className="chat-log"
            ref={logRef}
            role="region"
            aria-label={`Chat in ${APPS[app].name}`}
            tabIndex={0}
          >
            {sent && (
              <div className="chat-asked">
                {file}
                <p>{prompt}</p>
              </div>
            )}
            {messages.map(({ key, text, step, opens }) => (
              <p
                key={key}
                className={step ? "chat-step" : "chat-said"}
                data-step={step}
              >
                {opens && <FontcelIcon />}
                {step && !opens && (
                  <span className="chat-mark" aria-hidden="true">
                    {step === "done" && <Check size={14} strokeWidth={2.5} />}
                  </span>
                )}
                {text}
              </p>
            ))}
          </div>
          <div className="chat-box" aria-hidden="true">
            {!sent && file}
            <p className={typed ? "chat-typed" : undefined}>
              {typed ||
                (app === "claude" ? "Reply to Claude" : "Ask for changes")}
            </p>
            <Plus size={18} strokeWidth={1.75} />
            <span className="chat-send">
              <ArrowUp size={16} strokeWidth={2.25} />
            </span>
          </div>
        </div>
        <div className="app-pane" inert={!open}>
          <div className="app-pane-fixed" ref={paneRef}>
            {loaded && (
              <iframe
                key={run}
                ref={(frame: ReplayFrame | null) => {
                  if (!frame) return;
                  frame.replayStudioState = answer;
                  frame.replayInitialPanels = { inspector: false, proof: true };
                }}
                title={`Fontcel studio in ${APPS[app].name}`}
                srcDoc={STUDIO}
                style={{
                  width: `${100 / scale}%`,
                  height: `${100 / scale}%`,
                  transform: `scale(${scale})`,
                }}
              />
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
