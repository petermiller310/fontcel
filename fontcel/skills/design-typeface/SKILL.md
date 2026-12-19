---
name: design-typeface
description: Design or refine a typeface with Fontcel. Use when drawing letters, building an alphabet, fixing weight, joins or spacing, reviewing a font by eye, or splitting a font between several agents.
---

# Design a typeface with Fontcel

Coordinates default to a 1000-unit em (configurable via `units_per_em`, e.g. 1000 for CFF/OTF or 2048 for TrueType), with y pointing up and the baseline at 0.

For a large project, start with `read_font(project_id, compact=True)` for the revision, metrics and a short character sample. Request `characters`, `pairs` or a single `glyph_id` for the details you need. When you already know which glyphs a large script targets, pass `compact=True` to `run_glyph_script` for touched and changed counts. This keeps printed output, warnings and measured faults. Omit it when you need the IDs.

## Order of work

1. Open the live view (`live_panel` if available, otherwise `open_editor`) so the user can watch.
2. Set metrics and face information. Agree on one stem width, one bar width and one overshoot.
3. Draw H, O, n and o. Look at them with `render_critique` and fix them first, because every other letter copies their weight and curves.
4. Draw the rest in small groups that share parts, such as `n h m u r` or `b d p q`. For up to ~35 glyphs, stay in one agent: put related glyphs in parametric `run_glyph_script` batches, or send 2–3 disjoint batches in parallel from the same `expected_revision` (set `include_critique=false` on intermediate batches). Only split across subagents for large alphabets (50+ glyphs) when your host supports subagents — read `references/several-agents.md` first.
5. After each group, run the review loop below. Read, critique, and render calls can run in parallel in one turn.
6. Space, kern, author OpenType features (`features_fea`) and anchors/marks as needed, look at real words (passing `weight=...` or multi-axis `location={...}` to `render_specimen` / `render_critique` / `critique_family`), run `compare_revisions` to verify changes didn’t introduce spacing, kerning, or variable-instance regressions, run `validate_font` before final shipping, then export (`otf`, `ttf`, `woff2`, `variable_ttf`, `variable_otf`, `static_family`, `ufo`, `designspace`, `proof_html`).

## Review loop

Run this for every group. Do not skip the looking step because the numbers are clean.

1. **Look.** Call `render_specimen(mode="review", characters=...)`. It shows each letter large, with measured faults ringed in red.
2. **Write down what you see** for each letter: does every stroke join, does any part look heavier than H or n, are the curves even, does it belong with its neighbours? Name the letters that need work. "All fine" is an answer only after checking each one.
3. **Measure.** Call `critique_family`. Use `look_at` and `top_issues` to catch what you missed.
4. **Fix** the named letters.
5. **Look again at the same letters** with `render_critique`, and compare with your notes. A fix that clears a message can still look wrong.
6. Repeat until a full pass over every page of `mode="review"` finds nothing you would change.

Use `glyph_ids=[...]` instead of `characters` for exact IDs, alternates or ligatures. Follow `next_page` until null, keeping the revision and filters fixed. If the revision changes, restart the pass. Use `apply_edit` with `set_glyph_info` to save a note and `status="review"` for a designer. Retrieve those drawings with `render_specimen(mode="review", review_status="review")`. Read each note with `read_font(glyph_id=...)`. Leave approval to the designer.

For spacing, pass `characters="HOno"` in `mode="spacing"` for control strings. Pass `text="AVATAR"` instead for the same line with kerning off and on. The returned delta is the total advance change in font units. Check individual rules with `read_font(pairs=["AV","VA"])` and inspect the rendered rhythm before deciding on an adjustment.

The score counts measurable faults. It does not rate design, and respected fonts score anywhere from 28 to 98. Never raise it as evidence that a font looks good. Tell the user what you saw and what still looks weak.

Read `references/drawing.md` before combining shapes, drawing K, R, X or other diagonals, or recreating a font from a reference image. Read `references/several-agents.md` before splitting work between agents.
