# Drawing and combining shapes

## Weight

- Make round letters pass flat ones by 10-16 units at the top and bottom.
- Draw horizontals a little thinner than stems, about 0.85-0.92 of the stem in a plain sans.
- Measure diagonals square to the stroke, not along a level line. In most sans faces they look even at 0.88-0.98 of the stem.
- Thin strokes slightly where two or three meet, so the join does not turn dark.

## Joins

- Run each stroke well inside the stroke it meets. A square end that stops at the edge leaves a wedge, and the stroke looks detached. K, k, R, X and Q are the usual places.
- In K, carry the leg's top inside the arm, so no corner of the leg shows on the arm's right side.

## Combining contours

- The first contour listed keeps its ID. Use that ID in later steps.
- `contours` in the reply to `apply_edit` lists the IDs of each combined glyph.
- `union` and `remove_overlap` keep holes open and merge overlapping counters cleanly. `subtract` keeps the first contour and cuts the rest out of it. An outline followed by its counters, as `copy_from` and `ring` return them, cuts with its hole left open.
- To make a hole where several outlines overlap, union the outlines first, then subtract the hole shape.
- Contour and point IDs only need to be unique within one glyph. Glyph IDs are unique in the family.
- Points that sit on a curve are marked smooth for you. Set `smooth` yourself to override that.

## Scripts (`run_glyph_script`)

`run_glyph_script` runs a small subset of Python: assignments, loops, functions, lists, dicts, f-strings, and `math`. There are no imports, classes, `try` blocks, or files. A script stops after 20 seconds, so split very large jobs. Use `print()` to inspect values, and `dry_run=True` to test without saving. `apply_edit` performs the same drawing work via JSON operations.

### `font` methods & properties

- `font.metrics` -> dict of vertical metrics (`ascender`, `cap_height`, `x_height`, `descender`); `font.units_per_em` / `font.set_upm(upm)`; `font.glyphs` -> list of `{"id", "char", "name", "advance"}`.
- `font.set_metrics(ascender=..., cap_height=..., x_height=..., descender=...)`
- `font.set_info(name=..., style=..., postscript_name=..., weight_class=..., width_class=..., vendor_id=..., fs_type=..., italic_angle=..., is_oblique=..., is_monospace=..., line_gap=..., designer=..., manufacturer=..., copyright=..., license_text=..., underline_position=..., underline_thickness=..., emit_legacy_kern=..., remove_overlap_on_export=...)`
- `font.set_preview(text)`, `font.features` (current feature code), `font.add_features(fea, name="custom")` (keeps the rest; the same name replaces its last block), `font.set_features(fea, languagesystems=None)` (replaces all of it), `font.add_guideline(x, y, angle=0, name="", color=None)`
- `font.set_axes(axes)`, `font.set_instances(instances)`, `font.set_variation_rules(rules)`, `font.fix_compatibility(glyph=None)`
- `font.generate_repertoire(preset=..., characters=...)`, `font.build_accents(characters="", recipes=None)`, `font.recalculate_metrics(glyphs=None)`
- `font.set_color_palette(palettes)`, `font.set_color_layers(glyph_ref, layers)`
- `font.glyph(char="", *, advance=None, name=None, clear=False)` -> `GlyphBuilder` (keeps existing contours; pass `clear=True` or call `g.clear()` to redraw from scratch; both keep anchors and components); `font.remove_glyph(char_or_id)` removes an unreferenced glyph (undoable).
- `font.master(id_or_name, *, weight=None, name=None, location=None, sparse=False)` -> `MasterBuilderAPI` with `.glyph(...)`, `.set_metrics(...)`, `.kern(left, right, value)` that preserves Regular contour/point IDs whenever topology matches; `font.remove_master(id_or_name)` removes a non-default master (undoable).
- `font.auto_space(mode="proportional"|"monospace", advance=600, straight_bearing=65, round_bearing=45, open_bearing=30, characters=None)` (keeps component-based accented composites aligned with their base glyph).
- `font.kern(left, right, value)` (accepts single characters, glyph IDs, or `@group`); `font.kern_class(side="left"|"right", name, characters)` (left and right classes are independent; pass `""` or `[]` to remove a class).

### `GlyphBuilder` methods & properties

- Properties: `g.id`, `g.advance` (readable & settable), `g.unicodes`, `g.export`, `g.category`, `g.contours` (list of `{"id", "role", "points", "point_ids"}` dicts; `points` are `(x, y, incoming, outgoing, smooth)` tuples that `g.contour()` takes back), `g.contour_ids` (list of ID strings).
- Primitives (return contour ID `str`, except `ring` returns `(outer_id, counter_id)`):
  - `g.rect(x, y, w, h, role="outline"|"counter")`
  - `g.ellipse(x, y, w, h, role="outline"|"counter")`
  - `g.superellipse(x, y, w, h, tension=0.65, role="outline"|"counter")`
  - `g.ring(x, y, w, h, stem_x, stem_y=None, tension=0.65)`
- Pen (`p = g.pen(role="outline"|"counter")`, reusable after `close()`):
  - `p.move(x, y)` (aliases: `moveTo`, `move_to`; also accepts `(x, y)` tuple)
  - `p.line(x, y)` (aliases: `lineTo`, `line_to`)
  - `p.cubic(c1x, c1y, c2x, c2y, x, y, *, smooth=None)` (aliases: `curveTo`, `cubicTo`, `curve_to`; also accepts 3 `(x, y)` tuples)
  - `p.quad(cx, cy, x, y, *, smooth=None)` (aliases: `qCurveTo`, `quadTo`, `quad_to`)
  - `p.close()` -> contour ID `str` (aliases: `closePath`, `close_path`)
