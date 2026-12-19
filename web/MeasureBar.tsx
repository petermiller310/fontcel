interface Part {
  key: string;
  size: number;
  ink?: boolean;
}

/**
 * A fixed measure, always filled, shared between its parts. A part that has
 * gone below nothing is a hairline in the signal color.
 */
export function MeasureBar({ parts, label }: { parts: Part[]; label: string }) {
  return (
    <span className="measure-bar" role="img" aria-label={label}>
      {parts.map(({ key, size, ink }) => (
        <span
          key={key}
          className={[
            "measure-part",
            ink && "measure-ink",
            size < 0 && "measure-owed",
          ]
            .filter(Boolean)
            .join(" ")}
          style={{ flexGrow: Math.max(0, size) }}
        />
      ))}
    </span>
  );
}
