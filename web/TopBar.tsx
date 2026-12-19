import {
  Columns2,
  Ellipsis,
  GitCompareArrows,
  Maximize2,
  PanelBottom,
  PanelRight,
  Plus,
  Redo2,
  RotateCcw,
  Trash2,
  Undo2,
  Upload,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ICON } from "./brand/identity";
import { Wordmark } from "./brand/Wordmark";
import type { DeletedProjectSummary, ProjectSummary } from "./bridge";

export type ExportFormat =
  | "otf"
  | "ttf"
  | "woff"
  | "woff2"
  | "ufo"
  | "variable"
  | "variable_ttf"
  | "variable_woff2"
  | "static_family"
  | "designspace"
  | "glyphs"
  | "babelfont"
  | "proof_html";

const MORE_EXPORTS: ReadonlyArray<[ExportFormat, string, boolean]> = [
  ["ttf", "TTF (TrueType)", false],
  ["woff2", "WOFF2 webfont", false],
  ["woff", "WOFF 1.0 webfont", false],
  ["ufo", "UFO 3 archive", false],
  ["variable", "Variable OTF (CFF2)", true],
  ["variable_ttf", "Variable TTF (gvar)", true],
  ["variable_woff2", "Variable WOFF2", true],
  ["static_family", "Static family ZIP", false],
  ["designspace", "Designspace 5 ZIP", true],
  ["glyphs", "Glyphs 3 (.glyphs)", false],
  ["babelfont", "Babelfont (.babelfont)", false],
  ["proof_html", "Interactive HTML specimen", false],
];

export type WorkspaceView =
  "editor" | "characters" | "compare_fonts" | "compare";

interface TopBarProps {
  projectId: string;
  familyName: string;
  revision: number;
  projects: ProjectSummary[];
  deletedProjects: DeletedProjectSummary[];
  hasMasters: boolean;
  undoLabel: string | null;
  redoLabel: string | null;
  fontBuildError?: string | null;
  critiqueScore: number;
  problem: string | null;
  busy: boolean;
  embedded: boolean;
  workspaceView: WorkspaceView;
  proofOpen: boolean;
  inspectorOpen: boolean;
  projectMenuOpen: boolean;
  onProjectMenuOpenChange: (open: boolean) => void;
  onSelectProject: (projectId: string) => void;
  onCreateProject: (name: string, characters: string) => Promise<boolean>;
  onDeleteProject: () => Promise<boolean>;
  onRestoreProject: (projectId: string) => Promise<boolean>;
  onImportFile: (file: File | null) => Promise<void>;
  onWorkspaceViewChange: (view: WorkspaceView) => void;
  onStepHistory: (direction: "undo" | "redo") => void;
  onExport: (format: ExportFormat) => void;
  onToggleProof: () => void;
  onToggleInspector: () => void;
  onToggleFullscreen: () => void;
}

