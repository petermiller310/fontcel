import { Check, Copy } from "lucide-react";
import { useEffect, useState } from "react";

const WHEEL =
  "https://github.com/petermiller310/fontcel/releases/download/v0.1.0b1/fontcel-0.1.0b1-py3-none-any.whl";

const STEPS = [
  {
    title: "Install Fontcel",
    command: `uv tool install --python 3.13 ${WHEEL}`,
    note: (
      <>
        Needs{" "}
        <a href="https://docs.astral.sh/uv/getting-started/installation/">uv</a>
        .
      </>
    ),
  },
  {
    title: "Add it to Claude",
    command: "fontcel setup claude",
    note: "Then quit Claude Desktop and open it again.",
  },
  {
    title: "Add it to Codex",
    command: "fontcel setup chatgpt",
    note: "Then select Fontcel in a new local chat. Needs the Codex CLI.",
  },
  {
    title: "Or open it in your browser",
    command: "fontcel browser",
    note: "The editor works offline, without an API key.",
  },
] as const;

function CopyButton({ text, what }: { text: string; what: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), 1600);
    return () => window.clearTimeout(timer);
  }, [copied]);
  const Icon = copied ? Check : Copy;
  return (
    <button
      type="button"
      className="button"
      aria-label={`Copy the command: ${what}`}
      onClick={() => {
        navigator.clipboard.writeText(text).then(
          () => setCopied(true),
          () => setCopied(false),
        );
      }}
    >
      <Icon size={16} strokeWidth={2.5} aria-hidden="true" />
      <span aria-live="polite">{copied ? "Copied" : "Copy"}</span>
    </button>
  );
}

export function Install() {
  return (
    <section className="install" id="install">
      <h2>Install</h2>
      <ol>
        {STEPS.map(({ title, command, note }) => (
          <li key={command}>
            <div>
              <h3>{title}</h3>
              <p>{note}</p>
            </div>
            <code>{command}</code>
            <CopyButton text={command} what={title} />
          </li>
        ))}
      </ol>
    </section>
  );
}
