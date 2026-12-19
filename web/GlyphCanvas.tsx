import { RotateCcw } from "lucide-react";
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
  type PointerEvent,
} from "react";
import {
  chooseGridInterval,
  clampPan,
  clampZoom,
  contourPathData,
  cubicCombLines,
  defaultView,
  findKinkPoints,
  glyphPathData,
  glyphViewBounds,
  HALF_H,
  HALF_W,
  isGlyphAreaVisible,
  OVERSHOOT,
  snapValue,
  type GlyphViewBounds,
} from "./canvasGeometry";
import {
  ContoursLayer,
  FontGridLayer,
  GuidesLayer,
  PenPreviewLayer,
} from "./CanvasLayers";
import type { Contour, Family, Glyph, Point } from "./model.generated";
import {
  clampCoord,
  clampXY,
  closestParamOnSegment,
  dragSegment,
  isCubicSegment,
  makeId,
  moveHandle,
  replaceContour,
  splitSegment,
  togglePointSmooth,
  translateSelectedPoints,
  type XY,
} from "./outlineOps";

export { contourPathData, glyphPathData } from "./canvasGeometry";

export type EditorTool = "select" | "pen" | "hand" | "knife" | "ruler";

export interface SegmentSelection {
  contourId: string;
  index: number;
}

export interface PointCommit {
  contourId: string;
  point: Point;
}

/** The same glyph at another weight, drawn over the one being edited. */
export interface Ghost {
  path: string;
  /** The glyph in each master, lightest first. */
  stops: Glyph[];
}

type HandleKind = "node" | "in" | "out";

type Interaction =
  | {
      kind: "node";
      originGlyph: Glyph;
      contourId: string;
      pointId: string;
      moveIds: Set<string>;
      startFont: XY;
      startClient: XY;
      moved: boolean;
      latestGlyph: Glyph;
      latestPoint: Point;
    }
  | {
      kind: "handle";
      handleKind: "in" | "out";
      contourId: string;
      originPoint: Point;
      latestPoint: Point;
      startFont: XY;
      startClient: XY;
      moved: boolean;
    }
  | {
      kind: "segment";
      originGlyph: Glyph;
      contourId: string;
      segIndex: number;
      t: number;
      startFont: XY;
      startClient: XY;
      moved: boolean;
      latestGlyph: Glyph;
    }
  | {
      kind: "advance";
      originAdvance: number;
      latestAdvance: number;
      startFontX: number;
      moved: boolean;
    }
  | {
      kind: "marquee";
      startFont: XY;
      currentFont: XY;
      additive: boolean;
      moved: boolean;
    }
  | {
      kind: "pan";
      startClient: XY;
      startPan: XY;
      moved: boolean;
      clearOnClick: boolean;
    }
  | {
      kind: "pen-drag";
      pointIndex: number;
      closing: boolean;
      anchor: XY;
    }
  | {
      kind: "knife";
      startFont: XY;
      currentFont: XY;
    }
  | {
      kind: "ruler";
      startFont: XY;
      currentFont: XY;
    };

interface SnapLines {
  x: number | null;
  y: number | null;
}

interface CanvasView {
  key: string;
  panX: number;
  panY: number;
  scale: number;
}

interface SafariGestureEvent extends Event {
  scale: number;
  clientX: number;
  clientY: number;
}

function normalizeWheelDelta(delta: number, deltaMode: number): number {
  if (deltaMode === 1) return delta * 28;
  if (deltaMode === 2) return delta * 400;
  return delta;
}

function applyAnchoredZoom(
  prev: CanvasView,
  viewKey: string,
  fallback: Omit<CanvasView, "key">,
  factor: number,
  rect: DOMRect,
  clientX: number,
  clientY: number,
  bounds: GlyphViewBounds,
): CanvasView {
  const base = prev.key === viewKey ? prev : { key: viewKey, ...fallback };
  const nextScale = clampZoom(base.scale * factor);
  if (nextScale === base.scale) return base;
  const vbW = (HALF_W * 2) / base.scale;
  const vbH = (HALF_H * 2) / base.scale;
  const fitScale = Math.min(rect.width / vbW, rect.height / vbH);
  if (!fitScale) return { ...base, scale: nextScale };
  const offsetX = (rect.width - vbW * fitScale) / 2;
  const offsetY = (rect.height - vbH * fitScale) / 2;
  const anchorX =
    base.panX - vbW / 2 + (clientX - rect.left - offsetX) / fitScale;
  const anchorY =
    base.panY - vbH / 2 + (clientY - rect.top - offsetY) / fitScale;
  const ratio = base.scale / nextScale;
  const [panX, panY] = clampPan(
    anchorX + (base.panX - anchorX) * ratio,
    anchorY + (base.panY - anchorY) * ratio,
    nextScale,
    bounds,
  );
  return { key: viewKey, panX, panY, scale: nextScale };
}

function applyPanDelta(
  prev: CanvasView,
  viewKey: string,
  fallback: Omit<CanvasView, "key">,
  dxPx: number,
  dyPx: number,
  rect: DOMRect,
  bounds: GlyphViewBounds,
): CanvasView {
  const base = prev.key === viewKey ? prev : { key: viewKey, ...fallback };
  const vbW = (HALF_W * 2) / base.scale;
  const vbH = (HALF_H * 2) / base.scale;
  const fitScale = Math.min(rect.width / vbW, rect.height / vbH);
  if (!fitScale) return base;
  const [panX, panY] = clampPan(
    base.panX + dxPx / fitScale,
    base.panY + dyPx / fitScale,
    base.scale,
    bounds,
  );
  return { key: viewKey, panX, panY, scale: base.scale };
}

interface GlyphCanvasProps {
  family: Family;
  glyph: Glyph;
  ghost: Ghost | null;
  tool?: EditorTool;
  penRole?: "outline" | "counter";
  manualEdit?: boolean;
  showFill: boolean;
  showNodes?: boolean;
  showGrid?: boolean;
  showComb: boolean;
  fitTick: number;
  zoomStep?: number;
  selectedIds?: string[];
  selectedSegment?: SegmentSelection | null;
  onSelectIds?: (ids: string[]) => void;
  onSelectSegment?: (seg: SegmentSelection | null) => void;
  onFit?: () => void;
  onZoomPercentChange?: (percent: number) => void;
  onCommitPoint: (commit: PointCommit) => void;
  onCommitGlyph?: (label: string, nextGlyph: Glyph) => void;
  onCommitAdvance?: (advance: number) => void;
  onKnifeCut?: (start: XY, end: XY) => void;
}

