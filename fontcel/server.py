from __future__ import annotations

import argparse
import base64
import functools
import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, wait
from contextlib import suppress
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlparse
from zipfile import ZipFile

from mcp.server.apps import APP_MIME_TYPE, Apps, ResourceCsp, Visibility
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.resources import FileResource
from mcp.types import CallToolResult, Icon, ImageContent, TextContent, ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response

from . import (
    __version__,
    compiled,
    critique,
    designspace,
    diff,
    edits,
    foreign,
    interpolation,
    live,
    masters,
    panel,
    proofing,
    script_engine,
    semver_version,
    setup_host,
    sheet_import,
    skills,
    snapshot,
    spacing,
    store,
    ufo,
    validate,
    vector_io,
)
from .drawing import bearings, contour_measurements, resolved, resolved_glyph
from .font import (
    cached_font_bytes_for,
    compiled_feature_tags,
    font_build,
    font_bytes,
    is_undrawn_placeholder,
)
from .mcp_errors import for_agents
from .model import (
    Family,
    GlyphStatus,
    Id,
    Name,
    Operation,
    all_unicodes,
    by_id,
    default_location,
)

GlyphRef = Annotated[str, Field(min_length=1, max_length=64)]
Label = Annotated[str, Field(min_length=1, max_length=160)]
Weight = Annotated[int, Field(ge=1, le=1000)]

URI = "ui://fontcel/studio.html"
HTML = Path(__file__).with_name("studio.html")
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
MAX_UPLOAD_BYTES = 32 * 1024 * 1024
MAX_UPLOAD_B64_CHARS = (MAX_UPLOAD_BYTES * 4 // 3) + 1024
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_loopback_origin(origin: str | None) -> bool:
    if not origin:
        return True
    parsed = urlparse(origin)
    return parsed.scheme in {"http", "https"} and parsed.hostname in _LOOPBACK_HOSTS


PANEL = panel.enabled()


def _icon(name: str, mime_type: str, sizes: str) -> Icon:
    data = base64.b64encode(Path(__file__).with_name(name).read_bytes()).decode("ascii")
    return Icon(
        src=f"data:{mime_type};base64,{data}", mime_type=mime_type, sizes=[sizes]
    )


ICONS = [
    _icon("icon.png", "image/png", "128x128"),
    _icon("icon.svg", "image/svg+xml", "any"),
]

READ = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, open_world_hint=False
)
CHANGE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=False,
)
EXPORT = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


def _compact_json(data: Any) -> str:
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def _compact_wire[CallableT: Callable[..., Any]](fn: CallableT) -> CallableT:
    """Encode dict tool results as compact JSON text while preserving structured_content."""

    @functools.wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        res = fn(*args, **kwargs)
        if isinstance(res, snapshot.Packed):
            return CallToolResult(content=[], structured_content=res)
        if isinstance(res, dict):
            return CallToolResult(
                content=[TextContent(type="text", text=_compact_json(res))],
                structured_content=res,
            )
        return res

    return wrapped  # ty: ignore[invalid-explicit-return]


def _ready[CallableT: Callable[..., Any]](fn: CallableT) -> CallableT:
    wrapped = for_agents(_compact_wire(fn))
    return live.recorded(wrapped) if PANEL else wrapped


