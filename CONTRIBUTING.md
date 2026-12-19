# Contributing to Fontcel

## Setup and checks

Use [Bun](https://bun.sh) 1.4.5+ and [uv](https://docs.astral.sh/uv/getting-started/installation/) with Python 3.12–3.14 (3.13 recommended). From a clean checkout, run the same verification pipeline as CI:

```sh
uv sync --locked --python 3.13
bun install --frozen-lockfile
bun run generate:types
bun run build
bun run check
uv run --locked pytest -q
bunx playwright install chromium
bun run test:browser
bun run test:panel
bun run test:site
```

- **Python toolchain (Astral)**: `uv` locks dependencies, `ruff` lints and formats (`fontcel/`, `scripts/`, `tests/`, `typings/`), and `ty check --error-on-warning` performs static type checking.
- **Frontend toolchain (Bun)**: `bun` manages JS/TS dependencies (`bun.lock`), bundles offline HTML and CSS natively via `Bun.build` (`scripts/build.mjs`), and executes `oxlint --deny-warnings`, `stylelint`, `tsc --noEmit`, `prettier`, and Playwright tests (`bunfig.toml` pins `[run] bun = true` so Node is not required).
- **Format everything**: `bun run format`.
- **Type contract sync**: Whenever Pydantic models in `fontcel/model/` change, run `bun run generate:types` to regenerate `web/model.generated.ts`. CI verifies regeneration matches the committed file.
- **Bundled offline assets**: Whenever `web/` changes, run `bun run build` (`scripts/build.mjs`) and commit the rebuilt `fontcel/studio.html`, `fontcel/panel.html`, `fontcel/icon.svg`, `fontcel/THIRD_PARTY_NOTICES.txt`, `docs/brand/`, and `site/index.html` alongside their sources.

## Engineering conventions

- **Single ownership**: Give one module ownership of each invariant. Kerning resolution lives in `fontcel/spacing.py`; pure Bézier edits live in `web/outlineOps.ts`; SVG path/winding rendering lives in `web/canvasGeometry.ts`; revision checks, document writes, and undo entries commit atomically inside `fontcel/store.py`.
- **Shared operations**: Manual canvas interactions and agent edits go through the same validated `Operation` union (`fontcel/model/operations.py`) and `apply_edit` boundary, so undo, activity attribution, and multi-client consistency behave identically.
- **Actionable errors**: Raise `ValueError` with the failing operation/ID and next step for recoverable user or agent errors. `fontcel/errors.py` and `fontcel/mcp_errors.py` format those cleanly without leaking internal stack traces.
- **Skills as single source of truth**: Author agent workflow guidance in `fontcel/skills/design-typeface/`. The MCP Skills extension (`fontcel/skills.py`), `read_guide` tool, `design_typeface` prompt, and host plugin builders (`fontcel/setup_host.py`) all read from that directory.
- **Keep imports top-level and code self-documenting**: Rely on clear names, small cohesive functions, and type annotations rather than comments restating obvious code. Reserve comments for non-obvious geometric or concurrency invariants.

## Test map

See [workflow benchmarks](docs/performance.md) to reproduce the small, large and dense-kerning measurements using isolated projects.

| Area | Suite |
| --- | --- |
| Core model, store, undo, compilation, OTS, SVG import, UFO, designspace, masters & revision diffing | `tests/test_core.py`, `tests/test_structure.py`, `tests/test_production_compiler.py`, `tests/test_ots_validation.py`, `tests/test_svg_import.py`, `tests/test_variable_and_interchange.py`, `tests/test_diff_revisions.py`, `tests/test_fontc_crosscheck.py` |
| OpenType conformance, multilingual shaping, repertoire sync & audit regressions | `tests/test_opentype_conformance.py`, `tests/test_multilingual_and_craft.py`, `tests/test_repertoire_sync.py`, `tests/test_audit_p0_regressions.py`, `tests/test_audit_p1_authoring_and_qa.py` |
| Agent ergonomics, script builder, reference import, delete/restore, performance & parallel calls | `tests/test_agent_ergonomics.py`, `tests/test_agent_craft.py`, `tests/test_agent_failures.py`, `tests/test_claude_feedback_and_delete.py`, `tests/test_parallel_agents.py`, `tests/test_performance_and_tokens.py` |
| Security boundaries, upload/archive validation & script sandbox isolation | `tests/test_security_and_hygiene.py`, `tests/test_script_safety.py` |
| MCP stdio/HTTP surface, protocol eras, SEP-2640 skills & plugin bundling | `tests/test_mcp_v2.py`, `tests/test_protocol.py` |
| Live watch-only side panel (backend + Playwright host simulation) | `tests/test_panel.py`, `tests/panel-browser.mjs` |
| Manual studio Bézier editor, Characters view, canvas controls, safe areas & MCP App embed | `tests/browser.mjs` |
| Static website & recorded studio replays | `tests/site-browser.mjs` |

All test suites use isolated temporary `FONTCEL_HOME` directories and never touch `~/.fontcel`. Run coverage locally with:

```sh
uv run --locked coverage run -m pytest -q
uv run --locked coverage report -m
```

### Optional compiler cross-check (`fontc`)

`googlefonts/fontc` is intentionally kept out of Fontcel's runtime dependencies and used only as a dev/CI compiler cross-check via [scripts/crosscheck_fontc.py](scripts/crosscheck_fontc.py). It compiles representative Fontcel UFO 3 and Designspace 5 exports (static Latin with marks/composites/kerning/ligatures, starter `Forma`, and 2-axis `wght`+`wdth` variable font with `avar`, `STAT`, `rvrn`, sparse master, and variable kerning) with both Fontcel and `fontc`, validates both with OTS, and distinguishes expected compiler conventions (e.g. `gasp`/`GDEF` emission, `.notdef` geometry, `U+00A0` NBSP mapping, `STAT` AxisValue generation left to `gftools gen-stat` by `fontc`, sub-2-unit `cu2qu` vs `kurbo` curve tolerance) from actionable metric, `hmtx.lsb`, outline, or HarfBuzz shaping regressions:

```sh
FONTC_BIN=/path/to/fontc uv run --locked python scripts/crosscheck_fontc.py
FONTC_BIN=/path/to/fontc uv run --locked pytest -v tests/test_fontc_crosscheck.py
```

## Preparing a beta release

1. Match the Python version in `pyproject.toml` and `fontcel/__init__.py` with its SemVer equivalent in `package.json`. Refresh the lockfile, README wheel URL and [release notes](docs/releases/v0.1.0b1.md). Name the notes file after the tag, for example `docs/releases/v0.1.0b1.md`.
2. Run the checks above and `uv build`. Inspect the wheel and source archive in `dist/` for unexpected files. Test the wheel by substituting its absolute path for the URL in the README installation command. Run `fontcel --version` and `fontcel browser` outside the checkout.
3. After publication approval, tag the reviewed tip of `main` with `v` plus the Python version. Run **Fontcel checks** manually on **main** with that existing tag as input. Push and pull request builds only run checks.
4. The [workflow](.github/workflows/checks.yml) tests the wheel with uv and launches its generated MCP connection. After all jobs pass, a separate job verifies the tag points at the tested commit and creates a **draft prerelease** with the wheel, source distribution and `SHA256SUMS`. Check the notes and hashes before manually publishing on GitHub. Verify the published URL from a fresh environment. No PyPI upload is involved.