export function GlyphCanvas({
  family,
  glyph,
  ghost,
  tool = "select",
  penRole = "outline",
  manualEdit = false,
  showFill,
  showNodes = true,
  showGrid = false,
  showComb,
  fitTick,
  zoomStep,
  selectedIds: controlledIds,
  selectedSegment: controlledSegment,
  onSelectIds: onControlledSelectIds,
  onSelectSegment: onControlledSelectSegment,
  onFit,
  onZoomPercentChange,
  onCommitPoint,
  onCommitGlyph = () => {},
  onCommitAdvance = () => {},
  onKnifeCut,
}: GlyphCanvasProps) {
  const [localIds, setLocalIds] = useState<string[]>([]);
  const [localSegment, setLocalSegment] = useState<SegmentSelection | null>(
    null,
  );
  const selectedIds = controlledIds ?? localIds;
  const selectedSegment =
    controlledSegment !== undefined ? controlledSegment : localSegment;
  const onSelectIds = onControlledSelectIds ?? setLocalIds;
  const onSelectSegment = onControlledSelectSegment ?? setLocalSegment;

  const svgRef = useRef<SVGSVGElement | null>(null);
  const bounds = useMemo(
    () => glyphViewBounds(family.vertical, glyph),
    [family.vertical, glyph],
  );
  const fallbackView = useMemo(
    () => defaultView(family.vertical, glyph),
    [family.vertical, glyph],
  );
  const [viewState, setViewState] = useState<CanvasView>(() => ({
    key: `${glyph.id}:${fitTick}`,
    ...fallbackView,
  }));
  const viewKey = `${glyph.id}:${fitTick}`;
  const view =
    viewState.key === viewKey ? viewState : { key: viewKey, ...fallbackView };

  const viewMetaRef = useRef({ viewKey, fallbackView, bounds });
  useLayoutEffect(() => {
    viewMetaRef.current = { viewKey, fallbackView, bounds };
  }, [viewKey, fallbackView, bounds]);

  const zoomPercent = Math.max(
    1,
    Math.round((view.scale / fallbackView.scale) * 100),
  );
  useLayoutEffect(() => {
    onZoomPercentChange?.(zoomPercent);
  }, [zoomPercent, onZoomPercentChange]);

  const [draftGlyph, setDraftGlyph] = useState<Glyph | null>(null);
  const [draftAdvance, setDraftAdvance] = useState<number | null>(null);
  const [liveStatus, setLiveStatus] = useState<string | null>(null);
  const [snapLines, setSnapLines] = useState<SnapLines>({ x: null, y: null });
  const [marquee, setMarquee] = useState<[XY, XY] | null>(null);
  const [cutLine, setCutLine] = useState<[XY, XY] | null>(null);
  const [rulerLine, setRulerLine] = useState<[XY, XY] | null>(null);
  const [hoveredSegment, setHoveredSegment] = useState<SegmentSelection | null>(
    null,
  );
  const [penPoints, setPenPoints] = useState<Point[]>([]);
  const [penCursor, setPenCursor] = useState<XY | null>(null);
  const [spacePan, setSpacePan] = useState(false);
  const [isPanning, setIsPanning] = useState(false);

  const interactionRef = useRef<Interaction | null>(null);
  const penPointsRef = useRef<Point[]>([]);
  const lastZoomStepRef = useRef(zoomStep ?? 0);

  function updatePenPoints(next: Point[] | ((prev: Point[]) => Point[])) {
    const resolved =
      typeof next === "function" ? next(penPointsRef.current) : next;
    penPointsRef.current = resolved;
    setPenPoints(resolved);
  }

  useEffect(() => {
    if (!interactionRef.current) {
      setDraftGlyph(null);
      setDraftAdvance(null);
    }
  }, [glyph]);

  useEffect(() => {
    setDraftGlyph(null);
    setDraftAdvance(null);
    setLiveStatus(null);
    setSnapLines({ x: null, y: null });
    setMarquee(null);
    setCutLine(null);
    setRulerLine(null);
    setHoveredSegment(null);
    updatePenPoints([]);
    setPenCursor(null);
    interactionRef.current = null;
  }, [glyph.id]);

  useEffect(() => {
    if (tool !== "pen" && penPointsRef.current.length > 0) {
      updatePenPoints([]);
      setPenCursor(null);
    }
  }, [tool]);

  useLayoutEffect(() => {
    if (zoomStep === undefined || zoomStep === lastZoomStepRef.current) return;
    const delta = zoomStep - lastZoomStepRef.current;
    lastZoomStepRef.current = zoomStep;
    const factor = delta > 0 ? 1.2 : 1 / 1.2;
    setViewState((prev) => {
      const {
        viewKey: key,
        fallbackView: fallback,
        bounds: b,
      } = viewMetaRef.current;
      const base = prev.key === key ? prev : { key, ...fallback };
      const nextScale = clampZoom(base.scale * factor);
      const [panX, panY] = clampPan(base.panX, base.panY, nextScale, b);
      return { key, panX, panY, scale: nextScale };
    });
  }, [zoomStep]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName))
        return;
      if (e.code === "Space" && !e.repeat) {
        e.preventDefault();
        setSpacePan(true);
      } else if (tool === "pen" && penPointsRef.current.length > 0) {
        if (e.key === "Escape") {
          e.preventDefault();
          updatePenPoints([]);
          setPenCursor(null);
        } else if (e.key === "Backspace") {
          e.preventDefault();
          updatePenPoints((pts) => pts.slice(0, -1));
        } else if (e.key === "Enter" && penPointsRef.current.length >= 2) {
          e.preventDefault();
          const pts = penPointsRef.current;
          const nextContour: Contour = {
            id: makeId("c"),
            role: penRole,
            points: pts,
          };
          const nextGlyph: Glyph = {
            ...glyph,
            contours: [...glyph.contours, nextContour],
          };
          updatePenPoints([]);
          setPenCursor(null);
          onSelectIds([pts[pts.length - 1].id]);
          onSelectSegment(null);
          onCommitGlyph(
            `Draw ${penRole} contour in ${glyph.char || glyph.id}`,
            nextGlyph,
          );
        }
      }
    };
    const onKeyUp = (e: KeyboardEvent) => {
      if (e.code === "Space") setSpacePan(false);
    };
    const onBlur = () => setSpacePan(false);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onBlur);
    };
  }, [tool, penRole, glyph, onCommitGlyph, onSelectIds, onSelectSegment]);

  const displayedGlyph = useMemo<Glyph>(() => {
    const base = draftGlyph ?? glyph;
    if (draftAdvance === null) return base;
    return { ...base, advance: draftAdvance };
  }, [glyph, draftGlyph, draftAdvance]);

  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const pathData = useMemo(
    () => glyphPathData(family, displayedGlyph),
    [family, displayedGlyph],
  );
  const combData = useMemo(
    () => (showComb ? cubicCombLines(displayedGlyph.contours) : ""),
    [showComb, displayedGlyph.contours],
  );
  const kinks = useMemo(
    () => findKinkPoints(displayedGlyph.contours),
    [displayedGlyph.contours],
  );
  const selectedPoint = useMemo(
    () =>
      selectedIds.length === 1
        ? (displayedGlyph.contours
            .flatMap((c) => c.points)
            .find((p) => p.id === selectedIds[0]) ?? null)
        : null,
    [displayedGlyph.contours, selectedIds],
  );
  const trail = useMemo(
    () =>
      ghost && selectedIds.length === 1
        ? ghost.stops.flatMap((stop) =>
            stop.contours
              .flatMap((c) => c.points)
              .filter((p) => p.id === selectedIds[0]),
          )
        : [],
    [ghost, selectedIds],
  );

  // Pixels per font unit before zooming, so marks keep their size on screen.
  const [fit, setFit] = useState(0.5);
  const [viewportSize, setViewportSize] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      if (width && height) {
        setFit(Math.min(width / (2 * HALF_W), height / (2 * HALF_H)));
        setViewportSize({ width, height });
      }
    });
    observer.observe(svg);
    return () => observer.disconnect();
  }, []);

  const glyphVisible = isGlyphAreaVisible(
    view.panX,
    view.panY,
    view.scale,
    viewportSize.width,
    viewportSize.height,
    bounds,
  );
  const halfW = HALF_W / view.scale;
  const halfH = HALF_H / view.scale;
  const viewBox = `${view.panX - halfW} ${view.panY - halfH} ${halfW * 2} ${halfH * 2}`;
  const px = 1 / (view.scale * fit);

  const gridInterval = useMemo(() => chooseGridInterval(px), [px]);
  const gridBounds = useMemo(() => {
    const aspect =
      viewportSize.width > 0 && viewportSize.height > 0
        ? viewportSize.width / viewportSize.height
        : HALF_W / HALF_H;
    const baseAspect = HALF_W / HALF_H;
    const visHalfW = aspect > baseAspect ? halfH * aspect : halfW;
    const visHalfH = aspect > baseAspect ? halfH : halfW / aspect;
    const bleed = gridInterval.major * 2;
    return {
      x: view.panX - visHalfW - bleed,
      y: view.panY - visHalfH - bleed,
      width: (visHalfW + bleed) * 2,
      height: (visHalfH + bleed) * 2,
    };
  }, [
    view.panX,
    view.panY,
    halfW,
    halfH,
    viewportSize.width,
    viewportSize.height,
    gridInterval.major,
  ]);

  const v = family.vertical;
  const snapTargetsY = useMemo(
    () => [
      v.descender,
      -OVERSHOOT,
      0,
      v.x_height,
      v.x_height + OVERSHOOT,
      v.cap_height,
      v.cap_height + OVERSHOOT,
      v.ascender,
    ],
    [v.ascender, v.cap_height, v.descender, v.x_height],
  );
  const snapTargetsX = useMemo(
    () => [0, displayedGlyph.advance],
    [displayedGlyph.advance],
  );

  function clientToFont(clientX: number, clientY: number): XY {
    const svg = svgRef.current;
    if (!svg) return [0, 0];
    const rect = svg.getBoundingClientRect();
    const vbW = halfW * 2;
    const vbH = halfH * 2;
    const fitScale = Math.min(rect.width / vbW, rect.height / vbH);
    const offsetX = (rect.width - vbW * fitScale) / 2;
    const offsetY = (rect.height - vbH * fitScale) / 2;
    const svgX = view.panX - halfW + (clientX - rect.left - offsetX) / fitScale;
    const svgY = view.panY - halfH + (clientY - rect.top - offsetY) / fitScale;
    return [svgX, -svgY];
  }

  function captureTarget(el: Element, pointerId: number) {
    try {
      el.setPointerCapture(pointerId);
    } catch {
      // Synthetic pointer events in tests may not have an active pointerId.
    }
  }

  function startNodeOrHandleDrag(
    e: PointerEvent<SVGElement>,
    contourId: string,
    point: Point,
    kind: HandleKind,
  ) {
    if (tool !== "select" || spacePan || e.button !== 0) return;
    e.stopPropagation();
    captureTarget(e.currentTarget, e.pointerId);
    const startFont = clientToFont(e.clientX, e.clientY);
    onSelectSegment(null);

    if (kind === "node") {
      if (e.shiftKey) {
        const nextIds = selectedSet.has(point.id)
          ? selectedIds.filter((id) => id !== point.id)
          : [...selectedIds, point.id];
        onSelectIds(nextIds);
        return;
      }
      const alreadyMulti = selectedSet.has(point.id) && selectedIds.length > 1;
      const moveIds = alreadyMulti ? new Set(selectedIds) : new Set([point.id]);
      if (!alreadyMulti) onSelectIds([point.id]);
      interactionRef.current = {
        kind: "node",
        originGlyph: glyph,
        contourId,
        pointId: point.id,
        moveIds,
        startFont,
        startClient: [e.clientX, e.clientY],
        moved: false,
        latestGlyph: glyph,
        latestPoint: point,
      };
      setDraftGlyph(glyph);
      return;
    }

    onSelectIds([point.id]);
    interactionRef.current = {
      kind: "handle",
      handleKind: kind,
      contourId,
      originPoint: point,
      latestPoint: point,
      startFont,
      startClient: [e.clientX, e.clientY],
      moved: false,
    };
    setDraftGlyph(glyph);
  }

  function startSegmentDrag(
    e: PointerEvent<SVGElement>,
    contour: Contour,
    segIndex: number,
  ) {
    if (tool !== "select" || spacePan || e.button !== 0) return;
    e.stopPropagation();
    captureTarget(e.currentTarget, e.pointerId);
    const startFont = clientToFont(e.clientX, e.clientY);
    const a = contour.points[segIndex];
    const b = contour.points[(segIndex + 1) % contour.points.length];
    const hit = closestParamOnSegment(a, b, startFont[0], startFont[1]);
    onSelectIds([]);
    onSelectSegment({ contourId: contour.id, index: segIndex });
    interactionRef.current = {
      kind: "segment",
      originGlyph: glyph,
      contourId: contour.id,
      segIndex,
      t: hit.t,
      startFont,
      startClient: [e.clientX, e.clientY],
      moved: false,
      latestGlyph: glyph,
    };
    setDraftGlyph(glyph);
  }

  function handleSegmentDoubleClick(
    e: MouseEvent<SVGElement>,
    contour: Contour,
    segIndex: number,
  ) {
    if (tool !== "select") return;
    e.stopPropagation();
    const [fx, fy] = clientToFont(e.clientX, e.clientY);
    const a = contour.points[segIndex];
    const b = contour.points[(segIndex + 1) % contour.points.length];
    const hit = closestParamOnSegment(a, b, fx, fy);
    const { contour: nextContour, insertedId } = splitSegment(
      contour,
      segIndex,
      hit.t,
    );
    const nextGlyph = replaceContour(glyph, nextContour);
    onSelectSegment(null);
    onSelectIds([insertedId]);
    onCommitGlyph(`Insert point in ${glyph.char || glyph.id}`, nextGlyph);
  }

  function handleNodeDoubleClick(
    e: MouseEvent<SVGElement>,
    contour: Contour,
    point: Point,
  ) {
    if (tool !== "select") return;
    e.stopPropagation();
    const nextContour = togglePointSmooth(contour, point.id);
    const nextGlyph = replaceContour(glyph, nextContour);
    onSelectIds([point.id]);
    onCommitGlyph(
      `${point.smooth ? "Corner" : "Smooth"} point in ${glyph.char || glyph.id}`,
      nextGlyph,
    );
  }

  function startAdvanceDrag(e: PointerEvent<SVGElement>) {
    if (tool === "pen" || tool === "hand" || spacePan || e.button !== 0) return;
    e.stopPropagation();
    captureTarget(e.currentTarget, e.pointerId);
    const [fx] = clientToFont(e.clientX, e.clientY);
    interactionRef.current = {
      kind: "advance",
      originAdvance: glyph.advance,
      latestAdvance: glyph.advance,
      startFontX: fx,
      moved: false,
    };
    setDraftAdvance(glyph.advance);
  }

  function handleSvgPointerDown(e: PointerEvent<SVGSVGElement>) {
    window.focus();
    e.currentTarget.focus({ preventScroll: true });
    const panOnBlank =
      e.button === 1 ||
      tool === "hand" ||
      spacePan ||
      (e.button === 0 && (!manualEdit || !showNodes) && tool === "select");
    if (panOnBlank) {
      captureTarget(e.currentTarget, e.pointerId);
      setIsPanning(true);
      interactionRef.current = {
        kind: "pan",
        startClient: [e.clientX, e.clientY],
        startPan: [view.panX, view.panY],
        moved: false,
        clearOnClick:
          e.button === 0 && (!manualEdit || !showNodes) && tool === "select",
      };
      return;
    }
    if (e.button !== 0) return;
    const [rawX, rawY] = clientToFont(e.clientX, e.clientY);

    if (tool === "knife") {
      captureTarget(e.currentTarget, e.pointerId);
      const start: XY = [clampCoord(rawX), clampCoord(rawY)];
      interactionRef.current = {
        kind: "knife",
        startFont: start,
        currentFont: start,
      };
      setCutLine([start, start]);
      return;
    }

    if (tool === "ruler") {
      captureTarget(e.currentTarget, e.pointerId);
      const start: XY = [clampCoord(rawX), clampCoord(rawY)];
      interactionRef.current = {
        kind: "ruler",
        startFont: start,
        currentFont: start,
      };
      setRulerLine([start, start]);
      return;
    }

    if (tool === "pen") {
      captureTarget(e.currentTarget, e.pointerId);
      const pts = penPointsRef.current;
      const sx = e.altKey
        ? { value: clampCoord(rawX), snapped: null }
        : snapValue(clampCoord(rawX), snapTargetsX, 8 * px);
      const sy = e.altKey
        ? { value: clampCoord(rawY), snapped: null }
        : snapValue(clampCoord(rawY), snapTargetsY, 8 * px);
      const pos: XY = [sx.value, sy.value];

      if (pts.length >= 2) {
        const first = pts[0];
        if (Math.hypot(rawX - first.x, rawY - first.y) <= 14 * px) {
          interactionRef.current = {
            kind: "pen-drag",
            pointIndex: 0,
            closing: true,
            anchor: [first.x, first.y],
          };
          return;
        }
      }

      const nextPoint: Point = {
        id: makeId("pt"),
        x: pos[0],
        y: pos[1],
        smooth: false,
        incoming: null,
        outgoing: null,
      };
      const nextList = [...pts, nextPoint];
      updatePenPoints(nextList);
      setSnapLines({ x: sx.snapped, y: sy.snapped });
      interactionRef.current = {
        kind: "pen-drag",
        pointIndex: nextList.length - 1,
        closing: false,
        anchor: pos,
      };
      return;
    }

    captureTarget(e.currentTarget, e.pointerId);
    interactionRef.current = {
      kind: "marquee",
      startFont: [rawX, rawY],
      currentFont: [rawX, rawY],
      additive: e.shiftKey,
      moved: false,
    };
  }

  function onPointerMove(e: PointerEvent<SVGSVGElement>) {
    const active = interactionRef.current;
    if (!active) {
      if (tool === "pen") {
        const [fx, fy] = clientToFont(e.clientX, e.clientY);
        setPenCursor([clampCoord(fx), clampCoord(fy)]);
      }
      return;
    }

    if (active.kind === "pan" && svgRef.current) {
      const deltaClientX = e.clientX - active.startClient[0];
      const deltaClientY = e.clientY - active.startClient[1];
      if (!active.moved && Math.hypot(deltaClientX, deltaClientY) >= 3) {
        active.moved = true;
      }
      if (!active.moved) return;
      const rect = svgRef.current.getBoundingClientRect();
      const fitScale = Math.min(
        rect.width / (halfW * 2),
        rect.height / (halfH * 2),
      );
      if (!fitScale) return;
      const dx = deltaClientX / fitScale;
      const dy = deltaClientY / fitScale;
      const [panX, panY] = clampPan(
        active.startPan[0] - dx,
        active.startPan[1] - dy,
        view.scale,
        bounds,
      );
      setViewState({
        key: viewKey,
        scale: view.scale,
        panX,
        panY,
      });
      return;
    }

    const [fx, fy] = clientToFont(e.clientX, e.clientY);

    if (active.kind === "node") {
      if (
        !active.moved &&
        Math.hypot(
          e.clientX - active.startClient[0],
          e.clientY - active.startClient[1],
        ) < 2
      ) {
        return;
      }
      active.moved = true;
      let dx = Math.round(fx - active.startFont[0]);
      let dy = Math.round(fy - active.startFont[1]);
      if (e.shiftKey) {
        if (Math.abs(dx) >= Math.abs(dy)) dy = 0;
        else dx = 0;
      }
      let snapX: number | null = null;
      let snapY: number | null = null;
      if (active.moveIds.size === 1 && !e.altKey) {
        const originPt = active.originGlyph.contours
          .find((c) => c.id === active.contourId)
          ?.points.find((p) => p.id === active.pointId);
        if (originPt) {
          const sx = snapValue(originPt.x + dx, snapTargetsX, 8 * px);
          const sy = snapValue(originPt.y + dy, snapTargetsY, 8 * px);
          dx = sx.value - originPt.x;
          dy = sy.value - originPt.y;
          snapX = sx.snapped;
          snapY = sy.snapped;
        }
      }
      const nextGlyph = translateSelectedPoints(
        active.originGlyph,
        active.moveIds,
        dx,
        dy,
      );
      const nextPt =
        nextGlyph.contours
          .find((c) => c.id === active.contourId)
          ?.points.find((p) => p.id === active.pointId) ?? active.latestPoint;
      active.latestGlyph = nextGlyph;
      active.latestPoint = nextPt;
      setSnapLines({ x: snapX, y: snapY });
      setLiveStatus(
        active.moveIds.size === 1
          ? `x ${nextPt.x}  y ${nextPt.y}  (${dx >= 0 ? "+" : ""}${dx}, ${dy >= 0 ? "+" : ""}${dy})`
          : `${active.moveIds.size} pts  (${dx >= 0 ? "+" : ""}${dx}, ${dy >= 0 ? "+" : ""}${dy})`,
      );
      setDraftGlyph(nextGlyph);
      return;
    }

    if (active.kind === "handle") {
      if (
        !active.moved &&
        Math.hypot(
          e.clientX - active.startClient[0],
          e.clientY - active.startClient[1],
        ) < 2
      ) {
        return;
      }
      active.moved = true;
      const dx = Math.round(fx - active.startFont[0]);
      const dy = Math.round(fy - active.startFont[1]);
      const nextPt = moveHandle(active.originPoint, active.handleKind, dx, dy, {
        breakSmooth: e.altKey,
        constrainAngle: e.shiftKey,
      });
      active.latestPoint = nextPt;
      const hPos =
        active.handleKind === "in" ? nextPt.incoming : nextPt.outgoing;
      if (hPos) {
        const len = Math.round(
          Math.hypot(hPos[0] - nextPt.x, hPos[1] - nextPt.y),
        );
        const deg = Math.round(
          (Math.atan2(hPos[1] - nextPt.y, hPos[0] - nextPt.x) * 180) / Math.PI,
        );
        setLiveStatus(
          `${active.handleKind} ${len}u · ${deg}°${nextPt.smooth ? " smooth" : " corner"}`,
        );
      }
      setDraftGlyph({
        ...glyph,
        contours: glyph.contours.map((c) =>
          c.id !== active.contourId
            ? c
            : {
                ...c,
                points: c.points.map((p) => (p.id === nextPt.id ? nextPt : p)),
              },
        ),
      });
      return;
    }

    if (active.kind === "segment") {
      if (
        !active.moved &&
        Math.hypot(
          e.clientX - active.startClient[0],
          e.clientY - active.startClient[1],
        ) < 2
      ) {
        return;
      }
      active.moved = true;
      let dx = fx - active.startFont[0];
      let dy = fy - active.startFont[1];
      if (e.shiftKey) {
        if (Math.abs(dx) >= Math.abs(dy)) dy = 0;
        else dx = 0;
      }
      const originContour = active.originGlyph.contours.find(
        (c) => c.id === active.contourId,
      );
      if (!originContour) return;
      const nextContour = dragSegment(
        originContour,
        active.segIndex,
        active.t,
        dx,
        dy,
        e.altKey,
      );
      const nextGlyph = replaceContour(active.originGlyph, nextContour);
      active.latestGlyph = nextGlyph;
      setLiveStatus(
        `Curve (${Math.round(dx) >= 0 ? "+" : ""}${Math.round(dx)}, ${Math.round(dy) >= 0 ? "+" : ""}${Math.round(dy)})`,
      );
      setDraftGlyph(nextGlyph);
      return;
    }

    if (active.kind === "advance") {
      let nextAdv = Math.max(
        0,
        Math.min(
          32768,
          Math.round(active.originAdvance + (fx - active.startFontX)),
        ),
      );
      if (e.shiftKey) nextAdv = Math.round(nextAdv / 10) * 10;
      active.moved = true;
      active.latestAdvance = nextAdv;
      setDraftAdvance(nextAdv);
      return;
    }

    if (active.kind === "knife") {
      let endX = clampCoord(fx);
      let endY = clampCoord(fy);
      if (e.shiftKey) {
        if (
          Math.abs(endX - active.startFont[0]) >=
          Math.abs(endY - active.startFont[1])
        ) {
          endY = active.startFont[1];
        } else {
          endX = active.startFont[0];
        }
      }
      active.currentFont = [endX, endY];
      setCutLine([active.startFont, active.currentFont]);
      setLiveStatus(
        `Cut (${active.startFont[0]}, ${active.startFont[1]}) → (${endX}, ${endY})`,
      );
      return;
    }

    if (active.kind === "ruler") {
      let endX = clampCoord(fx);
      let endY = clampCoord(fy);
      if (e.shiftKey) {
        if (
          Math.abs(endX - active.startFont[0]) >=
          Math.abs(endY - active.startFont[1])
        ) {
          endY = active.startFont[1];
        } else {
          endX = active.startFont[0];
        }
      }
      active.currentFont = [endX, endY];
      setRulerLine([active.startFont, active.currentFont]);
      const dx = endX - active.startFont[0];
      const dy = endY - active.startFont[1];
      const len = Math.hypot(dx, dy);
      const deg = (Math.atan2(dy, dx) * 180) / Math.PI;
      setLiveStatus(
        `Ruler ${len.toFixed(1)}u · dx ${dx} · dy ${dy} · ${deg.toFixed(1)}°`,
      );
      return;
    }

    if (active.kind === "marquee") {
      if (
        Math.hypot(fx - active.startFont[0], fy - active.startFont[1]) >
        3 * px
      ) {
        active.moved = true;
      }
      active.currentFont = [fx, fy];
      if (active.moved) setMarquee([active.startFont, active.currentFont]);
      return;
    }

    if (active.kind === "pen-drag") {
      const [ax, ay] = active.anchor;
      if (Math.hypot(fx - ax, fy - ay) < 4 * px) return;
      const outPos = clampXY(fx, fy);
      const inPos = clampXY(2 * ax - fx, 2 * ay - fy);
      updatePenPoints((pts) =>
        pts.map((p, idx) =>
          idx !== active.pointIndex
            ? p
            : {
                ...p,
                smooth: !e.altKey,
                outgoing: outPos,
                incoming: e.altKey ? p.incoming : inPos,
              },
        ),
      );
      setPenCursor([clampCoord(fx), clampCoord(fy)]);
    }
  }

  function endPointer() {
    const active = interactionRef.current;
    interactionRef.current = null;
    setIsPanning(false);
    setSnapLines({ x: null, y: null });
    setLiveStatus(null);

    if (!active) return;

    if (active.kind === "pan") {
      if (!active.moved && active.clearOnClick) {
        onSelectIds([]);
        onSelectSegment(null);
      }
      return;
    }

    if (active.kind === "node") {
      let committed = false;
      if (active.moved) {
        if (active.moveIds.size === 1) {
          const originPt = active.originGlyph.contours
            .find((c) => c.id === active.contourId)
            ?.points.find((p) => p.id === active.pointId);
          const nextPt = active.latestPoint;
          if (
            originPt &&
            (originPt.x !== nextPt.x ||
              originPt.y !== nextPt.y ||
              JSON.stringify(originPt.incoming) !==
                JSON.stringify(nextPt.incoming) ||
              JSON.stringify(originPt.outgoing) !==
                JSON.stringify(nextPt.outgoing))
          ) {
            onCommitPoint({ contourId: active.contourId, point: nextPt });
            committed = true;
          }
        } else {
          onCommitGlyph(
            `Move ${active.moveIds.size} points in ${glyph.char || glyph.id}`,
            active.latestGlyph,
          );
          committed = true;
        }
      }
      if (!committed) setDraftGlyph(null);
      return;
    }

    if (active.kind === "handle") {
      const { contourId, originPoint, latestPoint } = active;
      const changed =
        active.moved &&
        (originPoint.smooth !== latestPoint.smooth ||
          JSON.stringify(originPoint.incoming) !==
            JSON.stringify(latestPoint.incoming) ||
          JSON.stringify(originPoint.outgoing) !==
            JSON.stringify(latestPoint.outgoing));
      if (changed) onCommitPoint({ contourId, point: latestPoint });
      else setDraftGlyph(null);
      return;
    }

    if (active.kind === "segment") {
      if (active.moved) {
        onCommitGlyph(
          `Bend curve in ${glyph.char || glyph.id}`,
          active.latestGlyph,
        );
      } else {
        setDraftGlyph(null);
      }
      return;
    }

    if (active.kind === "advance") {
      if (active.moved && active.latestAdvance !== active.originAdvance) {
        onCommitAdvance(active.latestAdvance);
      } else {
        setDraftAdvance(null);
      }
      return;
    }

    if (active.kind === "knife") {
      setCutLine(null);
      if (
        onKnifeCut &&
        Math.hypot(
          active.currentFont[0] - active.startFont[0],
          active.currentFont[1] - active.startFont[1],
        ) > 4
      ) {
        onKnifeCut(active.startFont, active.currentFont);
      }
      return;
    }

    if (active.kind === "ruler") {
      return;
    }

    if (active.kind === "marquee") {
      setMarquee(null);
      if (!active.moved) {
        if (!active.additive) {
          onSelectIds([]);
          onSelectSegment(null);
        }
        return;
      }
      const minX = Math.min(active.startFont[0], active.currentFont[0]);
      const maxX = Math.max(active.startFont[0], active.currentFont[0]);
      const minY = Math.min(active.startFont[1], active.currentFont[1]);
      const maxY = Math.max(active.startFont[1], active.currentFont[1]);
      const inside = glyph.contours
        .flatMap((c) => c.points)
        .filter((p) => p.x >= minX && p.x <= maxX && p.y >= minY && p.y <= maxY)
        .map((p) => p.id);
      onSelectSegment(null);
      onSelectIds(
        active.additive ? [...new Set([...selectedIds, ...inside])] : inside,
      );
      return;
    }

    if (active.kind === "pen-drag" && active.closing) {
      const pts = penPointsRef.current;
      if (pts.length >= 2) {
        const nextContour: Contour = {
          id: makeId("c"),
          role: penRole,
          points: pts,
        };
        const nextGlyph: Glyph = {
          ...glyph,
          contours: [...glyph.contours, nextContour],
        };
        updatePenPoints([]);
        setPenCursor(null);
        onSelectSegment(null);
        onSelectIds([pts[0].id]);
        onCommitGlyph(
          `Draw ${penRole} contour in ${glyph.char || glyph.id}`,
          nextGlyph,
        );
      }
    }
  }

  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    let lastGestureScale = 1;

    const onWheel = (e: globalThis.WheelEvent) => {
      e.preventDefault();
      const rect = svg.getBoundingClientRect();
      if (!rect.width || !rect.height) return;

      // Figma-style navigation:
      // - Pinch (ctrlKey) or Cmd/Ctrl + wheel zooms smoothly toward the cursor.
      // - Two-finger scroll (plain wheel) pans the canvas smoothly in 2D.
      if (e.ctrlKey || e.metaKey) {
        const rawDy = normalizeWheelDelta(e.deltaY, e.deltaMode);
        if (!rawDy) return;
        const isDiscreteDetent =
          e.deltaMode !== 0 ||
          (Math.abs(rawDy) >= 48 && Number.isInteger(rawDy));
        const sensitivity = isDiscreteDetent ? 0.002 : 0.008;
        const maxStep = isDiscreteDetent ? 140 : 40;
        const dy = Math.max(-maxStep, Math.min(maxStep, rawDy));
        const factor = Math.exp(-dy * sensitivity);
        const { clientX, clientY } = e;
        setViewState((prev) => {
          const {
            viewKey: key,
            fallbackView: fallback,
            bounds: b,
          } = viewMetaRef.current;
          return applyAnchoredZoom(
            prev,
            key,
            fallback,
            factor,
            rect,
            clientX,
            clientY,
            b,
          );
        });
        return;
      }

      const rawDx = normalizeWheelDelta(e.deltaX, e.deltaMode);
      const rawDy = normalizeWheelDelta(e.deltaY, e.deltaMode);
      const dx = e.shiftKey && rawDx === 0 ? rawDy : rawDx;
      const dy = e.shiftKey && rawDx === 0 ? 0 : rawDy;
      if (!dx && !dy) return;
      setViewState((prev) => {
        const {
          viewKey: key,
          fallbackView: fallback,
          bounds: b,
        } = viewMetaRef.current;
        return applyPanDelta(prev, key, fallback, dx, dy, rect, b);
      });
    };

    const onGestureStart = (ev: Event) => {
      ev.preventDefault();
      const ge = ev as SafariGestureEvent;
      lastGestureScale = ge.scale || 1;
    };

    const onGestureChange = (ev: Event) => {
      ev.preventDefault();
      const ge = ev as SafariGestureEvent;
      const next = ge.scale || 1;
      const factor = lastGestureScale > 0 ? next / lastGestureScale : 1;
      lastGestureScale = next;
      if (!Number.isFinite(factor) || Math.abs(factor - 1) < 1e-4) return;
      const rect = svg.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const clampedFactor = Math.max(0.85, Math.min(1.18, factor));
      const { clientX, clientY } = ge;
      setViewState((prev) => {
        const {
          viewKey: key,
          fallbackView: fallback,
          bounds: b,
        } = viewMetaRef.current;
        return applyAnchoredZoom(
          prev,
          key,
          fallback,
          clampedFactor,
          rect,
          clientX,
          clientY,
          b,
        );
      });
    };

    svg.addEventListener("wheel", onWheel, { passive: false });
    svg.addEventListener("gesturestart", onGestureStart, { passive: false });
    svg.addEventListener("gesturechange", onGestureChange, { passive: false });
    return () => {
      svg.removeEventListener("wheel", onWheel);
      svg.removeEventListener("gesturestart", onGestureStart);
      svg.removeEventListener("gesturechange", onGestureChange);
    };
  }, []);

  const penCloseHot =
    tool === "pen" &&
    penPoints.length >= 2 &&
    penCursor !== null &&
    Math.hypot(penCursor[0] - penPoints[0].x, penCursor[1] - penPoints[0].y) <=
      14 * px;
  const panModeActive =
    tool === "hand" ||
    spacePan ||
    ((!manualEdit || !showNodes) && tool === "select");
  const canvasClass = [
    "glyph-canvas",
    tool === "pen" || tool === "knife" || tool === "ruler"
      ? "canvas-pen"
      : panModeActive
        ? "canvas-hand"
        : "canvas-select",
    isPanning && "canvas-panning",
  ]
    .filter(Boolean)
    .join(" ");

  const allGuidelines = useMemo(
    () => [...(family.guidelines ?? []), ...(displayedGlyph.guidelines ?? [])],
    [family.guidelines, displayedGlyph.guidelines],
  );

  const visibleLayerPaths = useMemo(() => {
    const out: Array<{ name: string; d: string }> = [];
    for (const ly of displayedGlyph.layers ?? []) {
      if (!ly.visible) continue;
      const d = ly.contours.map((c) => contourPathData(c)).join(" ");
      if (d) out.push({ name: ly.name, d });
    }
    return out;
  }, [displayedGlyph.layers]);

  const selectedSegMeta = useMemo(() => {
    if (!selectedSegment) return null;
    const c = displayedGlyph.contours.find(
      (x) => x.id === selectedSegment.contourId,
    );
    if (!c || c.points.length < 2) return null;
    const a = c.points[selectedSegment.index % c.points.length];
    const b = c.points[(selectedSegment.index + 1) % c.points.length];
    return { contour: c, cubic: isCubicSegment(a, b) };
  }, [displayedGlyph.contours, selectedSegment]);

  return (
    <>
      <svg
        ref={svgRef}
        className={canvasClass}
        tabIndex={-1}
        viewBox={viewBox}
        aria-label={`Glyph editor for ${glyph.char || glyph.id}`}
        onPointerDown={handleSvgPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endPointer}
        onPointerCancel={endPointer}
      >
        {showGrid && (
          <FontGridLayer interval={gridInterval} bounds={gridBounds} px={px} />
        )}

        <GuidesLayer
          vertical={v}
          advance={displayedGlyph.advance}
          draftAdvance={draftAdvance}
          snapLines={snapLines}
          px={px}
          onStartAdvanceDrag={startAdvanceDrag}
        />

        {allGuidelines.map((gl) => {
          const rad = ((gl.angle ?? 0) * Math.PI) / 180;
          const dx = Math.cos(rad) * 3200;
          const dy = Math.sin(rad) * 3200;
          return (
            <g key={gl.id} className="custom-guideline">
              <line
                x1={gl.x - dx}
                y1={-(gl.y - dy)}
                x2={gl.x + dx}
                y2={-(gl.y + dy)}
                stroke={gl.color || "#0284c7"}
                strokeWidth={px}
                strokeDasharray={`${5 * px} ${3 * px}`}
              />
              {gl.name && (
                <text
                  x={gl.x + 6 * px}
                  y={-gl.y - 4 * px}
                  fontSize={10 * px}
                  fill={gl.color || "#0284c7"}
                >
                  {gl.name}
                </text>
              )}
            </g>
          );
        })}

        {visibleLayerPaths.map((ly) => (
          <path
            key={ly.name}
            className="bg-layer-outline"
            d={ly.d}
            strokeWidth={1.25 * px}
            strokeDasharray={`${4 * px} ${3 * px}`}
          />
        ))}

        {pathData && (
          <path
            className={showFill ? "glyph-fill" : "glyph-wireframe"}
            d={pathData}
            fillRule="nonzero"
            strokeWidth={1.5 * px}
          />
        )}

        {ghost && (
          <path
            className="ghost-outline"
            d={ghost.path}
            strokeWidth={1.5 * px}
          />
        )}

        {combData && (
          <path className="curvature-comb" d={combData} strokeWidth={px} />
        )}

        {showNodes && (
          <ContoursLayer
            contours={displayedGlyph.contours}
            kinks={kinks}
            tool={tool}
            px={px}
            selectedSet={selectedSet}
            selectedSegment={selectedSegment}
            hoveredSegment={hoveredSegment}
            onHoverSegment={setHoveredSegment}
            onStartSegmentDrag={startSegmentDrag}
            onSegmentDoubleClick={handleSegmentDoubleClick}
            onStartNodeOrHandleDrag={startNodeOrHandleDrag}
            onNodeDoubleClick={handleNodeDoubleClick}
          />
        )}

        {tool === "pen" && (
          <PenPreviewLayer
            penPoints={penPoints}
            penCursor={penCursor}
            penCloseHot={penCloseHot}
            px={px}
          />
        )}

        {(displayedGlyph.anchors ?? []).map((anc) => {
          const s = 5 * px;
          return (
            <g
              key={anc.id}
              className="canvas-anchor"
              data-anchor-name={anc.name}
            >
              <polygon
                points={`${anc.x},${-anc.y - s} ${anc.x + s},${-anc.y} ${anc.x},${-anc.y + s} ${anc.x - s},${-anc.y}`}
                strokeWidth={1.25 * px}
              />
              <text x={anc.x + 7 * px} y={-anc.y + 3 * px} fontSize={10 * px}>
                {anc.name}
              </text>
            </g>
          );
        })}

        {cutLine && (
          <line
            className="knife-line"
            x1={cutLine[0][0]}
            y1={-cutLine[0][1]}
            x2={cutLine[1][0]}
            y2={-cutLine[1][1]}
            strokeWidth={2 * px}
            strokeDasharray={`${6 * px} ${3 * px}`}
          />
        )}

        {rulerLine && (
          <g className="ruler-overlay">
            <line
              x1={rulerLine[0][0]}
              y1={-rulerLine[0][1]}
              x2={rulerLine[1][0]}
              y2={-rulerLine[1][1]}
              strokeWidth={1.5 * px}
            />
            <circle cx={rulerLine[0][0]} cy={-rulerLine[0][1]} r={3 * px} />
            <circle cx={rulerLine[1][0]} cy={-rulerLine[1][1]} r={3 * px} />
          </g>
        )}

        {marquee && (
          <rect
            className="marquee-box"
            x={Math.min(marquee[0][0], marquee[1][0])}
            y={-Math.max(marquee[0][1], marquee[1][1])}
            width={Math.abs(marquee[1][0] - marquee[0][0])}
            height={Math.abs(marquee[1][1] - marquee[0][1])}
            strokeWidth={1.25 * px}
            strokeDasharray={`${4 * px} ${3 * px}`}
          />
        )}

        {trail.length > 1 && (
          <g className="point-trail" strokeWidth={1.5 * px}>
            <polyline points={trail.map((p) => `${p.x},${-p.y}`).join(" ")} />
            {trail.map((p, i) => (
              <circle key={i} cx={p.x} cy={-p.y} r={2.5 * px} />
            ))}
          </g>
        )}
      </svg>
      {showGrid && (
        <div
          className="canvas-grid-badge"
          role="status"
          aria-label={`Sizing interval: ${gridInterval.minor} font units, major ${gridInterval.major} units`}
          title={`Sizing grid (visual only): ${gridInterval.minor} font units per square, ${gridInterval.major} units per major square`}
        >
          Grid {gridInterval.minor}u · {gridInterval.major}u
        </div>
      )}
      {!glyphVisible && onFit && (
        <button
          type="button"
          className="canvas-recover-btn"
          aria-label="Center glyph"
          title="Bring glyph back into view (0)"
          onClick={onFit}
        >
          <RotateCcw size={13} />
          <span>Center glyph</span>
        </button>
      )}
      <output className="point-readout">
        {draftAdvance !== null ? (
          <span>Adv {draftAdvance}</span>
        ) : liveStatus ? (
          <span>{liveStatus}</span>
        ) : tool === "pen" ? (
          <span>
            Pen · {penRole}
            {penPoints.length > 0 ? ` (${penPoints.length}p)` : ""}
          </span>
        ) : selectedPoint ? (
          <>
            <span>x {selectedPoint.x}</span>
            <span>y {selectedPoint.y}</span>
            <span>{selectedPoint.smooth ? "smooth" : "corner"}</span>
          </>
        ) : selectedIds.length > 1 ? (
          <span>{selectedIds.length} points</span>
        ) : selectedSegMeta ? (
          <span>{selectedSegMeta.cubic ? "Cubic curve" : "Straight line"}</span>
        ) : null}
      </output>
    </>
  );
}
