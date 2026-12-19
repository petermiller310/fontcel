import type { MouseEvent, PointerEvent } from "react";
import {
  openPathData,
  OVERSHOOT,
  startDirectionPoints,
  type GridInterval,
} from "./canvasGeometry";
import type { EditorTool, SegmentSelection } from "./GlyphCanvas";
import type { Contour, Point, VerticalMetrics } from "./model.generated";
import { segmentPathData, type XY } from "./outlineOps";

export function FontGridLayer({
  interval,
  bounds,
  px,
}: {
  interval: GridInterval;
  bounds: { x: number; y: number; width: number; height: number };
  px: number;
}) {
  const { minor, major } = interval;
  const subdivs = Math.max(1, Math.round(major / minor));
  const minorOffsets: number[] = [];
  for (let i = 1; i < subdivs; i += 1) {
    minorOffsets.push(i * minor);
  }
  return (
    <g
      className="font-grid-layer"
      data-grid-minor={minor}
      data-grid-major={major}
      aria-hidden="true"
    >
      <defs>
        <pattern
          id="font-unit-grid"
          patternUnits="userSpaceOnUse"
          x={0}
          y={0}
          width={major}
          height={major}
        >
          {minorOffsets.map((pos) => (
            <g key={pos}>
              <line
                className="font-grid-minor"
                x1={pos}
                y1={0}
                x2={pos}
                y2={major}
                strokeWidth={px}
              />
              <line
                className="font-grid-minor"
                x1={0}
                y1={pos}
                x2={major}
                y2={pos}
                strokeWidth={px}
              />
            </g>
          ))}
          <path
            className="font-grid-major"
            d={`M 0 ${major} L 0 0 L ${major} 0`}
            strokeWidth={px}
          />
        </pattern>
      </defs>
      <rect
        className="font-grid-rect"
        x={bounds.x}
        y={bounds.y}
        width={bounds.width}
        height={bounds.height}
        fill="url(#font-unit-grid)"
      />
    </g>
  );
}

export function GuidesLayer({
  vertical,
  advance,
  draftAdvance,
  snapLines,
  px,
  onStartAdvanceDrag,
}: {
  vertical: VerticalMetrics;
  advance: number;
  draftAdvance: number | null;
  snapLines: { x: number | null; y: number | null };
  px: number;
  onStartAdvanceDrag: (e: PointerEvent<SVGElement>) => void;
}) {
  const guides: Array<[string, number]> = [
    ["Asc", vertical.ascender],
    ["Cap", vertical.cap_height],
    ["x", vertical.x_height],
    ["Base", 0],
    ["Desc", vertical.descender],
  ];
  const band = { x: 0, width: advance, height: OVERSHOOT };
  return (
    <>
      <defs>
        <pattern
          id="overshoot-hatch"
          patternUnits="userSpaceOnUse"
          width={5 * px}
          height={5 * px}
          patternTransform="rotate(45)"
        >
          <line className="hatch" y2={5 * px} strokeWidth={px} />
        </pattern>
      </defs>
      {[
        -vertical.cap_height - OVERSHOOT,
        -vertical.x_height - OVERSHOOT,
        0,
      ].map((y, i) => (
        <rect key={i} className="overshoot-band" y={y} {...band} />
      ))}

      {guides.map(([label, y]) => (
        <g key={label}>
          <line
            className={y === 0 ? "guide-line guide-baseline" : "guide-line"}
            x1={-1500}
            y1={-y}
            x2={2500}
            y2={-y}
            strokeWidth={px}
          />
          <text
            className="guide-label"
            x={-12 * px}
            y={-y - 5 * px}
            fontSize={11 * px}
            textAnchor="end"
          >
            {label} {y}
          </text>
        </g>
      ))}

      <line
        className="guide-advance"
        x1={0}
        y1={-(vertical.ascender + 120)}
        x2={0}
        y2={-(vertical.descender - 120)}
        strokeWidth={px}
      />
      <g
        className={
          draftAdvance !== null ? "advance-guide active" : "advance-guide"
        }
      >
        <line
          className="guide-advance"
          x1={advance}
          y1={-(vertical.ascender + 120)}
          x2={advance}
          y2={-(vertical.descender - 120)}
          strokeWidth={draftAdvance !== null ? 2 * px : px}
        />
        <rect
          className="advance-hit"
          data-advance-handle="true"
          x={advance - 6 * px}
          y={-(vertical.ascender + 120)}
          width={12 * px}
          height={vertical.ascender - vertical.descender + 240}
          onPointerDown={onStartAdvanceDrag}
        />
        <rect
          className="advance-grip"
          x={advance - 4 * px}
          y={-8 * px}
          width={8 * px}
          height={16 * px}
          strokeWidth={1.5 * px}
          onPointerDown={onStartAdvanceDrag}
        />
      </g>

      {snapLines.y !== null && (
        <line
          className="snap-guide"
          x1={-1500}
          y1={-snapLines.y}
          x2={2500}
          y2={-snapLines.y}
          strokeWidth={1.5 * px}
        />
      )}
      {snapLines.x !== null && (
        <line
          className="snap-guide"
          x1={snapLines.x}
          y1={-(vertical.ascender + 160)}
          x2={snapLines.x}
          y2={-(vertical.descender - 160)}
          strokeWidth={1.5 * px}
        />
      )}
    </>
  );
}

