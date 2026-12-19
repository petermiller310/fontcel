import {
  AudioLines,
  Check,
  ChevronLeft,
  ChevronRight,
  Code,
  MessagesSquare,
  Mic,
  PanelLeft,
  PanelRight,
  Plus,
} from "lucide-react";
import { useLayoutEffect, useRef, useState } from "react";
import type { StudioSnapshot, StudioUnchanged } from "../bridge";
import { ICON } from "../brand/identity";
import type { ToolArguments } from "../model.generated";
import type { AppName, Scene } from "./story";
import type { ReplayFrame } from "./studio-bridge";

// Simplified drawings of the two desktop apps. Only the Studio pane is the real app.

/** The Studio as it ships, put into the page by scripts/build.mjs. */
const STUDIO = JSON.parse(
  document.getElementById("studio-page")?.textContent ?? '""',
) as string;

/** Virtual desktop widths (> 960px) so the Studio shows its full wordmark and left glyph rail. */
const STUDIO_WIDE_FULL = 1030;
const STUDIO_WIDE_CLEAN = 980;
/** Below this pane width, use Studio's single-column responsive layout with comfortable virtual height. */
const STUDIO_NARROW = 560;
const STUDIO_COMPACT_WIDTH = 460;
const STUDIO_COMPACT_HEIGHT_FULL = 720;
const STUDIO_COMPACT_HEIGHT_CLEAN = 540;

/** How long each line in the sidebar is, as a share of its width. */
const MENU = [34, 46, 54, 62, 48, 40];
const CHATS = [66, 78, 58, 88, 70, 46, 82, 60];

const FontcelIcon = () => (
  <svg className="app-fontcel" viewBox="0 0 512 512" aria-hidden="true">
    <path d="M0 0H512V512H0Z" />
    <path d={ICON} />
  </svg>
);

function Sidebar({ app }: { app: AppName }) {
  return (
    <div className="app-side" aria-hidden="true">
      <div className="app-top">
        <span className="app-lights">
          <i />
          <i />
          <i />
        </span>
        <PanelLeft size={16} strokeWidth={1.75} />
        {app === "claude" ? (
          <span className="app-modes">
            <MessagesSquare size={15} strokeWidth={1.75} />
            <Code size={15} strokeWidth={1.75} />
          </span>
        ) : (
          <span className="app-arrows">
            <ChevronLeft size={16} strokeWidth={1.75} />
            <ChevronRight size={16} strokeWidth={1.75} />
          </span>
        )}
      </div>
      {app === "chatgpt" && <strong>Codex</strong>}
      <div className="app-lines app-menu">
        {MENU.map((width, i) => (
          <i key={i} style={{ width: `${width}%` }} />
        ))}
      </div>
      <div className="app-lines">
        {CHATS.map((width, i) => (
          <i key={i} style={{ width: `${width}%` }} />
        ))}
      </div>
      <div className="app-person">
        <i />
      </div>
    </div>
  );
}

interface AppWindowProps {
  app: AppName;
  title: string;
  prompt: string;
  scene: Scene;
  initialPanels?: { inspector?: boolean; proof?: boolean };
  /** Changes when the replay starts over, so the Studio does too. */
  run: number;
  answer: (
    args: ToolArguments["studio_state"],
  ) => StudioSnapshot | StudioUnchanged;
}

/** A chat in one of the desktop apps, with the current Fontcel Studio beside it. */
export function AppWindow({
  app,
  title,
  prompt,
  scene,
  initialPanels,
  run,
  answer,
}: AppWindowProps) {
  const { typed, sent, ready, open, messages } = scene;
  const logRef = useRef<HTMLDivElement | null>(null);
  const paneRef = useRef<HTMLDivElement | null>(null);
  const [scale, setScale] = useState(1);
  const studioWide =
    initialPanels?.inspector === false ? STUDIO_WIDE_CLEAN : STUDIO_WIDE_FULL;
  const compactHeight =
    initialPanels?.proof === false
      ? STUDIO_COMPACT_HEIGHT_CLEAN
      : STUDIO_COMPACT_HEIGHT_FULL;

  // Only the chat scrolls, never the page around it.
  useLayoutEffect(() => {
    const log = logRef.current;
    if (!log) return;
    const toEnd = () => {
      log.scrollTop = log.scrollHeight;
    };
    toEnd();
    const observer = new ResizeObserver(toEnd);
    observer.observe(log);
    return () => observer.disconnect();
  }, [messages.length, sent]);

  // Scale cleanly so desktop shows the full Studio and narrow viewports keep the canvas visible.
  useLayoutEffect(() => {
    const pane = paneRef.current;
    if (!pane) return;
    const fit = () => {
      const width = pane.clientWidth;
      const height = pane.clientHeight;
      if (width >= STUDIO_NARROW) {
        setScale(Math.min(1, width / studioWide));
      } else {
        const byWidth =
          width > 0 ? Math.min(1, width / STUDIO_COMPACT_WIDTH) : 1;
        const byHeight = height > 0 ? Math.min(1, height / compactHeight) : 1;
        setScale(Math.min(1, byWidth, byHeight));
      }
    };
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(pane);
    return () => observer.disconnect();
  }, [studioWide, compactHeight]);

  return (
    <div
      className={`app app-${app}`}
      data-open={open || undefined}
      data-sent={sent || undefined}
    >
      <Sidebar app={app} />
      <div className="chat">
        <div className="app-top">
          <span className="app-title">{sent ? title : "New chat"}</span>
          {!open && (
            <PanelRight size={17} strokeWidth={1.75} aria-hidden="true" />
          )}
        </div>
        <div
          className="chat-log"
          ref={logRef}
          role="region"
          aria-label="Chat"
          tabIndex={0}
        >
          <div className="chat-lines">
            {sent && <p className="chat-asked">{prompt}</p>}
            {messages.map(({ key, text, step, opens }) => (
              <p
                key={key}
                className={step ? "chat-step" : undefined}
                data-step={step}
              >
                {opens && <FontcelIcon />}
                {step && !opens && (
                  <span className="chat-mark" aria-hidden="true">
                    {step === "done" && <Check size={13} strokeWidth={2.5} />}
                  </span>
                )}
                {text}
              </p>
            ))}
          </div>
        </div>
        <div className="chat-box" aria-hidden="true">
          <p className={typed ? "chat-typed" : undefined}>
            {typed || (app === "claude" ? "Reply" : "Do anything")}
          </p>
          <Plus size={18} strokeWidth={1.75} />
          <Mic size={17} strokeWidth={1.75} />
          <span className="chat-voice">
            <AudioLines size={17} strokeWidth={1.75} />
          </span>
        </div>
      </div>
      <div className="beside" inert={!open}>
        <div className="beside-fixed">
          <div className="app-top">
            <PanelRight size={17} strokeWidth={1.75} aria-hidden="true" />
          </div>
          <div className="app-pane" ref={paneRef}>
            {ready && (
              <iframe
                key={run}
                ref={(frame: ReplayFrame | null) => {
                  if (frame) {
                    frame.replayStudioState = answer;
                    frame.replayInitialPanels = initialPanels;
                  }
                }}
                title={`Fontcel studio in ${app === "claude" ? "Claude" : "ChatGPT"}`}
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
