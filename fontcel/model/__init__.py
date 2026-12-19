from typing import Annotated

from pydantic import Field

from .document import (
    SCHEMA_VERSION as SCHEMA_VERSION,
    Anchor as Anchor,
    Axis as Axis,
    AxisLabel as AxisLabel,
    AxisTag as AxisTag,
    ColorLayer as ColorLayer,
    ColorStop as ColorStop,
    Component as Component,
    Contour as Contour,
    Coord as Coord,
    FaceInfo as FaceInfo,
    Family as Family,
    Glyph as Glyph,
    GlyphCategory as GlyphCategory,
    GlyphLayer as GlyphLayer,
    GlyphName as GlyphName,
    GlyphStatus as GlyphStatus,
    Guideline as Guideline,
    Id as Id,
    KernGroup as KernGroup,
    LocalizedName as LocalizedName,
    Master as Master,
    Model as Model,
    Name as Name,
    NamedInstance as NamedInstance,
    Point as Point,
    ProofFeatures as ProofFeatures,
    RulerLine as RulerLine,
    Side as Side,
    SourceDrawing as SourceDrawing,
    Stroke as Stroke,
    Unit as Unit,
    VariationRule as VariationRule,
    VerticalMetrics as VerticalMetrics,
    Width as Width,
    agl_glyph_name as agl_glyph_name,
    all_unicodes as all_unicodes,
    by_id as by_id,
    default_location as default_location,
    effective_axes as effective_axes,
    glyph_name as glyph_name,
    production_glyph_name as production_glyph_name,
    readable_glyph_id as readable_glyph_id,
    readable_master_id as readable_master_id,
    schema_fingerprint as schema_fingerprint,
    uid as uid,
)
from .operations import (
    AddShape,
    AutoSpace,
    BooleanOp,
    BuildAccents,
    CleanOutline,
    ConvertCurves,
    CreateMaster,
    DecomposeComponent,
    EditLayer,
    EditSource,
    FixCompatibility,
    GenerateRepertoire,
    HarmonizeContour,
    ImportSvg,
    KernGroupEdit,
    KernRule,
    KnifeCut,
    Ligature,
    Metrics,
    OffsetPath,
    PutGlyph,
    RecalculateMetrics,
    RecipeText as RecipeText,
    RemoveContour,
    RemoveGlyph,
    RemoveMaster,
    RemovePoint,
    RenameGlyph,
    ReorderContours,
    ReverseContour,
    RoundCorners,
    SetAnchor,
    SetAxes,
    SetColorLayers,
    SetColorPalette,
    SetComponent,
    SetFeatures,
    SetFontInfo,
    SetGlyphInfo,
    SetGuideline,
    SetInstances,
    SetPoint,
    SetProofFeatures,
    SetStartPoint,
    SetVariationRules,
    SetVertical,
    SimplifyOutline,
    SlantFamily,
    Specimen,
    Transform,
)

Operation = Annotated[
    PutGlyph
    | RemoveGlyph
    | RemoveContour
    | RemovePoint
    | SetPoint
    | Metrics
    | KernGroupEdit
    | KernRule
    | Ligature
    | Specimen
    | AddShape
    | Transform
    | SlantFamily
    | BooleanOp
    | CleanOutline
    | HarmonizeContour
    | SimplifyOutline
    | AutoSpace
    | SetVertical
    | SetFontInfo
    | SetAnchor
    | BuildAccents
    | CreateMaster
    | RemoveMaster
    | EditSource
    | ImportSvg
    | SetStartPoint
    | ReverseContour
    | ReorderContours
    | ConvertCurves
    | KnifeCut
    | OffsetPath
    | RoundCorners
    | SetComponent
    | DecomposeComponent
    | SetGlyphInfo
    | RenameGlyph
    | RecalculateMetrics
    | EditLayer
    | SetGuideline
    | SetFeatures
    | SetProofFeatures
    | SetAxes
    | SetInstances
    | SetVariationRules
    | FixCompatibility
    | GenerateRepertoire
    | SetColorPalette
    | SetColorLayers,
    Field(discriminator="op"),
]