export function TopBar({
  projectId,
  familyName,
  revision,
  projects,
  deletedProjects,
  hasMasters,
  undoLabel,
  redoLabel,
  fontBuildError,
  critiqueScore,
  problem,
  busy,
  embedded,
  workspaceView,
  proofOpen,
  inspectorOpen,
  projectMenuOpen,
  onProjectMenuOpenChange,
  onSelectProject,
  onCreateProject,
  onDeleteProject,
  onRestoreProject,
  onImportFile,
  onWorkspaceViewChange,
  onStepHistory,
  onExport,
  onToggleProof,
  onToggleInspector,
  onToggleFullscreen,
}: TopBarProps) {
  const [newProjectOpen, setNewProjectOpen] = useState(false);
  const [newProjectName, setNewProjectName] = useState("");
  const [newProjectChars, setNewProjectChars] = useState("HOno");
  const [confirmDeleteProject, setConfirmDeleteProject] = useState(false);

  const importInputRef = useRef<HTMLInputElement | null>(null);
  const projectMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!projectMenuOpen) return;
    const onPointerDown = (e: PointerEvent) => {
      if (
        projectMenuRef.current &&
        !projectMenuRef.current.contains(e.target as Node)
      ) {
        onProjectMenuOpenChange(false);
        setConfirmDeleteProject(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onProjectMenuOpenChange(false);
        setConfirmDeleteProject(false);
      }
    };
    window.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [projectMenuOpen, onProjectMenuOpenChange]);

  async function submitCreateProject() {
    const ok = await onCreateProject(newProjectName, newProjectChars);
    if (ok) {
      setNewProjectName("");
      setNewProjectOpen(false);
      setConfirmDeleteProject(false);
      onProjectMenuOpenChange(false);
    }
  }

  async function submitDeleteProject() {
    const ok = await onDeleteProject();
    if (ok) {
      setConfirmDeleteProject(false);
      onProjectMenuOpenChange(false);
    }
  }

  async function submitRestoreProject(pid: string) {
    const ok = await onRestoreProject(pid);
    if (ok) {
      setConfirmDeleteProject(false);
      onProjectMenuOpenChange(false);
    }
  }

  return (
    <header className="topbar">
      <div className="topbar-left" ref={projectMenuRef}>
        <span className="brand">
          <Wordmark height={32} reactive />
          <svg
            className="brand-icon"
            viewBox="0 0 512 512"
            role="img"
            aria-label="Fontcel"
          >
            <path className="icon-ground" d="M0 0H512V512H0Z" />
            <path className="icon-letter" d={ICON} />
          </svg>
        </span>
        <select
          className="project-select"
          aria-label="Active project"
          value={projectId}
          onChange={(e) => onSelectProject(e.target.value)}
        >
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
              {p.glyphs !== undefined && ` (${p.glyphs})`}
            </option>
          ))}
        </select>
        {!embedded && (
          <input
            ref={importInputRef}
            type="file"
            className="sr-only"
            aria-label="Import font file"
            accept=".ttf,.otf,.woff,.woff2,.ttc,.otc,.ufoz,.zip,.glyphs,.babelfont"
            onChange={(e) => {
              const input = e.currentTarget;
              const file = input.files?.[0] ?? null;
              void onImportFile(file).finally(() => {
                input.value = "";
              });
            }}
          />
        )}
        <div className="topbar-menu-wrap">
          <button
            type="button"
            className={projectMenuOpen ? "icon-btn active" : "icon-btn"}
            aria-label="Project actions"
            aria-expanded={projectMenuOpen}
            title="New, import, delete, or restore project"
            onClick={() => {
              onProjectMenuOpenChange(!projectMenuOpen);
              setConfirmDeleteProject(false);
            }}
          >
            <Ellipsis size={16} />
          </button>
          {projectMenuOpen && (
            <div
              className="topbar-popover"
              role="dialog"
              aria-label="Project actions menu"
            >
              <div className="popover-actions">
                <button
                  type="button"
                  className="btn-subtle"
                  onClick={() => {
                    setNewProjectOpen((o) => !o);
                    setConfirmDeleteProject(false);
                  }}
                >
                  <Plus size={14} /> New project
                </button>
                {!embedded && (
                  <button
                    type="button"
                    className="btn-subtle"
                    disabled={busy}
                    onClick={() => {
                      onProjectMenuOpenChange(false);
                      importInputRef.current?.click();
                    }}
                  >
                    <Upload size={13} /> Import font…
                  </button>
                )}
                <button
                  type="button"
                  className="btn-subtle"
                  disabled={busy}
                  onClick={() => {
                    onProjectMenuOpenChange(false);
                    onWorkspaceViewChange("compare_fonts");
                  }}
                >
                  <Columns2 size={13} /> Compare fonts
                </button>
                <button
                  type="button"
                  className="btn-subtle"
                  disabled={busy}
                  onClick={() => {
                    onProjectMenuOpenChange(false);
                    onWorkspaceViewChange("compare");
                  }}
                >
                  <GitCompareArrows size={13} /> Compare revisions
                </button>
                {!confirmDeleteProject ? (
                  <button
                    type="button"
                    className="btn-subtle btn-danger"
                    disabled={busy || projects.length <= 1}
                    title={
                      projects.length <= 1
                        ? "Create another project before deleting this one"
                        : `Move "${familyName}" to recoverable trash`
                    }
                    onClick={() => {
                      setConfirmDeleteProject(true);
                      setNewProjectOpen(false);
                    }}
                  >
                    <Trash2 size={13} /> Delete project…
                  </button>
                ) : (
                  <div className="confirm-box">
                    <p>
                      Move <strong>{familyName}</strong> to recoverable trash?
                    </p>
                    <div className="row-btns">
                      <button
                        type="button"
                        className="btn-primary"
                        disabled={busy}
                        onClick={() => void submitDeleteProject()}
                      >
                        Confirm delete
                      </button>
                      <button
                        type="button"
                        className="btn-subtle"
                        onClick={() => setConfirmDeleteProject(false)}
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                )}
              </div>
              {newProjectOpen && (
                <form
                  className="popover-form"
                  onSubmit={(e) => {
                    e.preventDefault();
                    void submitCreateProject();
                  }}
                >
                  <input
                    placeholder="Family name"
                    aria-label="New project name"
                    value={newProjectName}
                    onChange={(e) => setNewProjectName(e.target.value)}
                    autoFocus
                  />
                  <input
                    placeholder="Starter characters (e.g. HOno)"
                    aria-label="Starter characters"
                    value={newProjectChars}
                    onChange={(e) => setNewProjectChars(e.target.value)}
                  />
                  <button
                    type="submit"
                    className="btn-primary"
                    disabled={busy || !newProjectName.trim()}
                  >
                    Create
                  </button>
                </form>
              )}
              {deletedProjects.length > 0 && (
                <div className="popover-trash">
                  <h4>Trash ({deletedProjects.length})</h4>
                  <ul className="mini-list">
                    {deletedProjects.slice(0, 5).map((dp) => (
                      <li key={dp.id}>
                        <span>{dp.name}</span>
                        <button
                          type="button"
                          className="pill"
                          disabled={busy}
                          onClick={() => void submitRestoreProject(dp.id)}
                        >
                          <RotateCcw size={11} /> Restore
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      <nav className="view-switch segments" aria-label="Workspace view">
        <button
          type="button"
          className={workspaceView === "editor" ? "pill active" : "pill"}
          aria-pressed={workspaceView === "editor"}
          onClick={() => onWorkspaceViewChange("editor")}
        >
          Editor
        </button>
        <button
          type="button"
          className={workspaceView === "characters" ? "pill active" : "pill"}
          aria-pressed={workspaceView === "characters"}
          onClick={() => onWorkspaceViewChange("characters")}
        >
          Characters
        </button>
        <button
          type="button"
          className={
            workspaceView === "compare_fonts" || workspaceView === "compare"
              ? "pill active"
              : "pill"
          }
          aria-pressed={
            workspaceView === "compare_fonts" || workspaceView === "compare"
          }
          title="Compare fonts side by side"
          onClick={() => onWorkspaceViewChange("compare_fonts")}
        >
          Compare
        </button>
      </nav>

      <div className="topbar-history" aria-label="Document history">
        <span
          className={problem ? "save-state save-trouble" : "save-state"}
          role="status"
          title={problem ?? undefined}
        >
          {problem ? "Reconnecting" : busy ? "Saving" : "Saved"}
        </span>
        <span className="rev-tag">r{revision}</span>
        <div className="history-btns">
          <button
            type="button"
            className="icon-btn"
            aria-label="Undo"
            title={undoLabel ? `Undo: ${undoLabel}` : "Nothing to undo"}
            disabled={!undoLabel || busy}
            onClick={() => onStepHistory("undo")}
          >
            <Undo2 size={15} />
          </button>
          <button
            type="button"
            className="icon-btn"
            aria-label="Redo"
            title={redoLabel ? `Redo: ${redoLabel}` : "Nothing to redo"}
            disabled={!redoLabel || busy}
            onClick={() => onStepHistory("redo")}
          >
            <Redo2 size={15} />
          </button>
        </div>
      </div>

      <div className="topbar-actions">
        <div className="export-group" role="group" aria-label="Export font">
          <button
            type="button"
            title="Export OpenType font (.otf)"
            disabled={busy}
            onClick={() => onExport("otf")}
          >
            OTF
          </button>
          <select
            className="export-more"
            aria-label="More export formats"
            defaultValue=""
            disabled={busy}
            onChange={(e) => {
              const fmt = e.target.value as ExportFormat | "";
              e.target.value = "";
              if (fmt) onExport(fmt);
            }}
          >
            <option value="">Export…</option>
            {MORE_EXPORTS.filter(
              ([, , needsMasters]) => !needsMasters || hasMasters,
            ).map(([fmt, label]) => (
              <option key={fmt} value={fmt}>
                {label}
              </option>
            ))}
          </select>
        </div>
        <span className="topbar-sep" aria-hidden="true" />
        <div
          className="panel-toggles segments"
          role="group"
          aria-label="Workspace panels"
        >
          <button
            type="button"
            className={[
              "icon-btn",
              proofOpen && "active",
              !proofOpen && fontBuildError && "panel-alert",
            ]
              .filter(Boolean)
              .join(" ")}
            aria-label="Toggle live proof"
            aria-expanded={proofOpen}
            title={
              !proofOpen && fontBuildError
                ? `Show Live proof (compile error: ${fontBuildError})`
                : proofOpen
                  ? "Hide Live proof panel"
                  : "Show Live proof panel"
            }
            onClick={onToggleProof}
          >
            <PanelBottom size={15} />
          </button>
          <button
            type="button"
            className={inspectorOpen ? "icon-btn active" : "icon-btn"}
            aria-label="Toggle inspector"
            aria-expanded={inspectorOpen}
            title={
              inspectorOpen
                ? `Hide Activity & inspector (Checks ${critiqueScore}/100)`
                : `Show Activity & inspector (Checks ${critiqueScore}/100)`
            }
            onClick={onToggleInspector}
          >
            <PanelRight size={15} />
          </button>
        </div>
        <button
          type="button"
          className="icon-btn"
          aria-label="Toggle fullscreen"
          title="Toggle fullscreen"
          onClick={onToggleFullscreen}
        >
          <Maximize2 size={14} />
        </button>
      </div>
    </header>
  );
}
