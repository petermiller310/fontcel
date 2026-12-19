import { DEFAULT_WEIGHT, pathAt, type Stop } from "./interpolate";
import type { Family } from "./model.generated";

interface WeightAxisProps {
  family: Family;
  stops: Stop[];
  usable: boolean;
  weight: number;
  onWeight: (weight: number) => void;
}

/** The weight axis of the open glyph, with each master drawn at its place. */
export function WeightAxis({
  family,
  stops,
  usable,
  weight,
  onWeight,
}: WeightAxisProps) {
  const first = stops[0].weight;
  const last = stops[stops.length - 1].weight;
  const { ascender, descender } = family.vertical;
  const shares = stops.map((stop) => (stop.weight - first) / (last - first));
  // Drawings stand at their weight on the axis while there is room for that.
  const placed = shares.every((x, i) => i === 0 || x - shares[i - 1] > 0.19);
  return (
    <section className="panel" aria-label="Weight axis">
      <h3>
        Weight axis
        <output>{weight}</output>
      </h3>
      <div className={placed ? "axis-masters placed" : "axis-masters"}>
        {stops.map((stop, i) => (
          <button
            key={stop.weight}
            type="button"
            className={
              stop.weight === weight ? "axis-stop active" : "axis-stop"
            }
            title={`${stop.name}, ${stop.weight}`}
            style={
              placed
                ? {
                    left: `${shares[i] * 100}%`,
                    translate: `${shares[i] * -100}%`,
                  }
                : undefined
            }
            onClick={() => onWeight(stop.weight)}
          >
            <svg
              viewBox={`0 ${-ascender} ${Math.max(1, stop.glyph.advance)} ${ascender - descender}`}
              aria-hidden="true"
            >
              <path d={pathAt(family, stops, stop.weight)} />
            </svg>
            <span>{stop.weight}</span>
          </button>
        ))}
      </div>
      {usable ? (
        <>
          <input
            type="range"
            aria-label="Weight"
            min={first}
            max={last}
            value={weight}
            onChange={(e) => onWeight(Number(e.target.value))}
          />
          <p className="note">
            {(() => {
              const exact = stops.find((s) => s.weight === weight);
              if (exact?.sourceId) {
                return `Editing ${exact.name} (${exact.weight}) directly. Move between stops to preview interpolated weights.`;
              }
              return weight === DEFAULT_WEIGHT
                ? "Move the weight to inspect or click a master stop to edit it."
                : "Red shows the interpolated outline. Click a master stop to edit it directly.";
            })()}
          </p>
        </>
      ) : (
        <p className="note">
          The masters of this glyph do not match, so it has no weights between
          them.
        </p>
      )}
    </section>
  );
}