export function ContoursLayer({
  contours,
  kinks,
  tool,
  px,
  selectedSet,
  selectedSegment,
  hoveredSegment,
  onHoverSegment,
  onStartSegmentDrag,
  onSegmentDoubleClick,
  onStartNodeOrHandleDrag,
  onNodeDoubleClick,
}: {
  contours: Contour[];
  kinks: Array<[number, number]>;
  tool: EditorTool;
  px: number;
  selectedSet: Set<string>;
  selectedSegment: SegmentSelection | null;
  hoveredSegment: SegmentSelection | null;
  onHoverSegment: (seg: SegmentSelection | null) => void;
  onStartSegmentDrag: (
    e: PointerEvent<SVGElement>,
    contour: Contour,
    segIndex: number,
  ) => void;
  onSegmentDoubleClick: (
    e: MouseEvent<SVGElement>,
    contour: Contour,
    segIndex: number,
  ) => void;
  onStartNodeOrHandleDrag: (
    e: PointerEvent<SVGElement>,
    contourId: string,
    point: Point,
    kind: "node" | "in" | "out",
  ) => void;
  onNodeDoubleClick: (
    e: MouseEvent<SVGElement>,
    contour: Contour,
    point: Point,
  ) => void;
}) {
  return (
    <>
      {tool === "select" &&
        contours.map((contour) => (
          <g key={`segs-${contour.id}`}>
            {contour.points.map((a, idx) => {
              const b = contour.points[(idx + 1) % contour.points.length];
              const d = segmentPathData(a, b);
              const isSel =
                selectedSegment?.contourId === contour.id &&
                selectedSegment.index === idx;
              const isHov =
                hoveredSegment?.contourId === contour.id &&
                hoveredSegment.index === idx;
              return (
                <g key={`${contour.id}:${idx}`}>
                  {(isSel || isHov) && (
                    <path
                      className={isSel ? "segment-selected" : "segment-hovered"}
                      d={d}
                      strokeWidth={(isSel ? 3 : 2) * px}
                    />
                  )}
                  <path
                    className="segment-hit"
                    data-segment-id={`${contour.id}:${idx}`}
                    d={d}
                    strokeWidth={12 * px}
                    onPointerEnter={() =>
                      onHoverSegment({ contourId: contour.id, index: idx })
                    }
                    onPointerLeave={() => {
                      if (
                        hoveredSegment?.contourId === contour.id &&
                        hoveredSegment.index === idx
                      ) {
                        onHoverSegment(null);
                      }
                    }}
                    onPointerDown={(e) => onStartSegmentDrag(e, contour, idx)}
                    onDoubleClick={(e) => onSegmentDoubleClick(e, contour, idx)}
                  />
                </g>
              );
            })}
          </g>
        ))}

      {kinks.map(([kx, ky], idx) => (
        <circle
          key={idx}
          className="kink-ring"
          cx={kx}
          cy={-ky}
          r={11 * px}
          strokeWidth={2 * px}
        />
      ))}

      {contours.map((contour) => {
        const arrow = startDirectionPoints(contour, px);
        const startSelected =
          contour.points[0] && selectedSet.has(contour.points[0].id);
        return (
          <g key={contour.id}>
            {arrow && (
              <polygon
                className={
                  startSelected
                    ? "contour-start contour-start-selected"
                    : "contour-start"
                }
                data-contour-start="true"
                points={arrow}
              />
            )}
            {contour.points.map((point) => {
              const isSelected = selectedSet.has(point.id);
              const half = (isSelected ? 6.5 : 4.5) * px;
              return (
                <g
                  key={point.id}
                  className={isSelected ? "point point-selected" : "point"}
                >
                  {point.incoming && (
                    <>
                      <line
                        className="handle-arm"
                        x1={point.x}
                        y1={-point.y}
                        x2={point.incoming[0]}
                        y2={-point.incoming[1]}
                        strokeWidth={px}
                      />
                      <circle
                        className="handle-dot"
                        data-handle-id={`${point.id}:in`}
                        cx={point.incoming[0]}
                        cy={-point.incoming[1]}
                        r={4 * px}
                        strokeWidth={1.5 * px}
                        onPointerDown={(e) =>
                          onStartNodeOrHandleDrag(e, contour.id, point, "in")
                        }
                      />
                    </>
                  )}
                  {point.outgoing && (
                    <>
                      <line
                        className="handle-arm"
                        x1={point.x}
                        y1={-point.y}
                        x2={point.outgoing[0]}
                        y2={-point.outgoing[1]}
                        strokeWidth={px}
                      />
                      <circle
                        className="handle-dot"
                        data-handle-id={`${point.id}:out`}
                        cx={point.outgoing[0]}
                        cy={-point.outgoing[1]}
                        r={4 * px}
                        strokeWidth={1.5 * px}
                        onPointerDown={(e) =>
                          onStartNodeOrHandleDrag(e, contour.id, point, "out")
                        }
                      />
                    </>
                  )}
                  {point.smooth ? (
                    <circle
                      className={
                        isSelected ? "node-dot node-selected" : "node-dot"
                      }
                      data-node-id={point.id}
                      data-smooth="true"
                      cx={point.x}
                      cy={-point.y}
                      r={half * 1.1}
                      strokeWidth={1.5 * px}
                      onPointerDown={(e) =>
                        onStartNodeOrHandleDrag(e, contour.id, point, "node")
                      }
                      onDoubleClick={(e) =>
                        onNodeDoubleClick(e, contour, point)
                      }
                    />
                  ) : (
                    <rect
                      className={
                        isSelected ? "node-dot node-selected" : "node-dot"
                      }
                      data-node-id={point.id}
                      data-smooth="false"
                      x={point.x - half}
                      y={-point.y - half}
                      width={2 * half}
                      height={2 * half}
                      strokeWidth={1.5 * px}
                      onPointerDown={(e) =>
                        onStartNodeOrHandleDrag(e, contour.id, point, "node")
                      }
                      onDoubleClick={(e) =>
                        onNodeDoubleClick(e, contour, point)
                      }
                    />
                  )}
                </g>
              );
            })}
          </g>
        );
      })}
    </>
  );
}

