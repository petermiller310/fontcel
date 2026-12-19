from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, get_args

from pydantic import BaseModel, TypeAdapter, ValidationError

from . import (
    auto_features,
    curve_fit,
    masters,
    path_tools,
    precision,
    sources,
    spacing,
    vector_io,
)
from .catalog import build_accents, generate_repertoire
from .drawing import (
    align_components,
    bearings,
    boolean,
    decompose_components,
    map_point,
    mark_smooth,
    resolved_glyph,
    resolved_source,
    slant_family,
    transform,
)
from .errors import NothingToDo, explain
from .font import validate_fea
from .geometry_types import Drawing
from .model import (
    EditLayer,
    Family,
    Glyph,
    GlyphLayer,
    KernGroup,
    Metrics,
    Operation,
    RenameGlyph,
    SetGlyphInfo,
    SetPoint,
    by_id,
    production_glyph_name,
    readable_glyph_id,
)
from .model.document import check_member_ids
from .opentype import fea_references_glyph, rewrite_fea_glyph_name


def _target_drawing(family: Family, glyph_id: str, source: str | None) -> Drawing:
    if source is not None:
        return sources.get(family, glyph_id, source)
    return by_id(family.glyphs, glyph_id)


def _set_metrics(family: Family, op: Metrics) -> None:
    if op.source is not None:
        drawing = sources.get(family, op.glyph, op.source)
        if op.advance is not None:
            drawing.advance = op.advance
        elif op.advance_delta is not None:
            adv = drawing.advance + op.advance_delta
            if not 0 <= adv <= 32768:
                raise ValueError("Advance must be between 0 and 32768 font units.")
            drawing.advance = adv
        if op.vertical_advance is not None:
            drawing.vertical_advance = op.vertical_advance
        if op.vertical_origin is not None:
            drawing.vertical_origin = op.vertical_origin
        if op.left is not None or op.right is not None:
            flat_d = resolved_source(family, op.source, op.glyph)
            lsb, rsb = bearings(flat_d)
            if op.left is not None:
                dx = op.left - lsb
                for c in drawing.contours:
                    for p in c.points:
                        map_point(p, lambda x, y, d=dx: (x + d, y))
                for a in drawing.anchors:
                    a.x += dx
                for comp in drawing.components:
                    comp.x += dx
                drawing.advance = max(0, drawing.advance + dx)
            if op.right is not None:
                drawing.advance = max(0, drawing.advance + (op.right - rsb))
        return
    glyph = by_id(family.glyphs, op.glyph)
    if op.char is not None:
        glyph.char = op.char
        if op.unicodes is None and glyph.unicodes:
            glyph.unicodes = [ord(op.char)] if op.char else []
    if op.unicodes is not None:
        glyph.unicodes = list(op.unicodes)
        if op.char is None:
            glyph.char = (
                chr(op.unicodes[0])
                if op.unicodes and chr(op.unicodes[0]).isprintable()
                else ""
            )
    if op.advance is not None:
        glyph.advance = op.advance
    elif op.advance_delta is not None:
        adv = glyph.advance + op.advance_delta
        if not 0 <= adv <= 32768:
            raise ValueError("Advance must be between 0 and 32768 font units.")
        glyph.advance = adv
    if op.vertical_advance is not None:
        glyph.vertical_advance = op.vertical_advance
    if op.vertical_origin is not None:
        glyph.vertical_origin = op.vertical_origin
    if op.left is not None or op.right is not None:
        lsb, rsb = bearings(resolved_glyph(family, glyph))
        if op.left is not None:
            dx = op.left - lsb
            for c in glyph.contours:
                for p in c.points:
                    map_point(p, lambda x, y, d=dx: (x + d, y))
            for a in glyph.anchors:
                a.x += dx
            for comp in glyph.components:
                comp.x += dx
            glyph.advance = max(0, glyph.advance + dx)
        if op.right is not None:
            glyph.advance = max(0, glyph.advance + (op.right - rsb))


