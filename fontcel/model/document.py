from __future__ import annotations

import difflib
import hashlib
import re
from collections.abc import Iterable, Sequence
from functools import lru_cache
from typing import Annotated, Any, Literal, Protocol, Self
from uuid import uuid4

from fontTools import agl
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

SCHEMA_VERSION = 2


def uid() -> str:
    return uuid4().hex


def _normalize_coord(v: int | float) -> int | float:
    if isinstance(v, bool):
        raise ValueError("Coordinate must be a number, not a boolean.")
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def readable_glyph_id(
    char: str = "", name: str | None = None, used: Iterable[str] = ()
) -> str:
    taken = set(used)
    if name and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        base = name
    elif char == " ":
        base = "space"
    elif char and char.isascii() and char.isalnum():
        base = char
    elif char:
        base = f"u{ord(char):04x}"
    else:
        return uid()
    if base not in taken:
        return base
    number = 2
    while f"{base}_{number}" in taken:
        number += 1
    return f"{base}_{number}"


def readable_master_id(name: str = "", used: Iterable[str] = ()) -> str:
    taken = {"default", *used}
    slug = re.sub(r"[^A-Za-z0-9]+", "_", name.strip().lower()).strip("_")[:56]
    base = slug or "master"
    if base not in taken:
        return base
    number = 2
    while f"{base}_{number}" in taken:
        number += 1
    return f"{base}_{number}"


