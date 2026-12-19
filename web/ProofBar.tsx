import { Moon, SlidersHorizontal, Sun, X } from "lucide-react";
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
} from "react";

import { call, type StudioProof } from "./bridge";
import { DEFAULT_WEIGHT } from "./interpolate";
import type { Family, Operation, VerticalMetrics } from "./model.generated";

interface ProofBarProps {
  projectId: string;
  weight: number;
  busy: boolean;
  revision: number;
  family: Family;
  preview: string;
  vertical: VerticalMetrics;
  fontOtfBase64: string;
  fontBuildError?: string | null;
  fontFeatures?: string[];
  activeGlyphId: string;
  editingSourceId: string | null;
  visible?: boolean;
  onHide?: () => void;
  onPickGlyph: (glyphId: string) => void;
  onSavePreview: (text: string) => void;
  onCommit: (label: string, ops: Operation[]) => void;
}

const SIZES = [18, 28, 44, 64] as const;
const BASE_FEAT_TAGS = [
  "kern",
  "liga",
  "calt",
  "mark",
  "smcp",
  "onum",
  "ss01",
] as const;
const DEFAULT_ON_FEATS = new Set([
  "kern",
  "liga",
  "calt",
  "mark",
  "mkmk",
  "ccmp",
  "rclt",
  "locl",
  "rlig",
]);
/** Text set to fill the line is measured at this size, then scaled. */
const TRIAL = 100;
const SMALLEST_FILL = 18;
/** An input cuts off ink outside the font's metrics, so allow some, in em. */
const SPILL = 0.08;