def _remove_glyph(family: Family, gid: str) -> None:
    glyph = by_id(family.glyphs, gid)
    users = [
        g.id
        for g in family.glyphs
        if g.id != gid
        and (
            any(c.source == gid for c in g.components)
            or any(cl.glyph == gid for cl in g.color_layers)
        )
    ]
    for m in family.masters:
        for other_id, drawing in m.drawings.items():
            if (
                other_id != gid
                and other_id not in users
                and any(c.source == gid for c in drawing.components)
            ):
                users.append(other_id)
    if users:
        raise ValueError(
            f"Glyph {gid!r} is referenced by {', '.join(users[:8])} (component or color layer). "
            "Detach or decompose it there before removing it."
        )
    prod_name = production_glyph_name(glyph)
    if family.features_fea.strip() and fea_references_glyph(
        family.features_fea, prod_name
    ):
        raise ValueError(
            f"Glyph {gid!r} ({prod_name!r}) is referenced in features_fea. "
            "Update or remove those OpenType feature rules before removing it."
        )
    family.glyphs.remove(glyph)
    for m in family.masters:
        m.drawings.pop(gid, None)
        if m.kerning:
            m.kerning = {k: v for k, v in m.kerning.items() if gid not in k.split("/")}
    family.kern_groups = [
        KernGroup(name=grp.name, side=grp.side, members=rem)
        for grp in family.kern_groups
        if (rem := [m for m in grp.members if m != gid])
    ]
    family.kerning = {
        k: v for k, v in family.kerning.items() if gid not in k.split("/")
    }
    family.ligatures = {
        k: v
        for k, v in family.ligatures.items()
        if v != gid and gid not in k.split("/")
    }
    for rule in family.variation_rules:
        rule.substitutions = {
            k: v for k, v in rule.substitutions.items() if k != gid and v != gid
        }
    family.variation_rules = [r for r in family.variation_rules if r.substitutions]


def _rename_glyph(family: Family, op: RenameGlyph) -> None:
    glyph = by_id(family.glyphs, op.glyph)
    old_id = glyph.id
    old_prod = production_glyph_name(glyph)
    if op.new_name is not None:
        glyph.name = op.new_name
    if op.new_id is not None and op.new_id != old_id:
        if any(g.id == op.new_id for g in family.glyphs):
            raise ValueError(f"Glyph ID {op.new_id!r} already exists.")
        new_id = op.new_id
        glyph.id = new_id
        for g in family.glyphs:
            for c in g.components:
                if c.source == old_id:
                    c.source = new_id
            for cl in g.color_layers:
                if cl.glyph == old_id:
                    cl.glyph = new_id
        for m in family.masters:
            if old_id in m.drawings:
                m.drawings[new_id] = m.drawings.pop(old_id)
            for d in m.drawings.values():
                for c in d.components:
                    if c.source == old_id:
                        c.source = new_id
            if m.kerning:
                m.kerning = {
                    "/".join(
                        new_id if part == old_id else part for part in k.split("/")
                    ): v
                    for k, v in m.kerning.items()
                }
        for grp in family.kern_groups:
            grp.members = [new_id if m == old_id else m for m in grp.members]
        family.kerning = {
            "/".join(new_id if part == old_id else part for part in k.split("/")): v
            for k, v in family.kerning.items()
        }
        family.ligatures = {
            "/".join(new_id if part == old_id else part for part in k.split("/")): (
                new_id if v == old_id else v
            )
            for k, v in family.ligatures.items()
        }
        for rule in family.variation_rules:
            rule.substitutions = {
                (new_id if k == old_id else k): (new_id if v == old_id else v)
                for k, v in rule.substitutions.items()
            }
    new_prod = production_glyph_name(glyph)
    if old_prod != new_prod and family.features_fea.strip():
        family.features_fea = rewrite_fea_glyph_name(
            family.features_fea, old_prod, new_prod
        )


