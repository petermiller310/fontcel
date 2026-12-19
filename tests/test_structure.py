from __future__ import annotations

from typing import Any

import pytest

from fontcel import critique, proofing, server
from fontcel.model import Family, Glyph

# The K from the Thumbline test. Its leg ends in a square corner beside the arm.
THUMBLINE_K = [
    (44, 0),
    (172, 0),
    (172, 207),
    (213, 275),
    (314, 0),
    (469, 0),
    (340, 400),
    (256, 346),
    (469, 700),
    (317, 700),
    (172, 424),
    (172, 700),
    (44, 700),
]
JOINED_K = [
    (44, 0), (172, 0), (172, 207), (213, 275), (330, 0), (469, 0), (297, 414),
    (469, 700), (317, 700), (172, 424), (172, 700), (44, 700),
]  # fmt: skip


def box(x: int, y: int, w: int, h: int) -> list[tuple[int, int]]:
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def glyph(char: str, *outlines: list[tuple[int, int]]) -> Glyph:
    contours: list[dict[str, Any]] = [
        {"points": [{"x": x, "y": y} for x, y in points]} for points in outlines
    ]
    gid = char if char.isalnum() else f"u{ord(char):04x}"
    return Glyph.model_validate({"id": gid, "char": char, "contours": contours})


def family(*glyphs: Glyph) -> Family:
    h = glyph("H", box(44, 0, 128, 700), box(172, 300, 160, 100), box(332, 0, 128, 700))
    return Family(name="Test", glyphs=[h, *glyphs])


def found(f: Family, char: str) -> dict[str, str]:
    report = critique.critique(f, 100)
    return {i["kind"]: i["message"] for i in report["top_issues"] if i["char"] == char}


def test_the_thumbline_k_is_flagged_and_a_joined_one_is_not() -> None:
    issues = found(family(glyph("K", THUMBLINE_K)), "K")
    assert "(256, 346)" in issues["open_join"]
    assert "detached" in issues["open_join"]
    assert "154u" in issues["uneven_weight"]
    better = found(family(glyph("K", JOINED_K)), "K")
    assert "open_join" not in better
    assert "uneven_weight" not in better


def test_a_stroke_that_does_not_touch_is_flagged_with_the_gap() -> None:
    apart = glyph("T", box(0, 600, 500, 100), box(200, 0, 128, 588))
    issues = found(family(apart), "T")
    assert "2 separate parts" in issues["disconnected_parts"]
    assert "12u" in issues["disconnected_parts"]


@pytest.mark.parametrize("char", ["i", "!", "=", ":"])
def test_letters_made_of_two_parts_are_fine(char: str) -> None:
    two = family(glyph(char, box(0, 0, 120, 300), box(0, 400, 120, 100)))
    assert "disconnected_parts" not in found(two, char)
    one = family(glyph(char, box(0, 0, 120, 500)))
    assert "merged_parts" in found(one, char)


def test_an_uneven_stem_is_measured() -> None:
    n = glyph("N", box(0, 0, 128, 700), box(128, 300, 100, 100), box(228, 0, 128, 700))
    u = glyph("U", box(0, 0, 128, 700), box(128, 0, 100, 90), box(228, 0, 160, 700))
    f = family(n, u)
    assert "160u" in found(f, "U")["stem_inconsistency"]
    assert "stem_inconsistency" not in found(f, "N")


def test_saving_a_faulty_letter_says_to_look_again() -> None:
    pid = server.manage_project(action="create", name="Look")["project_id"]
    script = f"""
h = font.glyph("H", advance=500)
h.rect(44, 0, 128, 700)
h.rect(332, 0, 128, 700)
h.rect(100, 300, 300, 100)
h.boolean("union", [c["id"] for c in h.contours])
font.glyph("K", advance=500).contour({THUMBLINE_K})
"""
    reply = server.run_glyph_script(pid, 0, "Caps", script)
    assert [i["kind"] for i in reply["look_again"]] == ["open_join"]
    sheet = server.render_specimen(pid, mode="review")
    assert sheet.structured_content is not None
    assert any("detached" in p for p in sheet.structured_content["problems"])


def test_review_pages_cover_every_drawn_letter() -> None:
    chars = "ABCDEFGIJKLMNOPQRSTUVWXYZabcdefgh"
    f = family(*(glyph(c, box(0, 0, 120, 700)) for c in chars))
    first, second = (proofing.review_sheet(f, page=n)[1] for n in (1, 2))
    assert first["pages"] == 2
    assert {*first["glyphs"], *second["glyphs"]} == {g.id for g in f.glyphs}
    with pytest.raises(ValueError, match="page from 1 to 2"):
        proofing.review_sheet(f, page=3)


def test_the_report_does_not_present_its_score_as_taste() -> None:
    report = critique.critique(family(glyph("K", THUMBLINE_K)))
    assert "does not rate design" in report["score_means"]
    assert report["look_at"][0] == "K"
