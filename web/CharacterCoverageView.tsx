import { Plus, X } from "lucide-react";
import {
  memo,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import { glyphPathData } from "./canvasGeometry";
import { MeasureBar } from "./MeasureBar";
import type { Family } from "./model.generated";
import {
  buildCoverage,
  COVERAGE_PRESET_ORDER,
  REPERTOIRE_PRESETS,
  type CoverageItem,
  type CoverageTargetId,
} from "./repertoire";

type CoverageFilter = "all" | "gaps" | "drawn";

interface CharacterCoverageViewProps {
  family: Family;
  targetId: CoverageTargetId;
  activeGlyphId: string;
  busy: boolean;
  onTargetChange: (targetId: CoverageTargetId) => void;
  onOpenGlyph: (glyphId: string) => void;
  onAddCharacter: (ch: string) => Promise<void>;
  onCloseView: () => void;
}

const CoverageGlyphArt = memo(function CoverageGlyphArt({
  family,
  item,
}: {
  family: Family;
  item: CoverageItem;
}) {
  const glyph = item.glyph;
  const d = glyph ? glyphPathData(family, glyph) : "";
  if (item.state === "drawn" && glyph) {
    if (item.intentionallyBlank && !d) {
      return (
        <span className="cov-blank" aria-hidden="true">
          <span className="cov-blank-mark">{item.displayLabel}</span>
          <span className="cov-blank-width">{glyph.advance}</span>
        </span>
      );
    }
    const { ascender, descender } = family.vertical;
    const width = Math.max(glyph.advance, 1);
    const height = Math.max(1, ascender - descender);
    return (
      <svg
        className="cov-svg"
        viewBox={`0 ${-ascender} ${width} ${height}`}
        aria-hidden="true"
      >
        <path d={d} fillRule="nonzero" />
      </svg>
    );
  }

  // Empty placeholder or missing: explicitly rendered as non-font UI reference
  // (never via the project's @font-face) so it cannot be mistaken for drawn ink.
  return (
    <span
      className={
        item.state === "missing"
          ? "cov-ref cov-ref-missing"
          : "cov-ref cov-ref-placeholder"
      }
      data-fallback="ui-reference"
      aria-hidden="true"
    >
      {item.char === " "
        ? "␣"
        : item.char === "\u00a0"
          ? "⍽"
          : item.displayLabel}
    </span>
  );
});

function stateDescription(item: CoverageItem): string {
  if (item.state === "drawn") {
    if (item.intentionallyBlank) {
      return `In project (intentionally blank, advance ${item.glyph?.advance ?? 0}). Click to open in editor.`;
    }
    return "Drawn in project. Click to open in editor.";
  }
  if (item.state === "placeholder") {
    return "Undrawn placeholder in project (no outline yet). Click to draw in editor.";
  }
  return "Missing from project (shown in UI reference font, not in font). Click to inspect or add.";
}

function groupStatusText(
  total: number,
  drawn: number,
  placeholders: number,
  missing: number,
): string {
  if (missing === 0 && placeholders === 0) return `all ${total} drawn`;
  const parts: string[] = [];
  if (missing > 0) parts.push(`${missing} missing`);
  if (placeholders > 0) parts.push(`${placeholders} empty`);
  return `${drawn}/${total} drawn · ${parts.join(" · ")}`;
}

function matchesFilter(item: CoverageItem, filter: CoverageFilter): boolean {
  if (filter === "all") return true;
  if (filter === "drawn") return item.state === "drawn";
  return item.state !== "drawn";
}

export function CharacterCoverageView({
  family,
  targetId,
  activeGlyphId,
  busy,
  onTargetChange,
  onOpenGlyph,
  onAddCharacter,
  onCloseView,
}: CharacterCoverageViewProps) {
  const [filter, setFilter] = useState<CoverageFilter>("all");
  const [customText, setCustomText] = useState("");
  const [selectedMissing, setSelectedMissing] = useState<CoverageItem | null>(
    null,
  );
  const rootRef = useRef<HTMLDivElement | null>(null);
  const addBtnRef = useRef<HTMLButtonElement | null>(null);

  const summary = useMemo(
    () => buildCoverage(family, targetId, customText),
    [family, targetId, customText],
  );

  // Clear selected missing banner automatically once that character is added
  useEffect(() => {
    if (!selectedMissing) return;
    const stillMissing = summary.groups.some((group) =>
      group.items.some(
        (item) => item.key === selectedMissing.key && item.state === "missing",
      ),
    );
    if (!stillMissing) setSelectedMissing(null);
  }, [summary, selectedMissing]);

  const gapCount = summary.missingCount + summary.placeholderCount;
  const projectTargetCount = new Set(family.repertoire ?? []).size;

  const visibleGroups = useMemo(
    () =>
      summary.groups
        .map((group) => ({
          ...group,
          visibleItems: group.items.filter((item) =>
            matchesFilter(item, filter),
          ),
        }))
        .filter((group) => group.visibleItems.length > 0),
    [summary.groups, filter],
  );

  const visibleExtras = useMemo(
    () => summary.extraItems.filter((item) => matchesFilter(item, filter)),
    [summary.extraItems, filter],
  );

  function handleCellClick(item: CoverageItem) {
    if (item.glyph) {
      setSelectedMissing(null);
      onOpenGlyph(item.glyph.id);
      return;
    }
    setSelectedMissing(item);
  }

  function handleGridKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key === "Escape") {
      e.preventDefault();
      if (selectedMissing) setSelectedMissing(null);
      else onCloseView();
      return;
    }
    if (
      ![
        "ArrowRight",
        "ArrowLeft",
        "ArrowDown",
        "ArrowUp",
        "Home",
        "End",
      ].includes(e.key)
    ) {
      return;
    }
    const target = e.target as HTMLElement | null;
    if (!target || !target.classList.contains("cov-cell")) return;
    const container = rootRef.current;
    if (!container) return;
    const cells = Array.from(
      container.querySelectorAll<HTMLButtonElement>(".cov-cell"),
    );
    const idx = cells.indexOf(target as HTMLButtonElement);
    if (idx === -1) return;

    e.preventDefault();
    let nextIdx = idx;
    if (e.key === "ArrowRight") nextIdx = Math.min(cells.length - 1, idx + 1);
    else if (e.key === "ArrowLeft") nextIdx = Math.max(0, idx - 1);
    else if (e.key === "Home") nextIdx = 0;
    else if (e.key === "End") nextIdx = cells.length - 1;
    else {
      const rect = cells[idx].getBoundingClientRect();
      const cx = rect.left + rect.width / 2;
      const goingDown = e.key === "ArrowDown";
      const candidates = cells
        .map((el, i) => ({ i, r: el.getBoundingClientRect() }))
        .filter(({ r }) =>
          goingDown ? r.top >= rect.bottom - 2 : r.bottom <= rect.top + 2,
        );
      if (candidates.length > 0) {
        const targetRowY = goingDown
          ? Math.min(...candidates.map((c) => c.r.top))
          : Math.max(...candidates.map((c) => c.r.bottom));
        const sameRow = candidates.filter((c) =>
          goingDown
            ? Math.abs(c.r.top - targetRowY) < 12
            : Math.abs(c.r.bottom - targetRowY) < 12,
        );
        sameRow.sort(
          (a, b) =>
            Math.abs(a.r.left + a.r.width / 2 - cx) -
            Math.abs(b.r.left + b.r.width / 2 - cx),
        );
        nextIdx = sameRow[0].i;
      }
    }
    if (nextIdx !== idx) {
      cells[nextIdx].focus();
      cells[nextIdx].scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }

  return (
    <section
      className="coverage-view"
      aria-label="Character coverage"
      ref={rootRef}
      onKeyDown={handleGridKeyDown}
    >
      <div className="coverage-head">
        <div className="coverage-controls">
          <label className="coverage-target-label">
            <span>Target</span>
            <select
              aria-label="Coverage target"
              value={summary.targetId}
              onChange={(e) => {
                setSelectedMissing(null);
                onTargetChange(e.target.value as CoverageTargetId);
              }}
            >
              {summary.hasProjectTarget && (
                <option value="project">
                  Project repertoire ({projectTargetCount})
                </option>
              )}
              {COVERAGE_PRESET_ORDER.map((id) => (
                <option key={id} value={id}>
                  {REPERTOIRE_PRESETS[id].label} (
                  {Array.from(REPERTOIRE_PRESETS[id].chars).length})
                </option>
              ))}
              <option value="custom">Custom text…</option>
            </select>
          </label>
          {summary.targetId === "custom" && (
            <input
              type="text"
              className="coverage-custom-input"
              aria-label="Custom coverage text"
              placeholder="Paste text or characters to check (e.g. 45° × 2 ≠ 90)"
              value={customText}
              onChange={(e) => {
                setSelectedMissing(null);
                setCustomText(e.target.value);
              }}
            />
          )}
          <div
            className="segments coverage-filter"
            role="group"
            aria-label="Filter characters"
          >
            <button
              type="button"
              className={filter === "all" ? "pill active" : "pill"}
              aria-pressed={filter === "all"}
              onClick={() => setFilter("all")}
            >
              All ({summary.total})
            </button>
            <button
              type="button"
              className={filter === "gaps" ? "pill active" : "pill"}
              aria-pressed={filter === "gaps"}
              onClick={() => setFilter("gaps")}
            >
              Missing &amp; empty ({gapCount})
            </button>
            <button
              type="button"
              className={filter === "drawn" ? "pill active" : "pill"}
              aria-pressed={filter === "drawn"}
              onClick={() => setFilter("drawn")}
            >
              Drawn ({summary.drawnCount})
            </button>
          </div>
        </div>

        <div className="coverage-meta-row">
          <div className="coverage-summary" role="status">
            <div className="coverage-counts">
              <strong>
                {summary.drawnCount} of {summary.total} drawn
              </strong>
              {summary.missingCount === 0 && summary.placeholderCount === 0 ? (
                <span className="cov-complete">
                  Complete in {summary.targetLabel}
                </span>
              ) : (
                <>
                  {summary.missingCount > 0 && (
                    <span className="cov-stat-missing">
                      {summary.missingCount} missing
                    </span>
                  )}
                  {summary.placeholderCount > 0 && (
                    <span className="cov-stat-placeholder">
                      {summary.placeholderCount} empty
                    </span>
                  )}
                </>
              )}
              {summary.extraItems.length > 0 && (
                <span className="cov-stat-extra">
                  +{summary.extraItems.length} extra in project
                </span>
              )}
            </div>
            {summary.total > 0 && (
              <MeasureBar
                label={`${summary.drawnCount} of ${summary.total} target characters drawn`}
                parts={[
                  { key: "drawn", size: summary.drawnCount, ink: true },
                  {
                    key: "gaps",
                    size: summary.missingCount + summary.placeholderCount,
                  },
                ]}
              />
            )}
          </div>

          <div className="coverage-legend" aria-label="Status key">
            <span
              className="legend-item"
              title="Project glyph rendered from its real outline"
            >
              <span className="legend-swatch swatch-drawn" aria-hidden="true" />
              Real outline
            </span>
            <span
              className="legend-item"
              title="Empty placeholder glyph in project (not yet drawn)"
            >
              <span
                className="legend-swatch swatch-placeholder"
                aria-hidden="true"
              />
              Empty
            </span>
            <span
              className="legend-item"
              title="Missing from project (shown in UI reference font, not in your font)"
            >
              <span
                className="legend-swatch swatch-missing"
                aria-hidden="true"
              />
              Missing (UI ref)
            </span>
          </div>
        </div>

        {selectedMissing && (
          <div
            className="coverage-missing-bar"
            role="region"
            aria-label="Selected missing character"
          >
            <span className="cov-missing-preview" aria-hidden="true">
              {selectedMissing.displayLabel}
            </span>
            <div className="cov-missing-meta">
              <strong>
                {selectedMissing.displayLabel} · {selectedMissing.codeLabel}
              </strong>
              <span>
                Not in project (shown in UI reference font). Add a placeholder
                glyph to start drawing it.
              </span>
            </div>
            <button
              ref={addBtnRef}
              type="button"
              className="btn-primary"
              disabled={busy}
              onClick={() => void onAddCharacter(selectedMissing.char)}
            >
              <Plus size={13} /> Add {selectedMissing.displayLabel}
            </button>
            <button
              type="button"
              className="icon-btn"
              aria-label="Dismiss missing character details"
              onClick={() => setSelectedMissing(null)}
            >
              <X size={14} />
            </button>
          </div>
        )}
      </div>

      <div className="coverage-body">
        {visibleGroups.length === 0 && visibleExtras.length === 0 ? (
          <p className="coverage-empty-note">
            {filter === "gaps"
              ? `No missing or empty characters in ${summary.targetLabel}.`
              : filter === "drawn"
                ? `No drawn characters yet in ${summary.targetLabel}.`
                : "No characters to display for this target."}
          </p>
        ) : (
          <>
            {visibleGroups.map((group) => (
              <section
                key={group.id}
                className="coverage-group"
                aria-label={group.title}
              >
                <div className="coverage-group-head">
                  <h3>{group.title}</h3>
                  <span
                    className={
                      group.missingCount > 0
                        ? "cov-group-stat has-missing"
                        : "cov-group-stat"
                    }
                  >
                    {groupStatusText(
                      group.items.length,
                      group.drawnCount,
                      group.placeholderCount,
                      group.missingCount,
                    )}
                  </span>
                </div>
                <div className="coverage-grid">
                  {group.visibleItems.map((item) => {
                    const isActive =
                      item.glyph !== null && item.glyph.id === activeGlyphId;
                    const isSelectedMissing =
                      selectedMissing?.key === item.key &&
                      item.state === "missing";
                    return (
                      <button
                        key={item.key}
                        type="button"
                        className={[
                          "cov-cell",
                          `cov-${item.state}`,
                          isActive && "active",
                          isSelectedMissing && "selected-missing",
                        ]
                          .filter(Boolean)
                          .join(" ")}
                        data-state={item.state}
                        data-char={item.char}
                        data-glyph-id={item.glyph?.id ?? undefined}
                        aria-pressed={isActive || isSelectedMissing}
                        aria-label={`${item.displayLabel} ${item.codeLabel}: ${stateDescription(item)}`}
                        title={`${item.displayLabel} ${item.codeLabel} — ${stateDescription(item)}`}
                        onClick={() => handleCellClick(item)}
                      >
                        <span className="cov-art">
                          <CoverageGlyphArt family={family} item={item} />
                        </span>
                        <span className="cov-meta">
                          <strong>{item.displayLabel}</strong>
                          {item.state === "placeholder" && (
                            <span className="cov-tag">empty</span>
                          )}
                          {item.state === "missing" && (
                            <span className="cov-tag cov-tag-missing">
                              miss
                            </span>
                          )}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </section>
            ))}

            {visibleExtras.length > 0 && (
              <section
                className="coverage-group coverage-group-extra"
                aria-label="Also in project"
              >
                <div className="coverage-group-head">
                  <h3>Also in project</h3>
                  <span className="cov-group-stat">
                    {visibleExtras.length} outside {summary.targetLabel}
                  </span>
                </div>
                <div className="coverage-grid">
                  {visibleExtras.map((item) => {
                    const isActive =
                      item.glyph !== null && item.glyph.id === activeGlyphId;
                    return (
                      <button
                        key={item.key}
                        type="button"
                        className={[
                          "cov-cell",
                          `cov-${item.state}`,
                          isActive && "active",
                        ]
                          .filter(Boolean)
                          .join(" ")}
                        data-state={item.state}
                        data-char={item.char}
                        data-glyph-id={item.glyph?.id ?? undefined}
                        aria-pressed={isActive}
                        aria-label={`${item.displayLabel} ${item.codeLabel}: ${stateDescription(item)}`}
                        title={`${item.displayLabel} ${item.codeLabel} — ${stateDescription(item)}`}
                        onClick={() => handleCellClick(item)}
                      >
                        <span className="cov-art">
                          <CoverageGlyphArt family={family} item={item} />
                        </span>
                        <span className="cov-meta">
                          <strong>{item.displayLabel}</strong>
                          {item.state === "placeholder" && (
                            <span className="cov-tag">empty</span>
                          )}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </section>
            )}
          </>
        )}
      </div>
    </section>
  );
}