def _set_glyph_info(family: Family, op: SetGlyphInfo) -> None:
    g = by_id(family.glyphs, op.glyph)
    fields = op.model_fields_set - {"op", "glyph"}
    for key in fields:
        setattr(g, key, getattr(op, key))
    if "unicodes" in fields and "char" not in fields:
        if g.unicodes and chr(g.unicodes[0]).isprintable():
            g.char = chr(g.unicodes[0])
        elif not g.unicodes:
            g.char = ""
    elif "char" in fields and "unicodes" not in fields and g.unicodes:
        g.unicodes = [ord(g.char)] if g.char else []


def _edit_layer(family: Family, op: EditLayer) -> None:
    g = by_id(family.glyphs, op.glyph)
    existing_idx = next(
        (i for i, layer in enumerate(g.layers) if layer.name == op.name), None
    )
    if op.action == "copy_foreground":
        copied = GlyphLayer(
            name=op.name,
            contours=[c.model_copy(deep=True) for c in g.contours],
            components=[c.model_copy(deep=True) for c in g.components],
            anchors=[a.model_copy(deep=True) for a in g.anchors],
            guidelines=[gl.model_copy(deep=True) for gl in g.guidelines],
        )
        if existing_idx is not None:
            g.layers[existing_idx] = copied
        else:
            g.layers.append(copied)
        return
    if op.action == "set":
        if op.layer is None:
            raise ValueError("edit_layer action='set' requires a layer payload.")
        layer = op.layer.model_copy(update={"name": op.name})
        if existing_idx is not None:
            g.layers[existing_idx] = layer
        else:
            g.layers.append(layer)
        return
    if existing_idx is None:
        raise ValueError(f"Unknown layer {op.name!r} on glyph {g.id!r}.")
    if op.action == "remove":
        del g.layers[existing_idx]
    elif op.action == "toggle_visible":
        g.layers[existing_idx].visible = not g.layers[existing_idx].visible
    elif op.action == "swap_foreground":
        layer = g.layers[existing_idx]
        old_fg = GlyphLayer(
            name=op.name,
            contours=[c.model_copy(deep=True) for c in g.contours],
            components=[c.model_copy(deep=True) for c in g.components],
            anchors=[a.model_copy(deep=True) for a in g.anchors],
            guidelines=[gl.model_copy(deep=True) for gl in g.guidelines],
            visible=layer.visible,
        )
        g.contours = [c.model_copy(deep=True) for c in layer.contours]
        g.components = [c.model_copy(deep=True) for c in layer.components]
        g.anchors = [a.model_copy(deep=True) for a in layer.anchors]
        g.guidelines = [gl.model_copy(deep=True) for gl in layer.guidelines]
        g.layers[existing_idx] = old_fg


def _put_glyph(family: Family, glyph: Glyph) -> None:
    if "id" not in glyph.model_fields_set and (glyph.char or glyph.name):
        glyph = glyph.model_copy(
            update={
                "id": readable_glyph_id(
                    glyph.char, glyph.name, used=(g.id for g in family.glyphs)
                )
            }
        )
    check_member_ids(glyph)
    for contour in glyph.contours:
        given = {
            p.id: p.smooth for p in contour.points if "smooth" in p.model_fields_set
        }
        mark_smooth(contour)
        for point in contour.points:
            point.smooth = given.get(point.id, point.smooth)
    for i, old in enumerate(family.glyphs):
        if old.id == glyph.id:
            family.glyphs[i] = glyph
            return
    family.glyphs.append(glyph)


