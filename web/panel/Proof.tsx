import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { Family } from "../model.generated";

const SMALLEST = 14;
const LARGEST = 96;

let faces = 0;

/** The font on screen. The last one stays until the next one is ready. */
function useFace(otf: string): string | null {
  const [name, setName] = useState<string | null>(null);
  useEffect(() => {
    if (!otf) {
      setName(null);
      return;
    }
    faces += 1;
    const next = `Fontcel live ${faces}`;
    // Loaded from memory, because a host may refuse fonts from a data URL.
    const bytes = Uint8Array.from(atob(otf), (c) => c.charCodeAt(0));
    const face = new FontFace(next, bytes);
    let current = true;
    face.load().then(
      () => {
        if (!current) return;
        document.fonts.add(face);
        setName(next);
      },
      () => current && setName(null),
    );
    return () => {
      current = false;
      // The next font takes over first, so the line never goes blank.
      window.setTimeout(() => document.fonts.delete(face), 1000);
    };
  }, [otf]);
  return name;
}

/** Characters in order, split where the font stops having a drawing for them. */
function runsOf(family: Family): Array<{ text: string; drawn: boolean }> {
  const drawn = new Set(
    family.glyphs
      .filter((g) => g.contours.length + g.components.length > 0)
      .map((g) => g.char),
  );
  const runs: Array<{ text: string; drawn: boolean }> = [];
  for (const char of family.preview) {
    const known = drawn.has(char) || !char.trim();
    const last = runs.at(-1);
    if (last && (last.drawn === known || !char.trim())) last.text += char;
    else runs.push({ text: char, drawn: known });
  }
  return runs;
}

interface ProofProps {
  family: Family;
  otf: string;
}

/** The proof text in the font as it is saved. Missing letters are hairlines. */
export function Proof({ family, otf }: ProofProps) {
  const boxRef = useRef<HTMLDivElement | null>(null);
  const textRef = useRef<HTMLParagraphElement | null>(null);
  const face = useFace(otf);
  const runs = useMemo(() => runsOf(family), [family]);

  // The largest size at which the text still fits.
  useLayoutEffect(() => {
    const box = boxRef.current;
    const text = textRef.current;
    if (!box || !text) return;
    const fit = () => {
      let low = SMALLEST;
      let high = LARGEST;
      while (high - low > 0.5) {
        const size = (low + high) / 2;
        text.style.fontSize = `${size}px`;
        const fits =
          text.scrollWidth <= box.clientWidth &&
          text.offsetHeight <= box.clientHeight;
        if (fits) low = size;
        else high = size;
      }
      text.style.fontSize = `${low}px`;
    };
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(box);
    return () => observer.disconnect();
  }, [runs, face]);

  return (
    <section className="live-proof" aria-label="Live proof">
      <div className="live-proof-box" ref={boxRef}>
        {otf ? (
          <p ref={textRef}>
            {runs.map(({ text, drawn }, i) => (
              <span
                key={i}
                className={drawn ? undefined : "live-missing"}
                style={drawn && face ? { fontFamily: `"${face}"` } : undefined}
              >
                {text}
              </span>
            ))}
          </p>
        ) : (
          "This font cannot be set yet."
        )}
      </div>
      {otf && runs.some((run) => !run.drawn) && (
        <small>Thin letters are not drawn yet</small>
      )}
    </section>
  );
}
