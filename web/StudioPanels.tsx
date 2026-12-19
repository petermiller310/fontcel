import { useMemo, useState } from "react";
import { call, type ValidationReport } from "./bridge";
import type { Axis, Family, Glyph, Operation } from "./model.generated";
import { glyphToPutPayload, makeId } from "./outlineOps";
import { CATALOG_PRESET_IDS, type CatalogPresetId } from "./repertoire";

type StudioTab = "craft" | "kern" | "opentype" | "masters" | "qa";

interface StudioPanelsProps {
  projectId: string;
  revision: number;
  family: Family;
  glyph: Glyph;
  glyphLabel: string;
  editingSourceId: string | null;
  busy: boolean;
  onCommit: (label: string, ops: Operation[]) => Promise<boolean> | void;
  onSelectWeight: (weight: number) => void;
  onOpenCompare?: () => void;
  onNotify: (msg: string) => void;
  onFail: (err: unknown) => void;
}

export function StudioPanels({
  projectId,
  revision,
  family,
  glyph,
  glyphLabel,
  editingSourceId,
  busy,
  onCommit,
  onSelectWeight,
  onOpenCompare,
  onNotify,
  onFail,
}: StudioPanelsProps) {
  const [tab, setTab] = useState<StudioTab>("craft");

  // Craft state
  const [anchorName, setAnchorName] = useState("top");
  const [anchorX, setAnchorX] = useState("300");
  const [anchorY, setAnchorY] = useState(String(family.vertical.cap_height));
  const [compSource, setCompSource] = useState(family.glyphs[0]?.id ?? "");
  const [compX, setCompX] = useState("0");
  const [compY, setCompY] = useState("0");
  const [compScale, setCompScale] = useState("1");
  const [guideName, setGuideName] = useState("");
  const [guideY, setGuideY] = useState(String(family.vertical.x_height));
  const [guideAngle, setGuideAngle] = useState("0");
  const [accentInput, setAccentInput] = useState("");
  const [repertoirePreset, setRepertoirePreset] =
    useState<CatalogPresetId>("latin-1");
  const [txScale, setTxScale] = useState("1.0");
  const [txRotate, setTxRotate] = useState("0");
  const [txSlant, setTxSlant] = useState("0");

  // Kern state
  const [kernLeft, setKernLeft] = useState("");
  const [kernRight, setKernRight] = useState("");
  const [kernVal, setKernVal] = useState("-40");
  const [kernFilter, setKernFilter] = useState("");
  const [showAllKern, setShowAllKern] = useState(false);
  const [grpSide, setGrpSide] = useState<"left" | "right">("left");
  const [grpName, setGrpName] = useState("");
  const [grpMembers, setGrpMembers] = useState("");

  // OpenType state
  const [feaDraft, setFeaDraft] = useState<string | null>(null);
  const [ligSources, setLigSources] = useState("");
  const [ligTarget, setLigTarget] = useState("");

  // Masters & Axes state
  const [masterName, setMasterName] = useState("Bold");
  const [masterWeight, setMasterWeight] = useState("700");
  const [masterSparse, setMasterSparse] = useState(false);
  const [axisTag, setAxisTag] = useState("wdth");
  const [axisName, setAxisName] = useState("Width");
  const [axisMin, setAxisMin] = useState("75");
  const [axisDef, setAxisDef] = useState("100");
  const [axisMax, setAxisMax] = useState("125");
  const [instName, setInstName] = useState("Medium");
  const [instWeight, setInstWeight] = useState("500");

  // QA state
  const [qaFormat, setQaFormat] = useState<
    "otf" | "ttf" | "woff2" | "variable_ttf" | "variable_otf"
  >("otf");
  const [qaRunning, setQaRunning] = useState(false);
  const [lastQa, setLastQa] = useState<{
    target: string;
    report: ValidationReport;
  } | null>(null);
  const qaReport =
    lastQa?.target === qaFormat &&
    lastQa.report.project_id === projectId &&
    lastQa.report.revision === revision
      ? lastQa.report
      : null;

  const activeMaster = useMemo(
    () =>
      editingSourceId
        ? (family.masters.find((m) => m.id === editingSourceId) ?? null)
        : null,
    [family.masters, editingSourceId],
  );
  const activeKerning = activeMaster?.kerning ?? family.kerning;
  const filteredKernEntries = useMemo(() => {
    const entries = Object.entries(activeKerning);
    const q = kernFilter.trim().toLowerCase();
    if (!q) return entries;
    return entries.filter(([key]) => key.toLowerCase().includes(q));
  }, [activeKerning, kernFilter]);
  const visibleKernEntries = showAllKern
    ? filteredKernEntries
    : filteredKernEntries.slice(0, 20);
  const feaValue = feaDraft ?? family.features_fea ?? "";

  function duplicateAsAlternate() {
    const rawBase = (glyph.name || glyph.id).split(".")[0] || "glyph";
    const existingIds = new Set(family.glyphs.map((g) => g.id));
    const existingNames = new Set(family.glyphs.map((g) => g.name || g.id));
    let idx = 1;
    while (
      existingNames.has(`${rawBase}.alt${idx}`) ||
      existingIds.has(`${rawBase}_alt${idx}`)
    ) {
      idx += 1;
    }
    const newName = `${rawBase}.alt${idx}`;
    const newId = `${rawBase}_alt${idx}`.replace(/[^A-Za-z0-9_-]/g, "_");
    const cloned: Glyph = {
      ...glyph,
      id: newId,
      char: "",
      unicodes: [],
      name: newName,
      contours: glyph.contours.map((c) => ({
        ...c,
        id: makeId("c"),
        points: c.points.map((p) => ({ ...p, id: makeId("p") })),
      })),
      components: glyph.components.map((comp) => ({
        ...comp,
        id: makeId("cmp"),
      })),
      anchors: glyph.anchors.map((a) => ({ ...a, id: makeId("a") })),
    };
    onCommit(`Duplicate ${glyphLabel} as ${newName}`, [
      { op: "put_glyph", glyph: glyphToPutPayload(cloned) },
    ]);
  }

  function resolveGlyphId(raw: string): string | null {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    if (trimmed.startsWith("@")) return trimmed;
    const exact = family.glyphs.find(
      (g) => g.id === trimmed || g.char === trimmed || g.name === trimmed,
    );
    return exact?.id ?? null;
  }

  async function runQa() {
    setQaRunning(true);
    try {
      const report = await call("validate_font", {
        project_id: projectId,
        format: qaFormat,
        run_external: true,
      });
      setLastQa({ target: qaFormat, report });
    } catch (err) {
      onFail(err);
    } finally {
      setQaRunning(false);
    }
  }

  return (
    <section className="panel studio-tabs-panel" aria-label="Studio tools">
      <div className="segments studio-tab-bar" role="tablist">
        {(
          [
            ["craft", "Craft"],
            ["kern", "Kern"],
            ["opentype", "FEA"],
            ["masters", "Masters"],
            ["qa", "QA"],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            className={tab === id ? "pill active" : "pill"}
            onClick={() => setTab(id)}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === "craft" && (
        <div className="tab-body">
          <div className="sub-group">
            <h4>Primitives &amp; Booleans</h4>
            <div className="action-grid">
              {(
                [
                  ["rectangle", "Rect"],
                  ["ellipse", "Ellipse"],
                  ["superellipse", "Super"],
                  ["ring", "Ring"],
                ] as const
              ).map(([shape, label]) => (
                <button
                  key={shape}
                  type="button"
                  className="btn-subtle"
                  disabled={busy}
                  onClick={() =>
                    onCommit(`Add ${label} to ${glyphLabel}`, [
                      {
                        op: "add_shape",
                        glyph: glyph.id,
                        source: editingSourceId ?? undefined,
                        shape,
                        x: 80,
                        y: 0,
                        width: Math.max(120, Math.round(glyph.advance - 160)),
                        height: Math.max(120, family.vertical.x_height),
                        stem_x: shape === "ring" ? 80 : undefined,
                      },
                    ])
                  }
                >
                  + {label}
                </button>
              ))}
              {(
                [
                  ["remove_overlap", "No Overlap"],
                  ["union", "Union"],
                  ["subtract", "Subtract"],
                  ["intersect", "Intersect"],
                  ["xor", "XOR"],
                ] as const
              ).map(([action, label]) => (
                <button
                  key={action}
                  type="button"
                  className="btn-subtle"
                  disabled={busy || glyph.contours.length === 0}
                  onClick={() =>
                    onCommit(`${label} ${glyphLabel}`, [
                      {
                        op: "boolean",
                        glyph: glyph.id,
                        source: editingSourceId ?? undefined,
                        action,
                      },
                    ])
                  }
                >
                  {label}
                </button>
              ))}
            </div>
          </div>

          <div className="sub-group">
            <h4>Transform {glyphLabel}</h4>
            <div className="compact-row">
              <label>
                Scale
                <input
                  type="number"
                  step="0.05"
                  value={txScale}
                  onChange={(e) => setTxScale(e.target.value)}
                />
              </label>
              <label>
                Rot°
                <input
                  type="number"
                  step="1"
                  value={txRotate}
                  onChange={(e) => setTxRotate(e.target.value)}
                />
              </label>
              <label>
                Slant°
                <input
                  type="number"
                  step="1"
                  value={txSlant}
                  onChange={(e) => setTxSlant(e.target.value)}
                />
              </label>
            </div>
            <div className="action-grid">
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() => {
                  const s = Number(txScale) || 1;
                  const r = Number(txRotate) || 0;
                  const sl = Number(txSlant) || 0;
                  onCommit(`Transform ${glyphLabel}`, [
                    {
                      op: "transform",
                      glyph: glyph.id,
                      source: editingSourceId ?? undefined,
                      scale_x: s,
                      scale_y: s,
                      degrees: r,
                      slant_degrees: sl,
                    },
                  ]);
                }}
              >
                Apply transform
              </button>
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() => {
                  const deg = Number(txSlant) || 10;
                  onCommit(`Slant family ${deg}°`, [
                    {
                      op: "slant_family",
                      degrees: deg,
                      reinsert_extrema: true,
                      optical_compensation: 0.35,
                    },
                  ]);
                }}
              >
                Slant family
              </button>
            </div>
          </div>

          <div className="sub-group">
            <h4>Anchors ({glyph.anchors.length})</h4>
            {glyph.anchors.length > 0 && (
              <ul className="mini-list">
                {glyph.anchors.map((a) => (
                  <li key={a.id}>
                    <span>
                      <strong>{a.name}</strong> ({a.x}, {a.y})
                    </span>
                    <button
                      type="button"
                      className="pill"
                      disabled={busy}
                      onClick={() =>
                        onCommit(`Remove anchor ${a.name}`, [
                          {
                            op: "set_anchor",
                            glyph: glyph.id,
                            source: editingSourceId ?? undefined,
                            anchor: a,
                            remove: true,
                          },
                        ])
                      }
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <div className="compact-row">
              <input
                aria-label="Anchor name"
                placeholder="top / _top"
                value={anchorName}
                onChange={(e) => setAnchorName(e.target.value)}
              />
              <input
                type="number"
                aria-label="Anchor X"
                value={anchorX}
                onChange={(e) => setAnchorX(e.target.value)}
              />
              <input
                type="number"
                aria-label="Anchor Y"
                value={anchorY}
                onChange={(e) => setAnchorY(e.target.value)}
              />
              <button
                type="button"
                className="btn-subtle"
                disabled={busy || !anchorName.trim()}
                onClick={() =>
                  onCommit(`Add anchor ${anchorName}`, [
                    {
                      op: "set_anchor",
                      glyph: glyph.id,
                      source: editingSourceId ?? undefined,
                      anchor: {
                        id: makeId("anc"),
                        name: anchorName.trim(),
                        x: Math.round(Number(anchorX) || 0),
                        y: Math.round(Number(anchorY) || 0),
                      },
                    },
                  ])
                }
              >
                Add
              </button>
            </div>
          </div>

          <div className="sub-group">
            <h4>Components ({glyph.components.length})</h4>
            {glyph.components.length > 0 && (
              <ul className="mini-list">
                {glyph.components.map((c) => (
                  <li key={c.id}>
                    <span>
                      <strong>{c.source}</strong> ({c.x}, {c.y})
                    </span>
                    <span className="row-btns">
                      <button
                        type="button"
                        className="pill"
                        disabled={busy}
                        onClick={() =>
                          onCommit(`Decompose ${c.source}`, [
                            {
                              op: "decompose_component",
                              glyph: glyph.id,
                              source: editingSourceId ?? undefined,
                              component: c.id,
                            },
                          ])
                        }
                      >
                        Flat
                      </button>
                      <button
                        type="button"
                        className="pill"
                        disabled={busy}
                        onClick={() =>
                          onCommit(`Remove component ${c.source}`, [
                            {
                              op: "set_component",
                              glyph: glyph.id,
                              source: editingSourceId ?? undefined,
                              component: c,
                              remove: true,
                            },
                          ])
                        }
                      >
                        ×
                      </button>
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <div className="compact-row">
              <select
                aria-label="Component source glyph"
                value={compSource}
                onChange={(e) => setCompSource(e.target.value)}
              >
                {family.glyphs
                  .filter((g) => g.id !== glyph.id)
                  .slice(0, 200)
                  .map((g) => (
                    <option key={g.id} value={g.id}>
                      {g.char ? `${g.char} (${g.id})` : g.id}
                    </option>
                  ))}
              </select>
              <input
                type="number"
                aria-label="Component X"
                value={compX}
                onChange={(e) => setCompX(e.target.value)}
              />
              <input
                type="number"
                aria-label="Component Y"
                value={compY}
                onChange={(e) => setCompY(e.target.value)}
              />
              <input
                type="number"
                step="0.05"
                aria-label="Component scale"
                value={compScale}
                onChange={(e) => setCompScale(e.target.value)}
              />
              <button
                type="button"
                className="btn-subtle"
                disabled={busy || !compSource}
                onClick={() => {
                  const s = Number(compScale) || 1;
                  onCommit(`Add component ${compSource}`, [
                    {
                      op: "set_component",
                      glyph: glyph.id,
                      source: editingSourceId ?? undefined,
                      component: {
                        id: makeId("cmp"),
                        source: compSource,
                        x: Math.round(Number(compX) || 0),
                        y: Math.round(Number(compY) || 0),
                        xx: s,
                        xy: 0,
                        yx: 0,
                        yy: s,
                      },
                    },
                  ]);
                }}
              >
                Add
              </button>
            </div>
          </div>

          <div className="sub-group">
            <h4>Layers &amp; Guidelines</h4>
            <div className="action-grid">
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() =>
                  onCommit(`Copy ${glyphLabel} to background`, [
                    {
                      op: "edit_layer",
                      glyph: glyph.id,
                      name: "background",
                      action: "copy_foreground",
                    },
                  ])
                }
              >
                Copy to BG
              </button>
              <button
                type="button"
                className="btn-subtle"
                disabled={busy || !glyph.layers?.length}
                onClick={() =>
                  onCommit(`Swap ${glyphLabel} background`, [
                    {
                      op: "edit_layer",
                      glyph: glyph.id,
                      name: glyph.layers?.[0]?.name ?? "background",
                      action: "swap_foreground",
                    },
                  ])
                }
              >
                Swap BG
              </button>
            </div>
            {(glyph.layers ?? []).map((ly) => (
              <div key={ly.name} className="mini-row">
                <label className="checkbox-field">
                  <input
                    type="checkbox"
                    checked={Boolean(ly.visible)}
                    onChange={() =>
                      onCommit(`Toggle layer ${ly.name}`, [
                        {
                          op: "edit_layer",
                          glyph: glyph.id,
                          name: ly.name,
                          action: "toggle_visible",
                        },
                      ])
                    }
                  />
                  {ly.name} ({ly.contours.length}c)
                </label>
                <button
                  type="button"
                  className="pill"
                  disabled={busy}
                  onClick={() =>
                    onCommit(`Remove layer ${ly.name}`, [
                      {
                        op: "edit_layer",
                        glyph: glyph.id,
                        name: ly.name,
                        action: "remove",
                      },
                    ])
                  }
                >
                  ×
                </button>
              </div>
            ))}
            <div className="compact-row">
              <input
                placeholder="Guide name"
                aria-label="Guideline name"
                value={guideName}
                onChange={(e) => setGuideName(e.target.value)}
              />
              <input
                type="number"
                aria-label="Guideline Y"
                value={guideY}
                onChange={(e) => setGuideY(e.target.value)}
              />
              <input
                type="number"
                aria-label="Guideline angle"
                value={guideAngle}
                onChange={(e) => setGuideAngle(e.target.value)}
              />
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() =>
                  onCommit("Add global guideline", [
                    {
                      op: "set_guideline",
                      guideline: {
                        id: makeId("gl"),
                        name: guideName.trim() || `y=${guideY}`,
                        x: 0,
                        y: Math.round(Number(guideY) || 0),
                        angle: Number(guideAngle) || 0,
                      },
                    },
                  ])
                }
              >
                + Guide
              </button>
            </div>
          </div>

          <div className="sub-group">
            <h4>Glyph &amp; Repertoire</h4>
            <div className="field-grid">
              <label>
                Name
                <input
                  aria-label="Glyph name"
                  key={`gname-${glyph.id}-${glyph.name ?? ""}`}
                  defaultValue={glyph.name ?? ""}
                  placeholder={glyph.id}
                  onBlur={(e) => {
                    const next = e.target.value.trim();
                    if (next && next !== (glyph.name ?? "")) {
                      onCommit(`Rename ${glyphLabel} to ${next}`, [
                        {
                          op: "rename_glyph",
                          glyph: glyph.id,
                          new_name: next,
                        },
                      ]);
                    }
                  }}
                />
              </label>
              <label>
                Unicode(s)
                <input
                  aria-label="Glyph unicodes"
                  key={`guni-${glyph.id}-${glyph.char}-${(glyph.unicodes ?? []).join(",")}`}
                  defaultValue={
                    glyph.unicodes && glyph.unicodes.length > 0
                      ? glyph.unicodes
                          .map((cp) =>
                            cp.toString(16).toUpperCase().padStart(4, "0"),
                          )
                          .join(", ")
                      : glyph.char
                        ? (glyph.char.codePointAt(0) ?? 0)
                            .toString(16)
                            .toUpperCase()
                            .padStart(4, "0")
                        : ""
                  }
                  placeholder="e.g. 0041 or blank"
                  onBlur={(e) => {
                    const raw = e.target.value.trim();
                    const prevHex = (
                      glyph.unicodes && glyph.unicodes.length > 0
                        ? glyph.unicodes
                        : glyph.char
                          ? [glyph.char.codePointAt(0) ?? 0]
                          : []
                    )
                      .map((cp) =>
                        cp.toString(16).toUpperCase().padStart(4, "0"),
                      )
                      .join(", ");
                    if (raw === prevHex) return;
                    if (!raw) {
                      onCommit(`Unencode ${glyphLabel}`, [
                        {
                          op: "set_glyph_info",
                          glyph: glyph.id,
                          unicodes: [],
                        },
                      ]);
                      return;
                    }
                    const parsed: number[] = [];
                    for (const tok of raw.split(/[\s,]+/).filter(Boolean)) {
                      const clean = tok
                        .replace(/^U\+/i, "")
                        .replace(/^0x/i, "");
                      if (!/^[0-9A-Fa-f]{1,6}$/.test(clean)) {
                        onFail(`Invalid Unicode hex: ${tok}`);
                        return;
                      }
                      const cp = parseInt(clean, 16);
                      if (cp > 0x10ffff) {
                        onFail(`Unicode out of range: ${tok}`);
                        return;
                      }
                      if (!parsed.includes(cp)) parsed.push(cp);
                    }
                    onCommit(`Set ${glyphLabel} Unicode`, [
                      {
                        op: "set_glyph_info",
                        glyph: glyph.id,
                        unicodes: parsed,
                      },
                    ]);
                  }}
                />
              </label>
              <label className="checkbox-field">
                <input
                  type="checkbox"
                  checked={glyph.export !== false}
                  onChange={(e) =>
                    onCommit(`Toggle export on ${glyphLabel}`, [
                      {
                        op: "set_glyph_info",
                        glyph: glyph.id,
                        export: e.target.checked,
                      },
                    ])
                  }
                />
                Export
              </label>
              <label>
                Category
                <select
                  aria-label="Glyph category"
                  value={glyph.category ?? "auto"}
                  onChange={(e) =>
                    onCommit(`Set ${glyphLabel} category`, [
                      {
                        op: "set_glyph_info",
                        glyph: glyph.id,
                        category: e.target.value as
                          "auto" | "base" | "ligature" | "mark" | "component",
                      },
                    ])
                  }
                >
                  <option value="auto">Auto</option>
                  <option value="base">Base</option>
                  <option value="ligature">Ligature</option>
                  <option value="mark">Mark</option>
                  <option value="component">Component</option>
                </select>
              </label>
            </div>
            <div className="mini-row">
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={duplicateAsAlternate}
              >
                + Duplicate as alternate
              </button>
            </div>
            <div className="compact-row">
              <input
                placeholder="Accents (áéí) or Lslash=L+slash"
                aria-label="Build accents input"
                value={accentInput}
                onChange={(e) => setAccentInput(e.target.value)}
              />
              <button
                type="button"
                className="btn-subtle"
                disabled={busy || !accentInput.trim()}
                onClick={() => {
                  const val = accentInput.trim();
                  const isRecipe = val.includes("=");
                  onCommit(`Build accents ${val}`, [
                    {
                      op: "build_accents",
                      characters: isRecipe ? "" : val,
                      recipes: isRecipe ? [val] : [],
                    },
                  ]);
                  setAccentInput("");
                }}
              >
                Build
              </button>
            </div>
            <div className="compact-row">
              <select
                aria-label="Repertoire preset"
                value={repertoirePreset}
                onChange={(e) =>
                  setRepertoirePreset(e.target.value as CatalogPresetId)
                }
              >
                {CATALOG_PRESET_IDS.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() =>
                  onCommit(`Generate ${repertoirePreset} repertoire`, [
                    { op: "generate_repertoire", preset: repertoirePreset },
                  ])
                }
              >
                + Preset
              </button>
            </div>
          </div>
        </div>
      )}

      {tab === "kern" && (
        <div className="tab-body">
          <div className="sub-group">
            <h4>Linked Metric Keys ({glyphLabel})</h4>
            <div className="compact-row">
              <label>
                LSB Key
                <input
                  key={`lmk-${glyph.id}-${glyph.left_metric_key ?? ""}`}
                  placeholder="=H"
                  defaultValue={glyph.left_metric_key ?? ""}
                  onBlur={(e) => {
                    const next = e.target.value.trim();
                    if (next !== (glyph.left_metric_key ?? "")) {
                      onCommit(`Set ${glyphLabel} LSB key`, [
                        {
                          op: "set_glyph_info",
                          glyph: glyph.id,
                          left_metric_key: next || null,
                        },
                      ]);
                    }
                  }}
                />
              </label>
              <label>
                RSB Key
                <input
                  key={`rmk-${glyph.id}-${glyph.right_metric_key ?? ""}`}
                  placeholder="=|H"
                  defaultValue={glyph.right_metric_key ?? ""}
                  onBlur={(e) => {
                    const next = e.target.value.trim();
                    if (next !== (glyph.right_metric_key ?? "")) {
                      onCommit(`Set ${glyphLabel} RSB key`, [
                        {
                          op: "set_glyph_info",
                          glyph: glyph.id,
                          right_metric_key: next || null,
                        },
                      ]);
                    }
                  }}
                />
              </label>
            </div>
            <button
              type="button"
              className="btn-subtle"
              disabled={busy}
              onClick={() =>
                onCommit("Recalculate linked metrics", [
                  { op: "recalculate_metrics" },
                ])
              }
            >
              Recalculate metrics
            </button>
          </div>

          <div className="sub-group">
            <h4>Kerning Pairs ({Object.keys(activeKerning).length})</h4>
            <div className="compact-row">
              <input
                aria-label="Kern left"
                placeholder="A or @grp"
                value={kernLeft}
                onChange={(e) => setKernLeft(e.target.value)}
              />
              <input
                aria-label="Kern right"
                placeholder="V or @grp"
                value={kernRight}
                onChange={(e) => setKernRight(e.target.value)}
              />
              <input
                type="number"
                aria-label="Kern value"
                value={kernVal}
                onChange={(e) => setKernVal(e.target.value)}
              />
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() => {
                  const l = resolveGlyphId(kernLeft);
                  const r = resolveGlyphId(kernRight);
                  if (!l || !r) {
                    onFail("Specify valid left & right glyphs or @groups.");
                    return;
                  }
                  onCommit(`Kern ${l}/${r}`, [
                    {
                      op: "kern_rule",
                      left: l,
                      right: r,
                      value: Math.round(Number(kernVal) || 0),
                      source: editingSourceId ?? undefined,
                    },
                  ]);
                  setKernLeft("");
                  setKernRight("");
                }}
              >
                Set
              </button>
            </div>
            {Object.keys(activeKerning).length > 10 && (
              <div className="compact-row">
                <input
                  aria-label="Filter kerning pairs"
                  placeholder="Filter pairs (e.g. A or @round)"
                  value={kernFilter}
                  onChange={(e) => setKernFilter(e.target.value)}
                />
              </div>
            )}
            <ul className="mini-list">
              {visibleKernEntries.map(([key, val]) => {
                const [l, r] = key.split("/");
                return (
                  <li key={key}>
                    <span>
                      <strong>
                        {l} / {r}
                      </strong>{" "}
                      {val}u
                    </span>
                    <button
                      type="button"
                      className="pill"
                      disabled={busy}
                      onClick={() =>
                        onCommit(`Remove kern ${key}`, [
                          {
                            op: "kern_rule",
                            left: l,
                            right: r,
                            value: null,
                            source: editingSourceId ?? undefined,
                          },
                        ])
                      }
                    >
                      ×
                    </button>
                  </li>
                );
              })}
            </ul>
            {filteredKernEntries.length > 20 && (
              <button
                type="button"
                className="btn-subtle"
                onClick={() => setShowAllKern((v) => !v)}
              >
                {showAllKern
                  ? "Show first 20"
                  : `Show all (${filteredKernEntries.length})`}
              </button>
            )}
          </div>

          <div className="sub-group">
            <h4>Kerning Groups ({family.kern_groups.length})</h4>
            <div className="compact-row">
              <select
                aria-label="Group side"
                value={grpSide}
                onChange={(e) => setGrpSide(e.target.value as "left" | "right")}
              >
                <option value="left">Left</option>
                <option value="right">Right</option>
              </select>
              <input
                aria-label="Group name"
                placeholder="round"
                value={grpName}
                onChange={(e) => setGrpName(e.target.value)}
              />
              <input
                aria-label="Group members"
                placeholder="O Q C G"
                value={grpMembers}
                onChange={(e) => setGrpMembers(e.target.value)}
              />
              <button
                type="button"
                className="btn-subtle"
                disabled={busy || !grpName.trim()}
                onClick={() => {
                  const tokens = grpMembers.includes(" ")
                    ? grpMembers.split(/\s+/)
                    : Array.from(grpMembers);
                  const members = tokens
                    .map((t) => resolveGlyphId(t))
                    .filter((x): x is string =>
                      Boolean(x && !x.startsWith("@")),
                    );
                  if (!members.length) {
                    onFail("Enter at least one existing glyph for this group.");
                    return;
                  }
                  onCommit(`Set kern group @${grpName}`, [
                    {
                      op: "kern_group",
                      side: grpSide,
                      name: grpName.trim(),
                      members,
                    },
                  ]);
                  setGrpName("");
                  setGrpMembers("");
                }}
              >
                Add
              </button>
            </div>
            {family.kern_groups.length > 0 && (
              <ul className="mini-list">
                {family.kern_groups.map((grp) => (
                  <li key={`${grp.side}-${grp.name}`}>
                    <span>
                      @{grp.name} ({grp.side}: {grp.members.join(" ")})
                    </span>
                    <button
                      type="button"
                      className="pill"
                      disabled={busy}
                      onClick={() =>
                        onCommit(`Remove group @${grp.name}`, [
                          {
                            op: "kern_group",
                            side: grp.side,
                            name: grp.name,
                            members: [],
                          },
                        ])
                      }
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}

      {tab === "opentype" && (
        <div className="tab-body">
          <div className="sub-group">
            <h4>Ligatures ({Object.keys(family.ligatures).length})</h4>
            <div className="compact-row">
              <input
                aria-label="Ligature sources"
                placeholder="f i"
                value={ligSources}
                onChange={(e) => setLigSources(e.target.value)}
              />
              <input
                aria-label="Ligature target"
                placeholder="f_i"
                value={ligTarget}
                onChange={(e) => setLigTarget(e.target.value)}
              />
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                onClick={() => {
                  const parts = (
                    ligSources.includes(" ")
                      ? ligSources.split(/\s+/)
                      : Array.from(ligSources)
                  )
                    .map((t) => resolveGlyphId(t))
                    .filter((x): x is string => Boolean(x));
                  const tgt = resolveGlyphId(ligTarget);
                  if (parts.length < 2 || !tgt) {
                    onFail("Specify 2+ source glyphs and a target glyph.");
                    return;
                  }
                  onCommit(`Add ligature ${parts.join("+")}`, [
                    { op: "ligature", sources: parts, target: tgt },
                  ]);
                  setLigSources("");
                  setLigTarget("");
                }}
              >
                Add
              </button>
            </div>
            {Object.keys(family.ligatures).length > 0 && (
              <ul className="mini-list">
                {Object.entries(family.ligatures).map(([k, v]) => (
                  <li key={k}>
                    <span>
                      {k.replaceAll("/", " + ")} → <strong>{v}</strong>
                    </span>
                    <button
                      type="button"
                      className="pill"
                      disabled={busy}
                      onClick={() =>
                        onCommit(`Remove ligature ${k}`, [
                          {
                            op: "ligature",
                            sources: k.split("/"),
                            target: null,
                          },
                        ])
                      }
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="sub-group">
            <h4>OpenType Features (AFDKO FEA)</h4>
            <textarea
              className="fea-editor"
              aria-label="OpenType FEA source"
              rows={8}
              spellCheck={false}
              placeholder="feature smcp {&#10;  sub a by a.sc;&#10;} smcp;"
              value={feaValue}
              onChange={(e) => setFeaDraft(e.target.value)}
            />
            <div className="mini-row">
              <button
                type="button"
                className="btn-primary"
                disabled={busy}
                onClick={async () => {
                  const ok = await onCommit("Update OpenType FEA", [
                    { op: "set_features", features_fea: feaValue },
                  ]);
                  if (ok !== false) setFeaDraft(null);
                }}
              >
                Save FEA
              </button>
              <button
                type="button"
                className="btn-subtle"
                disabled={busy}
                title="Generate cyclic calt FEA for .alt1/.alt2 multi-alternate glyphs"
                onClick={async () => {
                  const ok = await onCommit("Generate calt shuffler", [
                    { op: "set_features", build_calt_shuffler: true },
                  ]);
                  if (ok !== false) {
                    setFeaDraft(null);
                    onNotify("Generated cyclic calt shuffler FEA");
                  }
                }}
              >
                Build calt shuffler
              </button>
            </div>
          </div>
        </div>
      )}

      {tab === "masters" && (
        <div className="tab-body">
          <div className="sub-group">
            <h4>Masters ({family.masters.length + 1})</h4>
            <div className="compact-row">
              <input
                aria-label="New master name"
                placeholder="Bold"
                value={masterName}
                onChange={(e) => setMasterName(e.target.value)}
              />
              <input
                type="number"
                aria-label="New master weight"
                value={masterWeight}
                onChange={(e) => setMasterWeight(e.target.value)}
              />
            </div>
            <div className="mini-row">
              <label className="checkbox-field">
                <input
                  type="checkbox"
                  checked={masterSparse}
                  onChange={(e) => setMasterSparse(e.target.checked)}
                />
                Sparse master
              </label>
              <button
                type="button"
                className="btn-subtle"
                disabled={busy || !masterName.trim()}
                onClick={() => {
                  const w = Math.max(
                    1,
                    Math.min(1000, Math.round(Number(masterWeight) || 700)),
                  );
                  const id = masterName
                    .trim()
                    .toLowerCase()
                    .replace(/[^a-z0-9_-]+/g, "_")
                    .slice(0, 32);
                  onCommit(`Create master ${masterName}`, [
                    {
                      op: "create_master",
                      id: id || makeId("m"),
                      name: masterName.trim(),
                      weight: w,
                      sparse: masterSparse,
                    },
                  ]);
                }}
              >
                + Master
              </button>
            </div>
            {family.masters.length > 0 && (
              <>
                <ul className="mini-list">
                  {family.masters.map((m) => (
                    <li key={m.id}>
                      <button
                        type="button"
                        className="link-btn"
                        onClick={() => onSelectWeight(m.weight)}
                      >
                        {m.name} ({m.weight}
                        {m.sparse ? ", sparse" : ""})
                      </button>
                      <button
                        type="button"
                        className="pill"
                        disabled={busy}
                        onClick={() =>
                          onCommit(`Remove master ${m.name}`, [
                            { op: "remove_master", source: m.id },
                          ])
                        }
                      >
                        ×
                      </button>
                    </li>
                  ))}
                </ul>
                <button
                  type="button"
                  className="btn-subtle"
                  disabled={busy}
                  onClick={() =>
                    onCommit("Fix master compatibility", [
                      { op: "fix_compatibility" },
                    ])
                  }
                >
                  Fix compatibility
                </button>
              </>
            )}
          </div>

          <div className="sub-group">
            <h4>Variation Axes ({family.axes?.length ?? 0})</h4>
            <div className="compact-row">
              <input
                aria-label="Axis tag"
                maxLength={4}
                value={axisTag}
                onChange={(e) => setAxisTag(e.target.value)}
              />
              <input
                aria-label="Axis name"
                value={axisName}
                onChange={(e) => setAxisName(e.target.value)}
              />
            </div>
            <div className="compact-row">
              <input
                type="number"
                aria-label="Axis min"
                value={axisMin}
                onChange={(e) => setAxisMin(e.target.value)}
              />
              <input
                type="number"
                aria-label="Axis default"
                value={axisDef}
                onChange={(e) => setAxisDef(e.target.value)}
              />
              <input
                type="number"
                aria-label="Axis max"
                value={axisMax}
                onChange={(e) => setAxisMax(e.target.value)}
              />
              <button
                type="button"
                className="btn-subtle"
                disabled={busy || axisTag.trim().length !== 4}
                onClick={() => {
                  const nextAxis: Axis = {
                    tag: axisTag.trim(),
                    name: axisName.trim() || axisTag.trim(),
                    minimum: Number(axisMin) || 0,
                    default: Number(axisDef) || 0,
                    maximum: Number(axisMax) || 100,
                    hidden: false,
                    map: [],
                    labels: [],
                  };
                  const existing = (family.axes ?? []).filter(
                    (a) => a.tag !== nextAxis.tag,
                  );
                  onCommit(`Set axis ${nextAxis.tag}`, [
                    { op: "set_axes", axes: [...existing, nextAxis] },
                  ]);
                }}
              >
                + Axis
              </button>
            </div>
          </div>

          <div className="sub-group">
            <h4>Named Instances ({family.instances?.length ?? 0})</h4>
            <div className="compact-row">
              <input
                aria-label="Instance name"
                value={instName}
                onChange={(e) => setInstName(e.target.value)}
              />
              <input
                type="number"
                aria-label="Instance weight"
                value={instWeight}
                onChange={(e) => setInstWeight(e.target.value)}
              />
              <button
                type="button"
                className="btn-subtle"
                disabled={busy || !instName.trim()}
                onClick={() => {
                  const nextInst = {
                    id: makeId("inst"),
                    name: instName.trim(),
                    style: instName.trim(),
                    location: { wght: Number(instWeight) || 400 },
                  };
                  onCommit(`Add instance ${nextInst.name}`, [
                    {
                      op: "set_instances",
                      instances: [...(family.instances ?? []), nextInst],
                    },
                  ]);
                }}
              >
                + Inst
              </button>
            </div>
          </div>
        </div>
      )}

      {tab === "qa" && (
        <div className="tab-body">
          <div className="sub-group">
            <h4>Production Binary Pre-Flight</h4>
            <div className="compact-row">
              <select
                aria-label="QA export target"
                value={qaFormat}
                onChange={(e) =>
                  setQaFormat(
                    e.target.value as
                      "otf" | "ttf" | "woff2" | "variable_ttf" | "variable_otf",
                  )
                }
              >
                <option value="otf">Static OTF</option>
                <option value="ttf">Static TTF</option>
                <option value="woff2">Web WOFF2</option>
                {family.masters.length > 0 && (
                  <>
                    <option value="variable_ttf">Variable TTF</option>
                    <option value="variable_otf">Variable CFF2</option>
                  </>
                )}
              </select>
              <button
                type="button"
                className="btn-primary"
                disabled={qaRunning || busy}
                onClick={() => void runQa()}
              >
                {qaRunning ? "Checking…" : "Run QA"}
              </button>
            </div>
            {onOpenCompare && (
              <button
                type="button"
                className="btn-subtle span-full"
                onClick={onOpenCompare}
              >
                Compare revisions (Diffenator3 / built-in)
              </button>
            )}
            {lastQa && !qaReport && lastQa.report.project_id === projectId && (
              <p className="note" role="status">
                Previous check was for {lastQa.target.toUpperCase()} at revision{" "}
                {lastQa.report.revision}. Run QA again for this target.
              </p>
            )}
            {qaReport && (
              <div className="qa-results" role="status">
                <strong>
                  {family.name} · {qaFormat.toUpperCase()} · revision{" "}
                  {qaReport.revision}
                </strong>
                <div className="metric-chips">
                  <span>Pass {qaReport.summary.pass}</span>
                  <span>Warn {qaReport.summary.warn}</span>
                  <span>Fail {qaReport.summary.fail}</span>
                </div>
                <ul className="issue-list">
                  {qaReport.checks.map((chk) => (
                    <li key={chk.id} className={`qa-item qa-${chk.status}`}>
                      <strong>
                        [{chk.status.toUpperCase()}] {chk.id}
                      </strong>
                      <span>{chk.message}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
