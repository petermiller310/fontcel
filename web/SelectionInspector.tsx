import type { EditorTool, PointCommit, SegmentSelection } from "./GlyphCanvas";
import type { Contour, Glyph, Operation, Point } from "./model.generated";
import {
  alignSelectedPoints,
  clampCoord,
  clampXY,
  convertSegmentKind,
  deletePointsFromGlyph,
  isCubicSegment,
  removeContour,
  replaceContour,
  retractPointHandles,
  reverseContour,
  splitSegment,
  toggleContourRole,
  togglePointSmooth,
} from "./outlineOps";

type ActiveContourSelection =
  | { contour: Contour; point: Point; index: number }
  | { contour: Contour; segment: { index: number; cubic: boolean } }
  | null;

interface SelectionInspectorProps {
  glyph: Glyph;
  glyphLabel: string;
  tool: EditorTool;
  penRole: "outline" | "counter";
  selectedIds: string[];
  selectedSegment: SegmentSelection | null;
  busy: boolean;
  editingSourceId?: string | null;
  onSelectIds: (ids: string[]) => void;
  onSelectSegment: (seg: SegmentSelection | null) => void;
  onCommitPoint: (commit: PointCommit) => void;
  onCommitGlyph: (label: string, nextGlyph: Glyph) => void;
  onCommitOps?: (label: string, ops: Operation[]) => void;
}

function resolveSelection(
  glyph: Glyph,
  selectedIds: string[],
  selectedSegment: SegmentSelection | null,
): ActiveContourSelection {
  if (selectedIds.length === 1) {
    const pid = selectedIds[0];
    for (const contour of glyph.contours) {
      const idx = contour.points.findIndex((p) => p.id === pid);
      if (idx >= 0) return { contour, point: contour.points[idx], index: idx };
    }
  }
  if (selectedSegment) {
    const contour = glyph.contours.find(
      (c) => c.id === selectedSegment.contourId,
    );
    if (contour && contour.points.length >= 2) {
      const a = contour.points[selectedSegment.index % contour.points.length];
      const b =
        contour.points[(selectedSegment.index + 1) % contour.points.length];
      return {
        contour,
        segment: { index: selectedSegment.index, cubic: isCubicSegment(a, b) },
      };
    }
  }
  return null;
}