export function PenPreviewLayer({
  penPoints,
  penCursor,
  penCloseHot,
  px,
}: {
  penPoints: Point[];
  penCursor: XY | null;
  penCloseHot: boolean;
  px: number;
}) {
  if (penPoints.length === 0) return null;
  const last = penPoints[penPoints.length - 1];
  const rubberTarget = penCloseHot
    ? ([penPoints[0].x, penPoints[0].y] as XY)
    : penCursor;
  const rubberPath = rubberTarget
    ? last.outgoing
      ? `M ${last.x} ${-last.y} C ${last.outgoing[0]} ${-last.outgoing[1]} ${rubberTarget[0]} ${-rubberTarget[1]} ${rubberTarget[0]} ${-rubberTarget[1]}`
      : `M ${last.x} ${-last.y} L ${rubberTarget[0]} ${-rubberTarget[1]}`
    : null;
  return (
    <g className="pen-preview">
      <path
        className="pen-stroke"
        d={openPathData(penPoints)}
        strokeWidth={2 * px}
      />
      {rubberPath && (
        <path
          className="pen-rubber"
          d={rubberPath}
          strokeWidth={1.25 * px}
          strokeDasharray={`${4 * px} ${4 * px}`}
        />
      )}
      {penPoints.map((p, idx) => (
        <g key={p.id}>
          {p.incoming && (
            <>
              <line
                className="pen-handle-arm"
                x1={p.x}
                y1={-p.y}
                x2={p.incoming[0]}
                y2={-p.incoming[1]}
                strokeWidth={px}
              />
              <circle
                className="pen-handle-dot"
                cx={p.incoming[0]}
                cy={-p.incoming[1]}
                r={3.5 * px}
                strokeWidth={1.5 * px}
              />
            </>
          )}
          {p.outgoing && (
            <>
              <line
                className="pen-handle-arm"
                x1={p.x}
                y1={-p.y}
                x2={p.outgoing[0]}
                y2={-p.outgoing[1]}
                strokeWidth={px}
              />
              <circle
                className="pen-handle-dot"
                cx={p.outgoing[0]}
                cy={-p.outgoing[1]}
                r={3.5 * px}
                strokeWidth={1.5 * px}
              />
            </>
          )}
          {idx === 0 && penPoints.length >= 2 && (
            <circle
              className={penCloseHot ? "pen-close-ring hot" : "pen-close-ring"}
              data-pen-close="true"
              cx={p.x}
              cy={-p.y}
              r={9 * px}
              strokeWidth={2 * px}
            />
          )}
          <circle
            className="pen-node"
            cx={p.x}
            cy={-p.y}
            r={4.5 * px}
            strokeWidth={1.5 * px}
          />
        </g>
      ))}
    </g>
  );
}