- Raw contours & strokes:
  - `g.contour(points, role="outline"|"counter")` -> contour ID `str`. Each point is `(x, y)`, `(x, y, incoming_xy_or_None, outgoing_xy_or_None)`, `(x, y, inc, out, smooth)`, or a point dict.
  - `g.stroke(points, width, *, contrast_width=None, angle=0.0, widths=None, cap="butt"|"round"|"square", join="round"|"miter"|"bevel", simplify=True, tolerance=0.8)` -> `list[str]`.
  - `g.copy_from(char_or_id, *, dx=0, dy=0, flip_x=False, flip_y=False, scale_x=1.0, scale_y=1.0, origin=None)` -> `list[str]`. Scales around the middle of the source glyph; pass `origin=(0, 0)` to scale from the baseline.
- Booleans & cleanup (chainable, return `g`; accept IDs, `g.contours`, tuples from `ring()`, lists from `stroke()`, or varargs):
  - `g.remove_overlap()`, `g.union(*contours)`, `g.subtract(*contours)`, `g.intersect(*contours)`, `g.xor(*contours)`, `g.boolean(action, contours=())`
  - `g.transform(*, dx=0, dy=0, scale_x=1.0, scale_y=1.0, slant_degrees=0.0, degrees=0.0, origin=None, contour=None)`
  - `g.set_bearings(*, left=None, right=None)`
  - `g.simplify(tolerance=1.2, corner_angle=38.0, extrema=True)`, `g.harmonize(max_angle=25.0, mode="align"|"balance"|"curvature")`, `g.clean(extrema=True, degenerates=True)`
  - `g.set_start_point(contour, point)`, `g.reverse(contour=None)`, `g.reorder_contours(order)`, `g.convert_curves(to="quadratic"|"cubic")`, `g.knife_cut(x0, y0, x1, y1)`, `g.offset(delta, join="round", keep_points=False)`, `g.round_corners(radius, contour=None, points=None)`
  - `g.component(source, x=0, y=0, xx=1, xy=0, yx=0, yy=1)`, `g.decompose(component=None)`, `g.set_metric_keys(left=..., right=..., width=...)`, `g.save_layer(name="background")`
  - `g.anchor(name, x, y)`, `g.remove_anchor(name_or_id)`, `g.remove_contour(contour_id)`, `g.bounds()` -> `(left, bottom, right, top)`, `g.clear()`

```python
STEM, BAR, CAP, OV = 92, 80, 700, 12
h = font.glyph("H", advance=640, clear=True)
h.rect(70, 0, STEM, CAP)
h.rect(640 - 70 - STEM, 0, STEM, CAP)
h.rect(70, 320, 500, BAR)
h.remove_overlap()

o = font.glyph("O", advance=700)
outer, inner = o.ring(45, -OV, 610, CAP + 2 * OV, stem_x=STEM + 4, stem_y=BAR)

c = font.glyph("C", advance=640)
ring_ids = c.ring(45, -OV, 560, CAP + 2 * OV, stem_x=STEM + 4, stem_y=BAR)
gap = c.rect(360, 140, 300, 420)
c.subtract(ring_ids, gap)
```

### Drawing other weights

- Masters are matched point by point: point 0 to point 0, contour 0 to contour 0. Equal counts are not enough. If they start at different corners, every weight in between collapses while both ends look right.
- Scripts line up start points and contour order when you redraw a glyph in a master. `font.fix_compatibility()` does it for the whole font and copies anchors the master lacks. `warnings` in the script reply names what is left.
- To make a weight by offsetting, use `g.offset(delta, join="miter")` on straight shapes or `g.offset(delta, keep_points=True)` on curves. Both keep the same points in the same order. Other offsets rebuild the outline.
- Anchors added in Regular are not added to other masters. Set them there too.
- Run `validate_font(format="variable_ttf")` and render a middle weight before you export.

## Recreating a font from a reference image

1. **Inspect first.** Call `render_specimen(project_id, mode="reference", reference_path="/path/to/image.png", characters="...")` (use `\n` in `characters` when the reference has multiple rows). Fontcel auto-detects light/dark polarity and Otsu threshold, draws pixel coordinate rulers, and overlays detected glyph boxes and baselines. If the image has headers or extra text, pick `crop=[x0, y0, x1, y1]` from the rulers.
2. **Trace & calibrate.** Call `import_specimen_sheet(project_id, expected_revision, path=..., characters=..., crop=...)`. It preserves vertical stems, merges multi-part glyphs (`i`, `j`, `!`, `?`, `=`), handles repeating letters in words, assigns readable glyph IDs, calibrates vertical metrics (`x_height`, `ascender`, `descender`), and returns `reference_profile` (measured stems and ratios).
3. **Compare & refine.** Call `render_specimen(mode="reference", reference_path=..., characters=..., crop=...)` again to see side-by-side crops, red/blue diff overlays, and per-glyph silhouette IoU. Clean up any remaining kinks or bloated nodes (either via `simplify_outline` / `harmonize_contour` or clean parametric redraws matching the exact `reference_profile` and silhouette).
4. **Extend unseen letters.** Copy exact `cap_height`, `x_height`, stem weight, contrast ratio, and curve tension from `reference_profile` so unseen letters blend invisibly with the reference set, then run the standard review loop.