/** The size at which the text fills its line, as far as the height allows. */
function useFillSize(
  lineRef: RefObject<HTMLDivElement | null>,
  trialRef: RefObject<HTMLSpanElement | null>,
  text: string,
  faceName: string,
  lineHeight: number,
  visible: boolean,
) {
  const [size, setSize] = useState(64);

  useLayoutEffect(() => {
    if (!visible) return;
    const line = lineRef.current;
    const trial = trialRef.current;
    if (!line || !trial) return;
    const measure = () => {
      const { width } = trial.getBoundingClientRect();
      if (!width || !line.clientWidth || !line.clientHeight) return;
      const widest = (TRIAL * (line.clientWidth - 2)) / width;
      const tallest = line.clientHeight / lineHeight;
      setSize(
        Math.max(
          SMALLEST_FILL,
          Math.floor(Math.min(widest, tallest) * 10) / 10,
        ),
      );
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(line);
    observer.observe(trial);
    return () => observer.disconnect();
  }, [lineRef, trialRef, text, faceName, lineHeight, visible]);

  return size;
}

// Never show a previous revision or the base face as the selected instance.
// Debounce slider motion, and discard replies for superseded locations.
function useInstanceProof(
  projectId: string,
  revision: number,
  location: Record<string, number> | null,
  visible: boolean,
) {
  const [result, setResult] = useState<{
    revision: number;
    location: Record<string, number>;
    proof?: StudioProof;
    error?: string;
  } | null>(null);
  useEffect(() => {
    if (!visible || !location) return;
    let current = true;
    const timer = window.setTimeout(async () => {
      try {
        const res = await call("studio_state", {
          project_id: projectId,
          proof_location: location,
        });
        if (!current) return;
        if (
          !("mode" in res) ||
          res.mode !== "proof" ||
          res.revision !== revision ||
          res.project_id !== projectId
        )
          throw new Error("Instance preview unavailable for this revision.");
        setResult({ revision, location, proof: res });
      } catch (err) {
        if (current) setResult({ revision, location, error: String(err) });
      }
    }, 110);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [projectId, revision, location, visible]);
  return result?.revision === revision && result.location === location
    ? result
    : null;
}

export function ProofBar({
  projectId,
  weight,
  busy,
  revision,
  family,
  preview,
  vertical: baseVertical,
  fontOtfBase64: baseFont,
  fontBuildError: baseError,
  fontFeatures: baseFeatures,
  activeGlyphId,
  editingSourceId,
  visible = true,
  onHide,
  onPickGlyph,
  onSavePreview,
  onCommit,
}: ProofBarProps) {
  const [text, setText] = useState(preview);
  const [chosen, setChosen] = useState<number | "fill">("fill");
  const [dark, setDark] = useState(false);
  const [showOptions, setShowOptions] = useState(false);
  const master = family.masters.find((m) => m.id === editingSourceId);
  const location = useMemo(
    () =>
      master?.location ??
      (master || weight !== DEFAULT_WEIGHT ? { wght: weight } : null),
    [master, weight],
  );
  const instance = useInstanceProof(projectId, revision, location, visible);
  const fontOtfBase64 = location ? instance?.proof?.font_otf_base64 : baseFont;
  const vertical = instance?.proof?.vertical ?? baseVertical;
  const fontBuildError = location ? instance?.error : baseError;
  const fontFeatures = location ? instance?.proof?.font_features : baseFeatures;
  const pending = !!location && !instance;
  const intermediate = !!location && !master;
  const settings = family.proof_features;
  const [rtlOverride, setRtlOverride] = useState<boolean | null>(null);
  const rtl = rtlOverride ?? settings?.direction === "rtl";
  const [overrides, setFeats] = useState<Record<string, boolean>>({});
  const feats = useMemo<Record<string, boolean>>(
    () => ({
      kern: settings?.kern ?? true,
      liga: settings?.liga ?? true,
      mark: settings?.mark ?? true,
      mkmk: settings?.mkmk ?? true,
      ...settings?.extra,
      ...overrides,
    }),
    [settings, overrides],
  );
  const [spacing, setSpacing] = useState(false);
  const [useRhythm, setUseRhythm] = useState(false);
  const [selection, setSelection] = useState({ text, index: 0 });
  const pairIdx = selection.text === text ? selection.index : 0;
  function setPairIdx(index: number) {
    setSelection({ text, index });
  }

  const presentFeatures = useMemo(
    () => new Set(fontFeatures ?? []),
    [fontFeatures],
  );
  const availableFeatTags = useMemo(() => {
    const ordered: string[] = [...BASE_FEAT_TAGS];
    for (const tag of [
      ...(fontFeatures ?? []),
      ...Object.keys(settings?.extra ?? {}),
    ]) {
      if (!ordered.includes(tag) && tag !== "aalt") ordered.push(tag);
    }
    return ordered;
  }, [fontFeatures, settings?.extra]);

  useEffect(() => {
    setText(preview);
  }, [preview, projectId]);

  const upm = Math.max(16, family.units_per_em || 1000);
  const ascent = vertical.ascender / upm + SPILL;
  const descent = Math.max(0, -vertical.descender / upm) + SPILL;
  const percent = (em: number) => `${(em * 100).toFixed(1)}%`;
  const faceName = `FontcelLive_${projectId.replace(/[^A-Za-z0-9]/g, "")}_r${revision}_w${weight}`;
  const fontFamily = fontOtfBase64 ? `"${faceName}", sans-serif` : "inherit";
  const lineRef = useRef<HTMLDivElement | null>(null);
  const trialRef = useRef<HTMLSpanElement | null>(null);
  const fillSize = useFillSize(
    lineRef,
    trialRef,
    text,
    faceName,
    ascent + descent,
    visible,
  );

  const fontFeatureSettings = useMemo(
    () =>
      availableFeatTags
        .map((tag) => {
          const on = feats[tag] ?? DEFAULT_ON_FEATS.has(tag);
          return `"${tag}" ${on ? 1 : 0}`;
        })
        .join(", "),
    [availableFeatTags, feats],
  );

  const byChar = useMemo(() => {
    const map = new Map<string, string>();
    for (const g of family.glyphs) {
      if (g.char) map.set(g.char, g.id);
      for (const cp of g.unicodes ?? [])
        map.set(String.fromCodePoint(cp), g.id);
    }
    return map;
  }, [family.glyphs]);

  const proofChars = useMemo(() => Array.from(text), [text]);
  const stripStart = Math.max(
    0,
    Math.min(pairIdx - 10, proofChars.length - 24),
  );
  const selectedChar = family.glyphs.find((g) => g.id === activeGlyphId)?.char;
  const control =
    selectedChar &&
    (selectedChar.toUpperCase() === selectedChar ? ["H", "O"] : ["n", "o"]);
  const rhythm =
    control && control.every((c) => byChar.has(c))
      ? control.map((c) => c + c + selectedChar + c + c).join("  ")
      : "";
  const activePair = useMemo(() => {
    if (proofChars.length < 2 || pairIdx < 0 || intermediate) return null;
    const idx = Math.max(0, Math.min(proofChars.length - 2, pairIdx));
    const l = byChar.get(proofChars[idx]);
    const r = byChar.get(proofChars[idx + 1]);
    if (
      !l ||
      !r ||
      /[\p{Mark}\u200d]/u.test(proofChars.slice(idx, idx + 3).join(""))
    )
      return null;
    const kernMap = master?.kerning ?? family.kerning;
    const leftGroup = family.kern_groups.find(
      (g) => g.side === "left" && g.members.includes(l),
    );
    const rightGroup = family.kern_groups.find(
      (g) => g.side === "right" && g.members.includes(r),
    );
    const lTerms = leftGroup ? [l, `@${leftGroup.name}`] : [l];
    const rTerms = rightGroup ? [r, `@${rightGroup.name}`] : [r];
    let effective = 0;
    let inherited = "";
    outer: for (const lt of lTerms) {
      for (const rt of rTerms) {
        const k = `${lt}/${rt}`;
        if (k in kernMap) {
          effective = kernMap[k];
          if (lt.startsWith("@") || rt.startsWith("@")) inherited = k;
          break outer;
        }
      }
    }
    return {
      leftChar: proofChars[idx],
      rightChar: proofChars[idx + 1],
      leftId: l,
      rightId: r,
      value: effective,
      inherited,
    };
  }, [proofChars, pairIdx, byChar, family, master, intermediate]);

  function commit() {
    const trimmed = text.trim();
    if (trimmed && trimmed !== preview) onSavePreview(trimmed);
  }

  function bumpKern(delta: number) {
    if (!activePair) return;
    const next = Math.round(activePair.value + delta);
    const operations: Operation[] = [];
    const trimmed = text.trim();
    if (trimmed && trimmed !== preview)
      operations.push({ op: "specimen", text: trimmed });
    operations.push({
      op: "kern_rule",
      left: activePair.leftId,
      right: activePair.rightId,
      value: next,
      source: editingSourceId ?? undefined,
    });
    onCommit(
      `Kern ${activePair.leftChar}${activePair.rightChar} ${next}`,
      operations,
    );
  }

  return (
    <section
      className={dark ? "proof-bar proof-dark" : "proof-bar"}
      aria-label="Live font proof"
    >
      {fontOtfBase64 && (
        <style>{`@font-face { font-family: "${faceName}"; src: url("data:font/otf;base64,${fontOtfBase64}") format("opentype"); font-display: block; ascent-override: ${percent(ascent)}; descent-override: ${percent(descent)}; line-gap-override: 0%; }`}</style>
      )}
      <div className="proof-controls">
        <h3>Live proof{location && ` · ${weight}`}</h3>
        <div className="proof-controls-right">
          <div
            className="segments proof-sizes"
            role="group"
            aria-label="Proof size"
          >
            <button
              type="button"
              className={chosen === "fill" ? "pill active" : "pill"}
              title="Set the text as large as the line allows"
              onClick={() => setChosen("fill")}
            >
              Fill
            </button>
            {SIZES.map((px) => (
              <button
                key={px}
                type="button"
                className={chosen === px ? "pill active" : "pill"}
                onClick={() => setChosen(px)}
              >
                {px}px
              </button>
            ))}
          </div>
          <button
            type="button"
            className={showOptions ? "pill active" : "pill"}
            aria-label="Proof options"
            aria-expanded={showOptions}
            title="OpenType features, RTL direction, and pair kerning"
            onClick={() => setShowOptions((v) => !v)}
          >
            <SlidersHorizontal size={12} />
            <span className="proof-opt-label">Options</span>
          </button>
          <button
            type="button"
            className="icon-btn"
            aria-label={dark ? "Switch to light proof" : "Switch to dark proof"}
            onClick={() => setDark((d) => !d)}
          >
            {dark ? <Sun size={15} /> : <Moon size={15} />}
          </button>
          {onHide && (
            <button
              type="button"
              className="icon-btn proof-hide-btn"
              aria-label="Hide live proof"
              title="Hide Live proof panel"
              onClick={onHide}
            >
              <X size={14} />
            </button>
          )}
        </div>
      </div>
      {pending && <span role="status">Preparing proof…</span>}
      {fontBuildError && (
        <div className="proof-error" role="alert">
          <strong>Proof unavailable. Showing fallback text.</strong>{" "}
          {fontBuildError}
        </div>
      )}
      <div
        className="proof-line"
        ref={lineRef}
        lang={settings?.language || undefined}
        style={{ visibility: pending ? "hidden" : "visible" }}
      >
        <span
          dir={rtl ? "rtl" : "ltr"}
          ref={trialRef}
          className="proof-trial"
          aria-hidden="true"
          style={{ fontFamily, fontSize: TRIAL, fontFeatureSettings }}
        >
          {text}
        </span>
        <input
          className="proof-input"
          aria-label="Proof text"
          maxLength={1000}
          dir={rtl ? "rtl" : "ltr"}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onSelect={(e) => {
            const { selectionStart, selectionEnd, value } = e.currentTarget;
            if (selectionStart === null || selectionStart !== selectionEnd) {
              setPairIdx(-1);
              return;
            }
            // Input offsets count UTF-16 code units, the glyph strip counts code points.
            setPairIdx(
              Math.max(
                0,
                Array.from(value.slice(0, selectionStart)).length - 1,
              ),
            );
          }}
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.currentTarget.blur();
            }
          }}
          style={{
            fontFamily,
            fontFeatureSettings,
            fontSize: chosen === "fill" ? fillSize : chosen,
          }}
        />
      </div>
      {showOptions && (
        <div className="proof-options-drawer" aria-label="Proof options panel">
          <div className="proof-options-row">
            <div
              className="segments proof-ot-bar"
              role="group"
              aria-label="OpenType proof features"
            >
              {availableFeatTags.map((tag) => {
                const on = feats[tag] ?? DEFAULT_ON_FEATS.has(tag);
                const present = presentFeatures.has(tag);
                return (
                  <button
                    key={tag}
                    type="button"
                    className={on ? "pill active" : "pill"}
                    data-present={present ? "true" : "false"}
                    title={
                      present
                        ? `${tag} (compiled in font)`
                        : `${tag} (not currently in font)`
                    }
                    aria-pressed={on}
                    onClick={() =>
                      setFeats((prev) => ({
                        ...prev,
                        [tag]: !on,
                      }))
                    }
                  >
                    {tag}
                  </button>
                );
              })}
              <button
                type="button"
                className={rtl ? "pill active" : "pill"}
                aria-pressed={rtl}
                title="Toggle right-to-left proof direction"
                onClick={() => setRtlOverride(!rtl)}
              >
                RTL
              </button>
            </div>
            <button
              type="button"
              className={spacing ? "pill active" : "pill"}
              aria-pressed={spacing}
              onClick={() => setSpacing(!spacing)}
            >
              Compare spacing
            </button>
            {intermediate && (
              <span className="note">Select a master to edit kerning.</span>
            )}
            {activePair && fontOtfBase64 && (
              <div
                className="proof-kern-chip"
                aria-label="Contextual pair kerning"
              >
                <span>
                  {activePair.leftChar}
                  {activePair.rightChar} {activePair.value}
                  {activePair.inherited &&
                    ` (${activePair.inherited} · edits create an exception)`}
                </span>
                <button
                  type="button"
                  className="pill"
                  title="Tighten pair -10u"
                  disabled={busy}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => bumpKern(-10)}
                >
                  -10
                </button>
                <button
                  type="button"
                  className="pill"
                  title="Loosen pair +10u"
                  disabled={busy}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => bumpKern(10)}
                >
                  +10
                </button>
              </div>
            )}
          </div>
          {spacing && fontOtfBase64 && (
            <div
              className="spacing-comparison"
              aria-label="Kerning comparison"
              lang={settings?.language || undefined}
            >
              {rhythm && (
                <button
                  type="button"
                  className="pill"
                  aria-pressed={useRhythm}
                  onClick={() => setUseRhythm(!useRhythm)}
                >
                  Control strings · {selectedChar}
                </button>
              )}
              <div className="spacing-lines" tabIndex={0}>
                {[false, true].map((on) => (
                  <div key={String(on)}>
                    <span>{on ? "Kern on" : "Kern off"}</span>
                    <span
                      dir={rtl ? "rtl" : "ltr"}
                      style={{
                        fontFamily,
                        fontFeatureSettings: fontFeatureSettings.replace(
                          /"kern" [01]/,
                          `"kern" ${Number(on)}`,
                        ),
                        fontSize: chosen === "fill" ? 28 : chosen,
                      }}
                    >
                      {(useRhythm && rhythm) || text}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
          {proofChars.length > 0 && (
            <div
              className="proof-context-strip"
              aria-label="Edit glyph from proof"
            >
              {proofChars
                .slice(stripStart, stripStart + 24)
                .map((ch, offset) => {
                  const idx = stripStart + offset;
                  const gid = byChar.get(ch);
                  if (!gid) return null;
                  return (
                    <button
                      key={`${idx}-${gid}`}
                      type="button"
                      className={
                        gid === activeGlyphId ? "ctx-ch active" : "ctx-ch"
                      }
                      title={`Edit ${ch === " " ? "space" : ch} · select pair at ${idx}`}
                      onClick={() => {
                        setPairIdx(idx);
                        onPickGlyph(gid);
                      }}
                    >
                      {ch === " " ? "␣" : ch}
                    </button>
                  );
                })}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