def _app_tool(
    visibility: list[Visibility], annotations: ToolAnnotations
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register a tool that opens or feeds the studio, with readable errors."""

    def register[CallableT: Callable[..., Any]](fn: CallableT) -> CallableT:
        apps.tool(resource_uri=URI, visibility=visibility, annotations=annotations)(
            _ready(fn)
        )
        return fn

    return register


def _tool(
    annotations: ToolAnnotations,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register a tool whose expected failures reach the model in full."""

    def register[CallableT: Callable[..., Any]](fn: CallableT) -> CallableT:
        mcp.tool(annotations=annotations)(_ready(fn))
        return fn

    return register


apps = panel.PanelApps() if PANEL else Apps()
apps.add_resource(
    FileResource(
        uri=URI,
        path=HTML.resolve(),
        name="Fontcel Studio",
        description="Interactive offline typeface viewer, node editor, live proof, and optical critic.",
        mime_type=APP_MIME_TYPE,
        encoding="utf-8",
        meta={
            "ui": {
                "csp": ResourceCsp(connect_domains=[], resource_domains=[]).model_dump(
                    by_alias=True, exclude_none=True
                ),
                "prefersBorder": False,
            }
        },
    )
)


@_app_tool(["model", "app"], READ)
def open_editor(project_id: Id = "forma") -> dict[str, Any]:
    """Open the interactive Fontcel MCP App studio card for a project."""
    project = store.read_document(project_id)
    return {
        "project_id": project.id,
        "name": project.family.name,
        "revision": project.revision,
        "glyph_count": len(project.family.glyphs),
    }


# How long one comparison read waits for a font that is still compiling. Large
# imported fonts (thousands of glyphs, ~1M kerning pairs) can take 30s+ to build
# cold, longer than the app's tool-call timeout; past this budget the entry comes
# back with pending=True, the build continues in the background, and the
# comparison view asks again.
PREVIEW_COMPILE_WAIT_SECONDS = 4.0


def _project_previews(pids: Sequence[str], wait_seconds: float) -> list[dict[str, Any]]:
    """Queue the whole batch before waiting so fast neighbors can finish first."""
    deadline = time.monotonic() + wait_seconds
    entries: list[dict[str, Any]] = []
    builds: list[tuple[dict[str, Any], Future[bytes]]] = []
    for pid in dict.fromkeys(pids):
        entry: dict[str, Any] = {
            "project_id": pid,
            "name": pid,
            "revision": 0,
            "sequence": 0,
            "available": False,
            "pending": False,
            "glyph_count": 0,
            "drawn_count": 0,
            "drawn_chars": "",
            "placeholder_chars": "",
            "font_otf_base64": "",
            "font_build_error": None,
            "font_features": [],
        }
        entries.append(entry)
        try:
            project = store.read_document(pid)
            family = project.family
            drawn: list[str] = []
            placeholders: list[str] = []
            count = 0
            # Family validation ensures each codepoint has a single owner.
            for glyph in family.glyphs:
                blank = is_undrawn_placeholder(glyph)
                if not blank:
                    count += 1
                (placeholders if blank else drawn).extend(map(chr, all_unicodes(glyph)))
            entry.update(
                name=family.name,
                revision=project.revision,
                sequence=project.sequence,
                units_per_em=family.units_per_em,
                vertical=family.vertical.model_dump(mode="json"),
                style=family.face_info.style,
                weight_class=family.face_info.weight_class,
                is_monospace=family.face_info.is_monospace,
                preview=family.preview,
                masters_count=len(family.masters),
                glyph_count=len(family.glyphs),
                drawn_count=count,
                drawn_chars="".join(drawn),
                placeholder_chars="".join(placeholders),
            )
            builds.append((entry, font_build(project.data, family, background=True)))
        except Exception as exc:
            entry["error"] = entry["font_build_error"] = (
                str(exc).strip() or type(exc).__name__
            )

    wait([future for _, future in builds], timeout=max(0, deadline - time.monotonic()))
    for entry, future in builds:
        if not future.done():
            entry["pending"] = True
            continue
        try:
            raw = future.result()
            entry.update(
                available=True,
                font_otf_base64=base64.b64encode(raw).decode("ascii"),
                font_features=compiled_feature_tags(raw),
            )
        except Exception as exc:
            entry["font_build_error"] = str(exc).strip() or type(exc).__name__
    return entries


@_app_tool(["app"], READ)
def studio_state(
    project_id: Id = "forma",
    since_sequence: int | None = None,
    only_changes: bool = False,
    preview_projects: Annotated[list[Id], Field(max_length=12)] | None = None,
    transport: Id | None = None,
    proof_location: dict[str, float] | None = None,
) -> dict[str, Any]:
    """App snapshot, comparison previews or an instance proof. Retry pending previews."""
    if transport and transport != "gzip":
        return snapshot.continuation(transport)
    if proof_location is not None:
        project = store.read_document(project_id)
        instance, raw = _family_for_instance(project, None, proof_location)
        proof = {
            "unchanged": False,
            "mode": "proof",
            "project_id": project.id,
            "revision": project.revision,
            "vertical": instance.vertical.model_dump(mode="json"),
            "font_otf_base64": base64.b64encode(raw).decode("ascii"),
            "font_features": compiled_feature_tags(raw),
        }
        return snapshot.pack(proof) if transport else proof
    result = _studio_state(
        project_id,
        since_sequence,
        only_changes,
        preview_projects,
        packed=bool(transport),
    )
    return snapshot.pack(result) if transport and not result["unchanged"] else result


def _studio_state(
    project_id: str,
    since_sequence: int | None,
    only_changes: bool,
    preview_projects: list[str] | None,
    *,
    packed: bool,
) -> dict[str, Any]:
    if preview_projects is not None:
        return {
            "unchanged": False,
            "mode": "previews",
            "projects": store.projects(),
            "previews": _project_previews(
                preview_projects, PREVIEW_COMPILE_WAIT_SECONDS
            ),
        }
    if since_sequence is not None:
        rev, seq = store.project_sequence(project_id)
        if since_sequence == seq:
            return {
                "unchanged": True,
                "project_id": project_id,
                "revision": rev,
                "sequence": seq,
            }
    bundle = store.studio_bundle(
        project_id, since_sequence=since_sequence, only_changes=only_changes
    )
    project = bundle.project
    family = project.family
    review = critique.cached_review(project.data)
    flat = resolved(family) if review is None else None
    font_build_error: str | None = None
    font_features: list[str] = []
    try:
        otf_raw = cached_font_bytes_for(project.data, family, "otf", flat=flat)
        otf_b64 = base64.b64encode(otf_raw).decode("ascii")
        font_features = compiled_feature_tags(otf_raw)
    except Exception as exc:
        otf_raw = None
        otf_b64 = ""
        font_build_error = str(exc).strip() or exc.__class__.__name__
    if otf_raw is not None:
        raw_crit, review = critique.cached_analysis(project.data, family, flat)
    else:
        raw_crit, review = critique.analyze(family, 16, None, flat)
    crit = {k: raw_crit[k] for k in ("score", "counts", "stem_metrics", "overshoot")}
    crit["top_issues"] = raw_crit["top_issues"][:16]
    partial = bundle.changed_glyphs
    if partial is not None:
        exclude = {"glyphs", "masters"}
        if packed and not bundle.kerning_changed:
            exclude.add("kerning")
        document = family.model_dump(mode="json", exclude=exclude)
        document["glyphs"] = [
            g.model_dump(mode="json") for g in family.glyphs if g.id in partial
        ]
        document["masters"] = [
            {
                **m.model_dump(mode="json", exclude={"drawings"}),
                "drawings": {
                    gid: drawing.model_dump(mode="json")
                    for gid, drawing in m.drawings.items()
                    if gid in partial
                },
            }
            for m in family.masters
        ]
    else:
        document = (
            family
            if packed and len(project.data) >= 65536
            else family.model_dump(mode="json")
        )
    return {
        "unchanged": False,
        "project_id": project.id,
        "revision": project.revision,
        "sequence": project.sequence,
        "undo": project.undo,
        "redo": project.redo,
        "projects": bundle.projects,
        "deleted_projects": bundle.deleted_projects,
        "family": document,
        "glyph_order": [g.id for g in family.glyphs] if partial is not None else None,
        "activity": bundle.activity,
        "bearings": {
            g.id: list(bearings(g, review.boxes.get(g.id, (0, 0, 0, 0))))
            for g in family.glyphs
        },
        "font_otf_base64": otf_b64,
        "font_build_error": font_build_error,
        "font_features": font_features,
        "critique": crit,
    }


if PANEL:
    panel.add_to(apps, studio_state, READ)

mcp = MCPServer(
    "Fontcel",
    version=semver_version(),
    icons=ICONS,
    extensions=[apps, skills.Skills()],
    instructions=(
        "Fontcel is a local typeface studio (static, multi-axis variable, WOFF/WOFF2, "
        "COLR/CPAL, multilingual; default UPM 1000, y up, baseline 0). Call open_editor "
        "first so the user can watch. Load the design-typeface skill (or read_guide) before "
        "drawing. Draw and review H, O, n, o (or script anchors) first, then work in batches "
        "with render_specimen(mode='review'), critique_family (measurable faults only, not "
        "design quality), and render_critique; run validate_font before final export. "
        "Use run_glyph_script for batched parametric drawing (set include_critique=false on "
        "intermediate batches) or apply_edit (dry_run=True to preview). Always pass your last "
        "revision as expected_revision; disjoint glyph edits auto-merge in parallel, as do "
        "read/critique/validate/render calls. On STALE_REVISION reread and retry; on BUSY "
        "retry; use distinct author names across parallel agents."
        + (panel.INSTRUCTIONS if PANEL else "")
    ),
    log_level="WARNING",
)


def _picture(
    png: bytes, summary: str, structured: dict[str, Any] | None = None
) -> CallToolResult:
    return CallToolResult(
        content=[
            TextContent(type="text", text=summary),
            ImageContent(
                type="image",
                data=base64.b64encode(png).decode("ascii"),
                mime_type="image/png",
            ),
        ],
        structured_content=structured,
    )


def _write_export(
    pid: str, filename: str, data: bytes, revision: int
) -> dict[str, Any]:
    if (
        not filename
        or filename in {".", ".."}
        or Path(filename).name != filename
        or "/" in filename
        or "\\" in filename
    ):
        raise ValueError(f"Invalid export filename: {filename!r}.")
    folder = (store.home() / "exports" / pid).resolve()
    folder.mkdir(exist_ok=True, parents=True)
    path = (folder / filename).resolve()
    if path.parent != folder:
        raise ValueError(f"Export filename escapes project folder: {filename!r}.")
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            tmp_path = tmp.name
            tmp.write(data)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
        tmp_path = None
    except OSError as exc:
        raise ValueError(
            f"Could not write export {filename!r}: {exc.strerror or exc}."
        ) from None
    finally:
        if tmp_path is not None:
            with suppress(OSError):
                os.unlink(tmp_path)
    return {
        "path": str(path),
        "filename": path.name,
        "download_url": f"/exports/{pid}/{path.name}",
        "revision": revision,
        "size": len(data),
    }


def _import_local_path(
    path: str | Path,
    *,
    characters: str | None = None,
    name: str | None = None,
    face_index: int = 0,
    preserve_upm: bool = True,
) -> dict[str, Any]:
    suffix = Path(path).expanduser().suffix.lower()
    if suffix in (".ttf", ".otf", ".woff", ".woff2", ".ttc", ".otc"):
        return compiled.load(
            path,
            characters=characters,
            project_name=name,
            face_index=face_index,
            preserve_upm=preserve_upm,
        )
    if suffix in (".ufo", ".ufoz"):
        return ufo.load(path)
    if suffix in (".zip", ".designspace"):
        return designspace.import_bundle(path)
    if suffix in (".glyphs", ".glyphspackage", ".babelfont", ".fontra"):
        return foreign.load(path)
    raise ValueError(f"Unsupported import format: {suffix}")


@_tool(CHANGE)
def manage_project(
    action: Literal[
        "list", "create", "duplicate", "import", "delete", "restore", "list_deleted"
    ] = "list",
    project_id: Id | None = None,
    expected_revision: int | None = None,
    name: Name | None = None,
    first_character: Annotated[str, Field(min_length=1, max_length=1)] = "H",
    path: Annotated[str, Field(min_length=1, max_length=1024)] | None = None,
    characters: Annotated[str, Field(max_length=4096)] | None = None,
    face_index: Annotated[int, Field(ge=0, le=256)] = 0,
    preserve_upm: bool = True,
    confirm: bool = False,
) -> dict[str, Any]:
    """Manage projects. Deletion requires confirm=True and is recoverable."""
    if action == "list":
        return {"projects": store.projects()}
    if action == "list_deleted":
        return {"deleted_projects": store.deleted_projects()}
    if action == "delete":
        if not project_id:
            raise ValueError("delete requires project_id and confirm=True.")
        return store.delete_project(
            project_id, expected_revision=expected_revision, confirm=confirm
        )
    if action == "restore":
        if not project_id:
            raise ValueError("restore requires project_id.")
        return store.restore_project(project_id)
    if action == "create":
        if not name:
            raise ValueError("Provide a project name.")
        pid = store.create(name, first_character, characters=characters)
        created = store.read_document(pid).family
        return {
            "project_id": pid,
            "name": created.name,
            "revision": 0,
            "glyph_count": len(created.glyphs),
            "characters": "".join(g.char for g in created.glyphs if g.char),
            "glyph_ids": {g.char: g.id for g in created.glyphs if g.char},
        }
    if action == "duplicate":
        if not project_id or expected_revision is None or not name:
            raise ValueError(
                "duplicate requires project_id, expected_revision, and name."
            )
        return store.duplicate(project_id, expected_revision, name)
    if not path:
        raise ValueError(
            "import requires a local path (.ttf, .otf, .woff, .woff2, .ttc, .ufo, .ufoz, .designspace, .zip, .glyphs, .babelfont, or .fontra)."
        )
    return _import_local_path(
        path,
        characters=characters,
        name=name,
        face_index=face_index,
        preserve_upm=preserve_upm,
    )


def _find_glyph(family: Family, key: str) -> Any:
    return next(
        (g for g in family.glyphs if g.id == key),
        next((g for g in family.glyphs if g.char == key), None),
    ) or by_id(family.glyphs, key)


_CORE_FACE_INFO = (
    "style",
    "version",
    "weight_class",
    "width_class",
    "italic_angle",
    "is_monospace",
    "line_gap",
    "vendor_id",
)


def _compact_face_info(family: Family) -> dict[str, Any]:
    full = family.face_info.model_dump()
    core = {k: full[k] for k in _CORE_FACE_INFO}
    return core | family.face_info.model_dump(exclude_defaults=True)


def _round_num(value: float) -> int | float:
    rounded = round(float(value), 1)
    return int(rounded) if rounded.is_integer() else rounded


def _round_bounds(box: Sequence[float] | None) -> list[int | float] | None:
    if box is None:
        return None
    return [_round_num(v) for v in box]


def _compact_contours(glyph: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in contour_measurements(glyph):
        b = _round_bounds(item.get("bounds"))
        nb = _round_bounds(item.get("node_bounds"))
        row: dict[str, Any] = {"id": item["id"], "role": item["role"], "bounds": b}
        if nb != b:
            row["node_bounds"] = nb
        rows.append(row)
    return rows


def _compact_glyph_raw(glyph: Any) -> dict[str, Any]:
    raw = glyph.model_dump(exclude_none=True)
    for key, empty in (
        ("note", ""),
        ("layers", []),
        ("guidelines", []),
        ("color_layers", []),
        ("lib", {}),
        ("category", "auto"),
        ("export", True),
    ):
        if raw.get(key) == empty:
            raw.pop(key, None)
    if raw.get("name") == raw.get("id"):
        raw.pop("name", None)
    ch = raw.get("char") or ""
    if ch and raw.get("unicodes") == [ord(ch)]:
        raw.pop("unicodes", None)
    return raw


@_tool(READ)
def read_guide(
    topic: Literal["workflow", "drawing", "several-agents", "operations"] = "workflow",
) -> str:
    """Read bundled design-typeface skill or apply_edit reference (workflow, drawing, several-agents, operations)."""
    if topic == "operations":
        return edits.operations_reference()
    return skills.page("design-typeface", topic)


@_tool(READ)
def read_font(
    project_id: Id,
    glyph_id: GlyphRef | None = None,
    characters: Annotated[str, Field(max_length=64)] | None = None,
    pairs: Annotated[list[str], Field(max_length=32)] | None = None,
    weights: Annotated[list[int], Field(max_length=8)] | None = None,
    location: dict[str, float] | None = None,
    compact: bool = False,
    features: bool = False,
) -> dict[str, Any]:
    """Inspect a project. Use compact=true for summary without glyph lists, features=true for FEA, glyph_id for raw outlines, or characters/pairs/weights/location for scoped metrics and compatibility."""
    project = store.read_document(project_id)
    f = masters.instance_at(project.family, location) if location else project.family
    if glyph_id is not None:
        g = _find_glyph(f, glyph_id)
        flat = resolved_glyph(f, g)
        return {
            "project_id": project.id,
            "revision": project.revision,
            "units_per_em": f.units_per_em,
            "glyph": _compact_glyph_raw(g),
            "bearings": bearings(flat),
        }
    if characters is None and not pairs and not weights:
        unencoded = [g.id for g in f.glyphs if not g.char]
        def_loc = default_location(project.family)
        var_summary = masters.variation_summary(project.family)
        master_rows: list[dict[str, Any]] = [
            {
                "id": "default",
                "name": project.family.face_info.style,
                "weight": project.family.face_info.weight_class,
                "location": def_loc,
                "sparse": False,
                "is_default": True,
            }
        ]
        for m in project.family.masters:
            ms = var_summary[m.id]
            master_rows.append(
                {
                    "id": m.id,
                    "name": m.name,
                    "weight": m.weight,
                    "location": {**def_loc, **m.location},
                    "sparse": m.sparse,
                    "is_default": False,
                    "has_variation": ms["has_variation"],
                    "changed_glyph_count": ms["changed_glyph_count"],
                    "unchanged_glyph_count": ms["unchanged_glyph_count"],
                }
            )
        base: dict[str, Any] = {
            "project_id": project.id,
            "name": f.name,
            "units_per_em": f.units_per_em,
            "revision": project.revision,
            "glyph_count": len(f.glyphs),
            "characters": "".join(g.char for g in f.glyphs if g.char),
            "vertical": f.vertical.model_dump(),
            "face_info": _compact_face_info(f),
            "preview": f.preview,
            "masters": master_rows,
        }
        if features:
            base["features_fea"] = project.family.features_fea
            base["languagesystems"] = project.family.languagesystems
        if f.axes:
            base["axes"] = [a.model_dump() for a in f.axes]
        if project.family.instances:
            base["instances"] = [inst.model_dump() for inst in project.family.instances]
        if project.undo is not None:
            base["undo"] = project.undo
        if project.redo is not None:
            base["redo"] = project.redo
        if compact:
            base["sample_characters"] = base.pop("characters")[:64]
            base["unencoded_count"] = len(unencoded)
            return base
        if len(f.glyphs) <= 16:
            base["glyph_ids"] = {g.char: g.id for g in f.glyphs if g.char}
        else:
            mismatched = {g.char: g.id for g in f.glyphs if g.char and g.id != g.char}
            if mismatched:
                base["non_matching_glyph_ids"] = mismatched
        if unencoded:
            base["unencoded_glyphs"] = unencoded
        return base
    scoped: dict[str, Any] = {
        "project_id": project.id,
        "name": f.name,
        "units_per_em": f.units_per_em,
        "revision": project.revision,
        "vertical": f.vertical.model_dump(),
    }
    by_char = {chr(cp): g for g in f.glyphs for cp in all_unicodes(g)}
    requested = list(
        {
            by_char[ch].id: by_char[ch] for ch in characters or "" if ch in by_char
        }.values()
    )
    flat_all = resolved(f, (g.id for g in requested)) if requested else {}
    scoped_glyphs: list[dict[str, Any]] = []
    for g in requested:
        row: dict[str, Any] = {
            "id": g.id,
            "char": g.char,
            "advance": g.advance,
            "bearings": bearings(flat_all[g.id]),
            "contours": _compact_contours(g),
        }
        if g.anchors:
            row["anchors"] = [a.model_dump() for a in g.anchors]
        if weights:
            row["master_issues"] = [
                *masters.compatibility(f, g.id),
                *interpolation.scrambled_glyphs(f, g.id),
            ]
            weight_rows: dict[str, Any] = {}
            for w in weights:
                try:
                    at_w = masters.at(f, g.id, w)
                except ValueError as exc:
                    weight_rows[str(w)] = {"error": str(exc)}
                else:
                    weight_rows[str(w)] = {
                        "advance": at_w.advance,
                        "contours": _compact_contours(at_w),
                    }
            row["weights"] = weight_rows
        scoped_glyphs.append(row)
    scoped["glyphs"] = scoped_glyphs
    if weights and not characters:
        scoped["master_issues"] = [
            *masters.compatibility(f),
            *interpolation.scrambled_glyphs(f),
        ]
    if pairs:
        scoped["pairs"] = {
            p: {
                "effective": spacing.effective_pair(
                    f, by_char[p[0]].id, by_char[p[1]].id
                ),
                "rules": spacing.pair_rules(f, by_char[p[0]].id, by_char[p[1]].id),
            }
            for p in pairs
            if len(p) == 2 and p[0] in by_char and p[1] in by_char
        }
    return scoped


def _master_warnings(after: Family, touched: Sequence[str]) -> list[str]:
    """What this change left for the other weights, before an export trips on it."""
    glyphs: dict[tuple[str, str], list[str]] = {}
    names = {m.id: m.name for m in after.masters}
    scope = set(touched) if len(touched) < len(after.glyphs) else None
    rows = [*masters.compatibility(after), *interpolation.scrambled_glyphs(after)]
    for row in rows:
        if scope is None or row["glyph"] in scope:
            found = glyphs.setdefault((row["master"], row["reason"]), [])
            if row["glyph"] not in found:
                found.append(row["glyph"])
    if not glyphs:
        return []
    lines = []
    for (master, reason), ids in list(glyphs.items())[:6]:
        more = f" (+{len(ids) - 8} more)" if len(ids) > 8 else ""
        lines.append(
            f"Master {names[master]!r} no longer matches Regular in {reason}: "
            f"{', '.join(ids[:8])}{more}."
        )
    lines[-1] += (
        " Redraw them there, or run font.fix_compatibility() to line up points and "
        "copy missing anchors from Regular."
    )
    return lines


def _emptied_glyph_warnings(
    before: Family, after: Family, touched: Sequence[str]
) -> list[str]:
    touched_set = set(touched)
    if not touched_set:
        return []
    before_by_id = {g.id: g for g in before.glyphs}
    warnings: list[str] = []
    for g in after.glyphs:
        if g.id not in touched_set or g.contours or g.components:
            continue
        prev = before_by_id.get(g.id)
        if prev is not None and prev.contours:
            label = f"{g.char!r} ({g.id})" if g.char and g.char != g.id else g.id
            warnings.append(
                f"Glyph {label} was cleared and now has no contours "
                f"(had {len(prev.contours)}). Use history_step(direction='undo') if unintentional."
            )
    before_masters = {m.id: m for m in before.masters}
    for m in after.masters:
        prev_m = before_masters.get(m.id)
        for gid in touched:
            drawing = m.drawings.get(gid)
            if drawing is None or drawing.contours or drawing.components:
                continue
            prev_d = (
                prev_m.drawings.get(gid) if prev_m is not None else None
            ) or before_by_id.get(gid)
            if prev_d is not None and prev_d.contours:
                warnings.append(
                    f"Master {m.name!r} glyph {gid} was cleared and now has no contours "
                    f"(had {len(prev_d.contours)}). Use history_step(direction='undo') if unintentional."
                )
    return warnings


@_tool(CHANGE)
def run_glyph_script(
    project_id: Id,
    expected_revision: int,
    label: Label,
    script: Annotated[str, Field(min_length=1, max_length=200000)],
    dry_run: bool = False,
    include_critique: bool = True,
    author: Name = "Assistant",
    compact: bool = False,
) -> dict[str, Any]:
    """Run sandboxed Python drawing script (20s limit, math + print(), no imports/classes/try). font.glyph(ch, advance=..., clear=False) builds rect/ellipse/superellipse/ring/pen/contour/stroke/copy_from/booleans/transform/simplify/harmonize/clean/anchor; font also sets metrics/info/masters/spacing/kerning. compact=true returns counts instead of glyph ID lists. dry_run=True checks without saving; read_guide('drawing') for full API."""

    def _run(
        before: Family, doc_json: str
    ) -> tuple[store.PreparedEdit, dict[str, Any]]:
        if script_engine.execute_script is script_engine._EXECUTE_SCRIPT:
            prepared, touched, printed = script_engine.execute_script_prepared(
                before, script, family_json=doc_json
            )
        else:
            after_fam, touched, printed = script_engine.execute_script(before, script)
            prepared = edits.prepare(after_fam)
        after = prepared.family
        meta: dict[str, Any] = {
            "touched_glyph_count": len(touched),
            "touched_glyph_ids": touched[:64],
            "glyph_count": len(after.glyphs),
        }
        if printed:
            meta["printed"] = printed
        warnings = [
            *_emptied_glyph_warnings(before, after, touched),
            *_master_warnings(after, touched),
        ]
        if warnings:
            meta["warnings"] = warnings
        return prepared, meta

    def _post(change: store.PreparedEdit) -> dict[str, Any]:
        if not include_critique:
            return {}
        rep = critique.cached_critique(
            change.document, max_issues=8, family=change.family
        )
        summary: dict[str, Any] = {
            "score": rep["score"],
            "counts": rep["counts"],
            "top_issues": rep["top_issues"][:5],
        }
        stems = {k: v for k, v in rep["stem_metrics"].items() if v is not None}
        if stems:
            summary["stem_metrics"] = stems
        overshoot = {k: v for k, v in rep["overshoot"].items() if v is not None}
        if overshoot:
            summary["overshoot"] = overshoot
        return {"critique": summary}

    result = store.commit_prepared_transform(
        project_id,
        expected_revision,
        label,
        _run,
        author,
        dry_run=dry_run,
        mutates_input=False,
        post=_post if include_critique else None,
    )
    if compact:
        result["changed_glyph_count"] = len(result.pop("changed_glyph_ids"))
        del result["touched_glyph_ids"]
    return result


def apply_edit(
    project_id: Id,
    expected_revision: int,
    label: Label,
    operations: Annotated[
        Sequence[Operation | dict[str, Any]], Field(min_length=1, max_length=256)
    ],
    author: Name = "Assistant",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Save a batch of operations as one undoable revision, or none of it. Pass dry_run=True to validate and preview changed glyphs and structural checks without saving. If an operation fails, the error names it."""
    return store.edit(
        project_id, expected_revision, label, operations, author, dry_run=dry_run
    )


def _register_apply_edit() -> None:
    def _apply_edit(
        project_id: Id,
        expected_revision: int,
        label: Label,
        operations: Annotated[
            Sequence[dict[str, Any]], Field(min_length=1, max_length=256)
        ],
        author: Name = "Assistant",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Apply an atomic batch of operation dicts (`{"op": ...}`); dry_run=True previews without saving. Covers glyphs/outlines, metrics/spacing/kerning, OpenType/FEA/color, and masters/axes/VF. Call read_guide(topic='operations') for exact op names and fields."""
        return apply_edit(
            project_id, expected_revision, label, operations, author, dry_run=dry_run
        )

    _apply_edit.__name__ = "apply_edit"
    mcp.tool(annotations=CHANGE)(_ready(_apply_edit))


_register_apply_edit()


@_tool(CHANGE)
def history_step(
    project_id: Id,
    expected_revision: int,
    direction: Literal["undo", "redo"],
    glyph_ids: Annotated[list[GlyphRef], Field(min_length=1, max_length=64)]
    | None = None,
    include_others: bool = False,
    author: Name = "Assistant",
) -> dict[str, Any]:
    """Undo/redo the latest step, or revert only glyph_ids (IDs or chars) while keeping other work. Refuses other authors' steps unless include_others=True."""
    resolved_ids: Sequence[str] = ()
    if glyph_ids:
        project = store.read_document(project_id)
        resolved_ids = [_find_glyph(project.family, gid).id for gid in glyph_ids]
    return store.history(
        project_id,
        expected_revision,
        direction,
        author,
        glyph_ids=resolved_ids,
        include_others=include_others,
    )


@_tool(CHANGE)
def import_specimen_sheet(
    project_id: Id,
    expected_revision: int,
    path: Annotated[str, Field(min_length=1, max_length=1024)],
    characters: Annotated[str, Field(min_length=1, max_length=256)],
    cols: Annotated[int, Field(ge=1, le=32)] | None = None,
    crop: Annotated[list[int], Field(min_length=4, max_length=4)] | None = None,
    threshold: Annotated[int, Field(ge=1, le=255)] | None = None,
    invert: bool | None = None,
    simplify_tolerance: Annotated[float, Field(gt=0, le=20)] = 1.5,
    auto_space_mode: Literal["proportional", "monospace", "none"] = "proportional",
    monospace_advance: Annotated[int, Field(ge=100, le=4000)] = 600,
    update_metrics: bool = True,
    author: Name = "Assistant",
) -> dict[str, Any]:
    """Trace and curve-fit a raster specimen/reference sheet (newlines in characters for rows; optional crop=[x0,y0,x1,y1]) into editable glyphs in one revision."""
    return store.commit_transform(
        project_id,
        expected_revision,
        f"Import specimen sheet ({sum(not c.isspace() for c in characters)} chars)",
        lambda fam: sheet_import.import_sheet(
            fam,
            path,
            characters,
            cols=cols,
            crop=crop,
            threshold=threshold,
            invert=invert,
            simplify_tolerance=simplify_tolerance,
            auto_space_mode=None if auto_space_mode == "none" else auto_space_mode,
            monospace_advance=monospace_advance,
            update_metrics=update_metrics,
        ),
        author,
    )


def _family_for_instance(
    project: store.ProjectDocument,
    weight: int | None,
    location: dict[str, float] | None = None,
) -> tuple[Family, bytes]:
    if location is not None:
        inst = masters.instance_at(project.family, location)
        return inst, font_bytes(inst, "otf")
    if weight is None:
        return project.family, cached_font_bytes_for(
            project.data, project.family, "otf"
        )
    inst = masters.instance(project.family, weight)
    return inst, font_bytes(inst, "otf")


@_tool(READ)
def critique_family(
    project_id: Id,
    max_issues: Annotated[int, Field(ge=1, le=100)] = 20,
    include_kerning: bool = True,
    kerning_pairs: Annotated[list[str], Field(max_length=64)] | None = None,
    weight: Weight | None = None,
    location: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Measure outlines, weight, overshoot, density, spacing and kerning at a weight or location."""
    project = store.read_document(project_id)
    if weight is None and location is None:
        family = project.family
        rep = critique.cached_critique(
            project.data, max_issues=max_issues, family=family
        )
    else:
        family, otf = _family_for_instance(project, weight, location)
        rep = critique.critique(family, max_issues=max_issues, otf_bytes=otf)
    out: dict[str, Any] = {"revision": project.revision, **rep}
    if weight is not None:
        out["weight"] = weight
    if location is not None:
        out["location"] = location
    if include_kerning:
        out["kerning_analysis"] = (
            critique.cached_analyze_kerning(project.data, family, pairs=kerning_pairs)
            if weight is None and location is None
            else critique.analyze_kerning(family, pairs=kerning_pairs)
        )
    return out


@_tool(READ)
def render_critique(
    project_id: Id,
    glyph_ids: Annotated[list[GlyphRef], Field(min_length=1, max_length=6)]
    | None = None,
    compare_controls: bool = True,
    show_comb: bool = True,
    weight: Weight | None = None,
    location: dict[str, float] | None = None,
) -> CallToolResult:
    """Render PNG anatomy critique for 1-6 glyphs (nodes, handles, combs, kinks, heatmap, rhythm strips) at Regular, weight, or location."""
    project = store.read_document(project_id)
    family, otf = _family_for_instance(project, weight, location)
    resolved_ids = (
        [_find_glyph(family, gid).id for gid in glyph_ids]
        if glyph_ids is not None
        else None
    )
    png, info = proofing.critique_sheet(
        family,
        resolved_ids,
        compare_controls=compare_controls,
        show_comb=show_comb,
        otf_bytes=otf,
    )
    meta = {"revision": project.revision, **info}
    if weight is not None:
        meta["weight"] = weight
    if location is not None:
        meta["location"] = location
    return _picture(png, _compact_json(meta), meta)


@_tool(READ)
def render_specimen(
    project_id: Id,
    mode: Literal["review", "full", "spacing", "text", "reference"] = "full",
    characters: Annotated[str, Field(max_length=256)] | None = None,
    text: Annotated[str, Field(max_length=400)] | None = None,
    page: Annotated[int, Field(ge=1)] = 1,
    weight: Weight | None = None,
    location: dict[str, float] | None = None,
    reference_path: Annotated[str, Field(min_length=1, max_length=1024)] | None = None,
    crop: Annotated[list[int], Field(min_length=4, max_length=4)] | None = None,
    threshold: Annotated[int, Field(ge=1, le=255)] | None = None,
    invert: bool | None = None,
    cols: Annotated[int, Field(ge=1, le=32)] | None = None,
    glyph_ids: Annotated[list[GlyphRef], Field(min_length=1, max_length=256)]
    | None = None,
    review_status: GlyphStatus | None = None,
    features: Annotated[dict[str, bool], Field(max_length=32)] | None = None,
) -> CallToolResult:
    """Render specimen PNG: review (28/page, filter by characters or glyph_ids and review_status), full (chart + light/dark text), spacing (text compares kern off/on, characters shows controls), text, or reference overlay. Optional weight/location. features={'dlig': true} sets OpenType features outside review."""
    if mode != "review" and (glyph_ids is not None or review_status is not None):
        raise ValueError("glyph_ids and review_status require mode='review'.")
    if glyph_ids is not None and characters is not None:
        raise ValueError("Choose either characters or glyph_ids for review.")
    if features and mode in ("review", "reference"):
        raise ValueError("features needs mode='text', 'spacing' or 'full'.")
    project = store.read_document(project_id)
    family, otf = _family_for_instance(project, weight, location)
    if mode == "reference":
        if not reference_path:
            raise ValueError("mode='reference' requires reference_path.")
        png, info = sheet_import.render_reference_sheet(
            family,
            reference_path,
            characters=characters,
            crop=crop,
            threshold=threshold,
            invert=invert,
            cols=cols,
            otf_bytes=otf,
        )
    elif mode == "review":
        png, info = proofing.review_sheet(
            family,
            characters,
            page,
            otf_bytes=otf,
            document=project.data if weight is None and location is None else None,
            glyph_ids=glyph_ids,
            review_status=review_status,
        )
    else:
        png, info = proofing.specimen_sheet(
            family,
            mode=mode,
            characters=characters,
            text=text,
            otf_bytes=otf,
            features=features,
        )
    meta = {"revision": project.revision, **info}
    if weight is not None:
        meta["weight"] = weight
    if location is not None:
        meta["location"] = location
    return _picture(png, _compact_json(meta), meta)


@_tool(READ)
def validate_font(
    project_id: Id | None = None,
    format: Literal[
        "otf", "ttf", "woff", "woff2", "variable_ttf", "variable_otf", "variable_woff2"
    ] = "otf",
    path: Annotated[str, Field(min_length=1, max_length=1024)] | None = None,
    run_external: bool = True,
    target_repertoire: Annotated[str, Field(max_length=4096)] | None = None,
    required_text: Annotated[str, Field(max_length=4096)] | None = None,
) -> dict[str, Any]:
    """Validate project or file: tables, metrics, names, layout, variations, shaping, rasterization and optional external checks."""
    if path is not None:
        raw = Path(path).expanduser().read_bytes()
        return validate.validate_bytes(
            raw,
            run_external=run_external,
            target_repertoire=target_repertoire,
            required_text=required_text,
        )
    if not project_id:
        raise ValueError("Provide either project_id or path to validate.")
    project = store.read_document(project_id)
    family = project.family
    if format in ("variable_ttf", "variable_otf", "variable_woff2"):
        outline: Literal["ttf", "cff2"] = "cff2" if format == "variable_otf" else "ttf"
        flavor: Literal["woff", "woff2"] | None = (
            "woff2" if format == "variable_woff2" else None
        )
        raw = designspace.compile_variable(
            family, outline_format=outline, web_flavor=flavor
        )
    else:
        raw = cached_font_bytes_for(project.data, family, format)
    report = validate.validate_bytes(
        raw,
        family=family,
        run_external=run_external,
        target_repertoire=target_repertoire,
        required_text=required_text,
    )
    return {"project_id": project.id, "revision": project.revision, **report}


@_tool(READ)
def compare_revisions(
    project_id: Id | None = None,
    before_revision: int | None = None,
    after_revision: int | None = None,
    before_path: Annotated[str, Field(min_length=1, max_length=1024)] | None = None,
    after_path: Annotated[str, Field(min_length=1, max_length=1024)] | None = None,
    format: diff.DiffFormat = "auto",
    location: dict[str, float] | None = None,
    words: list[str] | None = None,
    engine: diff.DiffEngine = "auto",
    html_report: bool = False,
    include_languages: bool = False,
    include_preview_fonts: bool = False,
) -> dict[str, Any]:
    """Compare project revisions or local fonts (static or variable) using diffenator3 or built-in binary diff."""
    if before_path and after_path:
        return diff.compare_font_files(
            before_path,
            after_path,
            location=location,
            words=words,
            engine=engine,
            html_report=html_report,
            include_languages=include_languages,
            include_preview_fonts=include_preview_fonts,
        )
    if before_path and project_id:
        after_doc = (
            store.read_revision(project_id, after_revision)
            if after_revision is not None
            else store.read_document(project_id)
        )
        chosen: Literal[
            "otf", "ttf", "woff2", "variable_ttf", "variable_otf", "variable_woff2"
        ] = (
            "variable_ttf"
            if format == "auto" and diff._can_compile_variable(after_doc.family)
            else "ttf"
            if format == "auto"
            else format
        )
        pb = Path(before_path).expanduser()
        if not pb.is_file():
            raise ValueError(f"Before font file not found: {before_path}")
        subdir = f"diff-file-r{after_doc.revision}-{chosen}"
        res = diff.compare_bytes(
            pb.read_bytes(),
            diff._compile_family_for_diff(after_doc, chosen),
            before_label=pb.name,
            after_label=f"{after_doc.family.name} r{after_doc.revision}",
            after_revision=after_doc.revision,
            location=location,
            words=words,
            preview_text=after_doc.family.preview,
            engine=engine,
            html_report=html_report,
            html_dir=(store.home() / "exports" / project_id / subdir)
            if html_report
            else None,
            html_url_prefix=f"/exports/{project_id}/{subdir}" if html_report else None,
            include_languages=include_languages,
            include_preview_fonts=include_preview_fonts,
        )
        res["project_id"] = project_id
        res["format"] = chosen
        res["after_revision"] = after_doc.revision
        res["available_revisions"] = store.list_revisions(project_id, limit=24)
        return res
    if not project_id:
        raise ValueError(
            "Provide project_id to compare revisions, or both before_path and after_path."
        )
    return diff.compare_project_revisions(
        project_id,
        before_revision=before_revision,
        after_revision=after_revision,
        format=format,
        location=location,
        words=words,
        engine=engine,
        html_report=html_report,
        include_languages=include_languages,
        include_preview_fonts=include_preview_fonts,
    )


def _validate_exported_binary(
    data: bytes, family: Family | None, label: str
) -> dict[str, Any]:
    report = validate.validate_bytes(data, family=family, run_external=False)
    if not report["ok"]:
        fails = [
            f"{c['id']}: {c['message']}"
            for c in report["checks"]
            if c["status"] == "fail"
        ]
        raise ValueError(f"Exported {label} failed binary QA: {'; '.join(fails)}")
    return {
        "ok": True,
        "status": report["status"],
        "format": report["format"],
        "summary": report["summary"],
        "warnings": [
            {"id": c["id"], "message": c["message"]}
            for c in report["checks"]
            if c["status"] == "warn"
        ],
    }


@_tool(EXPORT)
def export_font(
    project_id: Id,
    format: Literal[
        "otf",
        "ttf",
        "woff",
        "woff2",
        "variable",
        "variable_ttf",
        "variable_otf",
        "variable_woff2",
        "static_family",
        "ufo",
        "ufo_dir",
        "designspace",
        "svg",
        "glyphs",
        "babelfont",
        "proof_html",
    ] = "otf",
    expected_revision: int | None = None,
    glyph_id: GlyphRef | None = None,
    inline_base64: bool = False,
) -> dict[str, Any]:
    """Export static or variable binaries, a family, sources, HTML proof or glyph SVG. Binary QA runs before saving."""
    project = store.read_document(project_id, expected_revision)
    family = project.family
    result: dict[str, Any]
    if format == "ufo":
        result = ufo.save(project_id, structure="zip")
        result["download_url"] = f"/exports/{project_id}/{result['filename']}"
    elif format == "ufo_dir":
        result = ufo.save(project_id, structure="package")
    elif format in (
        "variable",
        "variable_ttf",
        "variable_otf",
        "variable_woff2",
        "static_family",
        "designspace",
    ):
        result = designspace.export(
            project_id,
            variable=(format == "variable"),
            format=format,
        )
        result["download_url"] = f"/exports/{project_id}/{result['filename']}"
        if format in ("variable", "variable_ttf", "variable_otf", "variable_woff2"):
            out_path = Path(result["path"])
            try:
                result["validation"] = _validate_exported_binary(
                    out_path.read_bytes(), family, format
                )
            except ValueError:
                with suppress(OSError):
                    out_path.unlink()
                raise
        elif format == "static_family":
            out_path = Path(result["path"])
            checked = 0
            warnings: list[dict[str, Any]] = []
            try:
                with ZipFile(out_path, "r") as zf:
                    for member in zf.namelist():
                        if Path(member).suffix.lower() in (
                            ".otf",
                            ".ttf",
                            ".woff",
                            ".woff2",
                        ):
                            v = _validate_exported_binary(zf.read(member), None, member)
                            checked += 1
                            for w in v["warnings"]:
                                warnings.append({"file": member, **w})
            except ValueError:
                with suppress(OSError):
                    out_path.unlink()
                raise
            result["validation"] = {
                "ok": True,
                "status": "warn" if warnings else "pass",
                "checked_files": checked,
                "warnings": warnings[:16],
            }
    elif format in ("glyphs", "babelfont"):
        result = foreign.save(project_id, format)
        result["download_url"] = f"/exports/{project_id}/{result['filename']}"
    elif format == "proof_html":
        font_raw: bytes | None = None
        mime = "font/otf"
        fmt_css = "opentype"
        if family.masters and not masters.compatibility(family):
            with suppress(Exception):
                font_raw = designspace.compile_variable(family, outline_format="ttf")
                mime = "font/ttf"
                fmt_css = "truetype"
        html_doc = proofing.html_specimen(
            family, font_data=font_raw, font_mime=mime, font_format=fmt_css
        )
        stem = re.sub("[^A-Za-z0-9_-]+", "-", family.name).strip("-") or "Fontcel"
        result = {
            **_write_export(
                project_id,
                f"{stem}-r{project.revision}-specimen.html",
                html_doc.encode("utf-8"),
                project.revision,
            ),
            "format": "proof_html",
        }
    elif format == "svg":
        if not glyph_id:
            raise ValueError("Provide glyph_id for SVG export.")
        glyph = _find_glyph(family, glyph_id)
        svg = vector_io.svg_text(resolved_glyph(family, glyph))
        stem = re.sub(r"[^A-Za-z0-9_-]+", "-", glyph.id).strip("-") or (
            f"u{ord(glyph.char[0]):04x}" if glyph.char else "glyph"
        )
        result = {
            **_write_export(
                project_id,
                f"{stem}-r{project.revision}.svg",
                svg.encode(),
                project.revision,
            ),
            "svg": svg,
        }
    else:
        rev_ts = store.revision_timestamp(project_id, project.revision)
        data = cached_font_bytes_for(project.data, family, format, timestamp=rev_ts)
        validation = _validate_exported_binary(data, family, format.upper())
        crit_rep = critique.cached_critique(project.data, max_issues=4, family=family)
        crit_summary = {
            "score": crit_rep["score"],
            "total_issues": crit_rep["total_issues"],
            "counts": crit_rep["counts"],
        }
        stem = re.sub("[^A-Za-z0-9_-]+", "-", family.name).strip("-") or "Fontcel"
        style = (
            re.sub("[^A-Za-z0-9_-]+", "-", family.face_info.style).strip("-")
            or "Regular"
        )
        result = {
            **_write_export(
                project_id,
                f"{stem}-{style}-r{project.revision}.{format}",
                data,
                project.revision,
            ),
            "format": format,
            "units_per_em": family.units_per_em,
            "validation": validation,
            "critique_summary": crit_summary,
        }
    if inline_base64 and Path(result["path"]).is_file():
        raw_out = Path(result["path"]).read_bytes()
        if len(raw_out) <= 8 * 1024 * 1024:
            result["data_base64"] = base64.b64encode(raw_out).decode("ascii")
    return result


@mcp.prompt()
def design_typeface(brief: str = "", style: str = "sans-serif") -> str:
    """The bundled design-typeface skill, for hosts that do not load skills."""
    goal = brief.strip() or f"an original {style} typeface"
    return f"Design {goal} in Fontcel.\n\n{skills.body('design-typeface')}"


_EXPORT_MIMES: dict[str, str] = {
    ".otf": "font/otf",
    ".ttf": "font/ttf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".zip": "application/zip",
    ".ufoz": "application/zip",
    ".svg": "image/svg+xml",
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".glyphs": "text/plain; charset=utf-8",
    ".babelfont": "application/json; charset=utf-8",
}


@mcp.custom_route("/exports/{project_id}/{filename:path}", methods=["GET"])
async def download_export(request: Request) -> Response:
    pid = request.path_params.get("project_id", "")
    raw_rel = request.path_params.get("filename", "")
    parts = [p for p in raw_rel.split("/") if p]
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", pid)
        or not raw_rel
        or raw_rel.startswith("/")
        or "\\" in raw_rel
        or not (1 <= len(parts) <= 2)
        or any(p in {".", ".."} or Path(p).name != p for p in parts)
    ):
        return JSONResponse({"error": "Invalid export path."}, status_code=400)
    folder = (store.home() / "exports" / pid).resolve()
    target = folder.joinpath(*parts).resolve()
    if not target.is_relative_to(folder) or not target.is_file():
        return JSONResponse({"error": "Export not found."}, status_code=404)
    media = _EXPORT_MIMES.get(target.suffix.lower(), "application/octet-stream")
    inline_html = target.suffix.lower() in {".html", ".css", ".js", ".svg"}
    return FileResponse(
        target,
        filename=None if inline_html else target.name,
        media_type=media,
        headers=PAGE_HEADERS,
    )


@mcp.custom_route("/import", methods=["POST"])
async def upload_import(request: Request) -> JSONResponse:
    if not _is_loopback_origin(request.headers.get("origin")):
        return JSONResponse(
            {"error": "Cross-origin imports are not permitted."},
            status_code=403,
            headers=PAGE_HEADERS,
        )
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            return JSONResponse(
                {"error": "Expected a JSON object."},
                status_code=400,
                headers=PAGE_HEADERS,
            )
        filename = Path(str(payload.get("filename") or "")).name
        b64 = str(payload.get("content_base64") or "")
        if not filename or not b64 or len(b64) > MAX_UPLOAD_B64_CHARS:
            return JSONResponse(
                {"error": "Provide a non-empty file up to 32 MiB."},
                status_code=400,
                headers=PAGE_HEADERS,
            )
        raw = base64.b64decode(b64, validate=True)
        if not raw or len(raw) > MAX_UPLOAD_BYTES:
            return JSONResponse(
                {"error": "Provide a non-empty file up to 32 MiB."},
                status_code=400,
                headers=PAGE_HEADERS,
            )
        suffix = Path(filename).suffix.lower()
        if suffix not in {
            ".ttf",
            ".otf",
            ".woff",
            ".woff2",
            ".ttc",
            ".otc",
            ".ufoz",
            ".zip",
            ".glyphs",
            ".babelfont",
        }:
            return JSONResponse(
                {"error": f"Unsupported uploaded file format {suffix!r}."},
                status_code=400,
                headers=PAGE_HEADERS,
            )
        with tempfile.TemporaryDirectory(prefix="fontcel-upload-") as tmp:
            tmp_path = Path(tmp) / filename
            tmp_path.write_bytes(raw)
            res = _import_local_path(
                tmp_path,
                characters=payload.get("characters"),
                name=payload.get("name"),
                face_index=int(payload.get("face_index") or 0),
                preserve_upm=bool(payload.get("preserve_upm", True)),
            )
        return JSONResponse(res, headers=PAGE_HEADERS)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400, headers=PAGE_HEADERS)
    except Exception:
        return JSONResponse(
            {"error": "Could not import the uploaded font file."},
            status_code=400,
            headers=PAGE_HEADERS,
        )


@mcp.custom_route("/", methods=["GET"])
async def browser(request: Request) -> HTMLResponse:
    return HTMLResponse(
        HTML.read_text(encoding="utf-8")
        if HTML.exists()
        else "<!doctype html><title>Fontcel</title>",
        headers=PAGE_HEADERS,
    )


if PANEL:

    @mcp.custom_route("/panel", methods=["GET"])
    async def panel_page(request: Request) -> HTMLResponse:
        return HTMLResponse(panel.html(), headers=PAGE_HEADERS)


def _strip_schema_titles(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip_schema_titles(v) for k, v in node.items() if k != "title"}
    if isinstance(node, list):
        return [_strip_schema_titles(v) for v in node]
    return node


def _compact_tool_schemas() -> None:
    """Strip redundant Pydantic titles and unconstrained DictOutput schemas from MCP tools."""
    for tool in mcp._tool_manager.list_tools():
        tool.parameters = _strip_schema_titles(tool.parameters)
        if isinstance(tool.output_schema, dict):
            if (
                tool.output_schema.get("type") == "object"
                and tool.output_schema.get("additionalProperties") is True
                and "properties" not in tool.output_schema
            ):
                tool.output_schema = None
            else:
                tool.output_schema = _strip_schema_titles(tool.output_schema)


_compact_tool_schemas()


def main() -> None:
    parser = argparse.ArgumentParser(description="Fontcel MCP v2 typeface studio")
    parser.add_argument("--version", action="version", version=f"fontcel {__version__}")
    parser.add_argument("--port", type=int, default=9176, help="browser port")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("stdio", help="run the MCP server (default)")
    browser = commands.add_parser("browser", help="open a local editor server")
    browser.add_argument("--port", type=int, default=argparse.SUPPRESS)
    setup = commands.add_parser("setup", help="configure an assistant")
    setup.add_argument("host", choices=setup_host.HOSTS)
    args = parser.parse_args()
    if args.command == "setup":
        setup_host.setup(args.host, store.home() / "hosts")
        return
    store.init()
    script_engine.warm_pool()
    if args.command != "browser":
        mcp.run(transport="stdio")
    else:
        mcp.run(
            transport="streamable-http",
            host="127.0.0.1",
            port=args.port,
            stateless_http=True,
            json_response=True,
        )


if __name__ == "__main__":
    main()
