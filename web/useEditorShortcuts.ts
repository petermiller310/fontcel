import { useEffect, useRef, type RefObject } from "react";
import type { EditorTool, SegmentSelection } from "./GlyphCanvas";
import type { Contour, Glyph } from "./model.generated";
import {
  clampCoord,
  convertSegmentKind,
  deletePointsFromGlyph,
  makeId,
  replaceContour,
  togglePointSmooth,
  translateSelectedPoints,
} from "./outlineOps";

export interface EditorShortcutOptions {
  busyRef: RefObject<boolean>;
  editingGlyph: Glyph | null;
  tool: EditorTool;
  selectedIds: string[];
  selectedSegment: SegmentSelection | null;
  showHelp: boolean;
  disableGlyphNav?: boolean;
  disableCanvasShortcuts?: boolean;
  onTool: (tool: EditorTool) => void;
  onStepGlyph?: (delta: -1 | 1) => void;
  onSelectIds: (ids: string[]) => void;
  onSelectSegment: (seg: SegmentSelection | null) => void;
  onFit: () => void;
  onZoom: (delta: number) => void;
  onToggleHelp: (next?: boolean) => void;
  onStepHistory: (direction: "undo" | "redo") => void;
  onCommitGlyph: (label: string, nextGlyph: Glyph) => void;
}

