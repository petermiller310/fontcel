from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from .document import (
    Anchor,
    Axis,
    ColorLayer,
    Component,
    Coord,
    FaceInfo,
    Glyph,
    GlyphCategory,
    GlyphLayer,
    GlyphName,
    GlyphStatus,
    Guideline,
    Id,
    KernGroup,
    Model,
    Name,
    NamedInstance,
    Point,
    ProofFeatures,
    SourceDrawing,
    Unit,
    VariationRule,
    VerticalMetrics,
    Width,
    uid,
)

RecipeText = Annotated[str, Field(min_length=1, max_length=256)]


class PutGlyph(Model):
    op: Literal["put_glyph"]
    glyph: Glyph


class RemoveGlyph(Model):
    op: Literal["remove_glyph"]
    glyph: Id


class RemoveContour(Model):
    op: Literal["remove_contour"]
    glyph: Id
    contour: Id
    source: Id | None = None


class RemovePoint(Model):
    op: Literal["remove_point"]
    glyph: Id
    contour: Id
    point: Id
    source: Id | None = None


class SetPoint(Model):
    op: Literal["set_point"]
    glyph: Id
    contour: Id
    point: Point
    source: Id | None = None


class Metrics(Model):
    op: Literal["metrics"]
    glyph: Id
    source: Id | None = None
    char: str | None = None
    unicodes: list[Annotated[int, Field(ge=0, le=0x10FFFF)]] | None = None
    advance: Width | None = None
    advance_delta: Unit | None = None
    left: Unit | None = None
    right: Unit | None = None
    vertical_advance: Width | None = None
    vertical_origin: Coord | None = None

    @model_validator(mode="after")
    def check_advance(self) -> Self:
        if self.advance is not None and self.advance_delta is not None:
            raise ValueError("Choose an absolute advance or a delta.")
        if self.source is not None and (
            self.char is not None or self.unicodes is not None
        ):
            raise ValueError(
                "Change char/unicodes on the default glyph, not on a master source."
            )
        return self


class KernGroupEdit(KernGroup):
    op: Literal["kern_group"]
    members: list[Id] = Field(default_factory=list, max_length=4096)


class KernRule(Model):
    op: Literal["kern_rule"]
    left: str
    right: str
    value: Unit | None = None
    source: Id | None = None


class Ligature(Model):
    op: Literal["ligature"]
    sources: list[Id] = Field(min_length=2, max_length=8)
    target: Id | None = None


class Specimen(Model):
    op: Literal["specimen"]
    text: str = Field(max_length=1000)


class ShapeGeometry(Model):
    glyph: Id
    source: Id | None = None
    contour_id: Id = Field(default_factory=uid)
    counter_id: Id = Field(default_factory=uid)
    shape: Literal["rectangle", "ellipse", "superellipse", "ring"]
    role: Literal["outline", "counter"] = "outline"
    x: Unit
    y: Unit
    width: int | float = Field(gt=0, le=32768)
    height: int | float = Field(gt=0, le=32768)
    tension: float = Field(default=0.65, ge=0.5, le=0.95)
    stem_x: int | float | None = Field(default=None, ge=1, le=16000)
    stem_y: int | float | None = Field(default=None, ge=1, le=16000)


class AddShape(ShapeGeometry):
    op: Literal["add_shape"]


class Transform(Model):
    op: Literal["transform"]
    glyph: Id
    source: Id | None = None
    contour: Id | None = None
    points: list[Id] | None = Field(default=None, min_length=1, max_length=16384)
    dx: Unit = 0
    dy: Unit = 0
    scale_x: float = Field(default=1, ge=-32, le=32)
    scale_y: float = Field(default=1, ge=-32, le=32)
    slant_degrees: float = Field(default=0, ge=-85, le=85)
    degrees: float = Field(default=0, ge=-3600, le=3600)
    origin: tuple[Unit, Unit] | None = None
    include_anchors: bool = False
    round_coords: bool = True


