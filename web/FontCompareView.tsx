import { base64ToBytes } from "./mcpClient";
import {
  AlertTriangle,
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Columns2,
  Moon,
  Plus,
  RefreshCw,
  Rows3,
  Sun,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  call,
  type ProjectPreview,
  type ProjectSummary,
  type StudioSnapshot,
} from "./bridge";
import {
  baseFamilyDisplayLabel,
  findSiblingGroupIds,
  formatCodePoint,
  MAX_COMPARE_FONTS,
  pickDefaultSampleText,
  segmentSampleForFont,
} from "./compareFonts";
import type { Family } from "./model.generated";

const SIZE_PRESETS = [24, 36, 48, 72] as const;
// The server answers a preview read within a few seconds (a font that is still
// compiling comes back pending), so this only guards against a stalled host.
const PREVIEW_TIMEOUT_MS = 45000;
const PENDING_RETRY_MS = 1200;
const SAMPLE_PRESETS: ReadonlyArray<{ label: string; text: string }> = [
  {
    label: "Math",
    text: "MathMigo 37 + 48 = 85  1/2 = 2/4  6 × 7 − 9 ÷ 3",
  },
  {
    label: "Pangram",
    text: "The quick brown fox jumps over 0123456789",
  },
  {
    label: "Mixed",
    text: "Hamburgefontsiv AaBbGgRrSs 0123456789",
  },
];

interface FontCompareViewProps {
  activeProjectId: string;
  activeFamily: Family;
  projects: ProjectSummary[];
  selectedIds: string[];
  onSelectedIdsChange: (ids: string[]) => void;
  onOpenProject: (projectId: string) => void;
  onSwitchToRevisions: () => void;
  onClose: () => void;
  onFail: (err: unknown) => void;
}

function faceKeyOf(p: ProjectPreview): string {
  const safeId = p.project_id.replace(/[^A-Za-z0-9]/g, "");
  return `FontcelCmp_${safeId}_r${p.revision}_s${p.sequence}`;
}

function isBlankChar(ch: string): boolean {
  return ch === " " || ch === "\u00a0" || ch === "\u1680" || ch === "\u3000";
}

function snapshotToPreview(snap: StudioSnapshot): ProjectPreview {
  const fam = snap.family;
  const drawn = new Set<string>();
  const placeholders = new Set<string>();
  let drawnCount = 0;
  for (const g of fam.glyphs) {
    const hasInk = g.contours.length + g.components.length > 0;
    const isDrawn = hasInk || (Boolean(g.char) && isBlankChar(g.char));
    if (isDrawn) drawnCount += 1;
    const chars = new Set<string>();
    if (g.char) chars.add(g.char);
    for (const cp of g.unicodes ?? []) {
      chars.add(String.fromCodePoint(cp));
    }
    for (const ch of chars) {
      if (isDrawn) drawn.add(ch);
      else placeholders.add(ch);
    }
  }
  for (const ch of drawn) placeholders.delete(ch);
  return {
    project_id: snap.project_id,
    name: fam.name,
    revision: snap.revision,
    sequence: snap.sequence,
    available: Boolean(snap.font_otf_base64) && !snap.font_build_error,
    units_per_em: fam.units_per_em ?? 1000,
    vertical: fam.vertical,
    style: fam.face_info.style,
    weight_class: fam.face_info.weight_class,
    is_monospace: fam.face_info.is_monospace,
    preview: fam.preview,
    masters_count: fam.masters.length,
    glyph_count: fam.glyphs.length,
    drawn_count: drawnCount,
    drawn_chars: Array.from(drawn).join(""),
    placeholder_chars: Array.from(placeholders).join(""),
    font_otf_base64: snap.font_otf_base64,
    font_build_error: snap.font_build_error ?? null,
    font_features: snap.font_features ?? [],
  };
}

function unavailablePreview(pid: string, err: unknown): ProjectPreview {
  const msg = err instanceof Error ? err.message : String(err);
  return {
    project_id: pid,
    name: pid,
    revision: 0,
    sequence: 0,
    available: false,
    error: msg || "Preview unavailable.",
    glyph_count: 0,
    drawn_count: 0,
    drawn_chars: "",
    placeholder_chars: "",
    font_otf_base64: "",
    font_build_error: msg || "Preview unavailable.",
    font_features: [],
  };
}

