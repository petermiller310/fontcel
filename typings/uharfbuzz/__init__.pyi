"""Public shaping API used by Fontcel from the native uharfbuzz extension."""

from collections.abc import Mapping

class GlyphInfo:
    codepoint: int
    cluster: int

class GlyphPosition:
    x_offset: int
    y_offset: int
    x_advance: int
    y_advance: int

class Face:
    def __init__(self, data: bytes, index: int = 0) -> None: ...

class Font:
    def __init__(self, face: Face) -> None: ...
    def set_variations(self, variations: Mapping[str, float]) -> None: ...

class Buffer:
    direction: str
    language: str
    glyph_positions: list[GlyphPosition] | None
    glyph_infos: list[GlyphInfo]
    def add_str(self, text: str) -> None: ...
    def guess_segment_properties(self) -> None: ...

def shape(
    font: Font, buffer: Buffer, features: Mapping[str, int | bool] | None = None
) -> None: ...