class SlantFamily(Model):
    op: Literal["slant_family"]
    degrees: float = Field(ge=-85, le=85)
    reinsert_extrema: bool = False
    optical_compensation: float = Field(default=0.0, ge=0.0, le=1.0)


class BooleanOp(Model):
    op: Literal["boolean"]
    glyph: Id
    source: Id | None = None
    action: Literal["remove_overlap", "union", "subtract", "intersect", "xor"]
    contours: list[Id] = Field(default_factory=list, max_length=4096)


class CleanOutline(Model):
    op: Literal["clean_outline"]
    glyph: Id
    source: Id | None = None
    contour: Id | None = None
    extrema: bool = True
    degenerates: bool = True


class HarmonizeContour(Model):
    op: Literal["harmonize_contour"]
    glyph: Id
    source: Id | None = None
    contour: Id | None = None
    max_angle: float = Field(default=25.0, gt=0, le=90)
    mode: Literal["align", "balance", "curvature"] = "align"


class SimplifyOutline(Model):
    op: Literal["simplify_outline"]
    glyph: Id
    source: Id | None = None
    contour: Id | None = None
    tolerance: float = Field(default=1.5, gt=0, le=20)
    corner_angle: float = Field(default=38.0, ge=5, le=175)
    extrema: bool = True


class AutoSpace(Model):
    op: Literal["auto_space"]
    source: Id | None = None
    glyphs: list[Id] | None = Field(default=None, min_length=1, max_length=65535)
    mode: Literal["monospace", "proportional"] = "proportional"
    advance: Width = 600
    straight_bearing: Unit = 65
    round_bearing: Unit = 45
    open_bearing: Unit = 30


class SetVertical(Model):
    op: Literal["vertical_metrics"]
    metrics: VerticalMetrics
    source: Id | None = None
    units_per_em: int | None = Field(default=None, ge=16, le=16384)


class SetFontInfo(Model):
    op: Literal["set_font_info"]
    family_name: Name | None = None
    units_per_em: int | None = Field(default=None, ge=16, le=16384)
    info: FaceInfo


class SetAnchor(Model):
    op: Literal["set_anchor"]
    glyph: Id
    source: Id | None = None
    anchor: Anchor
    remove: bool = False


class BuildAccents(Model):
    op: Literal["build_accents"]
    characters: RecipeText = ""
    recipes: list[str] | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def check_targets(self) -> Self:
        if not self.characters and not self.recipes:
            raise ValueError("Provide characters or explicit accent recipes.")
        return self


class CreateMaster(Model):
    op: Literal["create_master"]
    id: Id = Field(default_factory=uid)
    name: Name
    weight: int = Field(default=400, ge=1, le=1000)
    location: dict[str, float] | None = None
    sparse: bool = False
    layer_name: str | None = Field(default=None, max_length=80)


class RemoveMaster(Model):
    op: Literal["remove_master"]
    source: Id


class EditSource(Model):
    op: Literal["edit_source"]
    source: Id
    glyph: Id
    drawing: SourceDrawing


class ImportSvg(Model):
    op: Literal["import_svg"]
    glyph: Id
    source: Id | None = None
    svg: str = Field(min_length=1, max_length=500000)
    baseline: Unit | None = None
    scale: float = Field(default=1, gt=0, le=100)
    mode: Literal["append", "replace"] = "append"


class SetStartPoint(Model):
    op: Literal["set_start_point"]
    glyph: Id
    contour: Id
    point: Id
    source: Id | None = None


class ReverseContour(Model):
    op: Literal["reverse_contour"]
    glyph: Id
    contour: Id | None = None
    source: Id | None = None


class ReorderContours(Model):
    op: Literal["reorder_contours"]
    glyph: Id
    order: list[Id] = Field(min_length=1, max_length=4096)
    source: Id | None = None


class ConvertCurves(Model):
    op: Literal["convert_curves"]
    glyph: Id
    to: Literal["cubic", "quadratic"]
    contour: Id | None = None
    max_error: float = Field(default=0.5, gt=0.01, le=20.0)
    source: Id | None = None


