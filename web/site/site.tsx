import { createRoot } from "react-dom/client";
import editor from "../../docs/axis-workspace.png";
import { Wordmark } from "../brand/Wordmark";
import { Replay } from "./Replay";

// Set to "https://github.com/petermiller310/fontcel" once the repository is public.
const PUBLIC_REPO_URL: string | null = null;

const GITHUB_MARK =
  "M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38c0-.27.01-1.13.01-2.2c0-.75-.25-1.23-.54-1.48c1.78-.2 3.65-.88 3.65-3.95c0-.88-.31-1.59-.82-2.15c.08-.2.36-1.02-.08-2.12c0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61.55-2.33-.66-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.84 1.13.19.43.6 1.3 1.73.91 0 .73.01 1.33.01 1.52 0 .21-.16.46-.55.38A8.013 8.013 0 0 1 0 8c0-4.42 3.58-8 8-8Z";

const STEPS = [
  ["Ask in chat", "Describe the letters, or start from a font file or image."],
  [
    "Watch and refine",
    "Every save appears live with automated checks and full undo.",
  ],
  ["Export", "Installable OTF or TTF, or editable UFO source."],
] as const;

function GitHubMark() {
  return (
    <svg
      className="github-mark"
      viewBox="0 0 16 16"
      width={30}
      height={30}
      aria-hidden="true"
    >
      <path fill="currentColor" d={GITHUB_MARK} />
    </svg>
  );
}

function RepoStatus() {
  if (PUBLIC_REPO_URL) {
    return (
      <a
        className="top-repo top-repo-link"
        href={PUBLIC_REPO_URL}
        target="_blank"
        rel="noreferrer"
        aria-label="Fontcel on GitHub"
        title="Fontcel on GitHub"
      >
        <GitHubMark />
      </a>
    );
  }
  return (
    <span
      className="top-repo"
      role="img"
      aria-label="GitHub repository coming soon"
      title="GitHub repository coming soon"
    >
      <GitHubMark />
    </span>
  );
}

function Site() {
  return (
    <>
      <header className="top">
        <Wordmark height={56} reactive />
        <RepoStatus />
      </header>
      <main>
        <section className="intro">
          <h1>A typeface editor for your AI chat</h1>
          <p>
            A local MCP app for Claude Desktop and local Codex chats in ChatGPT
            Desktop. Ask in chat, edit by hand, and export OTF, TTF, or UFO.
          </p>
        </section>
        <Replay />
        <section className="steps">
          <h2>From prompt to font</h2>
          <ol>
            {STEPS.map(([title, text]) => (
              <li key={title}>
                <h3>{title}</h3>
                <p>{text}</p>
              </li>
            ))}
          </ol>
        </section>
        <section className="editor">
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
      </main>
    </>
  );
}

const root = document.getElementById("root");
if (root) createRoot(root).render(<Site />);