function isEditableTarget(target: HTMLElement | null): boolean {
  if (!target) return false;
  if (["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return true;
  return (
    target.isContentEditable ||
    Boolean(target.closest('[contenteditable="true"], [contenteditable=""]'))
  );
}

/** Global keyboard shortcuts for the studio canvas, guarded against in-flight commits. */
export function useEditorShortcuts({
  busyRef,
  editingGlyph,
  tool,
  selectedIds,
  selectedSegment,
  showHelp,
  disableGlyphNav = false,
  disableCanvasShortcuts = false,
  onTool,
  onStepGlyph,
  onSelectIds,
  onSelectSegment,
  onFit,
  onZoom,
  onToggleHelp,
  onStepHistory,
  onCommitGlyph,
}: EditorShortcutOptions) {
  const clipboardRef = useRef<Contour[]>([]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (isEditableTarget(target)) return;

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (!busyRef.current) onStepHistory(e.shiftKey ? "redo" : "undo");
        return;
      }
      if (disableCanvasShortcuts) return;
      if (
        (e.metaKey || e.ctrlKey) &&
        e.key.toLowerCase() === "c" &&
        editingGlyph &&
        selectedIds.length > 0
      ) {
        const selSet = new Set(selectedIds);
        const copied = editingGlyph.contours.filter((c) =>
          c.points.some((p) => selSet.has(p.id)),
        );
        if (copied.length > 0) {
          e.preventDefault();
          clipboardRef.current = structuredClone(copied);
        }
        return;
      }
      if (
        (e.metaKey || e.ctrlKey) &&
        e.key.toLowerCase() === "v" &&
        editingGlyph &&
        clipboardRef.current.length > 0
      ) {
        e.preventDefault();
        if (busyRef.current) return;
        const pasted = clipboardRef.current.map((c) => ({
          ...c,
          id: makeId("c"),
          points: c.points.map((p) => ({
            ...p,
            id: makeId("pt"),
            x: clampCoord(p.x + 20),
            y: clampCoord(p.y),
            incoming: p.incoming
              ? ([
                  clampCoord(p.incoming[0] + 20),
                  clampCoord(p.incoming[1]),
                ] as [number, number])
              : null,
            outgoing: p.outgoing
              ? ([
                  clampCoord(p.outgoing[0] + 20),
                  clampCoord(p.outgoing[1]),
                ] as [number, number])
              : null,
          })),
        }));
        const nextGlyph: Glyph = {
          ...editingGlyph,
          contours: [...editingGlyph.contours, ...pasted],
        };
        onSelectIds(pasted.flatMap((c) => c.points.map((p) => p.id)));
        onCommitGlyph(
          `Paste contour in ${editingGlyph.char || editingGlyph.id}`,
          nextGlyph,
        );
        return;
      }
      if (
        (e.metaKey || e.ctrlKey) &&
        e.key.toLowerCase() === "a" &&
        editingGlyph &&
        tool === "select"
      ) {
        e.preventDefault();
        onSelectSegment(null);
        onSelectIds(
          editingGlyph.contours.flatMap((c) => c.points.map((p) => p.id)),
        );
        return;
      }
      if (
        (e.metaKey || e.ctrlKey) &&
        (e.key === "+" || e.key === "=" || e.key === "-" || e.key === "0")
      ) {
        e.preventDefault();
        if (e.key === "0") onFit();
        else onZoom(e.key === "-" ? -1 : 1);
        return;
      }
      if (e.metaKey || e.ctrlKey) return;

      if (
        (e.key === "Backspace" || e.key === "Delete") &&
        editingGlyph &&
        tool === "select" &&
        selectedIds.length > 0
      ) {
        e.preventDefault();
        if (busyRef.current) return;
        const gLabel = editingGlyph.char || editingGlyph.id;
        const nextGlyph = deletePointsFromGlyph(
          editingGlyph,
          new Set(selectedIds),
          !e.altKey,
        );
        onSelectIds([]);
        onSelectSegment(null);
        onCommitGlyph(
          `Delete ${selectedIds.length === 1 ? "point" : `${selectedIds.length} points`} in ${gLabel}`,
          nextGlyph,
        );
        return;
      }

      if (e.altKey) return;

      const key = e.key.toLowerCase();
      if (key === "v") {
        onTool("select");
        return;
      }
      if (key === "p") {
        onTool("pen");
        onSelectIds([]);
        onSelectSegment(null);
        return;
      }
      if (key === "h") {
        onTool("hand");
        return;
      }
      if (key === "k") {
        onTool("knife");
        return;
      }
      if (key === "m") {
        onTool("ruler");
        return;
      }
      if (key === "0") {
        onFit();
        return;
      }
      if (key === "+" || key === "=") {
        onZoom(1);
        return;
      }
      if (key === "-") {
        onZoom(-1);
        return;
      }
      if (key === "?") {
        onToggleHelp();
        return;
      }
      if (key === "escape") {
        if (showHelp) {
          onToggleHelp(false);
        } else if (tool !== "pen") {
          onSelectIds([]);
          onSelectSegment(null);
        }
        return;
      }

      if (
        (e.key === "ArrowLeft" || e.key === "ArrowRight") &&
        !e.shiftKey &&
        onStepGlyph &&
        !showHelp &&
        !disableGlyphNav &&
        (tool === "select" || tool === "hand") &&
        selectedIds.length === 0 &&
        selectedSegment === null &&
        !target?.closest(
          '[role="dialog"], [role="menu"], [role="tablist"], [role="slider"]',
        )
      ) {
        e.preventDefault();
        onStepGlyph(e.key === "ArrowLeft" ? -1 : 1);
        return;
      }

      if (!editingGlyph || tool !== "select") return;
      const gLabel = editingGlyph.char || editingGlyph.id;

      if (
        ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(e.key) &&
        selectedIds.length > 0
      ) {
        e.preventDefault();
        if (busyRef.current) return;
        const step = e.shiftKey ? 10 : 1;
        const dx =
          e.key === "ArrowLeft" ? -step : e.key === "ArrowRight" ? step : 0;
        const dy =
          e.key === "ArrowUp" ? step : e.key === "ArrowDown" ? -step : 0;
        onCommitGlyph(
          `Nudge points in ${gLabel}`,
          translateSelectedPoints(editingGlyph, new Set(selectedIds), dx, dy),
        );
        return;
      }

      if (key === "s" && selectedIds.length > 0) {
        e.preventDefault();
        if (busyRef.current) return;
        let nextGlyph = editingGlyph;
        for (const pid of selectedIds) {
          const contour = nextGlyph.contours.find((c) =>
            c.points.some((p) => p.id === pid),
          );
          if (contour) {
            nextGlyph = replaceContour(
              nextGlyph,
              togglePointSmooth(contour, pid),
            );
          }
        }
        onCommitGlyph(`Toggle smooth in ${gLabel}`, nextGlyph);
        return;
      }

      if ((key === "c" || key === "l") && selectedSegment) {
        const contour = editingGlyph.contours.find(
          (c) => c.id === selectedSegment.contourId,
        );
        if (contour) {
          e.preventDefault();
          if (busyRef.current) return;
          const toCurve = key === "c";
          const nextContour = convertSegmentKind(
            contour,
            selectedSegment.index,
            toCurve,
          );
          if (nextContour !== contour) {
            onCommitGlyph(
              `Convert segment to ${toCurve ? "curve" : "line"} in ${gLabel}`,
              replaceContour(editingGlyph, nextContour),
            );
          }
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [
    busyRef,
    editingGlyph,
    tool,
    selectedIds,
    selectedSegment,
    showHelp,
    disableGlyphNav,
    disableCanvasShortcuts,
    onTool,
    onStepGlyph,
    onSelectIds,
    onSelectSegment,
    onFit,
    onZoom,
    onToggleHelp,
    onStepHistory,
    onCommitGlyph,
  ]);
}
