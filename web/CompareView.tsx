import { base64ToBytes } from "./mcpClient";
import { ArrowLeft, ExternalLink, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  call,
  embedded,
  type CompareRevisionsResult,
  type DiffLocationResult,
} from "./bridge";
import type { Family } from "./model.generated";

type CompareFormat =
  "auto" | "ttf" | "otf" | "woff2" | "variable_ttf" | "variable_otf";

interface CompareViewProps {
  projectId: string;
  family: Family;
  revision: number;
  onOpenGlyph: (glyphId: string) => void;
  onSwitchToFonts?: () => void;
  onClose: () => void;
  onNotify: (msg: string) => void;
  onFail: (err: unknown) => void;
}

function formatMetricVal(value: unknown): string {
  if (value === null || value === undefined) return "–";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function variationSettingsCss(
  coords: Record<string, number> | undefined,
): string | undefined {
  if (!coords) return undefined;
  const entries = Object.entries(coords);
  if (entries.length === 0) return undefined;
  return entries.map(([tag, val]) => `"${tag}" ${val}`).join(", ");
}

function defaultCompareSpecimen(family: Family): string {
  const drawn = family.glyphs
    .filter((g) => g.char && g.contours.length + g.components.length > 0)
    .map((g) => g.char);
  const drawnSet = new Set(drawn);
  const preview = (family.preview || "").trim();
  if (preview) {
    const letters = Array.from(preview).filter((ch) => ch !== " ");
    const covered = letters.filter((ch) => drawnSet.has(ch)).length;
    if (letters.length > 0 && covered * 2 >= letters.length) {
      return preview;
    }
  }
  if (drawn.length > 0) {
    return drawn.slice(0, 24).join("");
  }
  return preview || "Hamburgefontsiv 0123456789";
}

export function CompareView({
  projectId,
  family,
  revision,
  onOpenGlyph,
  onSwitchToFonts,
  onClose,
  onNotify,
  onFail,
}: CompareViewProps) {
  const [beforeRev, setBeforeRev] = useState<number | null>(null);
  const [afterRev, setAfterRev] = useState<number | null>(null);
  const [format, setFormat] = useState<CompareFormat>("auto");
  const [loading, setLoading] = useState(false);
  const [htmlLoading, setHtmlLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<CompareRevisionsResult | null>(null);
  const [activeLocIdx, setActiveLocIdx] = useState(0);
  const [proofMode, setProofMode] = useState<"overlay" | "side">("overlay");
  const [specimen, setSpecimen] = useState(() =>
    defaultCompareSpecimen(family),
  );
  const [fontFaces, setFontFaces] = useState<{
    before: string;
    after: string;
  } | null>(null);

  const runCompare = useCallback(
    async (opts?: {
      before?: number | null;
      after?: number | null;
      fmt?: CompareFormat;
      html?: boolean;
    }) => {
      const targetBefore = opts && "before" in opts ? opts.before : beforeRev;
      const targetAfter = opts && "after" in opts ? opts.after : afterRev;
      const targetFmt = opts?.fmt ?? format;
      const wantHtml = Boolean(opts?.html);
      if (wantHtml) setHtmlLoading(true);
      else setLoading(true);
      setError(null);
      try {
        const res = await call("compare_revisions", {
          project_id: projectId,
          before_revision: targetBefore ?? undefined,
          after_revision: targetAfter ?? undefined,
          format: targetFmt,
          html_report: wantHtml,
          include_preview_fonts: true,
        });
        setReport(res);
        setActiveLocIdx(0);
        if (typeof res.before_revision === "number") {
          setBeforeRev(res.before_revision);
        }
        if (typeof res.after_revision === "number") {
          setAfterRev(res.after_revision);
        }
        if (wantHtml && res.html_report) {
          if (!embedded && res.html_report.download_url) {
            window.open(res.html_report.download_url, "_blank", "noopener");
          }
          onNotify(
            `Saved ${res.html_report.engine} HTML diff: ${res.html_report.filename}`,
          );
        }
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        setError(msg);
        onFail(err);
      } finally {
        setLoading(false);
        setHtmlLoading(false);
      }
    },
    [projectId, beforeRev, afterRev, format, onNotify, onFail],
  );

  // Reset revision selection when switching projects or after a new revision arrives.
  useEffect(() => {
    setBeforeRev(null);
    setAfterRev(null);
    void runCompare({ before: null, after: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, revision]);

  // Register live before/after @font-face instances for visual overlay/side-by-side proofing.
  useEffect(() => {
    const pf = report?.preview_fonts;
    if (!pf || typeof FontFace === "undefined") {
      setFontFaces(null);
      return;
    }
    let cancelled = false;
    const stamp = `${projectId}-${report?.before_revision ?? 0}-${report?.after_revision ?? 0}-${Date.now()}`;
    const nameBefore = `fc-diff-b-${stamp}`;
    const nameAfter = `fc-diff-a-${stamp}`;
    const fBefore = new FontFace(nameBefore, base64ToBytes(pf.before_base64));
    const fAfter = new FontFace(nameAfter, base64ToBytes(pf.after_base64));
    Promise.all([fBefore.load(), fAfter.load()])
      .then(([loadedB, loadedA]) => {
        if (cancelled) return;
        document.fonts.add(loadedB);
        document.fonts.add(loadedA);
        setFontFaces({ before: nameBefore, after: nameAfter });
      })
      .catch(() => {
        if (!cancelled) setFontFaces(null);
      });
    return () => {
      cancelled = true;
      document.fonts.delete(fBefore);
      document.fonts.delete(fAfter);
    };
  }, [
    projectId,
    report?.preview_fonts,
    report?.before_revision,
    report?.after_revision,
  ]);

  const activeLocation: DiffLocationResult | null = useMemo(() => {
    if (!report || report.locations.length === 0) return null;
    return report.locations[activeLocIdx] ?? report.locations[0];
  }, [report, activeLocIdx]);

  const glyphIdByNameOrChar = useMemo(() => {
    const map = new Map<string, string>();
    for (const g of family.glyphs) {
      map.set(g.id, g.id);
      if (g.name) map.set(g.name, g.id);
      if (g.char) map.set(g.char, g.id);
    }
    return map;
  }, [family.glyphs]);

  const revisions = report?.available_revisions ?? [];
  const hasMasters = family.masters.length > 0;
  const varCss = variationSettingsCss(activeLocation?.coords);

  return (
    <section className="compare-view" aria-label="Compare revisions">
      <div className="compare-head">
        <div className="compare-controls">
          <button
            type="button"
            className="pill"
            onClick={onClose}
            aria-label="Back to editor"
          >
            <ArrowLeft size={13} />
            <span>Editor</span>
          </button>
          {onSwitchToFonts && (
            <div className="segments" role="group" aria-label="Comparison mode">
              <button
                type="button"
                className="pill"
                aria-pressed={false}
                onClick={onSwitchToFonts}
              >
                Fonts
              </button>
              <button type="button" className="pill active" aria-pressed={true}>
                Revisions
              </button>
            </div>
          )}
          <label className="compare-select">
            <span>Before</span>
            <select
              aria-label="Before revision"
              value={beforeRev ?? ""}
              disabled={loading || revisions.length === 0}
              onChange={(e) => {
                const next = Number(e.target.value);
                setBeforeRev(next);
                void runCompare({ before: next });
              }}
            >
              {revisions.map((r) => (
                <option key={r.revision} value={r.revision}>
                  r{r.revision} · {r.label}
                </option>
              ))}
            </select>
          </label>
          <label className="compare-select">
            <span>After</span>
            <select
              aria-label="After revision"
              value={afterRev ?? ""}
              disabled={loading || revisions.length === 0}
              onChange={(e) => {
                const next = Number(e.target.value);
                setAfterRev(next);
                void runCompare({ after: next });
              }}
            >
              {revisions.map((r) => (
                <option key={r.revision} value={r.revision}>
                  r{r.revision} · {r.label}
                  {r.current ? " (current)" : ""}
                </option>
              ))}
            </select>
          </label>
          <label className="compare-select">
            <span>Format</span>
            <select
              aria-label="Compare export format"
              value={format}
              disabled={loading}
              onChange={(e) => {
                const next = e.target.value as CompareFormat;
                setFormat(next);
                void runCompare({ fmt: next });
              }}
            >
              <option value="auto">Auto</option>
              <option value="ttf">TTF</option>
              <option value="otf">OTF</option>
              <option value="woff2">WOFF2</option>
              {hasMasters && (
                <>
                  <option value="variable_ttf">Variable TTF</option>
                  <option value="variable_otf">Variable CFF2</option>
                </>
              )}
            </select>
          </label>
        </div>
        <div className="compare-actions">
          <button
            type="button"
            className="pill"
            disabled={loading}
            onClick={() => void runCompare()}
            title="Re-run comparison"
          >
            <RefreshCw size={12} />
            <span>{loading ? "Comparing…" : "Refresh"}</span>
          </button>
          <button
            type="button"
            className="pill"
            disabled={loading || htmlLoading}
            onClick={() => void runCompare({ html: true })}
            title="Generate interactive HTML diff report"
          >
            <ExternalLink size={12} />
            <span>{htmlLoading ? "Saving…" : "HTML report"}</span>
          </button>
        </div>
      </div>

      {error && (
        <div className="compare-error" role="alert">
          {error}
        </div>
      )}

      {report && (
        <div className="compare-body">
          <div className="compare-banner">
            <div className="compare-overview">
              <strong>{report.summary.overview}</strong>
              <span className="compare-engine-badge">
                {report.engine === "diffenator3"
                  ? `Diffenator3${report.diffenator3.version ? ` · ${report.diffenator3.version}` : ""}`
                  : "Built-in binary diff"}
              </span>
              {report.format && (
                <span className="compare-meta-tag">
                  {report.format.toUpperCase()}
                </span>
              )}
            </div>
            {!report.diffenator3.available && (
              <details className="compare-setup">
                <summary>Enable Google Fonts Diffenator3</summary>
                <p>
                  Install <code>diffenator3</code> from{" "}
                  <code>github.com/googlefonts/diffenator3/releases</code> or
                  run <code>cargo install diffenator3</code> (or set{" "}
                  <code>FONTCEL_DIFFENATOR3</code>) for pixel-level word
                  diffing, Shaperglot language checks, and Diffenator3 HTML
                  reports.
                </p>
              </details>
            )}
            <div className="metric-chips">
              <span>Modified {report.summary.counts.modified_glyphs}</span>
              <span>
                Cmap +{report.summary.counts.added_glyphs} / −
                {report.summary.counts.removed_glyphs}
              </span>
              <span>Kerning {report.summary.counts.kerning_changes}</span>
              <span>Metrics {report.summary.counts.metric_changes}</span>
              <span>Words {report.summary.counts.word_diffs}</span>
              {report.critique_delta && (
                <span>
                  Critique {report.critique_delta.score_before} →{" "}
                  {report.critique_delta.score_after} (
                  {report.critique_delta.score_delta >= 0 ? "+" : ""}
                  {report.critique_delta.score_delta})
                </span>
              )}
            </div>
          </div>

          {report.locations.length > 1 && (
            <div
              className="compare-locations"
              role="tablist"
              aria-label="Variable locations"
            >
              {report.locations.map((loc, idx) => (
                <button
                  key={loc.location}
                  type="button"
                  role="tab"
                  aria-selected={idx === activeLocIdx}
                  className={idx === activeLocIdx ? "pill active" : "pill"}
                  onClick={() => setActiveLocIdx(idx)}
                >
                  {loc.location}
                  {loc.modified_glyph_count > 0 &&
                    ` (${loc.modified_glyph_count})`}
                </button>
              ))}
            </div>
          )}

          {fontFaces && (
            <div className="compare-specimen-card">
              <div className="compare-specimen-bar">
                <div
                  className="segments"
                  role="group"
                  aria-label="Comparison preview mode"
                >
                  <button
                    type="button"
                    className={proofMode === "overlay" ? "pill active" : "pill"}
                    aria-pressed={proofMode === "overlay"}
                    onClick={() => setProofMode("overlay")}
                  >
                    Overlay
                  </button>
                  <button
                    type="button"
                    className={proofMode === "side" ? "pill active" : "pill"}
                    aria-pressed={proofMode === "side"}
                    onClick={() => setProofMode("side")}
                  >
                    Side by side
                  </button>
                </div>
                <input
                  className="compare-specimen-input"
                  aria-label="Comparison specimen text"
                  value={specimen}
                  onChange={(e) => setSpecimen(e.target.value)}
                />
                {proofMode === "overlay" && (
                  <span className="compare-legend">
                    <span className="legend-before">
                      r{report.before_revision}
                    </span>
                    <span className="legend-after">
                      r{report.after_revision}
                    </span>
                  </span>
                )}
              </div>
              {proofMode === "overlay" ? (
                <div className="compare-overlay">
                  <div
                    className="compare-layer-before"
                    style={{
                      fontFamily: `"${fontFaces.before}", sans-serif`,
                      fontVariationSettings: varCss,
                    }}
                  >
                    {specimen}
                  </div>
                  <div
                    className="compare-layer-after"
                    style={{
                      fontFamily: `"${fontFaces.after}", sans-serif`,
                      fontVariationSettings: varCss,
                    }}
                  >
                    {specimen}
                  </div>
                </div>
              ) : (
                <div className="compare-side-grid">
                  <div>
                    <div className="compare-side-label">
                      {report.before.label}
                    </div>
                    <div
                      className="compare-side-sample"
                      style={{
                        fontFamily: `"${fontFaces.before}", sans-serif`,
                        fontVariationSettings: varCss,
                      }}
                    >
                      {specimen}
                    </div>
                  </div>
                  <div>
                    <div className="compare-side-label">
                      {report.after.label}
                    </div>
                    <div
                      className="compare-side-sample"
                      style={{
                        fontFamily: `"${fontFaces.after}", sans-serif`,
                        fontVariationSettings: varCss,
                      }}
                    >
                      {specimen}
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          {activeLocation && (
            <div className="compare-sections">
              <section className="compare-section">
                <h4>
                  Modified glyphs ({activeLocation.modified_glyph_count})
                  {activeLocation.location !== "default" &&
                    ` · ${activeLocation.location}`}
                </h4>
                {activeLocation.glyphs.length === 0 ? (
                  <p className="note">No glyph outline or metric changes.</p>
                ) : (
                  <div className="compare-glyph-list">
                    {activeLocation.glyphs.map((g) => {
                      const targetId =
                        glyphIdByNameOrChar.get(g.glyph) ??
                        (g.char ? glyphIdByNameOrChar.get(g.char) : undefined);
                      return (
                        <button
                          key={g.glyph}
                          type="button"
                          className="compare-glyph-row"
                          disabled={!targetId}
                          onClick={() => {
                            if (targetId) onOpenGlyph(targetId);
                          }}
                          title={
                            targetId
                              ? `Open ${g.char || g.glyph} in editor`
                              : g.glyph
                          }
                        >
                          <strong className="compare-glyph-char">
                            {g.char || g.glyph}
                          </strong>
                          <span className="compare-glyph-name">{g.glyph}</span>
                          <span className="compare-glyph-metrics">
                            adv {g.advance_before}→{g.advance_after}
                            {g.advance_delta !== 0 &&
                              ` (${g.advance_delta > 0 ? "+" : ""}${g.advance_delta})`}
                            {g.outline_changed ? " · outline" : ""}
                            {g.differing_pixels > 0
                              ? ` · ${g.differing_pixels}px`
                              : ""}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </section>

              {activeLocation.kerning.total_changes > 0 && (
                <section className="compare-section">
                  <h4>Kerning ({activeLocation.kerning.total_changes})</h4>
                  <ul className="compare-list">
                    {activeLocation.kerning.modified.map((k) => (
                      <li key={`m-${k.pair}`}>
                        <strong>{k.pair}</strong>
                        <span>
                          {k.before} → {k.after} ({k.delta > 0 ? "+" : ""}
                          {k.delta}u)
                        </span>
                      </li>
                    ))}
                    {activeLocation.kerning.added.map((k) => (
                      <li key={`a-${k.pair}`}>
                        <strong>+{k.pair}</strong>
                        <span>{k.value}u</span>
                      </li>
                    ))}
                    {activeLocation.kerning.removed.map((k) => (
                      <li key={`r-${k.pair}`}>
                        <strong>−{k.pair}</strong>
                        <span>was {k.value}u</span>
                      </li>
                    ))}
                  </ul>
                </section>
              )}

              {activeLocation.words.length > 0 && (
                <section className="compare-section">
                  <h4>Shaped words ({activeLocation.word_diff_count})</h4>
                  <ul className="compare-list">
                    {activeLocation.words.map((w) => (
                      <li key={w.word}>
                        <strong>{w.word}</strong>
                        <span>
                          width {w.width_before}→{w.width_after}
                          {w.width_delta !== 0 &&
                            ` (${w.width_delta > 0 ? "+" : ""}${w.width_delta}u)`}
                          {w.differing_pixels > 0 &&
                            ` · ${w.differing_pixels}px`}
                        </span>
                      </li>
                    ))}
                  </ul>
                </section>
              )}

              {report.metrics.length > 0 && (
                <section className="compare-section">
                  <h4>Metrics &amp; metadata ({report.metrics.length})</h4>
                  <ul className="compare-list">
                    {report.metrics.map((m) => (
                      <li key={m.field}>
                        <strong>{m.field}</strong>
                        <span>
                          {formatMetricVal(m.before)} →{" "}
                          {formatMetricVal(m.after)}
                        </span>
                      </li>
                    ))}
                  </ul>
                </section>
              )}

              {report.critique_delta &&
                (report.critique_delta.resolved_issues.length > 0 ||
                  report.critique_delta.new_issues.length > 0) && (
                  <section className="compare-section">
                    <h4>Critique changes</h4>
                    <ul className="compare-list">
                      {report.critique_delta.resolved_issues.map((it, i) => (
                        <li key={`res-${i}`} className="compare-resolved">
                          <strong>
                            Resolved{it.glyph ? ` · ${it.glyph}` : ""}
                          </strong>
                          <span>{it.message}</span>
                        </li>
                      ))}
                      {report.critique_delta.new_issues.map((it, i) => (
                        <li key={`new-${i}`} className="compare-regressed">
                          <strong>New{it.glyph ? ` · ${it.glyph}` : ""}</strong>
                          <span>{it.message}</span>
                        </li>
                      ))}
                    </ul>
                  </section>
                )}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
