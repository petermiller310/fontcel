import {
  Grid3x3,
  Hand,
  HelpCircle,
  Minus,
  MousePointer2,
  Pencil,
  PenTool,
  Plus,
  Ruler,
  Scissors,
  Spline,
  Trash2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  call,
  connect,
  embedded,
  initialFollowLatest,
  initialPanels,
  isClosed,
  pollMs,
  syncModelContext,
  toggleFullscreen,
  uploadImport,
  type StudioSnapshot,
} from "./bridge";
import { Wordmark } from "./brand/Wordmark";
import { CharacterCoverageView } from "./CharacterCoverageView";
import { pickInitialCompareIds } from "./compareFonts";
import { CompareView } from "./CompareView";
import { FontCompareView } from "./FontCompareView";
import {
  GlyphCanvas,
  type EditorTool,
  type PointCommit,
  type SegmentSelection,
} from "./GlyphCanvas";
import { GlyphList } from "./GlyphList";
import {
  ActivityPanel,
  CritiquePanel,
  FontInfoPanel,
  ReviewPanel,
} from "./InspectorPanels";
import { compatible, DEFAULT_WEIGHT, pathAt, weightStops } from "./interpolate";
import { MeasureBar } from "./MeasureBar";
import type { Glyph, Operation } from "./model.generated";
import {
  glyphHorizontalBounds,
  glyphToPutPayload,
  glyphToSourceDrawing,
  readableGlyphId,
  setGlyphLeftBearing,
} from "./outlineOps";
import { ProofBar } from "./ProofBar";
import { defaultTargetForFamily, type CoverageTargetId } from "./repertoire";
import { SelectionInspector } from "./SelectionInspector";
import { mergeSnapshot } from "./snapshot";
import { StudioPanels } from "./StudioPanels";
import { TopBar, type ExportFormat, type WorkspaceView } from "./TopBar";
import { useEditorShortcuts } from "./useEditorShortcuts";
import { WeightAxis } from "./WeightAxis";

const SLOWEST_POLL_MS = 15000;
const FRESH_SECONDS = 90;
const DESIGNER = "Designer";

const SHORTCUTS: ReadonlyArray<[string, string]> = [
  ["Pinch / Cmd+scroll", "Zoom smoothly anchored at cursor"],
  ["Two-finger scroll", "Pan canvas in any direction"],
  ["Drag blank canvas", "Pan (normal view) / Marquee select (Edit mode)"],
  ["Space + drag / H", "Pan canvas anytime (Hand tool)"],
  ["0 / + / -", "Fit glyph / Zoom in / Zoom out (or Cmd+0/+/-)"],
  ["V / P / H / K / M", "Select, Pen, Hand, Knife, or Ruler tool"],
  ["Drag curve", "Bend cubic curve or turn a line into a curve"],
  ["Double-click curve", "Insert point (exact split)"],
  ["Double-click node / S", "Toggle smooth ↔ corner"],
  ["Alt + drag handle", "Break smooth lock"],
  ["Shift + drag", "Axis lock / 45° handle snap"],
  ["← / →", "Previous / next glyph (when no points selected)"],
  ["Arrows / Shift+Arrows", "Nudge selection 1u / 10u"],
  ["Backspace / Alt+Backspace", "Smart curve delete / raw delete"],
  ["C / L", "Selected segment to curve / line"],
  ["Cmd/Ctrl + C / V", "Copy / paste selected contour(s)"],
  ["Cmd/Ctrl + A / Z", "Select all / Undo (Shift+Z Redo)"],
];

function unicodeOf(glyph: Glyph) {
  const code = glyph.char.codePointAt(0);
  if (code === undefined) return glyph.name || "No character";
  return `U+${code.toString(16).toUpperCase().padStart(4, "0")}`;
}

const reason = (err: unknown) =>
  err instanceof Error ? err.message : String(err);

