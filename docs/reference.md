# Fontcel reference

[Quick start](../README.md#quick-start) · [Editing](#editing-by-hand) · [Formats](#import-and-export) · [MCP tools](#mcp-tools) · [Revision comparison](#comparing-revisions) · [Code map](#code-map)

## Host setup

The [setup commands](../README.md#connect-an-assistant) configure the absolute path to the current environment’s `fontcel stdio` launcher. Keep that installation in place. For a host with manual MCP configuration, use the full path to the launcher as the command and `["stdio"]` as the arguments.

- **Claude Desktop** on macOS or Windows reads a local `mcpServers` entry. Setup stops if an existing Fontcel entry points elsewhere. Review that entry before switching installations. Fully quit and reopen Claude Desktop.
- **ChatGPT Desktop or Codex** requires the Codex CLI on your path. Setup builds a local marketplace in `~/.fontcel/hosts/fontcel-local` and calls the CLI to add the marketplace and plugin. Select **Fontcel** in a new local Work or Codex chat.
- **Claude Code** loads a plugin from `~/.fontcel/hosts/fontcel-claude-plugin`. Setup validates it if the Claude CLI is available and prints the launch command.

For a checkout, run e.g. `uv run --locked --no-dev fontcel setup claude`. The [original setup script](../scripts/setup_host.py) also works and keeps plugin files in the checkout’s `.hosts/`. With a release wheel, use a persistent `uv tool install` so the host can launch Fontcel between sessions. If the launcher is missing from your shell path, check `uv tool dir --bin`. To upgrade, back up your projects, install the new wheel URL with `uv tool install --force --python 3.13`, and rerun setup to refresh the plugins. Disconnect the host before removing the tool with `uv tool uninstall fontcel`.

The Codex and Claude Code plugins bundle the server configuration and [design-typeface skill](../fontcel/skills/design-typeface/SKILL.md). Hosts that support [MCP Apps](https://modelcontextprotocol.io/extensions/apps/overview) can display the editor in chat via `open_editor`. You can also run the browser editor alongside any of these hosts. Append `--port 9180` to the browser command if port 9176 is busy.

Browser and chat sessions that use the same `FONTCEL_HOME` share projects and history. By default, Fontcel saves projects and undo history in `~/.fontcel/studio.sqlite3`. Exports go to `~/.fontcel/exports/<project-id>/`. To use a different directory, set `FONTCEL_HOME` in each process that launches Fontcel. Setup also uses that directory for generated plugins. A desktop app may not inherit your shell environment.

## Editing by hand

**Characters** distinguishes drawn glyphs, placeholders, and missing characters. Select a glyph in **Editor**, click **Edit**, and press `?` for the shortcut card. Toggle **Live proof** and **Activity** from the top bar.

| Task | Controls |
| --- | --- |
| Move around | With no points selected, use ← and → to step through glyphs. Hold Space and drag to pan. Pinch or use Cmd/Ctrl + scroll to zoom. Press `0` to fit. |
| Draw and measure | `V` selects, `P` draws outlines or counters, `H` pans, `K` cuts contours, and `M` measures distance and angle. Toggle fill, nodes, grid, and curvature combs in the stage bar. |
| Shape a curve | Drag a segment to bend it. Double-click to split it at a new point. Use `C` or `L` for a curve or line. Double-click a node or press `S` to switch between smooth and corner. |
| Position points | Snap to metric guides. Hold Shift to lock an axis or snap a handle to 45° increments. Alt breaks the smooth handle lock. Arrow keys nudge by one unit, Shift + arrows by ten. |
| Revise outlines | Backspace removes a point and adjusts the curve. Alt + Backspace deletes it directly. Cmd/Ctrl + C and V copy and paste contours. Cmd/Ctrl + Z undoes a step, Shift + Cmd/Ctrl + Z redoes it. |

Use the selection inspector and **Craft** for primitives, boolean operations, curvature harmonization, rounding, offsets, quadratic and cubic conversion, winding, start points, components, layers, anchors, and guides.

### Spacing and masters

Drag the advance guide or edit **Adv**, **LSB**, and **RSB**. Linked metric keys such as `=H` and `=|O` reuse another glyph's metrics. Use **Kern** for pairs, groups, and exceptions, and **FEA** for ligatures and OpenType feature code.

In **Live proof → Options**, choose **Compare spacing** to see a line with kerning off and on. Control strings show a letter between straight and round neighbors when available. Move the caret between letters to adjust the pair. Editing an inherited value creates an exception. At intermediate weights, select a master before editing kerning.

For variable fonts, define axes, full or sparse masters, and named instances. Use **Fix compatibility** to address mismatched outlines, then inspect the interpolations in the proof.

### Glyph review

In **Glyph review**, choose **Draft**, **Needs review**, or **Approved**, add a note, and choose **Save review**. **Next pending** jumps to another flagged glyph. A review applies across masters and can be undone. Approval stays in place until you change it.

Use **Compare** to set the same text in up to eight projects, spot missing or undrawn characters, and jump back to a drawing. To inspect changes within one project, use [Compare revisions](#comparing-revisions).

## Import and export

These are the formats available through `manage_project` and `export_font`. Use a local path for directory packages. The editor's export menu depends on the project.

| Task | Formats and options |
| --- | --- |
| Import compiled fonts | TTF, OTF, WOFF, WOFF2, TTC, OTC. Select a collection face with `face_index`. Fontcel preserves units per em by default. |
| Import sources | UFO, UFOZ, Designspace file or ZIP bundle, Glyphs file or package, Babelfont, Fontra directory. |
| Export compiled fonts | `otf`, `ttf`, `woff`, `woff2`, or `static_family` ZIP. Color layers use COLR and CPAL. |
| Export variable fonts | `variable_ttf` (gvar), `variable_otf` (CFF2), or `variable_woff2`. |
| Export editable sources | UFO 3 as `ufo` (UFOZ) or `ufo_dir`, Designspace 5 ZIP (`designspace`), `glyphs`, or `babelfont`. |
| Share a proof or outline | `proof_html` for an interactive specimen, or `svg` with a single `glyph_id`. |

For a raster specimen, use the [reference image workflow](../fontcel/skills/design-typeface/references/drawing.md). For vector artwork, the `import_svg` edit accepts filled shapes and uses [picosvg](https://github.com/googlefonts/picosvg) to flatten strokes, lines, transforms, clipping paths, local `<use>` references, and nested viewports. Convert text to outlines, inline stylesheet rules, and remove filters, masks, raster images, external references, and document type or entity declarations first.

### Checking a font

Use **QA** or `validate_font` to check a compiled project or local file. Checks cover tables, naming, vertical metrics, sidebearings, outlines, layout and variation tables, HarfBuzz shaping, and rasterization. Variable fonts also fail when start points or contour order differ between masters, which breaks the weights in between; `font.fix_compatibility()` in a script repairs that. Pass `required_text` or `target_repertoire` to check coverage. External checks can use FontBakery when installed.

Compiled exports run binary checks, including OpenType Sanitizer. Fontcel looks for `FONTCEL_OTS_SANITIZE`, then `ots-sanitize` on your path, then the executable supplied by the `opentype-sanitizer` dependency. A missing sanitizer produces a warning. A failed validation blocks the export.

## MCP tools

Start with the [design and review workflow](../fontcel/skills/design-typeface/SKILL.md). The server offers the guide through MCP Skills, `skill://design-typeface/SKILL.md`, the `design_typeface` prompt, and `read_guide`. The [protocol tests](../tests/test_protocol.py) cover both the 2026-07-28 and 2025-11-25 handshakes.

| Tool | Use |
| --- | --- |
| `open_editor` | Open the bundled `ui://fontcel/studio.html` app for a project. |
| `manage_project` | List, create, duplicate, [import](#import-and-export), delete with confirmation, list deleted projects, or restore. |
| `read_guide` | Read `workflow`, `drawing`, `several-agents`, or `operations` for the current edit API. |
| `read_font` | Inspect a summary, raw glyph, metrics, pairs, or master compatibility. Use `compact=true` for counts and a short character sample. |
| `run_glyph_script` | Batch drawing, metrics, kerning, and master edits with the [Python drawing API](../fontcel/skills/design-typeface/references/drawing.md). Use `compact=true` to return change counts instead of ID lists. |
| `apply_edit` | Commit an atomic batch of [edit operations](../fontcel/model/operations.py), including geometry, spacing, features, axes, repertoire, and color layers. |
| `history_step` | Undo or redo a step, or revert specific `glyph_ids` while preserving unrelated edits. |
| `import_specimen_sheet` | Trace a raster reference into editable glyphs. Separate rows with newlines in `characters`. Optionally set crop, threshold, or polarity. |
| `critique_family` | Measure structural and optical issues at a weight or axis location. |
| `render_critique` | Inspect one to six glyphs in a PNG with handles, curvature combs, heatmaps, and rhythm strips. |
| `render_specimen` | Render `full`, `text`, `spacing`, `reference`, or `review` sheets. Review shows 28 glyphs per page and accepts character, glyph ID, and status filters. Pass `features={"dlig": true}` to try OpenType features in the other proofs. |
| `validate_font` | [Check a binary](#checking-a-font) compiled from a project or read from disk. |
| `compare_revisions` | Compare [revisions or files](#comparing-revisions) and optionally generate an HTML report. |
| `export_font` | Write [fonts, sources, or proofs](#import-and-export) to the project export folder. |
| `studio_state` | Supply snapshots and incremental changes to the app. This tool is private to the UI. |

### Scripts and concurrent edits

Both `apply_edit` and `run_glyph_script` accept `dry_run=true` to check edits without saving. Scripts use a restricted Python subset in a separate, time-limited worker. See the [interpreter](../fontcel/safe_eval.py) and [worker](../fontcel/script_worker.py) for the restrictions.

Use distinct `author` names and pass the `expected_revision` you read. Disjoint glyph edits can merge. For `STALE_REVISION` or a family-wide conflict (`WIDE`), reread the project before retrying. The [parallel editing guide](../fontcel/skills/design-typeface/references/several-agents.md) covers work allocation, retries, and selective undo.

## Comparing revisions

Open **Compare revisions** from the project menu, **Activity**, or **Manual tools → QA**. Inspect overlays or side-by-side proofs, glyph changes, metrics, kerning, and critique deltas. Save milestone exports for long-term comparisons. History retains about 100 active steps, and editing after undo replaces the redo branch.

With `compare_revisions`, pass revision numbers or local `before_path` and `after_path` files. You can also compare a saved file against a project. For compatible multi-master projects, `format="auto"` uses variable TTFs. Compare named instances or specify a `location` such as `{"wght": 700, "wdth": 100}`.

The built-in engine compares outlines, metrics, shaping, tables, and pixels. Set `html_report=true` for an offline report. For additional wordlists and language checks, install the optional [Diffenator3 CLI](https://github.com/googlefonts/diffenator3/releases) or use `cargo install diffenator3`. Fontcel checks `FONTCEL_DIFFENATOR3`, your path, and `~/.cargo/bin/diffenator3`, and decompresses web fonts before comparison. Automatic mode falls back to the built-in engine if needed. Explicit `engine="diffenator3"` reports an error if the CLI is unavailable.

## Live panel demo

Set `FONTCEL_PANEL=1` before starting the server to enable `live_panel` and `panel_state` for the watch-only `ui://fontcel/panel.html` view. To watch two scripted agents draw without a model, run this from the checkout. The demo stores its projects separately in `~/fontcel-panel-demo`.

```sh
uv run --locked --no-dev python scripts/panel_demo.py --home ~/fontcel-panel-demo --keep-serving
```

Open [127.0.0.1:9189/panel](http://127.0.0.1:9189/panel). The demo sets the panel flag itself. If port 9189 is busy, pass `--port` with a free port and use it in the URL.

## Code map

| Area | Starting points |
| --- | --- |
| Protocol | [MCP server](../fontcel/server.py), [skills](../fontcel/skills.py), [live panel](../fontcel/panel.py) |
| Project data | [Document model](../fontcel/model/document.py), [edits](../fontcel/edits.py), [SQLite store](../fontcel/store.py), [history](../fontcel/project_history.py) |
| Drawing | [Paths](../fontcel/path_tools.py), [curve fitting](../fontcel/curve_fit.py), [tracing](../fontcel/tracing.py), [script engine](../fontcel/script_engine.py) |
| Proofs and fonts | [Critique](../fontcel/critique.py), [proofs](../fontcel/proofing.py), [comparison](../fontcel/diff.py), [compilation](../fontcel/font.py), [designspaces](../fontcel/designspace.py), [validation](../fontcel/validate.py) |
| Editor | [Studio](../web/studio.tsx), [canvas](../web/GlyphCanvas.tsx), [proof bar](../web/ProofBar.tsx), [host bridge](../web/bridge.ts) |
| Assets | [Panel](../web/panel/), [brand](../web/brand/), [website source](../web/site/), [bundle builder](../scripts/build.mjs) |

See [Contributing](../CONTRIBUTING.md) for the build, test map, and optional fontc cross-check, and [workflow measurements](performance.md) for benchmarks.
