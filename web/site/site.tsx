import { Pause, Play } from "lucide-react";
import { useState } from "react";
import { createRoot } from "react-dom/client";
import editor from "../../docs/axis-workspace.png";
import { Wordmark } from "../brand/Wordmark";
import { calm } from "./calm";
import { Film } from "./Film";
import { Glimpse } from "./Glimpse";
import { Install } from "./Install";
import { Overlay } from "./Overlay";
import { Replay } from "./Replay";

function Header() {
  return (
    <header className="top">
      <nav aria-label="On this page">
        <a href="#demo">Demo</a>
        <a href="#compare">Compare</a>
        <a href="#edit">Edit</a>
        <a href="#install">Install</a>
      </nav>
      <Wordmark height={44} reactive />
      <a
        className="top-repo"
        href="https://github.com/petermiller310/fontcel"
        target="_blank"
        rel="noopener noreferrer"
      >
        GitHub
      </a>
    </header>
  );
}

function Site() {
  const [playing, setPlaying] = useState(() => !calm());
  const Icon = playing ? Pause : Play;
  return (
    <>
      <Header />
      <main>
        <section className="intro">
          <div className="plate intro-film">
            <Film reel="film" playing={playing} />
            <button
              type="button"
              className="film-pause"
              aria-label={playing ? "Pause the letters" : "Play the letters"}
              onClick={() => setPlaying(!playing)}
            >
              <Icon size={16} fill="currentColor" aria-hidden="true" />
            </button>
          </div>
          <div className="intro-title">
            <h1>
              <span>A typeface editor</span> <span>for your AI chat</span>
            </h1>
          </div>
          <div className="intro-about">
            <p>
              <span>
                Ask Claude or Codex for letters, change them by hand, export a
                font.
              </span>{" "}
              <span>Fontcel is an MCP app that runs on your own computer.</span>
            </p>
            <a className="button button-first" href="#install">
              Install Fontcel
            </a>
          </div>
          <Glimpse />
        </section>

        <Replay />

        <section className="compare" id="compare">
          <div className="head">
            <h2>Compare any two saves</h2>
          </div>
          <Overlay playing={playing} />
        </section>

        <section className="plate editor" id="edit">
          <div>
            <h2>Edit by hand, too</h2>
            <p>
              Open the full editor in chat or your browser. Drag points, adjust
              spacing, and proof live on the same drawing as your assistant.
            </p>
          </div>
          <img
            src={editor}
            width={2560}
            height={1640}
            alt="The Fontcel editor, with a grid of letters, the outline of a g with its points, and a line of text set in the font"
          />
        </section>

        <Install />
        <Film reel="march" playing={playing} />
      </main>
    </>
  );
}

const root = document.getElementById("root");
if (root) createRoot(root).render(<Site />);