export function FontCompareView({
  activeProjectId,
  activeFamily,
  projects,
  selectedIds,
  onSelectedIdsChange,
  onOpenProject,
  onSwitchToRevisions,
  onClose,
  onFail,
}: FontCompareViewProps) {
  const [previewsById, setPreviewsById] = useState<
    Record<string, ProjectPreview>
  >({});
  const [inFlightCount, setInFlightCount] = useState(0);
  const loading = inFlightCount > 0;
  const [sampleText, setSampleText] = useState(() =>
    pickDefaultSampleText(activeFamily, []),
  );
  const [sampleEdited, setSampleEdited] = useState(false);
  const [fontSize, setFontSize] = useState(44);
  const [layout, setLayout] = useState<"side" | "stacked">("side");
  const [dark, setDark] = useState(false);
  const [showMetrics, setShowMetrics] = useState(true);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerQuery, setPickerQuery] = useState("");
  const [loadedFaces, setLoadedFaces] = useState<
    Record<string, { status: "ready" | "error"; name?: string; error?: string }>
  >({});

  const pickerRef = useRef<HTMLDivElement | null>(null);
  const faceObjectsRef = useRef<Map<string, FontFace>>(new Map());
  const mountedRef = useRef(true);
  // Latest request token per project: a newer request for the same font wins.
  const inFlightRef = useRef<Map<string, number>>(new Map());
  const requestSeqRef = useRef(0);
  const retryTimersRef = useRef<Map<string, number>>(new Map());
  const previewsRef = useRef(previewsById);
  const selectedIdsRef = useRef(selectedIds);
  const onFailRef = useRef(onFail);

  useEffect(() => {
    previewsRef.current = previewsById;
    selectedIdsRef.current = selectedIds;
    onFailRef.current = onFail;
  });

  useEffect(() => {
    mountedRef.current = true;
    const timers = retryTimersRef.current;
    const inFlight = inFlightRef.current;
    return () => {
      mountedRef.current = false;
      for (const timer of timers.values()) window.clearTimeout(timer);
      timers.clear();
      inFlight.clear();
    };
  }, []);

  // Close picker on outside click or Escape.
  useEffect(() => {
    if (!pickerOpen) return;
    const onPointerDown = (e: PointerEvent) => {
      if (pickerRef.current && !pickerRef.current.contains(e.target as Node)) {
        setPickerOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setPickerOpen(false);
      }
    };
    window.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown, true);
    };
  }, [pickerOpen]);

  // Current revisions of every project, from the live project list.
  const revByProjectId = useMemo(() => {
    const map = new Map<string, number>();
    for (const p of projects) map.set(p.id, p.revision);
    return map;
  }, [projects]);

  // Each font is read on its own, so a large imported font that takes a while
  // to compile never holds back (or times out) the previews of the others.
  const fetchPreview = useCallback(async function fetchOne(pid: string) {
    const retry = retryTimersRef.current.get(pid);
    if (retry !== undefined) {
      window.clearTimeout(retry);
      retryTimersRef.current.delete(pid);
    }
    const token = (requestSeqRef.current += 1);
    inFlightRef.current.set(pid, token);
    setInFlightCount(inFlightRef.current.size);

    let entry: ProjectPreview;
    let failure: unknown = null;
    try {
      const res = await call(
        "studio_state",
        { project_id: pid, preview_projects: [pid] },
        { timeoutMs: PREVIEW_TIMEOUT_MS },
      );
      if ("mode" in res && res.mode === "previews") {
        entry =
          res.previews.find((p) => p.project_id === pid) ??
          unavailablePreview(pid, "Server returned no preview for this font.");
      } else if (!res.unchanged && !("mode" in res)) {
        // An older running connector ignores preview_projects and answers with
        // the project's full snapshot instead.
        entry = snapshotToPreview(res);
      } else {
        entry = unavailablePreview(
          pid,
          "Server did not return a font snapshot.",
        );
      }
    } catch (err) {
      failure = err;
      entry = unavailablePreview(pid, err);
    }

    if (!mountedRef.current || inFlightRef.current.get(pid) !== token) return;
    inFlightRef.current.delete(pid);
    setInFlightCount(inFlightRef.current.size);
    setPreviewsById((prev) => ({ ...prev, [pid]: entry }));
    if (failure) onFailRef.current(failure);
    if (entry.pending) {
      // Still compiling on the server (its build carries on between requests).
      const timer = window.setTimeout(() => {
        retryTimersRef.current.delete(pid);
        if (mountedRef.current && selectedIdsRef.current.includes(pid)) {
          void fetchOne(pid);
        }
      }, PENDING_RETRY_MS);
      retryTimersRef.current.set(pid, timer);
    }
  }, []);

  // Read previews for fonts that are new to the comparison or have changed.
  useEffect(() => {
    for (const pid of selectedIds) {
      const have = previewsRef.current[pid];
      const rev = revByProjectId.get(pid);
      // A pending retry can expire while its card is deselected.
      const stale =
        !have || have.pending || (rev !== undefined && have.revision !== rev);
      if (
        stale &&
        !inFlightRef.current.has(pid) &&
        !retryTimersRef.current.has(pid)
      ) {
        void fetchPreview(pid);
      }
    }
  }, [selectedIds, revByProjectId, fetchPreview]);

  const refreshAll = () => {
    for (const pid of selectedIds) void fetchPreview(pid);
  };

  const activePreviews = useMemo(
    () =>
      selectedIds
        .map((id) => previewsById[id])
        .filter((p): p is ProjectPreview => Boolean(p)),
    [selectedIds, previewsById],
  );

  useEffect(() => {
    if (sampleEdited) return;
    setSampleText(
      pickDefaultSampleText(
        activeFamily,
        activePreviews.filter((p) => !p.pending),
      ),
    );
  }, [activePreviews, activeFamily, sampleEdited]);

  // Register live FontFace instances for every loaded preview and clean up stale ones.
  useEffect(() => {
    if (typeof FontFace === "undefined") return;
    const neededKeys = new Set<string>();

    for (const preview of activePreviews) {
      if (!preview.available || !preview.font_otf_base64) continue;
      const key = faceKeyOf(preview);
      neededKeys.add(key);
      if (faceObjectsRef.current.has(key)) continue;

      try {
        const face = new FontFace(key, base64ToBytes(preview.font_otf_base64));
        faceObjectsRef.current.set(key, face);
        // Settle by face identity, not by effect run: this effect re-runs
        // whenever another preview arrives, and a large face that is still
        // decoding must still be marked ready when it finishes.
        const current = () =>
          mountedRef.current && faceObjectsRef.current.get(key) === face;
        void face.load().then(
          (loaded) => {
            if (!current()) return;
            document.fonts.add(loaded);
            setLoadedFaces((prev) => ({
              ...prev,
              [key]: { status: "ready", name: key },
            }));
          },
          (err: unknown) => {
            if (!current()) return;
            faceObjectsRef.current.delete(key);
            const msg =
              err instanceof Error
                ? err.message
                : "Browser could not load compiled font";
            setLoadedFaces((prev) => ({
              ...prev,
              [key]: { status: "error", error: msg },
            }));
          },
        );
      } catch (err) {
        const msg =
          err instanceof Error ? err.message : "Could not decode font preview";
        setLoadedFaces((prev) => ({
          ...prev,
          [key]: { status: "error", error: msg },
        }));
      }
    }

    for (const [key, face] of Array.from(faceObjectsRef.current.entries())) {
      if (!neededKeys.has(key)) {
        document.fonts.delete(face);
        faceObjectsRef.current.delete(key);
      }
    }
  }, [activePreviews]);

  // Clean up all registered FontFaces on unmount.
  useEffect(() => {
    const map = faceObjectsRef.current;
    return () => {
      for (const face of map.values()) {
        document.fonts.delete(face);
      }
      map.clear();
    };
  }, []);

  const siblingGroupIds = useMemo(
    () => findSiblingGroupIds(activeProjectId, projects),
    [activeProjectId, projects],
  );
  const siblingGroupLabel = useMemo(() => {
    const active = projects.find((p) => p.id === activeProjectId);
    return active ? baseFamilyDisplayLabel(active.name) : "";
  }, [activeProjectId, projects]);

  const filteredProjects = useMemo(() => {
    const q = pickerQuery.trim().toLowerCase();
    return projects.filter(
      (p) =>
        !q ||
        p.name.toLowerCase().includes(q) ||
        p.id.toLowerCase().includes(q),
    );
  }, [projects, pickerQuery]);

  const toggleProject = (pid: string) => {
    if (selectedIds.includes(pid)) {
      if (selectedIds.length <= 1) return;
      onSelectedIdsChange(selectedIds.filter((id) => id !== pid));
    } else if (selectedIds.length < MAX_COMPARE_FONTS) {
      onSelectedIdsChange([...selectedIds, pid]);
    }
  };

  const moveProject = (pid: string, delta: -1 | 1) => {
    const idx = selectedIds.indexOf(pid);
    const nextIdx = idx + delta;
    if (idx < 0 || nextIdx < 0 || nextIdx >= selectedIds.length) return;
    const next = [...selectedIds];
    const [item] = next.splice(idx, 1);
    next.splice(nextIdx, 0, item);
    onSelectedIdsChange(next);
  };

  const allSiblingsSelected =
    siblingGroupIds.length >= 2 &&
    siblingGroupIds
      .slice(0, MAX_COMPARE_FONTS)
      .every((id) => selectedIds.includes(id));

  const projectById = useMemo(() => {
    const map = new Map<string, ProjectSummary>();
    for (const p of projects) map.set(p.id, p);
    return map;
  }, [projects]);

  return (
    <section
      className={dark ? "fcompare-view fcompare-dark" : "fcompare-view"}
      aria-label="Compare fonts"
    >
      <div className="fcompare-head">
        <div className="fcompare-head-left">
          <button
            type="button"
            className="pill"
            onClick={onClose}
            aria-label="Back to editor"
          >
            <ArrowLeft size={13} />
            <span>Editor</span>
          </button>
          <div className="segments" role="group" aria-label="Comparison mode">
            <button type="button" className="pill active" aria-pressed={true}>
              Fonts
            </button>
            <button
              type="button"
              className="pill"
              aria-pressed={false}
              onClick={onSwitchToRevisions}
            >
              Revisions
            </button>
          </div>
          <span className="fcompare-count">
            {selectedIds.length} {selectedIds.length === 1 ? "font" : "fonts"}
          </span>
        </div>

        <div className="fcompare-head-right">
          <div className="segments" role="group" aria-label="Comparison layout">
            <button
              type="button"
              className={layout === "side" ? "pill active" : "pill"}
              aria-pressed={layout === "side"}
              title="Side-by-side columns"
              onClick={() => setLayout("side")}
            >
              <Columns2 size={13} />
              <span className="fcompare-btn-label">Side by side</span>
            </button>
            <button
              type="button"
              className={layout === "stacked" ? "pill active" : "pill"}
              aria-pressed={layout === "stacked"}
              title="Stacked full-width rows"
              onClick={() => setLayout("stacked")}
            >
              <Rows3 size={13} />
              <span className="fcompare-btn-label">Stacked</span>
            </button>
          </div>
          <button
            type="button"
            className={showMetrics ? "pill active" : "pill"}
            aria-pressed={showMetrics}
            title="Show vertical metrics on each font card"
            onClick={() => setShowMetrics((v) => !v)}
          >
            Metrics
          </button>
          <button
            type="button"
            className="icon-btn"
            aria-label={dark ? "Light surface" : "Dark surface"}
            title={dark ? "Switch to light surface" : "Switch to dark surface"}
            onClick={() => setDark((d) => !d)}
          >
            {dark ? <Sun size={14} /> : <Moon size={14} />}
          </button>
          <button
            type="button"
            className="icon-btn"
            aria-label="Refresh font previews"
            title="Refresh font previews"
            disabled={loading}
            onClick={refreshAll}
          >
            <RefreshCw size={14} className={loading ? "spin" : undefined} />
          </button>
        </div>
      </div>

      <div className="fcompare-toolbar">
        <div className="fcompare-picker-row" ref={pickerRef}>
          <div className="fcompare-selected-chips" aria-label="Selected fonts">
            {selectedIds.map((pid, idx) => {
              const meta = projectById.get(pid);
              const preview = previewsById[pid];
              const label = meta?.name ?? preview?.name ?? pid;
              const isActive = pid === activeProjectId;
              return (
                <span
                  key={pid}
                  className={
                    isActive
                      ? "fcompare-chip fcompare-chip-active"
                      : "fcompare-chip"
                  }
                >
                  <span className="fcompare-chip-name">{label}</span>
                  {selectedIds.length > 1 && (
                    <>
                      <button
                        type="button"
                        className="fcompare-chip-btn"
                        aria-label={`Move ${label} earlier`}
                        title="Move left"
                        disabled={idx === 0}
                        onClick={() => moveProject(pid, -1)}
                      >
                        <ChevronLeft size={11} />
                      </button>
                      <button
                        type="button"
                        className="fcompare-chip-btn"
                        aria-label={`Move ${label} later`}
                        title="Move right"
                        disabled={idx === selectedIds.length - 1}
                        onClick={() => moveProject(pid, 1)}
                      >
                        <ChevronRight size={11} />
                      </button>
                      <button
                        type="button"
                        className="fcompare-chip-btn"
                        aria-label={`Remove ${label} from comparison`}
                        title={`Remove ${label}`}
                        onClick={() => toggleProject(pid)}
                      >
                        <X size={11} />
                      </button>
                    </>
                  )}
                </span>
              );
            })}
            <div className="fcompare-add-wrap">
              <button
                type="button"
                className={pickerOpen ? "pill active" : "pill"}
                aria-expanded={pickerOpen}
                aria-label="Select fonts to compare"
                onClick={() => {
                  setPickerOpen((o) => !o);
                  setPickerQuery("");
                }}
              >
                <Plus size={13} />
                <span>Add font</span>
              </button>
              {pickerOpen && (
                <div
                  className="fcompare-popover"
                  role="dialog"
                  aria-label="Select projects to compare"
                >
                  <div className="fcompare-popover-head">
                    <input
                      type="text"
                      className="fcompare-search"
                      aria-label="Filter projects"
                      placeholder={`Filter ${projects.length} projects…`}
                      value={pickerQuery}
                      onChange={(e) => setPickerQuery(e.target.value)}
                      autoFocus
                    />
                    <span className="fcompare-limit">
                      {selectedIds.length}/{MAX_COMPARE_FONTS}
                    </span>
                  </div>
                  {siblingGroupIds.length >= 2 && !allSiblingsSelected && (
                    <button
                      type="button"
                      className="btn-subtle fcompare-group-btn"
                      onClick={() =>
                        onSelectedIdsChange(
                          siblingGroupIds.slice(0, MAX_COMPARE_FONTS),
                        )
                      }
                    >
                      Select all {siblingGroupLabel} ({siblingGroupIds.length})
                    </button>
                  )}
                  <div className="fcompare-popover-list" role="listbox">
                    {filteredProjects.map((p) => {
                      const checked = selectedIds.includes(p.id);
                      const disabled =
                        (!checked && selectedIds.length >= MAX_COMPARE_FONTS) ||
                        (checked && selectedIds.length <= 1);
                      return (
                        <label
                          key={p.id}
                          className={
                            checked
                              ? "fcompare-option fcompare-option-checked"
                              : "fcompare-option"
                          }
                        >
                          <input
                            type="checkbox"
                            checked={checked}
                            disabled={disabled}
                            onChange={() => toggleProject(p.id)}
                          />
                          <span className="fcompare-option-name">{p.name}</span>
                          <span className="fcompare-option-meta">
                            {p.glyphs !== undefined ? `${p.glyphs}g · ` : ""}r
                            {p.revision}
                          </span>
                        </label>
                      );
                    })}
                    {filteredProjects.length === 0 && (
                      <p className="fcompare-empty-search">
                        No projects match “{pickerQuery}”.
                      </p>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>

        <div className="fcompare-controls">
          <div className="fcompare-sample-bar">
            <input
              type="text"
              className="fcompare-sample-input"
              aria-label="Comparison sample text"
              placeholder="Type shared sample text to compare…"
              value={sampleText}
              onChange={(e) => {
                setSampleEdited(true);
                setSampleText(e.target.value);
              }}
            />
            <div
              className="fcompare-presets"
              role="group"
              aria-label="Sample presets"
            >
              {activeFamily.preview?.trim() && (
                <button
                  type="button"
                  className="pill"
                  onClick={() => {
                    setSampleEdited(true);
                    setSampleText(activeFamily.preview);
                  }}
                >
                  Project
                </button>
              )}
              {SAMPLE_PRESETS.map((preset) => (
                <button
                  key={preset.label}
                  type="button"
                  className="pill"
                  onClick={() => {
                    setSampleEdited(true);
                    setSampleText(preset.text);
                  }}
                >
                  {preset.label}
                </button>
              ))}
            </div>
          </div>

          <div className="fcompare-size-bar">
            <div
              className="segments fcompare-size-presets"
              role="group"
              aria-label="Comparison font size presets"
            >
              {SIZE_PRESETS.map((sz) => (
                <button
                  key={sz}
                  type="button"
                  className={fontSize === sz ? "pill active" : "pill"}
                  aria-pressed={fontSize === sz}
                  onClick={() => setFontSize(sz)}
                >
                  {sz}
                </button>
              ))}
            </div>
            <label className="fcompare-size-slider">
              <span className="sr-only">Comparison font size</span>
              <input
                type="range"
                aria-label="Comparison font size"
                min={16}
                max={120}
                step={2}
                value={fontSize}
                onChange={(e) => setFontSize(Number(e.target.value))}
              />
              <span className="fcompare-size-readout">{fontSize}px</span>
            </label>
          </div>
        </div>
      </div>

      <div className="fcompare-body">
        {projects.length <= 1 && (
          <p className="fcompare-hint">
            Only one project exists in this studio. Create or import another
            project from the project menu to compare fonts side by side.
          </p>
        )}

        <div
          className={
            layout === "stacked"
              ? "fcompare-grid fcompare-grid-stacked"
              : "fcompare-grid"
          }
          data-layout={layout}
        >
          {selectedIds.map((pid) => {
            const summary = projectById.get(pid);
            const preview = previewsById[pid];
            const title = preview?.name ?? summary?.name ?? pid;
            const isActive = pid === activeProjectId;
            const faceKey = preview ? faceKeyOf(preview) : "";
            const faceState = faceKey ? loadedFaces[faceKey] : undefined;

            const analysis = preview
              ? segmentSampleForFont(
                  sampleText,
                  preview.drawn_chars,
                  preview.placeholder_chars,
                )
              : null;

            const hasMissing = Boolean(
              analysis &&
              (analysis.missingChars.length > 0 ||
                analysis.placeholderChars.length > 0),
            );
            const isCompiling = Boolean(preview?.pending);
            const unavailableReason =
              !preview || isCompiling
                ? null
                : !preview.available
                  ? preview.font_build_error ||
                    preview.error ||
                    "Font preview could not be compiled."
                  : preview.drawn_count === 0
                    ? "No drawn glyphs yet — open in Editor to draw characters."
                    : faceState?.status === "error"
                      ? `Font failed to load in browser: ${faceState.error}`
                      : null;

            const isFaceLoading = Boolean(
              preview &&
              preview.available &&
              preview.drawn_count > 0 &&
              !unavailableReason &&
              faceState?.status !== "ready",
            );

            return (
              <article
                key={pid}
                className={
                  isActive
                    ? "fcompare-card fcompare-card-active"
                    : "fcompare-card"
                }
                data-project-id={pid}
                aria-label={`Font comparison card for ${title}`}
              >
                <header className="fcompare-card-head">
                  <div className="fcompare-card-title">
                    <strong>{title}</strong>
                    {preview && (
                      <span className="fcompare-rev">r{preview.revision}</span>
                    )}
                    {isActive && (
                      <span className="fcompare-badge fcompare-badge-active">
                        Active
                      </span>
                    )}
                  </div>
                  <div className="fcompare-card-actions">
                    {preview && (
                      <span className="fcompare-drawn-stat">
                        {preview.drawn_count}/{preview.glyph_count} drawn
                      </span>
                    )}
                    {unavailableReason ? (
                      <span
                        className="fcompare-badge fcompare-badge-warn"
                        data-preview-status="unavailable"
                      >
                        Unavailable
                      </span>
                    ) : (
                      hasMissing &&
                      analysis && (
                        <span
                          className="fcompare-badge fcompare-badge-warn"
                          title={[
                            analysis.missingChars.length > 0
                              ? `Missing: ${analysis.missingChars.join(" ")}`
                              : "",
                            analysis.placeholderChars.length > 0
                              ? `Undrawn placeholders: ${analysis.placeholderChars.join(" ")}`
                              : "",
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        >
                          {[
                            analysis.missingChars.length > 0
                              ? `${analysis.missingChars.length} missing`
                              : "",
                            analysis.placeholderChars.length > 0
                              ? `${analysis.placeholderChars.length} empty`
                              : "",
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        </span>
                      )
                    )}
                    {summary && (
                      <button
                        type="button"
                        className="pill fcompare-edit-btn"
                        title={`Open ${title} in Editor`}
                        onClick={() => onOpenProject(pid)}
                      >
                        Edit
                      </button>
                    )}
                    {selectedIds.length > 1 && (
                      <button
                        type="button"
                        className="icon-btn fcompare-remove-btn"
                        aria-label={`Remove ${title}`}
                        title={`Remove ${title}`}
                        onClick={() => toggleProject(pid)}
                      >
                        <X size={13} />
                      </button>
                    )}
                  </div>
                </header>

                {showMetrics && preview?.vertical && (
                  <div className="fcompare-metrics">
                    <span>UPM {preview.units_per_em ?? 1000}</span>
                    <span>x {preview.vertical.x_height}</span>
                    <span>cap {preview.vertical.cap_height}</span>
                    <span>
                      asc {preview.vertical.ascender} / desc{" "}
                      {preview.vertical.descender}
                    </span>
                    {preview.is_monospace && <span>Mono</span>}
                    {preview.masters_count ? (
                      <span>{preview.masters_count + 1} masters</span>
                    ) : null}
                  </div>
                )}

                <div className="fcompare-stage">
                  {!preview || isCompiling || isFaceLoading ? (
                    <div
                      className="fcompare-state-msg"
                      role="status"
                      data-preview-status="loading"
                      data-preview-phase={
                        isCompiling
                          ? "compiling"
                          : preview
                            ? "decoding"
                            : "fetching"
                      }
                    >
                      {isCompiling
                        ? "Compiling font preview… a large font can take a minute the first time."
                        : "Loading font preview…"}
                    </div>
                  ) : unavailableReason ? (
                    <div
                      className="fcompare-unavailable"
                      role="status"
                      data-preview-status="unavailable"
                    >
                      <AlertTriangle size={15} aria-hidden="true" />
                      <div>
                        <strong>Preview unavailable</strong>
                        <p>{unavailableReason}</p>
                      </div>
                    </div>
                  ) : !sampleText ? (
                    <div className="fcompare-state-msg">
                      Type sample text above to compare fonts.
                    </div>
                  ) : (
                    <div
                      className="fcompare-sample"
                      data-preview-status="ready"
                      data-font-size={fontSize}
                      style={{
                        fontFamily: `"${faceState?.name ?? faceKey}"`,
                        fontSize: `${fontSize}px`,
                      }}
                    >
                      {analysis?.segments.map((seg, i) => {
                        if (seg.kind === "drawn") {
                          return (
                            <span key={i} className="fcompare-run">
                              {seg.text}
                            </span>
                          );
                        }
                        const cpLabel = formatCodePoint(seg.codePoint);
                        const isPlaceholder = seg.kind === "placeholder";
                        const label = isPlaceholder
                          ? `“${seg.char}” (${cpLabel}) is an undrawn placeholder in ${title}`
                          : `“${seg.char}” (${cpLabel}) is missing from ${title}`;
                        return (
                          <span
                            key={i}
                            className={
                              isPlaceholder
                                ? "fcompare-glyph-chip fcompare-glyph-placeholder"
                                : "fcompare-glyph-chip fcompare-glyph-missing"
                            }
                            data-glyph-state={seg.kind}
                            title={label}
                            aria-label={label}
                          >
                            <span className="fcompare-chip-char">
                              {seg.char}
                            </span>
                            <span
                              className="fcompare-chip-tag"
                              aria-hidden="true"
                            >
                              {isPlaceholder ? "empty" : "miss"}
                            </span>
                          </span>
                        );
                      })}
                    </div>
                  )}
                </div>

                {!unavailableReason && hasMissing && analysis && (
                  <footer className="fcompare-card-foot">
                    {analysis.missingChars.length > 0 && (
                      <span>
                        Missing: {analysis.missingChars.join(" ")} (not
                        substituted)
                      </span>
                    )}
                    {analysis.placeholderChars.length > 0 && (
                      <span>
                        Undrawn: {analysis.placeholderChars.join(" ")}
                      </span>
                    )}
                  </footer>
                )}
              </article>
            );
          })}
        </div>
      </div>
    </section>
  );
}
