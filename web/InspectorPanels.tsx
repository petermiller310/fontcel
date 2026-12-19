import type { ActivityEntry, StudioSnapshot } from "./bridge";
import { useState } from "react";
import type { Family, Glyph, Operation } from "./model.generated";

function ago(seconds: number) {
  if (seconds < 60) return "now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h`;
  return `${Math.floor(seconds / 86400)}d`;
}

export function ActivityPanel({
  entries,
  now,
  glyphLabel,
  follow,
  onFollow,
  onPick,
  onCompare,
}: {
  entries: ActivityEntry[];
  now: number;
  glyphLabel: (id: string) => string;
  follow: boolean;
  onFollow: (on: boolean) => void;
  onPick: (glyphId: string) => void;
  onCompare?: () => void;
}) {
  return (
    <section className="panel" aria-label="Activity">
      <h3>
        Activity
        <span className="activity-header-actions">
          {onCompare && entries.length > 0 && (
            <button
              type="button"
              className="pill activity-compare-btn"
              onClick={onCompare}
              title="Compare compiled exports across revisions"
            >
              Compare
            </button>
          )}
          <label className="follow-toggle">
            <input
              type="checkbox"
              checked={follow}
              onChange={(e) => onFollow(e.target.checked)}
            />
            Follow
          </label>
        </span>
      </h3>
      {entries.length === 0 ? (
        <p className="note">Changes show up here as they are saved.</p>
      ) : (
        <ul className="activity-list">
          {entries.slice(0, 6).map((entry) => (
            <li key={entry.revision}>
              <div className="activity-head">
                <strong>{entry.author}</strong>
                <span>{ago(now - entry.at)}</span>
              </div>
              <div className="activity-label">{entry.label}</div>
              {entry.glyphs.length > 0 && (
                <div className="activity-glyphs">
                  {entry.glyphs.slice(0, 14).map((id) => (
                    <button key={id} type="button" onClick={() => onPick(id)}>
                      {glyphLabel(id)}
                    </button>
                  ))}
                  {entry.glyphs.length > 14 && (
                    <span>+{entry.glyphs.length - 14}</span>
                  )}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

interface ReviewProps {
  glyph: Glyph;
  onCommit: (label: string, operations: Operation[]) => Promise<boolean>;
  busy: boolean;
}

function ReviewForm({ glyph, onCommit, busy }: ReviewProps) {
  const [status, setStatus] = useState(glyph.status);
  const [note, setNote] = useState(glyph.note ?? "");
  const label = glyph.char || glyph.name || glyph.id;
  return (
    <form
      className="review-form"
      onSubmit={(event) => {
        event.preventDefault();
        void onCommit(`Review ${label}`, [
          { op: "set_glyph_info", glyph: glyph.id, status, note },
        ]);
      }}
    >
      <label>
        Review status · {label}
        <select
          value={status ?? ""}
          onChange={(event) =>
            setStatus((event.target.value || null) as Glyph["status"])
          }
        >
          <option value="">Unassigned</option>
          <option value="draft">Draft</option>
          <option value="review">Needs review</option>
          <option value="approved">Approved</option>
        </select>
      </label>
      <textarea
        className="fea-editor"
        aria-label="Glyph note"
        placeholder="Glyph note"
        rows={2}
        maxLength={4000}
        value={note}
        onChange={(event) => setNote(event.target.value)}
      />
      <button
        className="btn-subtle"
        disabled={
          busy ||
          ((status ?? null) === (glyph.status ?? null) &&
            note === (glyph.note ?? ""))
        }
      >
        Save review
      </button>
    </form>
  );
}

export function ReviewPanel({
  family,
  glyph,
  onPick,
  ...props
}: ReviewProps & { family: Family; onPick: (id: string) => void }) {
  const queue = family.glyphs.filter((g) => g.status === "review");
  const index = queue.indexOf(glyph);
  const next = queue[index + 1] ?? queue[0];
  return (
    <details className="panel inspector-disclosure">
      <summary>
        <span>Glyph review</span>
        <span className="summary-meta">{queue.length} pending</span>
      </summary>
      <div className="disclosure-body">
        <ReviewForm
          key={JSON.stringify([glyph.id, glyph.status, glyph.note])}
          glyph={glyph}
          {...props}
        />
        {next && next !== glyph && (
          <button className="btn-subtle" onClick={() => onPick(next.id)}>
            Next pending · {next.char || next.name || next.id}
          </button>
        )}
      </div>
    </details>
  );
}

export function CritiquePanel({
  family,
  critique,
  onPick,
}: {
  family: Family;
  critique: StudioSnapshot["critique"];
  onPick: (glyphId: string) => void;
}) {
  const total = Object.values(critique.counts).reduce((a, b) => a + b, 0);
  return (
    <details className="panel inspector-disclosure">
      <summary>
        <span>Measured checks</span>
        <output>
          {critique.score}/100
          {total > 0 && ` (${total})`}
        </output>
      </summary>
      <div className="disclosure-body">
        <div className="metric-chips">
          <span>
            Stem{" "}
            {critique.stem_metrics.uppercase_vertical_median ??
              critique.stem_metrics.lowercase_vertical_median ??
              "–"}
            u
          </span>
          <span>Contrast {critique.stem_metrics.contrast_ratio ?? "–"}</span>
          <span>Cap OV {critique.overshoot.cap_top_overshoot ?? "–"}u</span>
        </div>
        {total > critique.top_issues.length && (
          <p className="note">
            Showing the top {critique.top_issues.length} of {total} checks
            flagged.
          </p>
        )}
        {critique.top_issues.length === 0 ? (
          <p className="note">No critique issues detected.</p>
        ) : (
          <ul className="issue-list">
            {critique.top_issues.map((issue, idx) => (
              <li key={idx}>
                <button
                  type="button"
                  className={`issue-item sev-${issue.severity}`}
                  onClick={() => {
                    if (
                      issue.glyph &&
                      family.glyphs.some((g) => g.id === issue.glyph)
                    ) {
                      onPick(issue.glyph);
                    }
                  }}
                >
                  <span className="issue-kind">
                    {issue.char || issue.glyph
                      ? `${issue.char || issue.glyph} · `
                      : ""}
                    {issue.kind}
                  </span>
                  <span className="issue-detail">{issue.message}</span>
                  <span className="sr-only">Severity: {issue.severity}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </details>
  );
}

export function FontInfoPanel({
  family,
  revision,
  onCommit,
}: {
  family: Family;
  revision: number;
  onCommit: (label: string, ops: Operation[]) => void;
}) {
  return (
    <details className="panel inspector-disclosure">
      <summary>
        <span>Font info &amp; metrics</span>
        <span className="summary-meta">{family.face_info.style}</span>
      </summary>
      <div className="disclosure-body">
        <div className="field-grid">
          <label>
            Family
            <input
              key={`name-${revision}`}
              defaultValue={family.name}
              aria-label="Family name"
              onBlur={(e) => {
                const next = e.target.value.trim();
                if (next && next !== family.name) {
                  onCommit("Rename family", [
                    {
                      op: "set_font_info",
                      family_name: next,
                      info: family.face_info,
                    },
                  ]);
                }
              }}
            />
          </label>
          <label>
            Style
            <input
              key={`style-${revision}`}
              defaultValue={family.face_info.style}
              aria-label="Style name"
              onBlur={(e) => {
                const next = e.target.value.trim();
                if (next && next !== family.face_info.style) {
                  onCommit("Update style", [
                    {
                      op: "set_font_info",
                      info: { ...family.face_info, style: next },
                    },
                  ]);
                }
              }}
            />
          </label>
          {(
            [
              ["Cap", "cap_height"],
              ["x-Height", "x_height"],
              ["Ascender", "ascender"],
              ["Descender", "descender"],
            ] as const
          ).map(([label, key]) => (
            <label key={key}>
              {label}
              <input
                type="number"
                key={`${key}-${revision}`}
                defaultValue={family.vertical[key]}
                onBlur={(e) => {
                  const val = Number(e.target.value);
                  if (Number.isFinite(val) && val !== family.vertical[key]) {
                    onCommit(`Update ${key}`, [
                      {
                        op: "vertical_metrics",
                        metrics: {
                          ...family.vertical,
                          [key]: Math.round(val),
                        },
                      },
                    ]);
                  }
                }}
              />
            </label>
          ))}
          <label>
            Line gap
            <input
              type="number"
              key={`gap-${revision}`}
              defaultValue={family.face_info.line_gap}
              onBlur={(e) => {
                const val = Number(e.target.value);
                if (
                  Number.isFinite(val) &&
                  val >= 0 &&
                  val !== family.face_info.line_gap
                ) {
                  onCommit("Update line gap", [
                    {
                      op: "set_font_info",
                      info: {
                        ...family.face_info,
                        line_gap: Math.round(val),
                      },
                    },
                  ]);
                }
              }}
            />
          </label>
          <label className="checkbox-field">
            <input
              type="checkbox"
              checked={family.face_info.is_monospace}
              onChange={(e) =>
                onCommit("Toggle monospace", [
                  {
                    op: "set_font_info",
                    info: {
                      ...family.face_info,
                      is_monospace: e.target.checked,
                    },
                  },
                ])
              }
            />
            Monospace
          </label>
        </div>
        <details className="more-meta">
          <summary>OpenType &amp; Foundry Metadata</summary>
          <div className="field-grid">
            <label>
              UPM
              <input
                type="number"
                aria-label="Units per em"
                key={`upm-${revision}`}
                defaultValue={family.units_per_em ?? 1000}
                onBlur={(e) => {
                  const val = Math.round(Number(e.target.value));
                  if (
                    Number.isFinite(val) &&
                    val >= 16 &&
                    val <= 16384 &&
                    val !== (family.units_per_em ?? 1000)
                  ) {
                    onCommit(`Set UPM ${val}`, [
                      {
                        op: "set_font_info",
                        units_per_em: val,
                        info: family.face_info,
                      },
                    ]);
                  }
                }}
              />
            </label>
            <label>
              Version
              <input
                key={`ver-${revision}`}
                aria-label="Font version"
                defaultValue={family.face_info.version}
                onBlur={(e) => {
                  const val = e.target.value.trim();
                  if (
                    /^[0-9]{1,5}\.[0-9]{3}$/.test(val) &&
                    val !== family.face_info.version
                  ) {
                    onCommit("Update version", [
                      {
                        op: "set_font_info",
                        info: { ...family.face_info, version: val },
                      },
                    ]);
                  }
                }}
              />
            </label>
            <label>
              Weight
              <input
                type="number"
                aria-label="Weight class"
                key={`wcls-${revision}`}
                defaultValue={family.face_info.weight_class}
                onBlur={(e) => {
                  const val = Math.max(
                    1,
                    Math.min(1000, Math.round(Number(e.target.value))),
                  );
                  if (
                    Number.isFinite(val) &&
                    val !== family.face_info.weight_class
                  ) {
                    onCommit("Update weight class", [
                      {
                        op: "set_font_info",
                        info: { ...family.face_info, weight_class: val },
                      },
                    ]);
                  }
                }}
              />
            </label>
            <label>
              Width
              <input
                type="number"
                aria-label="Width class"
                key={`wdcls-${revision}`}
                defaultValue={family.face_info.width_class ?? 5}
                onBlur={(e) => {
                  const val = Math.max(
                    1,
                    Math.min(9, Math.round(Number(e.target.value))),
                  );
                  if (
                    Number.isFinite(val) &&
                    val !== (family.face_info.width_class ?? 5)
                  ) {
                    onCommit("Update width class", [
                      {
                        op: "set_font_info",
                        info: { ...family.face_info, width_class: val },
                      },
                    ]);
                  }
                }}
              />
            </label>
            <label>
              Italic°
              <input
                type="number"
                step="0.5"
                aria-label="Italic angle"
                key={`ital-${revision}`}
                defaultValue={family.face_info.italic_angle}
                onBlur={(e) => {
                  const val = Number(e.target.value);
                  if (
                    Number.isFinite(val) &&
                    val >= -90 &&
                    val <= 90 &&
                    val !== family.face_info.italic_angle
                  ) {
                    onCommit("Update italic angle", [
                      {
                        op: "set_font_info",
                        info: { ...family.face_info, italic_angle: val },
                      },
                    ]);
                  }
                }}
              />
            </label>
            <label>
              Vendor ID
              <input
                maxLength={4}
                aria-label="Vendor ID"
                key={`vend-${revision}`}
                defaultValue={family.face_info.vendor_id ?? "FNCL"}
                onBlur={(e) => {
                  const val = e.target.value.trim().slice(0, 4);
                  if (val && val !== (family.face_info.vendor_id ?? "FNCL")) {
                    onCommit("Update vendor ID", [
                      {
                        op: "set_font_info",
                        info: { ...family.face_info, vendor_id: val },
                      },
                    ]);
                  }
                }}
              />
            </label>
            <label>
              Designer
              <input
                aria-label="Designer"
                key={`des-${revision}`}
                defaultValue={family.face_info.designer}
                onBlur={(e) => {
                  const val = e.target.value.trim();
                  if (val !== family.face_info.designer) {
                    onCommit("Update designer", [
                      {
                        op: "set_font_info",
                        info: { ...family.face_info, designer: val },
                      },
                    ]);
                  }
                }}
              />
            </label>
            <label>
              Foundry
              <input
                aria-label="Manufacturer"
                key={`mfg-${revision}`}
                defaultValue={family.face_info.manufacturer}
                onBlur={(e) => {
                  const val = e.target.value.trim();
                  if (val !== family.face_info.manufacturer) {
                    onCommit("Update manufacturer", [
                      {
                        op: "set_font_info",
                        info: { ...family.face_info, manufacturer: val },
                      },
                    ]);
                  }
                }}
              />
            </label>
            <label>
              Copyright
              <input
                aria-label="Copyright"
                key={`cpr-${revision}`}
                defaultValue={family.face_info.copyright}
                onBlur={(e) => {
                  const val = e.target.value.trim();
                  if (val !== family.face_info.copyright) {
                    onCommit("Update copyright", [
                      {
                        op: "set_font_info",
                        info: { ...family.face_info, copyright: val },
                      },
                    ]);
                  }
                }}
              />
            </label>
            <label>
              License
              <input
                aria-label="License"
                key={`lic-${revision}`}
                defaultValue={family.face_info.license_text}
                onBlur={(e) => {
                  const val = e.target.value.trim();
                  if (val !== family.face_info.license_text) {
                    onCommit("Update license", [
                      {
                        op: "set_font_info",
                        info: { ...family.face_info, license_text: val },
                      },
                    ]);
                  }
                }}
              />
            </label>
            <label className="checkbox-field">
              <input
                type="checkbox"
                checked={family.face_info.use_typo_metrics !== false}
                onChange={(e) =>
                  onCommit("Toggle USE_TYPO_METRICS", [
                    {
                      op: "set_font_info",
                      info: {
                        ...family.face_info,
                        use_typo_metrics: e.target.checked,
                      },
                    },
                  ])
                }
              />
              Use typo metrics
            </label>
            <label className="checkbox-field">
              <input
                type="checkbox"
                checked={family.face_info.remove_overlap_on_export !== false}
                onChange={(e) =>
                  onCommit("Toggle overlap removal", [
                    {
                      op: "set_font_info",
                      info: {
                        ...family.face_info,
                        remove_overlap_on_export: e.target.checked,
                      },
                    },
                  ])
                }
              />
              Flatten overlap
            </label>
            <label className="checkbox-field">
              <input
                type="checkbox"
                checked={Boolean(family.face_info.emit_legacy_kern)}
                onChange={(e) =>
                  onCommit("Toggle legacy kern table", [
                    {
                      op: "set_font_info",
                      info: {
                        ...family.face_info,
                        emit_legacy_kern: e.target.checked,
                      },
                    },
                  ])
                }
              />
              Legacy kern
            </label>
          </div>
        </details>
      </div>
    </details>
  );
}