def apply(family: Family, op: Operation) -> dict[str, str | None]:
    """Apply one operation. Returns contour IDs that went away, and where to."""
    match op.op:
        case "put_glyph":
            _put_glyph(family, op.glyph)
        case "remove_glyph":
            _remove_glyph(family, op.glyph)
        case "remove_contour":
            target = _target_drawing(family, op.glyph, op.source)
            contour = by_id(target.contours, op.contour)
            target.contours.remove(contour)
            return {op.contour: None}
        case "remove_point":
            target = _target_drawing(family, op.glyph, op.source)
            contour = by_id(target.contours, op.contour)
            point = by_id(contour.points, op.point)
            min_pts = 1 if contour.open else 2
            if len(contour.points) <= min_pts:
                raise ValueError(
                    f"Contour {op.contour!r} needs at least {min_pts} point(s). "
                    "Use remove_contour to delete the contour."
                )
            contour.points.remove(point)
        case "set_point":
            target = _target_drawing(family, op.glyph, op.source)
            pts = by_id(target.contours, op.contour).points
            pts[pts.index(by_id(pts, op.point.id))] = op.point
        case "metrics":
            _set_metrics(family, op)
        case "kern_group":
            members = list(dict.fromkeys(op.members))
            cleaned: list[KernGroup] = []
            for grp in family.kern_groups:
                if grp.side == op.side and grp.name == op.name:
                    continue
                rem = [
                    m for m in grp.members if not (grp.side == op.side and m in members)
                ]
                if rem:
                    cleaned.append(KernGroup(name=grp.name, side=grp.side, members=rem))
            if members:
                cleaned.append(KernGroup(name=op.name, side=op.side, members=members))
            else:
                tag = f"@{op.name}"
                idx = 0 if op.side == "left" else 1
                family.kerning = {
                    k: v for k, v in family.kerning.items() if k.split("/")[idx] != tag
                }
                for m in family.masters:
                    if m.kerning:
                        m.kerning = {
                            k: v
                            for k, v in m.kerning.items()
                            if k.split("/")[idx] != tag
                        }
            family.kern_groups = cleaned
        case "kern_rule":
            key = f"{op.left}/{op.right}"
            if op.source is not None:
                master = by_id(family.masters, op.source)
                if master.kerning is None:
                    master.kerning = dict(family.kerning)
                if op.value is None:
                    master.kerning.pop(key, None)
                else:
                    master.kerning[key] = op.value
            else:
                if op.value is None:
                    family.kerning.pop(key, None)
                else:
                    family.kerning[key] = op.value
        case "ligature":
            for gid in op.sources:
                by_id(family.glyphs, gid)
            key = "/".join(op.sources)
            if op.target:
                by_id(family.glyphs, op.target)
                family.ligatures[key] = op.target
            else:
                family.ligatures.pop(key, None)
        case "specimen":
            family.preview = op.text
        case "add_shape":
            precision.add_shape(_target_drawing(family, op.glyph, op.source), op)
        case "transform":
            transform(_target_drawing(family, op.glyph, op.source), op)
        case "slant_family":
            slant_family(
                family,
                op.degrees,
                reinsert_extrema=op.reinsert_extrema,
                optical_compensation=op.optical_compensation,
            )
            if op.reinsert_extrema:
                all_drawings: list[Drawing] = list(family.glyphs)
                for m in family.masters:
                    all_drawings.extend(m.drawings.values())
                for d in all_drawings:
                    for c in d.contours:
                        if not c.open and c.curve_type == "cubic":
                            while precision.insert_extrema(c):
                                pass
        case "boolean":
            return boolean(_target_drawing(family, op.glyph, op.source), op)
        case "clean_outline":
            precision.clean(_target_drawing(family, op.glyph, op.source), op)
        case "harmonize_contour":
            path_tools.harmonize_contour(
                _target_drawing(family, op.glyph, op.source), op
            )
        case "simplify_outline":
            target = _target_drawing(family, op.glyph, op.source)
            if op.contour:
                c = by_id(target.contours, op.contour)
                target.contours[target.contours.index(c)] = curve_fit.simplify_contour(
                    c,
                    tolerance=op.tolerance,
                    corner_angle=op.corner_angle,
                    insert_extrema_nodes=op.extrema,
                )
            else:
                if not target.contours:
                    raise ValueError("Glyph has no editable foreground contours.")
                target.contours = [
                    curve_fit.simplify_contour(
                        c,
                        tolerance=op.tolerance,
                        corner_angle=op.corner_angle,
                        insert_extrema_nodes=op.extrema,
                    )
                    for c in target.contours
                ]
        case "auto_space":
            spacing.auto_space(family, op)
        case "vertical_metrics":
            if op.units_per_em is not None:
                family.units_per_em = op.units_per_em
            if op.source is not None:
                by_id(family.masters, op.source).vertical = op.metrics
            else:
                family.vertical = op.metrics
        case "set_font_info":
            if op.family_name is not None:
                family.name = op.family_name
            if op.units_per_em is not None:
                family.units_per_em = op.units_per_em
            family.face_info = family.face_info.model_copy(
                update=op.info.model_dump(exclude_unset=True)
            )
        case "set_anchor":
            target = _target_drawing(family, op.glyph, op.source)
            filtered = [
                a
                for a in target.anchors
                if a.id != op.anchor.id and a.name != op.anchor.name
            ]
            target.anchors = filtered if op.remove else [*filtered, op.anchor]
        case "build_accents":
            build_accents(family, op.characters, op.recipes)
        case "create_master":
            sources.create_master(family, op)
        case "remove_master":
            if op.source == "default":
                raise ValueError(
                    "Cannot remove the default master. Edit it directly or choose a non-default master ID."
                )
            master = by_id(family.masters, op.source)
            family.masters.remove(master)
        case "edit_source":
            sources.replace_drawing(family, op)
        case "import_svg":
            vector_io.import_art(family, op)
        case "set_start_point":
            path_tools.set_start_point(_target_drawing(family, op.glyph, op.source), op)
        case "reverse_contour":
            path_tools.reverse_contour(_target_drawing(family, op.glyph, op.source), op)
        case "reorder_contours":
            path_tools.reorder_contours(
                _target_drawing(family, op.glyph, op.source), op
            )
        case "convert_curves":
            path_tools.convert_curves(_target_drawing(family, op.glyph, op.source), op)
        case "knife_cut":
            path_tools.knife_cut(_target_drawing(family, op.glyph, op.source), op)
        case "offset_path":
            path_tools.offset_path(_target_drawing(family, op.glyph, op.source), op)
        case "round_corners":
            path_tools.round_corners(_target_drawing(family, op.glyph, op.source), op)
        case "set_component":
            target = _target_drawing(family, op.glyph, op.source)
            filtered_c = [c for c in target.components if c.id != op.component.id]
            target.components = filtered_c if op.remove else [*filtered_c, op.component]
        case "decompose_component":
            target = _target_drawing(family, op.glyph, op.source)
            if not decompose_components(family, target, op.component):
                raise NothingToDo("Glyph has no components to decompose.")
        case "set_glyph_info":
            _set_glyph_info(family, op)
        case "rename_glyph":
            _rename_glyph(family, op)
        case "recalculate_metrics":
            if not spacing.recalculate_metrics(family, op.glyphs):
                raise NothingToDo("Linked sidebearings are already up to date.")
        case "edit_layer":
            _edit_layer(family, op)
        case "set_guideline":
            if op.glyph is not None:
                target = _target_drawing(family, op.glyph, op.source)
                filtered_g = [
                    gl for gl in target.guidelines if gl.id != op.guideline.id
                ]
                target.guidelines = (
                    filtered_g if op.remove else [*filtered_g, op.guideline]
                )
            else:
                filtered_g = [
                    gl for gl in family.guidelines if gl.id != op.guideline.id
                ]
                family.guidelines = (
                    filtered_g if op.remove else [*filtered_g, op.guideline]
                )
        case "set_features":
            if op.features_fea is not None:
                family.features_fea = op.features_fea
            if op.languagesystems is not None:
                family.languagesystems = list(op.languagesystems)
            if op.build_calt_shuffler:
                auto_features.apply_calt_shuffler(family)
            validate_fea(family)
        case "set_proof_features":
            family.proof_features = op.features
        case "set_axes":
            family.axes = list(op.axes)
        case "set_instances":
            family.instances = list(op.instances)
        case "set_variation_rules":
            family.variation_rules = list(op.rules)
        case "fix_compatibility":
            res = masters.fix_compatibility(family, op.glyph)
            if not res["fixed_glyphs"]:
                raise NothingToDo("No compatible contour repairs could be applied.")
        case "generate_repertoire":
            if not generate_repertoire(
                family, preset=op.preset, characters=op.characters
            ):
                raise NothingToDo("All requested repertoire glyphs already exist.")
        case "set_color_palette":
            family.color_palettes = [list(pal) for pal in op.palettes]
        case "set_color_layers":
            by_id(family.glyphs, op.glyph).color_layers = list(op.layers)
        case _:
            raise ValueError(f"Unsupported edit: {op.op}")
    return {}


