import {
  memo,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { glyphPathData } from "./canvasGeometry";
import type { Family, Glyph } from "./model.generated";

/** Share of a row that stays free for the letter being worked on. */
const SLACK = 0.2;
const NARROWEST = 34;

function glyphLabelForTile(glyph: Glyph): string {
  if (glyph.char === " ") return "sp";
  return glyph.char || glyph.name || glyph.id;
}

const GlyphThumb = memo(function GlyphThumb({
  glyph,
  family,
}: {
  glyph: Glyph;
  family: Family;
}) {
  const d = glyphPathData(family, glyph);
  if (!d)
    return (
      <span className="thumb-empty" aria-hidden="true">
        {glyph.char === " " ? "␣" : glyph.char || "–"}
      </span>
    );
  const { ascender, descender } = family.vertical;
  return (
    <svg
      className="thumb-svg"
      viewBox={`0 ${-ascender} ${Math.max(glyph.advance, 1)} ${Math.max(1, ascender - descender)}`}
      aria-hidden="true"
    >
      <path d={d} fillRule="nonzero" />
    </svg>
  );
});

interface Row {
  glyphs: Glyph[];
  widths: number[];
}

/** Break the glyphs into rows by the width each one needs. */
function breakRows(glyphs: Glyph[], measure: number, scale: number): Row[] {
  const rows: Row[] = [];
  let used = Infinity;
  for (const glyph of glyphs) {
    const width = Math.min(
      measure,
      Math.max(NARROWEST, glyph.advance * scale + 12),
    );
    if (used + width > measure * (1 - SLACK)) {
      rows.push({ glyphs: [], widths: [] });
      used = 0;
    }
    const row = rows[rows.length - 1];
    row.glyphs.push(glyph);
    row.widths.push(width);
    used += width;
  }
  return rows;
}

interface GlyphListProps {
  family: Family;
  glyphs: Glyph[];
  activeId: string;
  fresh: Map<string, string>;
  flagged: Set<string>;
  onPick: (id: string) => void;
}

/** Every row fills the list. The glyph being worked on takes the free space. */
export function GlyphList({
  family,
  glyphs,
  activeId,
  fresh,
  flagged,
  onPick,
}: GlyphListProps) {
  const listRef = useRef<HTMLDivElement | null>(null);
  const [measure, setMeasure] = useState(0);
  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const observer = new ResizeObserver(([entry]) =>
      setMeasure(entry.contentRect.width),
    );
    observer.observe(list);
    setMeasure(list.clientWidth);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const list = listRef.current;
    if (!list || !activeId) return;
    const activeEl =
      list.querySelector<HTMLButtonElement>(".glyph-tile.active");
    if (!activeEl) return;
    const listRect = list.getBoundingClientRect();
    const itemRect = activeEl.getBoundingClientRect();
    if (listRect.height > 0) {
      if (itemRect.top < listRect.top) {
        list.scrollTop -= listRect.top - itemRect.top;
      } else if (itemRect.bottom > listRect.bottom) {
        list.scrollTop += itemRect.bottom - listRect.bottom;
      }
    }
    if (listRect.width > 0) {
      if (itemRect.left < listRect.left) {
        list.scrollLeft -= listRect.left - itemRect.left;
      } else if (itemRect.right > listRect.right) {
        list.scrollLeft += itemRect.right - listRect.right;
      }
    }
    if (
      document.activeElement &&
      list.contains(document.activeElement) &&
      document.activeElement !== activeEl
    ) {
      activeEl.focus({ preventScroll: true });
    }
  }, [activeId]);

  const count = family.glyphs.length;
  const height = count <= 12 ? 88 : count <= 48 ? 64 : 46;
  const { ascender, descender } = family.vertical;
  const scale = height / Math.max(1, ascender - descender);
  const rows = useMemo(
    () => breakRows(glyphs, measure || 240, scale),
    [glyphs, measure, scale],
  );

  return (
    <div className="glyph-grid" ref={listRef}>
      {rows.map((row) => (
        <GlyphRow
          key={row.glyphs[0].id}
          row={row}
          family={family}
          fresh={fresh}
          flagged={flagged}
          height={height}
          onPick={onPick}
          activeId={row.glyphs.some((g) => g.id === activeId) ? activeId : ""}
        />
      ))}
      {glyphs.length === 0 && (
        <p className="list-empty">No glyph matches this filter.</p>
      )}
    </div>
  );
}

const GlyphRow = memo(function GlyphRow({
  family,
  row,
  activeId,
  fresh,
  flagged,
  height,
  onPick,
}: Omit<GlyphListProps, "glyphs"> & { row: Row; height: number }) {
  return (
    <div className="glyph-row">
      {row.glyphs.map((g, i) => (
        <button
          key={g.id}
          type="button"
          data-glyph-id={g.id}
          className={[
            "glyph-tile",
            g.id === activeId && "active",
            fresh.has(g.id) && "fresh",
          ]
            .filter(Boolean)
            .join(" ")}
          aria-pressed={g.id === activeId}
          title={
            fresh.has(g.id) ? `Just changed by ${fresh.get(g.id)}` : undefined
          }
          style={{
            flexBasis: row.widths[i],
            flexGrow: !activeId ? row.widths[i] : g.id === activeId ? 1 : 0,
          }}
          onClick={() => onPick(g.id)}
        >
          <span className="thumb" style={{ height }}>
            <GlyphThumb glyph={g} family={family} />
          </span>
          <span className="tile-meta">
            <strong>{glyphLabelForTile(g)}</strong>
            <span>{g.advance}</span>
          </span>
          {flagged.has(g.id) && (
            <span className="issue-dot" title="Critique issue" />
          )}
        </button>
      ))}
    </div>
  );
});