export function SelectionInspector({
  glyph,
  glyphLabel,
  tool,
  penRole,
  selectedIds,
  selectedSegment,
  busy,
  editingSourceId = null,
  onSelectIds,
  onSelectSegment,
  onCommitPoint,
  onCommitGlyph,
  onCommitOps,
}: SelectionInspectorProps) {
  if (tool === "pen") {
    return (
      <section className="panel" aria-label="Pen tool">
        <h3>Pen · {penRole}</h3>
        <p className="note">
          Click for a corner, drag for a smooth curve, and click the start point
          or press Enter to close. Backspace removes the last point; Esc
          cancels.
        </p>
      </section>
    );
  }

  if (tool === "knife") {
    return (
      <section className="panel" aria-label="Knife tool">
        <h3>Knife</h3>
        <p className="note">
          Drag a line across any contour to slice it cleanly into separate
          contours. Hold Shift for horizontal or vertical cuts.
        </p>
      </section>
    );
  }

  if (tool === "ruler") {
    return (
      <section className="panel" aria-label="Ruler tool">
        <h3>Ruler</h3>
        <p className="note">
          Drag across the canvas to measure distance, dx, dy, and angle in font
          units. Hold Shift for horizontal or vertical measurements.
        </p>
      </section>
    );
  }

  if (tool !== "select") return null;

  if (selectedIds.length > 1) {
    return (
      <section className="panel" aria-label="Selection">
        <h3>{selectedIds.length} points selected</h3>
        <div className="action-grid">
          <button
            type="button"
            className="btn-subtle"
            disabled={busy}
            onClick={() =>
              onCommitGlyph(
                `Align X in ${glyphLabel}`,
                alignSelectedPoints(glyph, new Set(selectedIds), "x"),
              )
            }
          >
            Align X
          </button>
          <button
            type="button"
            className="btn-subtle"
            disabled={busy}
            onClick={() =>
              onCommitGlyph(
                `Align Y in ${glyphLabel}`,
                alignSelectedPoints(glyph, new Set(selectedIds), "y"),
              )
            }
          >
            Align Y
          </button>
          <button
            type="button"
            className="btn-subtle span-full"
            disabled={busy}
            onClick={() => {
              const nextGlyph = deletePointsFromGlyph(
                glyph,
                new Set(selectedIds),
              );
              onSelectIds([]);
              onCommitGlyph(
                `Delete ${selectedIds.length} points in ${glyphLabel}`,
                nextGlyph,
              );
            }}
          >
            Delete points
          </button>
        </div>
      </section>
    );
  }

  const sel = resolveSelection(glyph, selectedIds, selectedSegment);
  if (!sel) return null;

  return (
    <section className="panel" aria-label="Selection">
      {"point" in sel ? (
        <>
          <h3>
            Point
            <span>{sel.point.smooth ? "Smooth" : "Corner"}</span>
          </h3>
          <div className="field-grid selection-coords">
            <label>
              X
              <input
                type="number"
                aria-label="Point X"
                key={`px-${sel.point.id}-${sel.point.x}`}
                defaultValue={sel.point.x}
                onKeyDown={(e) => {
                  if (e.key === "Enter") e.currentTarget.blur();
                }}
                onBlur={(e) => {
                  const val = Number(e.target.value);
                  const pt = sel.point;
                  if (Number.isFinite(val) && Math.round(val) !== pt.x) {
                    const dx = clampCoord(val) - pt.x;
                    onCommitPoint({
                      contourId: sel.contour.id,
                      point: {
                        ...pt,
                        x: clampCoord(pt.x + dx),
                        incoming: pt.incoming
                          ? clampXY(pt.incoming[0] + dx, pt.incoming[1])
                          : null,
                        outgoing: pt.outgoing
                          ? clampXY(pt.outgoing[0] + dx, pt.outgoing[1])
                          : null,
                      },
                    });
                  }
                }}
              />
            </label>
            <label>
              Y
              <input
                type="number"
                aria-label="Point Y"
                key={`py-${sel.point.id}-${sel.point.y}`}
                defaultValue={sel.point.y}
                onKeyDown={(e) => {
                  if (e.key === "Enter") e.currentTarget.blur();
                }}
                onBlur={(e) => {
                  const val = Number(e.target.value);
                  const pt = sel.point;
                  if (Number.isFinite(val) && Math.round(val) !== pt.y) {
                    const dy = clampCoord(val) - pt.y;
                    onCommitPoint({
                      contourId: sel.contour.id,
                      point: {
                        ...pt,
                        y: clampCoord(pt.y + dy),
                        incoming: pt.incoming
                          ? clampXY(pt.incoming[0], pt.incoming[1] + dy)
                          : null,
                        outgoing: pt.outgoing
                          ? clampXY(pt.outgoing[0], pt.outgoing[1] + dy)
                          : null,
                      },
                    });
                  }
                }}
              />
            </label>
          </div>
          <div className="action-grid">
            <button
              type="button"
              className="btn-subtle"
              disabled={busy}
              onClick={() =>
                onCommitGlyph(
                  `${sel.point.smooth ? "Corner" : "Smooth"} point in ${glyphLabel}`,
                  replaceContour(
                    glyph,
                    togglePointSmooth(sel.contour, sel.point.id),
                  ),
                )
              }
            >
              {sel.point.smooth ? "Make corner" : "Make smooth"}
            </button>
            <button
              type="button"
              className="btn-subtle"
              disabled={busy || (!sel.point.incoming && !sel.point.outgoing)}
              onClick={() =>
                onCommitGlyph(
                  `Retract handles in ${glyphLabel}`,
                  replaceContour(
                    glyph,
                    retractPointHandles(sel.contour, sel.point.id),
                  ),
                )
              }
            >
              Clear handles
            </button>
            <button
              type="button"
              className="btn-subtle"
              disabled={busy}
              onClick={() => {
                const { contour, insertedId } = splitSegment(
                  sel.contour,
                  sel.index,
                  0.5,
                );
                onSelectIds([insertedId]);
                onCommitGlyph(
                  `Insert point in ${glyphLabel}`,
                  replaceContour(glyph, contour),
                );
              }}
            >
              Insert after
            </button>
            <button
              type="button"
              className="btn-subtle"
              disabled={busy}
              onClick={() => {
                const nextGlyph = deletePointsFromGlyph(
                  glyph,
                  new Set([sel.point.id]),
                );
                onSelectIds([]);
                onCommitGlyph(`Delete point in ${glyphLabel}`, nextGlyph);
              }}
            >
              Delete point
            </button>
            {onCommitOps && sel.index !== 0 && (
              <button
                type="button"
                className="btn-subtle span-full"
                disabled={busy}
                onClick={() =>
                  onCommitOps(`Set start point in ${glyphLabel}`, [
                    {
                      op: "set_start_point",
                      glyph: glyph.id,
                      contour: sel.contour.id,
                      point: sel.point.id,
                      source: editingSourceId ?? undefined,
                    },
                  ])
                }
              >
                Set start point
              </button>
            )}
          </div>
        </>
      ) : (
        <>
          <h3>
            Segment
            <span>{sel.segment.cubic ? "Cubic" : "Line"}</span>
          </h3>
          <div className="action-grid">
            <button
              type="button"
              className="btn-subtle"
              disabled={busy}
              onClick={() => {
                const toCurve = !sel.segment.cubic;
                onCommitGlyph(
                  `Convert segment to ${toCurve ? "curve" : "line"} in ${glyphLabel}`,
                  replaceContour(
                    glyph,
                    convertSegmentKind(sel.contour, sel.segment.index, toCurve),
                  ),
                );
              }}
            >
              {sel.segment.cubic ? "Make line" : "Make curve"}
            </button>
            <button
              type="button"
              className="btn-subtle"
              disabled={busy}
              onClick={() => {
                const { contour, insertedId } = splitSegment(
                  sel.contour,
                  sel.segment.index,
                  0.5,
                );
                onSelectSegment(null);
                onSelectIds([insertedId]);
                onCommitGlyph(
                  `Split segment in ${glyphLabel}`,
                  replaceContour(glyph, contour),
                );
              }}
            >
              Split segment
            </button>
          </div>
        </>
      )}
      <div className="contour-actions">
        <span>
          Contour · {sel.contour.role} ({sel.contour.points.length}p)
        </span>
        <div className="action-grid">
          <button
            type="button"
            className="btn-subtle"
            disabled={busy}
            onClick={() => {
              onSelectSegment(null);
              onSelectIds(sel.contour.points.map((p) => p.id));
            }}
          >
            Select contour
          </button>
          <button
            type="button"
            className="btn-subtle"
            disabled={busy}
            onClick={() =>
              onCommitGlyph(
                `Switch contour role in ${glyphLabel}`,
                toggleContourRole(glyph, sel.contour.id),
              )
            }
          >
            {sel.contour.role === "outline" ? "Make counter" : "Make outline"}
          </button>
          <button
            type="button"
            className="btn-subtle"
            disabled={busy}
            onClick={() =>
              onCommitGlyph(
                `Reverse contour in ${glyphLabel}`,
                replaceContour(glyph, reverseContour(sel.contour)),
              )
            }
          >
            Reverse
          </button>
          <button
            type="button"
            className="btn-subtle"
            disabled={busy}
            onClick={() => {
              const nextGlyph = removeContour(glyph, sel.contour.id);
              onSelectIds([]);
              onSelectSegment(null);
              onCommitGlyph(`Delete contour in ${glyphLabel}`, nextGlyph);
            }}
          >
            Delete contour
          </button>
          {onCommitOps && (
            <>
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() =>
                  onCommitOps(`G2 harmonize ${glyphLabel}`, [
                    {
                      op: "harmonize_contour",
                      glyph: glyph.id,
                      contour: sel.contour.id,
                      mode: "curvature",
                      source: editingSourceId ?? undefined,
                    },
                  ])
                }
              >
                G2 Curve
              </button>
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() =>
                  onCommitOps(`Round corners in ${glyphLabel}`, [
                    {
                      op: "round_corners",
                      glyph: glyph.id,
                      contour: sel.contour.id,
                      radius: 20,
                      source: editingSourceId ?? undefined,
                    },
                  ])
                }
              >
                Round 20u
              </button>
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() =>
                  onCommitOps(`Offset contour in ${glyphLabel}`, [
                    {
                      op: "offset_path",
                      glyph: glyph.id,
                      contour: sel.contour.id,
                      delta: 12,
                      source: editingSourceId ?? undefined,
                    },
                  ])
                }
              >
                Outset +12
              </button>
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() =>
                  onCommitOps(`Convert curve type in ${glyphLabel}`, [
                    {
                      op: "convert_curves",
                      glyph: glyph.id,
                      contour: sel.contour.id,
                      to:
                        sel.contour.curve_type === "quadratic"
                          ? "cubic"
                          : "quadratic",
                      source: editingSourceId ?? undefined,
                    },
                  ])
                }
              >
                {sel.contour.curve_type === "quadratic"
                  ? "To Cubic"
                  : "To Quad"}
              </button>
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() =>
                  onCommitOps(`Flip horizontal ${glyphLabel}`, [
                    {
                      op: "transform",
                      glyph: glyph.id,
                      contour: sel.contour.id,
                      scale_x: -1,
                      source: editingSourceId ?? undefined,
                    },
                  ])
                }
              >
                Flip H
              </button>
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() =>
                  onCommitOps(`Flip vertical ${glyphLabel}`, [
                    {
                      op: "transform",
                      glyph: glyph.id,
                      contour: sel.contour.id,
                      scale_y: -1,
                      source: editingSourceId ?? undefined,
                    },
                  ])
                }
              >
                Flip V
              </button>
            </>
          )}
        </div>
      </div>
    </section>
  );
}
