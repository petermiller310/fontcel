from __future__ import annotations

from .model import (
    CreateMaster,
    EditSource,
    Family,
    Glyph,
    Master,
    SourceDrawing,
    by_id,
    default_location,
    readable_master_id,
)


def capture(g: Glyph | SourceDrawing) -> SourceDrawing:
    return SourceDrawing(
        contours=[c.model_copy(deep=True) for c in g.contours],
        advance=g.advance,
        vertical_advance=g.vertical_advance,
        vertical_origin=g.vertical_origin,
        components=[c.model_copy(deep=True) for c in g.components],
        anchors=[a.model_copy(deep=True) for a in g.anchors],
        guidelines=[gl.model_copy(deep=True) for gl in g.guidelines],
    )


def assign(target: Glyph | SourceDrawing, drawing: SourceDrawing) -> None:
    target.contours = [c.model_copy(deep=True) for c in drawing.contours]
    target.advance = drawing.advance
    target.vertical_advance = drawing.vertical_advance
    target.vertical_origin = drawing.vertical_origin
    target.components = [c.model_copy(deep=True) for c in drawing.components]
    target.anchors = [a.model_copy(deep=True) for a in drawing.anchors]
    target.guidelines = [gl.model_copy(deep=True) for gl in drawing.guidelines]


def get(family: Family, glyph_id: str, source: str) -> SourceDrawing:
    base = by_id(family.glyphs, glyph_id)
    master = by_id(family.masters, source)
    if glyph_id not in master.drawings:
        if master.sparse:
            master.drawings[glyph_id] = capture(base)
        else:
            raise ValueError(f"Glyph {glyph_id!r} missing in master {source!r}.")
    return master.drawings[glyph_id]


def create_master(f: Family, op: CreateMaster) -> None:
    if op.id == "default":
        raise ValueError(
            "Master ID 'default' is reserved for the default master. Choose another ID."
        )
    mid = (
        op.id
        if "id" in op.model_fields_set
        else readable_master_id(op.name, used=(m.id for m in f.masters))
    )
    loc = (
        {**default_location(f), **op.location}
        if op.location
        else {**default_location(f), "wght": float(op.weight)}
    )
    weight = max(1, min(1000, round(loc.get("wght", op.weight))))
    f.masters.append(
        Master(
            id=mid,
            name=op.name,
            weight=weight,
            location=loc,
            drawings={} if op.sparse else {g.id: capture(g) for g in f.glyphs},
            sparse=op.sparse,
            layer_name=op.layer_name,
        )
    )


def cover_glyphs(family: Family) -> None:
    """Give every full master each glyph of the family, copying Regular where new."""
    known = {g.id for g in family.glyphs}
    for m in family.masters:
        if m.sparse:
            m.drawings = {gid: d for gid, d in m.drawings.items() if gid in known}
        else:
            m.drawings = {
                g.id: m.drawings[g.id] if g.id in m.drawings else capture(g)
                for g in family.glyphs
            }


def align_to_base(base: Glyph, drawing: SourceDrawing) -> SourceDrawing:
    """Reuse Regular contour and point IDs when a master drawing has matching topology."""
    aligned = drawing.model_copy(deep=True)
    if len(aligned.contours) == len(base.contours) and all(
        c.role == b.role
        and c.open == b.open
        and c.curve_type == b.curve_type
        and len(c.points) == len(b.points)
        for c, b in zip(aligned.contours, base.contours, strict=True)
    ):
        for c, b in zip(aligned.contours, base.contours, strict=True):
            c.id = b.id
            for p, q in zip(c.points, b.points, strict=True):
                p.id = q.id
    if len(aligned.components) == len(base.components) and all(
        c.source == b.source and c.anchor == b.anchor
        for c, b in zip(aligned.components, base.components, strict=True)
    ):
        id_map = {
            c.id: b.id for c, b in zip(aligned.components, base.components, strict=True)
        }
        for c, b in zip(aligned.components, base.components, strict=True):
            c.id = b.id
            if c.attach_to is not None:
                c.attach_to = id_map.get(c.attach_to, b.attach_to)
    return SourceDrawing.model_validate(aligned.model_dump())


def replace_drawing(f: Family, op: EditSource) -> None:
    base = by_id(f.glyphs, op.glyph)
    by_id(f.masters, op.source).drawings[base.id] = align_to_base(base, op.drawing)