@dataclass(frozen=True)
class PreparedEdit:
    family: Family
    notes: list[str] = field(default_factory=list)
    reshaped: list[str] = field(default_factory=list)
    changed: bool = True
    _raw: str | None = None

    @cached_property
    def document(self) -> str:
        return self._raw if self._raw is not None else self.family.model_dump_json()


def prepare(family: Family) -> PreparedEdit:
    if not family.glyphs:
        raise ValueError(
            "This would leave the family with no glyphs. Add or keep at least one."
        )
    known = {g.id for g in family.glyphs}
    for m in family.masters:
        if m.sparse:
            m.drawings = {gid: d for gid, d in m.drawings.items() if gid in known}
        else:
            m.drawings = {
                g.id: m.drawings[g.id] if g.id in m.drawings else sources.capture(g)
                for g in family.glyphs
            }
    align_components(family)
    raw = family.model_dump_json()
    return PreparedEdit(Family.model_validate_json(raw), _raw=raw)


_OP_ADAPTER: TypeAdapter[Operation] = TypeAdapter(Operation)
_OP_MODELS: dict[str, type[BaseModel]] = {
    get_args(model.model_fields["op"].annotation)[0]: model
    for model in get_args(get_args(Operation)[0])
}
_RESHAPES = {"boolean", "import_svg", "knife_cut", "offset_path", "round_corners"}