@lru_cache(maxsize=1)
def schema_fingerprint() -> str:
    """Fast deterministic fingerprint of Family & nested model fields for worker drift detection."""
    models = (
        Point,
        Contour,
        Component,
        VerticalMetrics,
        Anchor,
        Guideline,
        GlyphLayer,
        ColorStop,
        ColorLayer,
        KernGroup,
        Glyph,
        SourceDrawing,
        ProofFeatures,
        AxisLabel,
        Axis,
        Master,
        NamedInstance,
        VariationRule,
        LocalizedName,
        FaceInfo,
        Family,
    )
    parts = [f"v{SCHEMA_VERSION}"]
    for m in models:
        for name, field in sorted(m.model_fields.items()):
            raw = f"{m.__name__}:{name}={field.annotation!r}|{field.metadata!r}"
            parts.append(re.sub(r" at 0x[0-9a-fA-F]+", "", raw))
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Coord = Annotated[
    int | float,
    Field(ge=-32768, le=32768),
    AfterValidator(_normalize_coord),
]
Unit = Coord
Width = Annotated[
    int | float,
    Field(ge=0, le=32768),
    AfterValidator(_normalize_coord),
]
Name = Annotated[str, Field(min_length=1, max_length=80)]
GlyphName = Annotated[
    str, Field(min_length=1, max_length=63, pattern=r"^[A-Za-z_.][A-Za-z0-9_.-]*$")
]
AxisTag = Annotated[str, Field(min_length=4, max_length=4, pattern=r"^[A-Za-z0-9]{4}$")]
GlyphCategory = Literal["auto", "base", "ligature", "mark", "component"]
GlyphStatus = Literal["draft", "review", "approved"]
Side = Literal["left", "right"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class StoredModel(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)


class Point(Model):
    id: Id = Field(default_factory=uid)
    x: Coord
    y: Coord
    smooth: bool = False
    incoming: tuple[Coord, Coord] | None = None
    outgoing: tuple[Coord, Coord] | None = None
    offcurves: list[tuple[Coord, Coord]] | None = None


class Contour(Model):
    id: Id = Field(default_factory=uid)
    role: Literal["outline", "counter"] = "outline"
    points: list[Point] = Field(min_length=1, max_length=16384)
    open: bool = False
    curve_type: Literal["cubic", "quadratic"] = "cubic"

    @model_validator(mode="after")
    def check_min_points(self) -> Self:
        if not self.open and len(self.points) < 2:
            raise ValueError("A closed contour needs at least 2 points.")
        return self


class Component(Model):
    attach_to: Id | None = None
    anchor: Name | None = None
    id: Id = Field(default_factory=uid)
    source: Id
    x: Coord = 0
    y: Coord = 0
    xx: float = 1.0
    xy: float = 0.0
    yx: float = 0.0
    yy: float = 1.0

    @property
    def transform_matrix(self) -> tuple[float, float, float, float, float, float]:
        return (self.xx, self.xy, self.yx, self.yy, float(self.x), float(self.y))

    @property
    def is_translated_only(self) -> bool:
        return (self.xx, self.xy, self.yx, self.yy) == (1.0, 0.0, 0.0, 1.0)


class VerticalMetrics(Model):
    ascender: int = Field(default=800, gt=0, le=32768)
    cap_height: int = Field(default=700, gt=0, le=32768)
    x_height: int = Field(default=500, gt=0, le=32768)
    descender: int = Field(default=-200, lt=0, ge=-32768)

    @model_validator(mode="after")
    def order(self) -> Self:
        if not self.x_height <= self.cap_height <= self.ascender:
            raise ValueError("Use x-height ≤ cap height ≤ ascender.")
        return self


class Anchor(Model):
    id: Id = Field(default_factory=uid)
    name: GlyphName
    x: Coord
    y: Coord


class Guideline(Model):
    id: Id = Field(default_factory=uid)
    name: str = Field(default="", max_length=80)
    x: Coord = 0
    y: Coord = 0
    angle: float = Field(default=0.0, ge=-360.0, le=360.0)
    color: str | None = Field(default=None, max_length=40)
    locked: bool = False


class GlyphLayer(Model):
    name: Name
    contours: list[Contour] = Field(default_factory=list, max_length=4096)
    components: list[Component] = Field(default_factory=list, max_length=512)
    anchors: list[Anchor] = Field(default_factory=list, max_length=512)
    guidelines: list[Guideline] = Field(default_factory=list, max_length=64)
    visible: bool = True


class ColorStop(Model):
    offset: float = Field(ge=0.0, le=1.0)
    palette_index: int = Field(ge=0, le=65535)
    alpha: float = Field(default=1.0, ge=0.0, le=1.0)


class ColorLayer(Model):
    glyph: Id
    paint: Literal["solid", "linear_gradient", "radial_gradient"] = "solid"
    palette_index: int = Field(default=0, ge=0, le=65535)
    alpha: float = Field(default=1.0, ge=0.0, le=1.0)
    stops: list[ColorStop] = Field(default_factory=list, max_length=32)
    x0: Coord = 0
    y0: Coord = 0
    x1: Coord = 0
    y1: Coord = 700
    x2: Coord | None = None
    y2: Coord | None = None
    r0: float = Field(default=0.0, ge=0.0)
    r1: float = Field(default=500.0, ge=0.0)
    extend: Literal["pad", "repeat", "reflect"] = "pad"


class KernGroup(Model):
    name: Id
    side: Literal["left", "right"]
    members: list[Id] = Field(min_length=1, max_length=4096)


class RulerLine(Model):
    start: tuple[Coord, Coord]
    end: tuple[Coord, Coord]

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if self.start == self.end:
            raise ValueError("Choose two different ruler endpoints.")
        return self


class Glyph(StoredModel):
    name: GlyphName | None = None
    production_name: GlyphName | None = None
    anchors: list[Anchor] = Field(default_factory=list, max_length=512)
    components: list[Component] = Field(default_factory=list, max_length=512)
    id: Id = Field(default_factory=uid)
    char: str = Field(default="", max_length=1)
    unicodes: list[Annotated[int, Field(ge=0, le=0x10FFFF)]] = Field(
        default_factory=list, max_length=32
    )
    advance: Width = 600
    vertical_advance: Width | None = None
    vertical_origin: Coord | None = None
    contours: list[Contour] = Field(default_factory=list, max_length=4096)
    category: GlyphCategory = "auto"
    export: bool = True
    note: str = Field(default="", max_length=4000)
    mark_color: str | None = Field(default=None, max_length=40)
    status: GlyphStatus | None = None
    left_metric_key: str | None = Field(default=None, max_length=64)
    right_metric_key: str | None = Field(default=None, max_length=64)
    width_metric_key: str | None = Field(default=None, max_length=64)
    layers: list[GlyphLayer] = Field(default_factory=list, max_length=32)
    guidelines: list[Guideline] = Field(default_factory=list, max_length=64)
    color_layers: list[ColorLayer] = Field(default_factory=list, max_length=64)
    lib: dict[str, Any] = Field(default_factory=dict)

    @field_validator("char")
    @classmethod
    def printable(cls, v: str) -> str:
        if v and (not v.isprintable() or 0xD800 <= ord(v) <= 0xDFFF):
            raise ValueError("Choose a printable Unicode character.")
        return v

    @model_validator(mode="after")
    def sync_unicodes(self) -> Self:
        if self.unicodes:
            cleaned: list[int] = []
            for cp in self.unicodes:
                if 0xD800 <= cp <= 0xDFFF:
                    raise ValueError(f"Surrogate code point U+{cp:04X} is invalid.")
                if cp not in cleaned:
                    cleaned.append(cp)
            if self.char:
                primary = ord(self.char)
                if primary not in cleaned:
                    cleaned.insert(0, primary)
            else:
                first = chr(cleaned[0])
                if first.isprintable():
                    self.char = first
            self.unicodes = cleaned
        return self


def all_unicodes(g: Glyph) -> list[int]:
    """Return every Unicode code point mapped to a glyph, primary first."""
    codes: list[int] = []
    if g.char:
        codes.append(ord(g.char))
    for cp in g.unicodes:
        if cp not in codes:
            codes.append(cp)
    return codes


class SourceDrawing(Model):
    contours: list[Contour] = Field(default_factory=list, max_length=4096)
    advance: Width = 600
    vertical_advance: Width | None = None
    vertical_origin: Coord | None = None
    components: list[Component] = Field(default_factory=list, max_length=512)
    anchors: list[Anchor] = Field(default_factory=list, max_length=512)
    guidelines: list[Guideline] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def unique_members(self) -> Self:
        ids = [c.id for c in self.components] + [a.id for a in self.anchors]
        for c in self.contours:
            ids.extend([c.id, *(p.id for p in c.points)])
        if len(ids) != len(set(ids)) or len({a.name for a in self.anchors}) != len(
            self.anchors
        ):
            raise ValueError("A source drawing needs distinct IDs and anchor names.")
        return self


_FEATURE_TAG = re.compile(r"[A-Za-z][A-Za-z0-9]{3}")


class ProofFeatures(Model):
    kern: bool = True
    liga: bool = True
    mark: bool = True
    mkmk: bool = True
    extra: dict[str, bool] = Field(default_factory=dict)
    direction: Literal["auto", "ltr", "rtl", "ttb"] = "auto"
    language: str = Field(default="", max_length=16)

    @model_validator(mode="before")
    @classmethod
    def accept_any_tag(cls, data: Any) -> Any:
        """Read `{"frac": true}` as `{"extra": {"frac": true}}`."""
        if not isinstance(data, dict):
            return data
        loose = {
            key: value
            for key, value in data.items()
            if key not in cls.model_fields
            and isinstance(key, str)
            and _FEATURE_TAG.fullmatch(key)
        }
        if not loose:
            return data
        rest = {key: value for key, value in data.items() if key not in loose}
        return {**rest, "extra": {**rest.get("extra", {}), **loose}}

    def to_harfbuzz(self) -> dict[str, bool]:
        return {
            "kern": self.kern,
            "liga": self.liga,
            "mark": self.mark,
            "mkmk": self.mkmk,
            **self.extra,
        }


class AxisLabel(Model):
    name: Name
    value: float
    linked_value: float | None = None
    min_value: float | None = None
    max_value: float | None = None
    elidable: bool = False
    older_sibling_font_attribute: bool = False


class Axis(Model):
    tag: AxisTag
    name: Name
    minimum: float
    default: float
    maximum: float
    hidden: bool = False
    map: list[tuple[float, float]] = Field(default_factory=list, max_length=64)
    labels: list[AxisLabel] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if not self.minimum <= self.default <= self.maximum:
            raise ValueError(f"Axis {self.tag!r} needs minimum <= default <= maximum.")
        return self


class NamedInstance(Model):
    id: Id = Field(default_factory=uid)
    name: Name
    style: str = Field(default="", max_length=80)
    location: dict[str, float] = Field(default_factory=dict)
    postscript_name: str = Field(
        default="", max_length=63, pattern=r"^[A-Za-z0-9_.-]*$"
    )
    weight_class: int | None = Field(default=None, ge=1, le=1000)
    width_class: int | None = Field(default=None, ge=1, le=9)
    italic_angle: float | None = Field(default=None, ge=-90, le=90)


class VariationRule(Model):
    name: Name = "rule"
    condition_sets: list[dict[str, tuple[float | None, float | None]]] = Field(
        min_length=1, max_length=32
    )
    substitutions: dict[Id, Id] = Field(min_length=1, max_length=256)
    processing: Literal["first", "last"] = "last"


class Master(Model):
    id: Id = Field(default_factory=uid)
    name: Name
    weight: int = Field(default=400, ge=1, le=1000)
    location: dict[str, float] = Field(default_factory=dict)
    drawings: dict[Id, SourceDrawing] = Field(default_factory=dict, max_length=65535)
    sparse: bool = False
    vertical: VerticalMetrics | None = None
    kerning: dict[str, Coord] | None = None
    italic_angle: float | None = Field(default=None, ge=-90, le=90)
    layer_name: str | None = Field(default=None, max_length=80)

    @model_validator(mode="after")
    def sync_location(self) -> Self:
        if not self.location:
            self.location = {"wght": float(self.weight)}
        elif "wght" in self.location and "weight" not in self.model_fields_set:
            self.weight = max(1, min(1000, round(self.location["wght"])))
        return self


class Stroke(Model):
    glyph: Id
    id: Id = Field(default_factory=uid)
    points: list[Point] = Field(min_length=2, max_length=4096)
    width: int = Field(default=80, ge=1, le=4000)
    contrast_width: int | None = Field(default=None, ge=1, le=4000)
    angle: float = Field(default=0, ge=-90, le=90)
    widths: list[Annotated[int, Field(ge=1, le=4000)]] | None = None
    cap: Literal["round", "butt", "square"] = "round"
    join: Literal["round", "miter", "bevel"] = "round"

    @model_validator(mode="after")
    def check_widths(self) -> Self:
        if self.widths is not None and len(self.widths) != len(self.points):
            raise ValueError(
                "Stroke widths must match the number of centerline points."
            )
        return self


class LocalizedName(Model):
    name_id: int = Field(ge=0, le=32767)
    language_id: int = Field(default=0x0409, ge=0, le=0xFFFF)
    string: str = Field(max_length=8192)


class FaceInfo(StoredModel):
    style: Name = "Regular"
    version: str = Field(default="1.000", pattern=r"^[0-9]{1,5}\.[0-9]{3}$")
    postscript_name: str = Field(
        default="", max_length=63, pattern=r"^[A-Za-z0-9_.-]*$"
    )
    designer: str = Field(default="", max_length=255)
    manufacturer: str = Field(default="", max_length=255)
    copyright: str = Field(default="", max_length=8192)
    license_text: str = Field(default="", max_length=32768)
    weight_class: int = Field(default=400, ge=1, le=1000)
    width_class: int = Field(default=5, ge=1, le=9)
    italic_angle: float = Field(default=0, ge=-90, le=90)
    is_oblique: bool = False
    is_monospace: bool = False
    line_gap: int = Field(default=0, ge=0, le=8000)
    vendor_id: str = Field(default="FNCL", min_length=1, max_length=4)
    fs_type: int = Field(default=0, ge=0, le=0xFFFF)
    style_map_family: str = Field(default="", max_length=80)
    style_map_style: Literal["", "regular", "italic", "bold", "bold italic"] = ""
    wws_family: str = Field(default="", max_length=80)
    wws_style: str = Field(default="", max_length=80)
    trademark: str = Field(default="", max_length=512)
    designer_url: str = Field(default="", max_length=512)
    manufacturer_url: str = Field(default="", max_length=512)
    license_url: str = Field(default="", max_length=512)
    description: str = Field(default="", max_length=4096)
    sample_text: str = Field(default="", max_length=512)
    panose: list[Annotated[int, Field(ge=0, le=255)]] | None = Field(
        default=None, min_length=10, max_length=10
    )
    underline_position: int | None = Field(default=None, ge=-16000, le=16000)
    underline_thickness: int | None = Field(default=None, ge=1, le=8000)
    strikeout_position: int | None = Field(default=None, ge=-16000, le=16000)
    strikeout_size: int | None = Field(default=None, ge=1, le=8000)
    subscript_x_size: int | None = Field(default=None, ge=0, le=16000)
    subscript_y_size: int | None = Field(default=None, ge=0, le=16000)
    subscript_x_offset: int | None = Field(default=None, ge=-16000, le=16000)
    subscript_y_offset: int | None = Field(default=None, ge=-16000, le=16000)
    superscript_x_size: int | None = Field(default=None, ge=0, le=16000)
    superscript_y_size: int | None = Field(default=None, ge=0, le=16000)
    superscript_x_offset: int | None = Field(default=None, ge=-16000, le=16000)
    superscript_y_offset: int | None = Field(default=None, ge=-16000, le=16000)
    hhea_ascender: int | None = Field(default=None, ge=-16000, le=32768)
    hhea_descender: int | None = Field(default=None, ge=-32768, le=16000)
    hhea_line_gap: int | None = Field(default=None, ge=0, le=8000)
    typo_ascender: int | None = Field(default=None, ge=-16000, le=32768)
    typo_descender: int | None = Field(default=None, ge=-32768, le=16000)
    typo_line_gap: int | None = Field(default=None, ge=0, le=8000)
    win_ascent: int | None = Field(default=None, ge=0, le=32768)
    win_descent: int | None = Field(default=None, ge=0, le=32768)
    use_typo_metrics: bool = True
    blue_values: list[int] = Field(default_factory=list, max_length=14)
    other_blues: list[int] = Field(default_factory=list, max_length=10)
    std_hw: int | None = Field(default=None, ge=1, le=8000)
    std_vw: int | None = Field(default=None, ge=1, le=8000)
    stem_snap_h: list[int] = Field(default_factory=list, max_length=12)
    stem_snap_v: list[int] = Field(default_factory=list, max_length=12)
    localized_names: list[LocalizedName] = Field(default_factory=list, max_length=64)
    emit_legacy_kern: bool = False
    remove_overlap_on_export: bool = True

    @field_validator("version")
    @classmethod
    def representable_revision(cls, value: str) -> str:
        if int(value.split(".")[0]) > 32767:
            raise ValueError(
                "Font version must fit the OpenType head revision (maximum 32767.999)."
            )
        return value


def _repeated(values: Iterable[str]) -> str | None:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            return value
        seen.add(value)
    return None


def check_member_ids(g: Glyph) -> None:
    """IDs inside a glyph only have to be unique within that glyph."""
    owners: dict[str, str] = {}
    members = [(a.id, f"anchor {a.name!r}") for a in g.anchors]
    members += [(c.id, "a component") for c in g.components]
    for c in g.contours:
        members.append((c.id, "a contour"))
        members += [(p.id, f"a point in contour {c.id!r}") for p in c.points]
    for member, owner in members:
        if member in owners:
            raise ValueError(
                f"Glyph {g.id!r} uses the ID {member!r} twice: for {owners[member]} "
                f"and for {owner}. Rename one, or omit the ID to get a new one."
            )
        owners[member] = owner
    if name := _repeated(a.name for a in g.anchors):
        raise ValueError(f"Glyph {g.id!r} has two anchors named {name!r}.")


def default_location(family: Family) -> dict[str, float]:
    """Return the variation location of the default (foreground) master."""
    if family.axes:
        return {a.tag: float(a.default) for a in family.axes}
    return {"wght": 400.0}


def effective_axes(family: Family) -> list[Axis]:
    """Return explicit axes, or synthesize the implicit Weight axis from masters."""
    if family.axes:
        return list(family.axes)
    if not family.masters:
        return []
    weights = [
        400.0,
        *(float(m.location.get("wght", m.weight)) for m in family.masters),
    ]
    return [
        Axis(
            tag="wght",
            name="Weight",
            minimum=min(weights),
            default=400.0,
            maximum=max(weights),
        )
    ]


class Family(StoredModel):
    schema_version: int = Field(default=SCHEMA_VERSION, ge=1, le=99)
    name: Name
    units_per_em: int = Field(default=1000, ge=16, le=16384)
    face_info: FaceInfo = Field(default_factory=FaceInfo)
    vertical: VerticalMetrics = Field(default_factory=VerticalMetrics)
    glyphs: list[Glyph] = Field(min_length=1, max_length=65535)
    axes: list[Axis] = Field(default_factory=list, max_length=16)
    masters: list[Master] = Field(default_factory=list, max_length=64)
    instances: list[NamedInstance] = Field(default_factory=list, max_length=128)
    variation_rules: list[VariationRule] = Field(default_factory=list, max_length=64)
    kern_groups: list[KernGroup] = Field(default_factory=list, max_length=4096)
    kerning: dict[str, Coord] = Field(default_factory=dict)
    ligatures: dict[str, Id] = Field(default_factory=dict, max_length=8192)
    features_fea: str = Field(default="", max_length=500000)
    languagesystems: list[tuple[str, str]] = Field(default_factory=list, max_length=128)
    guidelines: list[Guideline] = Field(default_factory=list, max_length=128)
    groups: dict[str, list[Id]] = Field(default_factory=dict)
    color_palettes: list[list[str]] = Field(default_factory=list, max_length=32)
    repertoire: list[str] = Field(default_factory=list, max_length=65535)
    proof_features: ProofFeatures = Field(default_factory=ProofFeatures)
    preview: str = Field(default="Hamburgefontsiv anona", max_length=1000)
    lib: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_family(self) -> Self:
        known = {g.id for g in self.glyphs}
        if len(known) != len(self.glyphs):
            twice = _repeated(g.id for g in self.glyphs)
            raise ValueError(
                f"Two glyphs share the ID {twice!r}. Glyph IDs are unique."
            )
        for g in self.glyphs:
            check_member_ids(g)
            if not g.char and not g.name and not g.unicodes:
                raise ValueError(
                    f"Glyph {g.id!r} has no character and no name. Set glyph.char "
                    "(such as 'K'), or glyph.name (such as 'K.alt') when it has no "
                    "Unicode character."
                )
        owners: dict[int, str] = {}
        for g in self.glyphs:
            for cp in all_unicodes(g):
                if cp in owners:
                    ch = chr(cp) if chr(cp).isprintable() else f"U+{cp:04X}"
                    raise ValueError(
                        f"The character {ch!r} already belongs to glyph "
                        f"{owners[cp]!r}, so glyph {g.id!r} cannot use it too. "
                        f"Edit {owners[cp]!r} instead, or leave char empty and set a name."
                    )
                owners[cp] = g.id
        if any(c.source not in known for g in self.glyphs for c in g.components):
            raise ValueError("Component source must refer to a glyph in this family.")
        if any(cl.glyph not in known for g in self.glyphs for cl in g.color_layers):
            raise ValueError("Color layer glyph must refer to a glyph in this family.")
        if self.axes:
            axis_tags = [a.tag for a in self.axes]
            if len(axis_tags) != len(set(axis_tags)):
                raise ValueError("Axis tags must be unique.")
        if self.masters:
            if not self.axes and all(
                set(m.location) == {"wght"} and not m.layer_name for m in self.masters
            ):
                if (
                    len({400, *(m.weight for m in self.masters)})
                    != len(self.masters) + 1
                    or len({"Regular", *(m.name for m in self.masters)})
                    != len(self.masters) + 1
                ):
                    raise ValueError(
                        "Master names and weights must be distinct from Regular at 400."
                    )
            else:
                def_loc = default_location(self)
                seen_locs: set[tuple[tuple[tuple[str, float], ...], str | None]] = {
                    (tuple(sorted(def_loc.items())), None)
                }
                seen_names = {self.face_info.style}
                for m in self.masters:
                    full_loc = {**def_loc, **m.location}
                    m.location = full_loc
                    key = (tuple(sorted(full_loc.items())), m.layer_name)
                    if key in seen_locs:
                        raise ValueError(
                            f"Master {m.name!r} duplicates an existing master location."
                        )
                    seen_locs.add(key)
                    if m.name in seen_names:
                        raise ValueError(f"Duplicate master name {m.name!r}.")
                    seen_names.add(m.name)
            for m in self.masters:
                invalid_drawings = (
                    not set(m.drawings) <= known
                    if m.sparse
                    else set(m.drawings) != known
                )
                if invalid_drawings or any(
                    c.source not in known
                    for d in m.drawings.values()
                    for c in d.components
                ):
                    raise ValueError("Each master must cover the family glyph set.")
        names = [glyph_name(g) for g in self.glyphs]
        if len(set(names)) != len(names):
            raise ValueError("Glyph names must be unique.")
        if any(
            (n == "space" and 0x20 not in all_unicodes(g))
            or (n == ".notdef" and bool(all_unicodes(g)))
            for n, g in zip(names, self.glyphs, strict=True)
        ):
            raise ValueError("space must encode ' ' and .notdef must be unencoded.")
        groups = {(grp.side, grp.name): grp for grp in self.kern_groups}
        if len(groups) != len(self.kern_groups):
            raise ValueError("Duplicate kerning group.")
        occupied = set()
        for grp in self.kern_groups:
            for member in grp.members:
                if member not in known or (grp.side, member) in occupied:
                    raise ValueError("Each glyph can belong to one group per side.")
                occupied.add((grp.side, member))
        by_char = {g.char: g.id for g in self.glyphs if g.char}

        def _validate_kerning(kern_map: dict[str, Coord]) -> None:
            for key in kern_map:
                parts = key.split("/")
                if len(parts) != 2:
                    raise ValueError(f"Invalid kerning rule key {key!r}.")
                if parts[0] in known and parts[1] in known:
                    continue
                for side, term in zip(("left", "right"), parts, strict=True):
                    if term not in known and not (
                        term.startswith("@") and (side, term[1:]) in groups
                    ):
                        hint = (
                            f" Did you mean glyph ID {by_char[term]!r} for {term!r}?"
                            if term in by_char
                            else ""
                        )
                        raise ValueError(
                            f"Unknown {side} kerning glyph or group {term!r} in rule {key!r}.{hint}"
                        )

        _validate_kerning(self.kerning)
        for m in self.masters:
            if m.kerning:
                _validate_kerning(m.kerning)
        for key, target in self.ligatures.items():
            sources = key.split("/")
            if (
                not 2 <= len(sources) <= 8
                or target not in known
                or set(sources) - known
            ):
                raise ValueError(
                    "A ligature needs 2-8 source glyphs and a target in this family."
                )
        for rule in self.variation_rules:
            for src, dst in rule.substitutions.items():
                if src not in known or dst not in known:
                    raise ValueError(
                        f"Variation rule {rule.name!r} refers to an unknown glyph."
                    )
        return self


def agl_glyph_name(codepoint: int) -> str:
    """Resolve an Adobe Glyph List (AGLFN) name, falling back to uniXXXX/uXXXXX."""
    name = agl.UV2AGL.get(codepoint)
    if name:
        return name
    return f"uni{codepoint:04X}" if codepoint <= 0xFFFF else f"u{codepoint:04X}"


def glyph_name(g: Glyph) -> str:
    if g.name:
        return g.name
    codes = all_unicodes(g)
    if not codes:
        return g.id
    return agl_glyph_name(codes[0])


def production_glyph_name(g: Glyph) -> str:
    """Return the final production PostScript/AGLFN name for binary export."""
    if g.production_name:
        return g.production_name
    if g.name:
        return g.name
    codes = all_unicodes(g)
    if codes:
        return agl_glyph_name(codes[0])
    return g.id


class Identified(Protocol):
    @property
    def id(self) -> str: ...


def by_id[IdentifiedT: Identified](
    items: Iterable[IdentifiedT], id: str
) -> IdentifiedT:
    items = list(items)
    for item in items:
        if item.id == id:
            return item
    raise ValueError(_unknown_id(items, id))


def _unknown_id(items: Sequence[Identified], id: str) -> str:
    if not items:
        return f"Unknown ID {id!r}: there is nothing here to choose from yet."
    kind = type(items[0]).__name__.lower()
    labels = {
        item.id: f"{item.id} ({detail})"
        if (detail := getattr(item, "char", "") or getattr(item, "role", ""))
        else item.id
        for item in items
    }
    same_char = [i.id for i in items if getattr(i, "char", "") == id]
    near = same_char or difflib.get_close_matches(id, labels, n=3, cutoff=0.6)
    shown = list(dict.fromkeys([*near, *labels]))[:12]
    more = f" and {len(labels) - len(shown)} more" if len(labels) > len(shown) else ""
    hint = f" Did you mean {near[0]!r}?" if near else ""
    return (
        f"Unknown {kind} ID {id!r}.{hint} "
        f"Available: {', '.join(labels[i] for i in shown)}{more}."
    )