class KnifeCut(Model):
    op: Literal["knife_cut"]
    glyph: Id
    start: tuple[Coord, Coord]
    end: tuple[Coord, Coord]
    source: Id | None = None


class OffsetPath(Model):
    op: Literal["offset_path"]
    glyph: Id
    delta: float = Field(ge=-2000, le=2000)
    contour: Id | None = None
    join: Literal["round", "miter", "bevel"] = "round"
    keep_points: bool = False
    source: Id | None = None


class RoundCorners(Model):
    op: Literal["round_corners"]
    glyph: Id
    radius: float = Field(gt=0, le=2000)
    contour: Id | None = None
    points: list[Id] | None = Field(default=None, min_length=1, max_length=4096)
    source: Id | None = None


class SetComponent(Model):
    op: Literal["set_component"]
    glyph: Id
    component: Component
    remove: bool = False
    source: Id | None = None


class DecomposeComponent(Model):
    op: Literal["decompose_component"]
    glyph: Id
    component: Id | None = None
    source: Id | None = None


class SetGlyphInfo(Model):
    op: Literal["set_glyph_info"]
    glyph: Id
    name: GlyphName | None = None
    production_name: GlyphName | None = None
    char: str | None = None
    unicodes: list[Annotated[int, Field(ge=0, le=0x10FFFF)]] | None = None
    category: GlyphCategory | None = None
    export: bool | None = None
    note: str | None = Field(default=None, max_length=4000)
    mark_color: str | None = Field(default=None, max_length=40)
    status: GlyphStatus | None = None
    left_metric_key: str | None = Field(default=None, max_length=64)
    right_metric_key: str | None = Field(default=None, max_length=64)
    width_metric_key: str | None = Field(default=None, max_length=64)


class RenameGlyph(Model):
    op: Literal["rename_glyph"]
    glyph: Id
    new_id: Id | None = None
    new_name: GlyphName | None = None


class RecalculateMetrics(Model):
    op: Literal["recalculate_metrics"]
    glyphs: list[Id] | None = Field(default=None, min_length=1, max_length=65535)


class EditLayer(Model):
    op: Literal["edit_layer"]
    glyph: Id
    action: Literal[
        "set", "copy_foreground", "swap_foreground", "remove", "toggle_visible"
    ]
    name: Name
    layer: GlyphLayer | None = None


class SetGuideline(Model):
    op: Literal["set_guideline"]
    glyph: Id | None = None
    source: Id | None = None
    guideline: Guideline
    remove: bool = False


class SetFeatures(Model):
    op: Literal["set_features"]
    features_fea: str | None = Field(default=None, max_length=500000)
    languagesystems: list[tuple[str, str]] | None = Field(default=None, max_length=128)
    build_calt_shuffler: bool = False


class SetProofFeatures(Model):
    op: Literal["set_proof_features"]
    features: ProofFeatures


class SetAxes(Model):
    op: Literal["set_axes"]
    axes: list[Axis] = Field(max_length=16)


class SetInstances(Model):
    op: Literal["set_instances"]
    instances: list[NamedInstance] = Field(max_length=128)


class SetVariationRules(Model):
    op: Literal["set_variation_rules"]
    rules: list[VariationRule] = Field(max_length=64)


class FixCompatibility(Model):
    op: Literal["fix_compatibility"]
    glyph: Id | None = None


class GenerateRepertoire(Model):
    op: Literal["generate_repertoire"]
    preset: str | None = Field(default=None, max_length=64)
    characters: str | None = Field(default=None, max_length=4096)


class SetColorPalette(Model):
    op: Literal["set_color_palette"]
    palettes: list[list[str]] = Field(max_length=32)


class SetColorLayers(Model):
    op: Literal["set_color_layers"]
    glyph: Id
    layers: list[ColorLayer] = Field(max_length=64)