def operations_reference() -> str:
    """Compact, always-current reference of all apply_edit operations and fields."""
    lines = [
        "# Fontcel `apply_edit` Operations",
        "",
        'Pass a list of dicts as `operations=[{"op": ...}, ...]`. '
        "Required fields have no `?`; optional fields end with `?`.",
        "",
    ]
    for op_name, model in _OP_MODELS.items():
        fields = []
        for fname, info in model.model_fields.items():
            if fname == "op":
                continue
            fields.append(fname if info.is_required() else f"{fname}?")
        lines.append(f"- `{op_name}`: {', '.join(fields)}")
    return "\n".join(lines)


def _culprit(
    start: str, ops: Sequence[Operation], message: str
) -> tuple[int, str] | None:
    """Find the operation after which the finished family became invalid."""
    family = Family.model_validate_json(start)
    found = None
    for index, op in enumerate(ops, start=1):
        try:
            apply(family, op)
        except NothingToDo:
            continue
        except ValueError:
            return found
        try:
            prepare(family.model_copy(deep=True))
        except ValueError as exc:
            if explain(exc) == message:
                found = found or (index, op.op)
                continue
        found = None
    return found


def apply_batch(
    family: Family,
    ops: Sequence[Operation | dict[str, Any]],
    *,
    start_doc: str | None = None,
) -> PreparedEdit:
    parsed: list[Operation] = []
    for index, raw in enumerate(ops, start=1):
        if isinstance(raw, dict):
            try:
                parsed.append(_OP_ADAPTER.validate_python(raw))
            except ValidationError as exc:
                op_name = raw.get("op")
                text = explain(exc) or str(exc)
                model = _OP_MODELS.get(op_name) if isinstance(op_name, str) else None
                if model is not None:
                    fields = ", ".join(
                        f if info.is_required() else f"{f}?"
                        for f, info in model.model_fields.items()
                        if f != "op"
                    )
                    hint = f" Fields for {op_name!r}: {fields}."
                else:
                    hint = (
                        " Call read_guide(topic='operations') for all valid op names."
                    )
                raise ValueError(
                    f"Operation {index} ({op_name!r}): {text}{hint} Nothing in this batch was saved."
                ) from exc
        else:
            parsed.append(raw)
    start = start_doc if start_doc is not None else family.model_dump_json()
    if start_doc is not None:
        # The store shares its parsed base across readers. Point and metrics
        # operations touch only their glyphs, but prepare() also aligns marks.
        # Keep the final full validation and the general path for master edits.
        local = [op for op in parsed if isinstance(op, (Metrics, SetPoint))]
        if not family.masters and len(local) == len(parsed):
            touched = {op.glyph for op in local}
            family = family.model_copy(
                update={
                    "glyphs": [
                        g.model_copy(deep=True)
                        if g.id in touched or any(c.attach_to for c in g.components)
                        else g
                        for g in family.glyphs
                    ]
                }
            )
        else:
            family = Family.model_validate_json(start_doc)
    gone: dict[tuple[str, str], tuple[int, str | None]] = {}
    notes: list[str] = []
    skipped = 0
    reshaped: list[str] = []
    for index, op in enumerate(parsed, start=1):
        glyph = getattr(op, "glyph", None)
        try:
            moved = apply(family, op)
        except NothingToDo as exc:
            skipped += 1
            notes.append(f"Operation {index} ({op.op}): {exc} Nothing to change.")
            continue
        except ValueError as exc:
            text = explain(exc) or str(exc)
            for old in (getattr(op, "contour", None), *getattr(op, "contours", ())):
                if isinstance(glyph, str) and (entry := gone.get((glyph, old or ""))):
                    when, target = entry
                    text += (
                        f" Operation {when} merged {old!r} into {target!r}."
                        if target
                        else f" Operation {when} removed {old!r}."
                    )
            raise ValueError(
                f"Operation {index} ({op.op}): {text} Nothing in this batch was saved."
            ) from exc
        if op.op == "create_master" and family.masters:
            created = family.masters[-1]
            if created.sparse:
                notes.append(
                    f"Sparse master {created.name!r} (id={created.id!r}, "
                    f"location={created.location}) created with no glyph overrides yet. "
                    f"Edit drawings via edit_source or font.master({created.id!r}) "
                    "before exporting a variable font."
                )
            else:
                notes.append(
                    f"Master {created.name!r} (id={created.id!r}, "
                    f"location={created.location}) was initialized as a copy of "
                    f"{family.face_info.style!r}. Edit its drawings via edit_source "
                    f"or run_glyph_script (font.master({created.id!r})) before variable "
                    "export so the axis produces real variation."
                )
        if isinstance(glyph, str):
            gone |= {(glyph, old): (index, new) for old, new in moved.items()}
            if op.op in _RESHAPES and glyph not in reshaped:
                reshaped.append(glyph)
    try:
        prepared = prepare(family)
    except ValueError as exc:
        text = explain(exc) or str(exc)
        replay = [
            _OP_ADAPTER.validate_python(raw)
            if isinstance(raw, dict)
            else raw.model_copy(deep=True)
            for raw in ops
        ]
        culprit = _culprit(start, replay, text)
        lead = f"Operation {culprit[0]} ({culprit[1]}): " if culprit else ""
        raise ValueError(f"{lead}{text} Nothing in this batch was saved.") from exc
    return PreparedEdit(
        prepared.family,
        notes=notes,
        reshaped=reshaped,
        changed=skipped < len(parsed),
        _raw=prepared._raw,
    )