function Studio() {
  const [projectId, setProjectId] = useState<string | null>(null);
  const [snap, setSnap] = useState<StudioSnapshot | null>(null);
  const [glyphId, setGlyphId] = useState<string>("");
  const [importReport, setImportReport] = useState<{
    name: string;
    warnings: string[];
  } | null>(null);
  const [search, setSearch] = useState("");
  const [showFill, setShowFill] = useState(true);
  const [showNodes, setShowNodes] = useState(true);
  const [showGrid, setShowGrid] = useState(false);
  const [showComb, setShowComb] = useState(false);
  const [showHelp, setShowHelp] = useState(false);
  const [tool, setTool] = useState<EditorTool>("select");
  const [penRole, setPenRole] = useState<"outline" | "counter">("outline");
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [selectedSegment, setSelectedSegment] =
    useState<SegmentSelection | null>(null);
  const [fitTick, setFitTick] = useState(0);
  const [zoomStep, setZoomStep] = useState(0);
  const [zoomPercent, setZoomPercent] = useState(100);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<{ text: string; failed: boolean } | null>(
    null,
  );
  const [problem, setProblem] = useState<string | null>(null);
  const [weight, setWeight] = useState(DEFAULT_WEIGHT);
  const [projectMenuOpen, setProjectMenuOpen] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(() => {
    const initial = initialPanels().inspector;
    if (typeof initial === "boolean") return initial;
    return typeof window === "undefined" ? true : window.innerWidth > 760;
  });
  const [proofOpen, setProofOpen] = useState(() => {
    const initial = initialPanels().proof;
    return typeof initial === "boolean" ? initial : true;
  });
  const [editToolsOpen, setEditToolsOpen] = useState(false);
  const [workspaceView, setWorkspaceView] = useState<WorkspaceView>("editor");
  const [compareFontIds, setCompareFontIds] = useState<string[] | null>(null);
  const [coverageTarget, setCoverageTarget] = useState<CoverageTargetId | null>(
    null,
  );
  const [newChar, setNewChar] = useState("");
  const [follow, setFollow] = useState(true);
  const [now, setNow] = useState(() => Date.now() / 1000);

  const snapRef = useRef<StudioSnapshot | null>(null);
  const busyRef = useRef(false);
  const followRef = useRef(true);
  const troubled = useRef(false);
  const seqRef = useRef<number | null>(null);
  const projectRef = useRef<string | null>(null);

  const notify = useCallback((text: string) => {
    setToast({ text, failed: false });
  }, []);

  const fail = useCallback((err: unknown) => {
    setToast({ text: reason(err), failed: true });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 4000);
    return () => window.clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now() / 1000), 15000);
    return () => window.clearInterval(id);
  }, []);

  useEffect(() => {
    if (!inspectorOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || window.innerWidth > 600) return;
      const target = e.target as HTMLElement | null;
      if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName))
        return;
      setInspectorOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [inspectorOpen]);

  const settled = useCallback(() => {
    troubled.current = false;
    setProblem(null);
  }, []);

  const loadSnapshot = useCallback(
    async (pid: string, force = false): Promise<boolean> => {
      try {
        const res = await call(
          "studio_state",
          {
            project_id: pid,
            since_sequence: force ? null : seqRef.current,
            only_changes: !force,
          },
          { timeoutMs: 60000 },
        );
        if (projectRef.current !== pid || res.unchanged || "mode" in res) {
          settled();
          return true;
        }
        let next = mergeSnapshot(snapRef.current, res);
        if (!next) {
          const full = await call("studio_state", { project_id: pid });
          if (projectRef.current !== pid || full.unchanged || "mode" in full)
            return true;
          next = full;
        }
        // Another poll or edit may have finished while receiving a large snapshot.
        if (snapRef.current && next.sequence < snapRef.current.sequence)
          return true;
        const hadSnap = snapRef.current !== null;
        const seen = snapRef.current?.revision ?? next.revision;
        seqRef.current = next.sequence;
        snapRef.current = next;
        setSnap(next);
        setNow(Date.now() / 1000);
        settled();
        const known = new Set(next.family.glyphs.map((g) => g.id));
        const drawn = next.activity
          ?.filter((e) => e.revision > seen && e.author !== DESIGNER)
          .flatMap((e) => e.glyphs)
          .find((id) => known.has(id));
        const initialDrawn =
          initialFollowLatest && !hadSnap && next.revision > 0
            ? next.activity
                ?.find(
                  (e) => e.revision === next.revision && e.author !== DESIGNER,
                )
                ?.glyphs.find((id) => known.has(id))
            : undefined;
        const targetGlyph = drawn ?? initialDrawn;
        const first = next.family.glyphs[0]?.id ?? "";
        setGlyphId((prev) =>
          followRef.current && targetGlyph
            ? targetGlyph
            : known.has(prev)
              ? prev
              : first,
        );
        return true;
      } catch (err) {
        if (force || !troubled.current) fail(err);
        setProblem(reason(err));
        troubled.current = true;
        return false;
      }
    },
    [fail, settled],
  );

  const changeFollow = useCallback((on: boolean) => {
    followRef.current = on;
    setFollow(on);
  }, []);

  const pickGlyph = useCallback(
    (id: string) => {
      changeFollow(false);
      setGlyphId(id);
    },
    [changeFollow],
  );

  useEffect(() => {
    connect((pid) => {
      projectRef.current = pid;
      seqRef.current = null;
      setProjectId(pid);
    }).catch((err) => setProblem(reason(err)));
  }, []);

  useEffect(() => {
    if (!projectId) return;
    projectRef.current = projectId;
    seqRef.current = null;
    snapRef.current = null;
    setGlyphId("");
    setSearch("");
    setWeight(DEFAULT_WEIGHT);
    setCoverageTarget(null);
    let timer = 0;
    let stopped = false;
    let onScreen = true;
    let wait = pollMs;
    const tick = async (force: boolean) => {
      if (stopped || isClosed()) return;
      if (force || (onScreen && !document.hidden)) {
        const ok = await loadSnapshot(projectId, force);
        wait = ok ? pollMs : Math.min(wait * 2, SLOWEST_POLL_MS);
      }
      if (!stopped) timer = window.setTimeout(() => void tick(false), wait);
    };
    const observer = new IntersectionObserver((seen) => {
      onScreen = seen[seen.length - 1]?.isIntersecting ?? true;
    });
    observer.observe(document.documentElement);
    void tick(true);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      observer.disconnect();
    };
  }, [projectId, loadSnapshot]);

  useEffect(() => {
    if (snap && glyphId) {
      syncModelContext(snap.project_id, snap.revision, glyphId);
    }
  }, [snap, glyphId]);

  const commit = useCallback(
    async (label: string, operations: Operation[]): Promise<boolean> => {
      if (!snap || busyRef.current) return false;
      busyRef.current = true;
      setBusy(true);
      try {
        const result = await call("apply_edit", {
          project_id: snap.project_id,
          expected_revision: snap.revision,
          label,
          operations,
          author: DESIGNER,
        });
        if (result.notes?.length) notify(result.notes.join(" "));
        await loadSnapshot(snap.project_id, false);
        return true;
      } catch (err) {
        fail(err);
        await loadSnapshot(snap.project_id, true);
        return false;
      } finally {
        busyRef.current = false;
        setBusy(false);
      }
    },
    [snap, loadSnapshot, notify, fail],
  );

  const stepHistory = useCallback(
    async (direction: "undo" | "redo") => {
      if (!snap || busyRef.current) return;
      busyRef.current = true;
      setBusy(true);
      try {
        await call("history_step", {
          project_id: snap.project_id,
          expected_revision: snap.revision,
          direction,
          author: DESIGNER,
          include_others: true,
        });
        await loadSnapshot(snap.project_id, true);
      } catch (err) {
        fail(err);
      } finally {
        busyRef.current = false;
        setBusy(false);
      }
    },
    [snap, loadSnapshot, fail],
  );

  const activeGlyph = useMemo(
    () =>
      snap?.family.glyphs.find((g) => g.id === glyphId) ??
      snap?.family.glyphs[0] ??
      null,
    [snap, glyphId],
  );

  const stops = useMemo(
    () =>
      snap && activeGlyph && snap.family.masters.length > 0
        ? weightStops(snap.family, activeGlyph)
        : [],
    [snap, activeGlyph],
  );
  const matching = useMemo(
    () => stops.length > 1 && compatible(stops),
    [stops],
  );
  const effectiveWeight = useMemo(() => {
    if (stops.length === 0) return DEFAULT_WEIGHT;
    if (matching) {
      const first = stops[0].weight;
      const last = stops[stops.length - 1].weight;
      return Math.max(first, Math.min(last, weight));
    }
    return stops.some((stop) => stop.weight === weight)
      ? weight
      : DEFAULT_WEIGHT;
  }, [stops, matching, weight]);
  const activeStop = useMemo(
    () => stops.find((stop) => stop.weight === effectiveWeight) ?? null,
    [stops, effectiveWeight],
  );
  const editingSourceId = activeStop?.sourceId ?? null;
  const editingGlyph = activeStop ? activeStop.glyph : activeGlyph;

  const ghost = useMemo(
    () =>
      snap && matching && effectiveWeight !== DEFAULT_WEIGHT && !editingSourceId
        ? {
            path: pathAt(snap.family, stops, effectiveWeight),
            stops: stops.map((stop) => stop.glyph),
          }
        : null,
    [snap, matching, stops, effectiveWeight, editingSourceId],
  );

  useEffect(() => {
    setSelectedIds([]);
    setSelectedSegment(null);
  }, [glyphId, editingSourceId]);

  useEffect(() => {
    if (!editingGlyph) return;
    const validPts = new Set(
      editingGlyph.contours.flatMap((c) => c.points.map((p) => p.id)),
    );
    setSelectedIds((prev) => {
      const filtered = prev.filter((id) => validPts.has(id));
      return filtered.length === prev.length ? prev : filtered;
    });
    setSelectedSegment((prev) => {
      if (!prev) return null;
      const c = editingGlyph.contours.find((x) => x.id === prev.contourId);
      return c && prev.index < c.points.length ? prev : null;
    });
  }, [editingGlyph]);

  const handleGlyphCommit = useCallback(
    (label: string, nextGlyph: Glyph) => {
      if (editingSourceId) {
        void commit(`${label} (${activeStop?.name ?? editingSourceId})`, [
          {
            op: "edit_source",
            source: editingSourceId,
            glyph: nextGlyph.id,
            drawing: glyphToSourceDrawing(nextGlyph),
          },
        ]);
        return;
      }
      void commit(label, [
        { op: "put_glyph", glyph: glyphToPutPayload(nextGlyph) },
      ]);
    },
    [commit, editingSourceId, activeStop],
  );

  const handlePointCommit = useCallback(
    ({ contourId, point }: PointCommit) => {
      if (!editingGlyph) return;
      if (editingSourceId) {
        const nextGlyph: Glyph = {
          ...editingGlyph,
          contours: editingGlyph.contours.map((c) =>
            c.id !== contourId
              ? c
              : {
                  ...c,
                  points: c.points.map((p) => (p.id === point.id ? point : p)),
                },
          ),
        };
        handleGlyphCommit(
          `Move a point in ${editingGlyph.char || "a glyph"}`,
          nextGlyph,
        );
        return;
      }
      void commit(`Move a point in ${editingGlyph.char || "a glyph"}`, [
        {
          op: "set_point",
          glyph: editingGlyph.id,
          contour: contourId,
          point,
        },
      ]);
    },
    [editingGlyph, editingSourceId, handleGlyphCommit, commit],
  );

  const handleAdvanceCommit = useCallback(
    (advance: number) => {
      if (!editingGlyph) return;
      const rounded = Math.max(0, Math.min(32768, Math.round(advance)));
      if (editingSourceId) {
        handleGlyphCommit(
          `Set ${editingGlyph.char || editingGlyph.id} advance`,
          { ...editingGlyph, advance: rounded },
        );
        return;
      }
      void commit(`Set ${editingGlyph.char || editingGlyph.id} advance`, [
        { op: "metrics", glyph: editingGlyph.id, advance: rounded },
      ]);
    },
    [editingGlyph, editingSourceId, handleGlyphCommit, commit],
  );

  const filteredGlyphs = useMemo(() => {
    const list = snap?.family.glyphs ?? [];
    const q = search.trim().toLowerCase();
    if (!q) return list;
    return list.filter(
      (g) => g.char.toLowerCase().includes(q) || g.id.toLowerCase().includes(q),
    );
  }, [snap, search]);

  const stepGlyph = useCallback(
    (delta: -1 | 1) => {
      if (filteredGlyphs.length === 0) return;
      const currentId = activeGlyph?.id ?? glyphId;
      const idx = filteredGlyphs.findIndex((g) => g.id === currentId);
      const nextIndex =
        idx === -1
          ? delta > 0
            ? 0
            : filteredGlyphs.length - 1
          : Math.max(0, Math.min(filteredGlyphs.length - 1, idx + delta));
      const nextGlyph = filteredGlyphs[nextIndex];
      if (nextGlyph && nextGlyph.id !== currentId) {
        pickGlyph(nextGlyph.id);
      }
    },
    [filteredGlyphs, activeGlyph, glyphId, pickGlyph],
  );

  useEditorShortcuts({
    busyRef,
    editingGlyph,
    tool,
    selectedIds,
    selectedSegment,
    showHelp,
    disableGlyphNav: projectMenuOpen || workspaceView !== "editor",
    disableCanvasShortcuts: workspaceView !== "editor",
    onTool: setTool,
    onStepGlyph: stepGlyph,
    onSelectIds: setSelectedIds,
    onSelectSegment: setSelectedSegment,
    onFit: () => setFitTick((t) => t + 1),
    onZoom: (delta) => setZoomStep((z) => z + delta),
    onToggleHelp: (next) =>
      setShowHelp((v) => (next === undefined ? !v : next)),
    onStepHistory: (direction) => void stepHistory(direction),
    onCommitGlyph: handleGlyphCommit,
  });

  const resolvedCompareFontIds = useMemo(() => {
    if (!snap) return [];
    const known = new Set(snap.projects.map((p) => p.id));
    if (compareFontIds && compareFontIds.length > 0) {
      const kept = compareFontIds.filter((id) => known.has(id));
      if (kept.length > 0) return kept;
    }
    return pickInitialCompareIds(snap.project_id, snap.projects);
  }, [snap, compareFontIds]);

  const handleWorkspaceViewChange = useCallback(
    (nextView: WorkspaceView) => {
      if (nextView === "compare_fonts" && snap) {
        setCompareFontIds((prev) => {
          const known = new Set(snap.projects.map((p) => p.id));
          if (prev && prev.length > 0) {
            const kept = prev.filter((id) => known.has(id));
            if (kept.length > 0) return kept;
          }
          return pickInitialCompareIds(snap.project_id, snap.projects);
        });
      }
      setWorkspaceView(nextView);
    },
    [snap],
  );

  useEffect(() => {
    if (workspaceView !== "compare_fonts") return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      const target = e.target as HTMLElement | null;
      if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName))
        return;
      setWorkspaceView("editor");
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [workspaceView]);

  const flaggedGlyphs = useMemo(() => {
    const set = new Set<string>();
    for (const issue of snap?.critique.top_issues ?? []) {
      if (issue.glyph) set.add(issue.glyph);
    }
    return set;
  }, [snap]);

  const freshGlyphs = useMemo(() => {
    const fresh = new Map<string, string>();
    const newest = now - FRESH_SECONDS;
    for (const entry of snap?.activity ?? []) {
      if (entry.at < newest) break;
      for (const id of entry.glyphs)
        if (!fresh.has(id)) fresh.set(id, entry.author);
    }
    return fresh;
  }, [snap, now]);

  async function handleExport(format: ExportFormat) {
    if (!snap) return;
    setBusy(true);
    try {
      const res = await call("export_font", {
        project_id: snap.project_id,
        format,
        expected_revision: snap.revision,
      });
      if (!embedded && res.download_url) {
        const link = document.createElement("a");
        link.href = res.download_url;
        link.download = res.filename;
        link.style.display = "none";
        document.body.appendChild(link);
        link.click();
        link.remove();
      }
      notify(`Exported ${res.filename} (${res.size.toLocaleString()} B)`);
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleFileImport(file: File | null) {
    if (!file) return;
    setBusy(true);
    try {
      const res = await uploadImport(file);
      setProjectId(res.project_id);
      if (res.warnings?.length)
        setImportReport({ name: res.name, warnings: res.warnings });
      else notify(`Imported "${res.name}"`);
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  }

  async function handleCreateProject(
    rawName: string,
    rawChars: string,
  ): Promise<boolean> {
    const name = rawName.trim();
    if (!name) return false;
    const chars = rawChars.trim();
    setBusy(true);
    try {
      const res = await call("manage_project", {
        action: "create",
        name,
        first_character: "H",
        characters: chars || undefined,
      });
      if ("project_id" in res) {
        setProjectId(res.project_id);
        notify(`Created project "${res.name}"`);
        return true;
      }
      return false;
    } catch (err) {
      fail(err);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteProject(): Promise<boolean> {
    if (!snap) return false;
    const targetId = snap.project_id;
    const targetName = snap.family.name;
    const fallback = snap.projects.find((p) => p.id !== targetId)?.id ?? null;
    setBusy(true);
    try {
      const res = await call("manage_project", {
        action: "delete",
        project_id: targetId,
        expected_revision: snap.revision,
        confirm: true,
      });
      if ("deleted" in res && res.deleted) {
        if (fallback) setProjectId(fallback);
        notify(`Deleted "${targetName}" — restore anytime from Project menu`);
        return true;
      }
      return false;
    } catch (err) {
      fail(err);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function handleRestoreProject(pid: string): Promise<boolean> {
    setBusy(true);
    try {
      const res = await call("manage_project", {
        action: "restore",
        project_id: pid,
      });
      if ("restored" in res && res.restored) {
        setProjectId(res.project_id);
        notify(`Restored "${res.name}"`);
        return true;
      }
      return false;
    } catch (err) {
      fail(err);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteGlyph() {
    if (!snap || !activeGlyph || snap.family.glyphs.length <= 1) return;
    const label =
      activeGlyph.char === " " ? "space" : activeGlyph.char || activeGlyph.id;
    await commit(`Delete glyph ${label}`, [
      { op: "remove_glyph", glyph: activeGlyph.id },
    ]);
  }

  async function handleAddCharacter(ch: string, selectInEditor = false) {
    if (!ch || !snap) return;
    const existingIds = new Set(snap.family.glyphs.map((g) => g.id));
    const id = readableGlyphId(ch, existingIds);
    const isSpace = ch === " ";
    const isMark = /\p{M}/u.test(ch);
    await commit(`Add glyph ${isSpace ? "space" : ch}`, [
      {
        op: "put_glyph",
        glyph: {
          id,
          char: ch,
          name: isSpace ? "space" : null,
          advance: isMark ? 0 : 600,
          category: isMark ? "mark" : "auto",
          contours: [],
        },
      },
    ]);
    if (selectInEditor) setGlyphId(id);
  }

  async function handleAddGlyph() {
    const raw = newChar;
    if (!raw || !snap) return;
    const existingIds = new Set(snap.family.glyphs.map((g) => g.id));
    const chars = Array.from(raw);
    if (chars.length === 1) {
      setNewChar("");
      await handleAddCharacter(chars[0], true);
      return;
    }
    const cleanName = raw.trim();
    if (!cleanName) return;
    const baseId =
      cleanName.replace(/[^A-Za-z0-9_-]+/g, "_").slice(0, 60) || "glyph";
    let id = baseId;
    let n = 2;
    while (existingIds.has(id)) {
      id = `${baseId.slice(0, 56)}_${n}`;
      n += 1;
    }
    setNewChar("");
    await commit(`Add unencoded glyph ${cleanName}`, [
      {
        op: "put_glyph",
        glyph: { id, char: "", name: cleanName, advance: 600, contours: [] },
      },
    ]);
    setGlyphId(id);
  }

  if (!snap || !activeGlyph || !editingGlyph) {
    return (
      <div className="loading">
        <Wordmark height={240} fluid working />
        <p role="status">{problem ?? "Connecting to Fontcel…"}</p>
      </div>
    );
  }

  const family = snap.family;
  const activeBearings: [number | null, number | null] = (() => {
    if (editingSourceId) {
      const hb = glyphHorizontalBounds(editingGlyph, family, editingSourceId);
      return hb ? [hb[0], editingGlyph.advance - hb[1]] : [null, null];
    }
    return snap.bearings[activeGlyph.id] ?? [null, null];
  })();
  const [left, right] = activeBearings;
  const nodeCount = editingGlyph.contours.reduce(
    (sum, c) => sum + c.points.length,
    0,
  );
  const glyphLabelText =
    activeGlyph.char === " " ? "space" : activeGlyph.char || activeGlyph.id;
  const hasSelectionUI =
    tool === "pen" ||
    tool === "knife" ||
    tool === "ruler" ||
    selectedIds.length > 0 ||
    selectedSegment !== null;
  const showManualStage = editToolsOpen || hasSelectionUI;
  const deletedProjects = snap.deleted_projects ?? [];
  const effectiveCoverageTarget =
    coverageTarget ?? defaultTargetForFamily(family);

  return (
    <div
      className={[
        "studio-shell",
        inspectorOpen ? "inspector-open" : "inspector-collapsed",
        proofOpen ? "proof-open" : "proof-collapsed",
      ].join(" ")}
    >
      <TopBar
        projectId={snap.project_id}
        familyName={family.name}
        revision={snap.revision}
        projects={snap.projects}
        deletedProjects={deletedProjects}
        hasMasters={family.masters.length > 0}
        undoLabel={snap.undo}
        redoLabel={snap.redo}
        fontBuildError={snap.font_build_error}
        critiqueScore={snap.critique.score}
        problem={problem}
        busy={busy}
        embedded={embedded}
        workspaceView={workspaceView}
        proofOpen={proofOpen}
        inspectorOpen={inspectorOpen}
        projectMenuOpen={projectMenuOpen}
        onProjectMenuOpenChange={setProjectMenuOpen}
        onSelectProject={(pid) => {
          setProjectId(pid);
          setCompareFontIds(null);
        }}
        onCreateProject={handleCreateProject}
        onDeleteProject={handleDeleteProject}
        onRestoreProject={handleRestoreProject}
        onImportFile={handleFileImport}
        onWorkspaceViewChange={handleWorkspaceViewChange}
        onStepHistory={(direction) => void stepHistory(direction)}
        onExport={(format) => void handleExport(format)}
        onToggleProof={() => setProofOpen((v) => !v)}
        onToggleInspector={() => setInspectorOpen((v) => !v)}
        onToggleFullscreen={() =>
          void toggleFullscreen().catch((err) => fail(err))
        }
      />

      <main
        className={
          workspaceView !== "editor"
            ? "workspace workspace-characters"
            : "workspace"
        }
      >
        {workspaceView === "characters" ? (
          <CharacterCoverageView
            family={family}
            targetId={effectiveCoverageTarget}
            activeGlyphId={activeGlyph.id}
            busy={busy}
            onTargetChange={setCoverageTarget}
            onOpenGlyph={(id) => {
              pickGlyph(id);
              setWorkspaceView("editor");
            }}
            onAddCharacter={(ch) => handleAddCharacter(ch, false)}
            onCloseView={() => setWorkspaceView("editor")}
          />
        ) : workspaceView === "compare_fonts" ? (
          <FontCompareView
            activeProjectId={snap.project_id}
            activeFamily={family}
            projects={snap.projects}
            selectedIds={resolvedCompareFontIds}
            onSelectedIdsChange={setCompareFontIds}
            onOpenProject={(pid) => {
              if (pid !== snap.project_id) setProjectId(pid);
              setWorkspaceView("editor");
            }}
            onSwitchToRevisions={() => setWorkspaceView("compare")}
            onClose={() => setWorkspaceView("editor")}
            onFail={fail}
          />
        ) : workspaceView === "compare" ? (
          <CompareView
            projectId={snap.project_id}
            family={family}
            revision={snap.revision}
            onOpenGlyph={(id) => {
              pickGlyph(id);
              setWorkspaceView("editor");
            }}
            onSwitchToFonts={() => handleWorkspaceViewChange("compare_fonts")}
            onClose={() => setWorkspaceView("editor")}
            onNotify={notify}
            onFail={fail}
          />
        ) : (
          <>
            <aside className="rail rail-left" aria-label="Glyphs">
              <div className="rail-header">
                <input
                  className="search-input"
                  placeholder={`Filter ${family.glyphs.length} glyphs…`}
                  aria-label="Filter glyphs"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
                <form
                  className="add-glyph-form"
                  onSubmit={(e) => {
                    e.preventDefault();
                    void handleAddGlyph();
                  }}
                >
                  <input
                    className="char-input"
                    maxLength={63}
                    placeholder="+"
                    title="Enter a character (e.g. A) or unencoded glyph name (e.g. f_i)"
                    aria-label="Add glyph character"
                    value={newChar}
                    onChange={(e) => setNewChar(e.target.value)}
                  />
                </form>
              </div>
              <GlyphList
                family={family}
                glyphs={filteredGlyphs}
                activeId={activeGlyph.id}
                fresh={freshGlyphs}
                flagged={flaggedGlyphs}
                onPick={pickGlyph}
              />
            </aside>

            <section className="stage">
              <div className="stage-title">
                <div className="stage-identity">
                  <strong>{glyphLabelText}</strong>
                  <span className="stage-unicode">
                    {unicodeOf(activeGlyph)}
                  </span>
                  {editingSourceId && activeStop && (
                    <span className="master-pill">
                      {activeStop.name} {activeStop.weight}
                    </span>
                  )}
                </div>
                <div className="stage-head-controls">
                  {showManualStage && (
                    <>
                      <div
                        className="segments tool-bar"
                        role="group"
                        aria-label="Drawing tools"
                      >
                        <button
                          type="button"
                          className={tool === "select" ? "pill active" : "pill"}
                          aria-label="Select"
                          title="Select and edit points or curves (V)"
                          onClick={() => setTool("select")}
                        >
                          <MousePointer2 size={13} />
                          <span className="tool-label">Select</span>
                        </button>
                        <button
                          type="button"
                          className={tool === "pen" ? "pill active" : "pill"}
                          aria-label="Pen"
                          title="Draw new contour (P)"
                          onClick={() => {
                            setTool("pen");
                            setSelectedIds([]);
                            setSelectedSegment(null);
                          }}
                        >
                          <PenTool size={13} />
                          <span className="tool-label">Pen</span>
                        </button>
                        <button
                          type="button"
                          className={tool === "hand" ? "pill active" : "pill"}
                          aria-label="Hand"
                          title="Pan canvas (H, or hold Space)"
                          onClick={() => setTool("hand")}
                        >
                          <Hand size={13} />
                          <span className="tool-label">Hand</span>
                        </button>
                        <button
                          type="button"
                          className={tool === "knife" ? "pill active" : "pill"}
                          aria-label="Knife"
                          title="Slice contours with a line (K)"
                          onClick={() => {
                            setTool("knife");
                            setSelectedIds([]);
                            setSelectedSegment(null);
                          }}
                        >
                          <Scissors size={13} />
                          <span className="tool-label">Knife</span>
                        </button>
                        <button
                          type="button"
                          className={tool === "ruler" ? "pill active" : "pill"}
                          aria-label="Ruler"
                          title="Measure distance and angle (M)"
                          onClick={() => setTool("ruler")}
                        >
                          <Ruler size={13} />
                          <span className="tool-label">Ruler</span>
                        </button>
                      </div>
                      {tool === "pen" && (
                        <div
                          className="segments tool-bar"
                          role="group"
                          aria-label="New contour role"
                        >
                          <button
                            type="button"
                            className={
                              penRole === "outline" ? "pill active" : "pill"
                            }
                            onClick={() => setPenRole("outline")}
                          >
                            Outline
                          </button>
                          <button
                            type="button"
                            className={
                              penRole === "counter" ? "pill active" : "pill"
                            }
                            onClick={() => setPenRole("counter")}
                          >
                            Counter
                          </button>
                        </div>
                      )}
                    </>
                  )}
                  <button
                    type="button"
                    className={showManualStage ? "pill active" : "pill"}
                    aria-label="Manual edit tools"
                    aria-pressed={showManualStage}
                    title="Show or hide manual drawing tools and sidebearing inputs"
                    onClick={() => {
                      if (showManualStage) {
                        setEditToolsOpen(false);
                        setTool("select");
                        setSelectedIds([]);
                        setSelectedSegment(null);
                      } else {
                        setEditToolsOpen(true);
                      }
                    }}
                  >
                    <Pencil size={12} />
                    <span>{showManualStage ? "Done" : "Edit"}</span>
                  </button>
                </div>
              </div>
              <GlyphCanvas
                family={family}
                glyph={editingGlyph}
                ghost={ghost}
                tool={tool}
                penRole={penRole}
                manualEdit={showManualStage}
                showFill={showFill}
                showNodes={showNodes}
                showGrid={showGrid}
                showComb={showComb}
                fitTick={fitTick}
                zoomStep={zoomStep}
                selectedIds={selectedIds}
                selectedSegment={selectedSegment}
                onSelectIds={setSelectedIds}
                onSelectSegment={setSelectedSegment}
                onFit={() => setFitTick((t) => t + 1)}
                onZoomPercentChange={setZoomPercent}
                onCommitPoint={handlePointCommit}
                onCommitGlyph={handleGlyphCommit}
                onCommitAdvance={handleAdvanceCommit}
                onKnifeCut={(start, end) =>
                  void commit(`Knife cut ${glyphLabelText}`, [
                    {
                      op: "knife_cut",
                      glyph: editingGlyph.id,
                      source: editingSourceId ?? undefined,
                      start,
                      end,
                    },
                  ])
                }
              />
              {showHelp && (
                <div
                  className="shortcuts-card"
                  role="dialog"
                  aria-label="Keyboard shortcuts"
                >
                  <div className="shortcuts-head">
                    <strong>Editor gestures &amp; shortcuts</strong>
                    <button
                      type="button"
                      className="pill"
                      onClick={() => setShowHelp(false)}
                    >
                      Close
                    </button>
                  </div>
                  <dl className="shortcuts-list">
                    {SHORTCUTS.map(([keys, desc]) => (
                      <div key={keys}>
                        <dt>{keys}</dt>
                        <dd>{desc}</dd>
                      </div>
                    ))}
                  </dl>
                </div>
              )}
              <div className="stage-bar">
                {showManualStage ? (
                  <div className="stage-stats">
                    <label className="inline-num">
                      Adv
                      <input
                        type="number"
                        aria-label="Glyph advance"
                        defaultValue={editingGlyph.advance}
                        key={`adv-${editingGlyph.id}-${editingSourceId ?? "reg"}-${editingGlyph.advance}`}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") e.currentTarget.blur();
                        }}
                        onBlur={(e) => {
                          const next = Number(e.target.value);
                          if (
                            Number.isFinite(next) &&
                            next >= 0 &&
                            Math.round(next) !== editingGlyph.advance
                          ) {
                            handleAdvanceCommit(next);
                          }
                        }}
                      />
                    </label>
                    <span className="bearings">
                      <label className="inline-num">
                        LSB
                        <input
                          type="number"
                          aria-label="Left sidebearing"
                          disabled={left === null}
                          defaultValue={left ?? ""}
                          placeholder="–"
                          key={`lsb-${editingGlyph.id}-${editingSourceId ?? "reg"}-${left ?? "none"}`}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") e.currentTarget.blur();
                          }}
                          onBlur={(e) => {
                            if (left === null) return;
                            const next = Number(e.target.value);
                            if (
                              Number.isFinite(next) &&
                              Math.round(next) !== left
                            ) {
                              handleGlyphCommit(
                                `Set ${glyphLabelText} LSB`,
                                setGlyphLeftBearing(
                                  editingGlyph,
                                  left,
                                  Math.round(next),
                                ),
                              );
                            }
                          }}
                        />
                      </label>
                      {left !== null && right !== null && (
                        <MeasureBar
                          label={`The letter fills ${editingGlyph.advance - left - right} of ${editingGlyph.advance} units`}
                          parts={[
                            { key: "left", size: Math.max(0, left) },
                            {
                              key: "letter",
                              size: Math.max(
                                0,
                                editingGlyph.advance - left - right,
                              ),
                              ink: true,
                            },
                            { key: "right", size: Math.max(0, right) },
                          ]}
                        />
                      )}
                      <label className="inline-num">
                        RSB
                        <input
                          type="number"
                          aria-label="Right sidebearing"
                          disabled={right === null}
                          defaultValue={right ?? ""}
                          placeholder="–"
                          key={`rsb-${editingGlyph.id}-${editingSourceId ?? "reg"}-${right ?? "none"}`}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") e.currentTarget.blur();
                          }}
                          onBlur={(e) => {
                            if (right === null) return;
                            const next = Number(e.target.value);
                            if (
                              Number.isFinite(next) &&
                              Math.round(next) !== right
                            ) {
                              handleAdvanceCommit(
                                editingGlyph.advance +
                                  (Math.round(next) - right),
                              );
                            }
                          }}
                        />
                      </label>
                    </span>
                    <span className="node-count">
                      {editingGlyph.contours.length}c · {nodeCount}p
                    </span>
                  </div>
                ) : (
                  <div className="stage-stats stage-stats-compact">
                    <span>Adv {editingGlyph.advance}</span>
                    <span>
                      SB {left ?? "–"}/{right ?? "–"}
                    </span>
                    <span className="node-count">
                      {editingGlyph.contours.length}c · {nodeCount}p
                    </span>
                  </div>
                )}
                <div className="stage-controls-right">
                  {!showManualStage && (
                    <button
                      type="button"
                      className={tool === "hand" ? "pill active" : "pill"}
                      aria-label="Pan tool"
                      aria-pressed={tool === "hand"}
                      title={
                        tool === "hand"
                          ? "Hand pan locked (H) — click to allow direct node dragging"
                          : "Lock Hand pan (H) — drag anywhere to pan without moving points (blank canvas already pans)"
                      }
                      onClick={() =>
                        setTool((t) => (t === "hand" ? "select" : "hand"))
                      }
                    >
                      <Hand size={12} />
                      <span className="stage-btn-label">Pan</span>
                    </button>
                  )}
                  <div
                    className="zoom-controls segments"
                    role="group"
                    aria-label="Canvas zoom"
                  >
                    <button
                      type="button"
                      className="pill zoom-step-btn"
                      aria-label="Zoom out"
                      title="Zoom out (-)"
                      onClick={() => setZoomStep((z) => z - 1)}
                    >
                      <Minus size={12} />
                    </button>
                    <button
                      type="button"
                      className="pill zoom-readout"
                      aria-label="Reset zoom"
                      title="Zoom level relative to Fit — click to reset (0)"
                      onClick={() => setFitTick((t) => t + 1)}
                    >
                      {zoomPercent}%
                    </button>
                    <button
                      type="button"
                      className="pill zoom-step-btn"
                      aria-label="Zoom in"
                      title="Zoom in (+)"
                      onClick={() => setZoomStep((z) => z + 1)}
                    >
                      <Plus size={12} />
                    </button>
                  </div>
                  <div className="stage-actions segments">
                    <button
                      type="button"
                      className={showFill ? "pill active" : "pill"}
                      aria-pressed={showFill}
                      title={
                        showFill
                          ? "Show wireframe outline"
                          : "Show filled glyph"
                      }
                      onClick={() => setShowFill((v) => !v)}
                    >
                      Fill
                    </button>
                    <button
                      type="button"
                      className={showNodes ? "pill active" : "pill"}
                      aria-label="Nodes"
                      aria-pressed={showNodes}
                      title={
                        showNodes
                          ? "Hide outline nodes and handles to inspect raw character"
                          : "Show outline nodes and handles for editing"
                      }
                      onClick={() =>
                        setShowNodes((v) => {
                          if (v) {
                            setSelectedIds([]);
                            setSelectedSegment(null);
                          }
                          return !v;
                        })
                      }
                    >
                      <Spline size={12} />
                      <span className="stage-btn-label">Nodes</span>
                    </button>
                    <button
                      type="button"
                      className={showGrid ? "pill active" : "pill"}
                      aria-label="Grid"
                      aria-pressed={showGrid}
                      title={
                        showGrid
                          ? "Hide font-unit sizing grid"
                          : "Show font-unit sizing grid (visual only)"
                      }
                      onClick={() => setShowGrid((v) => !v)}
                    >
                      <Grid3x3 size={12} />
                      <span className="stage-btn-label">Grid</span>
                    </button>
                    {showManualStage && (
                      <button
                        type="button"
                        className={showComb ? "pill active" : "pill"}
                        aria-pressed={showComb}
                        onClick={() => setShowComb((v) => !v)}
                      >
                        Comb
                      </button>
                    )}
                    <button
                      type="button"
                      className="pill"
                      title="Fit glyph in view (0)"
                      onClick={() => setFitTick((t) => t + 1)}
                    >
                      Fit
                    </button>
                    {showManualStage && (
                      <button
                        type="button"
                        className={showHelp ? "pill active" : "pill"}
                        aria-label="Keyboard shortcuts"
                        title="Editor gestures & shortcuts (?)"
                        onClick={() => setShowHelp((v) => !v)}
                      >
                        <HelpCircle size={13} />
                      </button>
                    )}
                  </div>
                </div>
              </div>
            </section>
          </>
        )}

        <aside className="rail rail-right" aria-label="Inspector">
          <div className="inspector-drawer-head">
            <strong>Inspector</strong>
            <button
              type="button"
              className="icon-btn"
              aria-label="Close inspector"
              title="Close inspector"
              onClick={() => setInspectorOpen(false)}
            >
              <X size={14} />
            </button>
          </div>
          {hasSelectionUI && (
            <SelectionInspector
              glyph={editingGlyph}
              glyphLabel={glyphLabelText}
              tool={tool}
              penRole={penRole}
              selectedIds={selectedIds}
              selectedSegment={selectedSegment}
              busy={busy}
              editingSourceId={editingSourceId}
              onSelectIds={setSelectedIds}
              onSelectSegment={setSelectedSegment}
              onCommitPoint={handlePointCommit}
              onCommitGlyph={handleGlyphCommit}
              onCommitOps={(label, ops) => void commit(label, ops)}
            />
          )}
          {stops.length > 1 && (
            <WeightAxis
              family={family}
              stops={stops}
              usable={matching}
              weight={effectiveWeight}
              onWeight={setWeight}
            />
          )}
          <ActivityPanel
            entries={snap.activity ?? []}
            now={now}
            glyphLabel={(id) =>
              family.glyphs.find((g) => g.id === id)?.char || id
            }
            follow={follow}
            onFollow={changeFollow}
            onPick={pickGlyph}
            onCompare={() => setWorkspaceView("compare")}
          />
          <ReviewPanel
            key={snap.project_id}
            family={family}
            glyph={activeGlyph}
            busy={busy}
            onCommit={commit}
            onPick={pickGlyph}
          />
          <CritiquePanel
            family={family}
            critique={snap.critique}
            onPick={pickGlyph}
          />
          <details className="panel inspector-disclosure">
            <summary>
              <span>Manual tools</span>
              <span className="summary-meta">{glyphLabelText}</span>
            </summary>
            <div className="disclosure-body">
              <div className="sub-group">
                <h4>
                  Polish {glyphLabelText}
                  {editingSourceId && activeStop ? ` · ${activeStop.name}` : ""}
                </h4>
                <div className="action-grid">
                  <button
                    type="button"
                    className="btn-subtle"
                    disabled={busy}
                    onClick={() =>
                      void commit(`Simplify ${activeGlyph.id}`, [
                        {
                          op: "simplify_outline",
                          glyph: activeGlyph.id,
                          source: editingSourceId ?? undefined,
                        },
                      ])
                    }
                  >
                    Simplify
                  </button>
                  <button
                    type="button"
                    className="btn-subtle"
                    disabled={busy}
                    onClick={() =>
                      void commit(`Harmonize ${activeGlyph.id}`, [
                        {
                          op: "harmonize_contour",
                          glyph: activeGlyph.id,
                          source: editingSourceId ?? undefined,
                        },
                      ])
                    }
                  >
                    Harmonize
                  </button>
                  <button
                    type="button"
                    className="btn-subtle"
                    disabled={busy}
                    onClick={() =>
                      void commit(`Clean ${activeGlyph.id}`, [
                        {
                          op: "clean_outline",
                          glyph: activeGlyph.id,
                          source: editingSourceId ?? undefined,
                        },
                      ])
                    }
                  >
                    Clean
                  </button>
                  <button
                    type="button"
                    className="btn-subtle"
                    disabled={busy}
                    onClick={() =>
                      void commit("Auto-space family", [
                        {
                          op: "auto_space",
                          source: editingSourceId ?? undefined,
                          mode: family.face_info.is_monospace
                            ? "monospace"
                            : "proportional",
                        },
                      ])
                    }
                  >
                    Auto-space
                  </button>
                </div>
                <button
                  type="button"
                  className="btn-subtle btn-danger span-full"
                  disabled={busy || family.glyphs.length <= 1}
                  title={
                    family.glyphs.length <= 1
                      ? "A project must keep at least one glyph"
                      : `Delete glyph ${glyphLabelText} (undoable)`
                  }
                  onClick={() => void handleDeleteGlyph()}
                >
                  <Trash2 size={13} /> Delete glyph {glyphLabelText}
                </button>
              </div>
              <StudioPanels
                revision={snap.revision}
                projectId={snap.project_id}
                family={family}
                glyph={editingGlyph}
                glyphLabel={glyphLabelText}
                editingSourceId={editingSourceId}
                busy={busy}
                onCommit={(label, ops) => commit(label, ops)}
                onSelectWeight={setWeight}
                onOpenCompare={() => setWorkspaceView("compare")}
                onNotify={notify}
                onFail={fail}
              />
            </div>
          </details>
          <FontInfoPanel
            family={family}
            revision={snap.revision}
            onCommit={(label, ops) => void commit(label, ops)}
          />
        </aside>

        <ProofBar
          key={snap.project_id}
          weight={effectiveWeight}
          busy={busy}
          projectId={snap.project_id}
          revision={snap.revision}
          family={family}
          preview={family.preview}
          vertical={family.vertical}
          fontOtfBase64={snap.font_otf_base64}
          fontBuildError={snap.font_build_error}
          fontFeatures={snap.font_features}
          activeGlyphId={activeGlyph.id}
          editingSourceId={editingSourceId}
          visible={proofOpen}
          onHide={() => setProofOpen(false)}
          onPickGlyph={pickGlyph}
          onSavePreview={(text) =>
            void commit("Update proof text", [{ op: "specimen", text }])
          }
          onCommit={(label, ops) => void commit(label, ops)}
        />
      </main>

      {importReport && (
        <dialog
          className="import-report"
          aria-labelledby="import-title"
          ref={(node) => {
            if (node && !node.open) node.showModal();
          }}
          onClose={() => setImportReport(null)}
        >
          <h2 id="import-title">Imported {importReport.name}</h2>
          <p>
            Review these changes before editing or exporting the imported copy.
          </p>
          <ul>
            {importReport.warnings.map((warning, i) => (
              <li key={i}>{warning}</li>
            ))}
          </ul>
          <form method="dialog">
            <button className="btn-primary">Continue editing</button>
          </form>
        </dialog>
      )}
      {toast && (
        <div
          className={toast.failed ? "toast toast-failed" : "toast"}
          role="status"
        >
          {toast.text}
        </div>
      )}
    </div>
  );
}

const root = document.getElementById("root");
if (root) createRoot(root).render(<Studio />);
