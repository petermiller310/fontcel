import { memo, useLayoutEffect, useMemo, useRef } from "react";
import type { Family, Glyph, VerticalMetrics } from "../model.generated";
import { drawingOf, pathOf } from "./morph";
import { nameOf } from "./words";

interface TileProps {
  name: string;
  d: string;
  advance: number;
  vertical: VerticalMetrics;
  current: boolean;
  fresh: boolean;
  id: string;
  onPick: (id: string) => void;
}

const HEIGHT = 30;

const Tile = memo(function Tile({
  name,
  d,
  advance,
  vertical: { ascender, descender },
  current,
  fresh,
  id,
  onPick,
}: TileProps) {
  const tall = Math.max(1, ascender - descender);
  return (
    <button
      type="button"
      className="live-tile"
      aria-label={`Show ${name}`}
      aria-current={current || undefined}
      data-fresh={fresh || undefined}
      style={{ flexBasis: (advance * HEIGHT) / tall + 14 }}
      onClick={() => onPick(id)}
    >
      {d ? (
        <svg
          viewBox={`0 ${-ascender} ${Math.max(1, advance)} ${tall}`}
          height={HEIGHT}
          aria-hidden="true"
        >
          <path d={d} />
        </svg>
      ) : (
        <span className="live-tile-empty" aria-hidden="true">
          {name}
        </span>
      )}
    </button>
  );
});

interface LettersProps {
  family: Family;
  current: string;
  fresh: ReadonlySet<string>;
  onPick: (id: string) => void;
}

/** Every row fills the width, and the letter on the stage takes what is free. */
export function Letters({ family, current, fresh, onPick }: LettersProps) {
  const listRef = useRef<HTMLDivElement | null>(null);
  const tiles = useMemo(
    () =>
      family.glyphs.map((glyph: Glyph) => ({
        id: glyph.id,
        name: nameOf(family, glyph.id),
        d: pathOf(drawingOf(family, glyph).contours),
        advance: glyph.advance,
      })),
    [family],
  );

  // Only the list scrolls, never the page around it.
  useLayoutEffect(() => {
    const list = listRef.current;
    const tile = list?.querySelector<HTMLElement>("[aria-current]");
    if (!list || !tile) return;
    const { offsetTop, offsetHeight } = tile;
    if (offsetTop < list.scrollTop) list.scrollTop = offsetTop;
    const end = offsetTop + offsetHeight - list.clientHeight;
    if (end > list.scrollTop) list.scrollTop = end;
  }, [current, tiles.length]);

  return (
    <section className="live-letters" aria-label="Letters" ref={listRef}>
      <div className="live-tiles">
        {tiles.map((tile) => (
          <Tile
            key={tile.id}
            {...tile}
            vertical={family.vertical}
            current={tile.id === current}
            fresh={fresh.has(tile.id)}
            onPick={onPick}
          />
        ))}
      </div>
    </section>
  );
}
