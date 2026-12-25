# Contributing to Fontcel

## Setup and checks

Use [Bun](https://bun.sh) 1.4.5+ and [uv](https://docs.astral.sh/uv/getting-started/installation/) with Python 3.12–3.14 (3.13 recommended). Nothing is checked or deployed on GitHub, so run all of this before you push to `main`:

```sh
uv sync --locked --python 3.13
bun install --frozen-lockfile
bun run generate:types
bun run build
bun run check
uv run --locked coverage run -m pytest -q
uv run --locked coverage report
bunx playwright install chromium
bun run test:browser
bun run test:panel
bun run test:site
git diff --exit-code -- web/model.generated.ts fontcel/studio.html fontcel/panel.html fontcel/icon.svg fontcel/THIRD_PARTY_NOTICES.txt docs/brand site/index.html
```

The last command looks only at generated files. If it shows a difference, commit the regenerated file with its source.

- **Python toolchain (Astral)**: `uv` locks dependencies, `ruff` lints and formats (`fontcel/`, `scripts/`, `tests/`, `typings/`), and `ty check --error-on-warning` performs static type checking.
- **Frontend toolchain (Bun)**: `bun` manages JS/TS dependencies (`bun.lock`), bundles offline HTML and CSS natively via `Bun.build` (`scripts/build.mjs`), and executes `oxlint --deny-warnings`, `stylelint`, `tsc --noEmit`, `prettier`, and Playwright tests (`bunfig.toml` pins `[run] bun = true` so Node is not required).
- **Format everything**: `bun run format`.
- **Type contract sync**: Whenever Pydantic models in `fontcel/model/` change, run `bun run generate:types` to regenerate `web/model.generated.ts`, and commit it.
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
| Agent ergonomics, script builder, reference import, delete/restore, performance & parallel calls | `tests/test_agent_ergonomics.py`, `tests/test_agent_craft.py`, `tests/test_agent_failures.py`, `tests/test_agent_feedback.py`, `tests/test_claude_feedback_and_delete.py`, `tests/test_parallel_agents.py`, `tests/test_performance_and_tokens.py` |
| Security boundaries, upload/archive validation & script sandbox isolation | `tests/test_security_and_hygiene.py`, `tests/test_script_safety.py` |
| MCP stdio/HTTP surface, protocol eras, SEP-2640 skills & plugin bundling | `tests/test_mcp_v2.py`, `tests/test_protocol.py` |
| Live watch-only side panel (backend + Playwright host simulation) | `tests/test_panel.py`, `tests/panel-browser.mjs` |
| Manual studio Bézier editor, Characters view, canvas controls, safe areas & MCP App embed | `tests/browser.mjs` |
| Static website & recorded studio replays | `tests/site-browser.mjs` |

All test suites use isolated temporary `FONTCEL_HOME` directories and never touch `~/.fontcel`. Before a release, also run the Python suite on each supported version, in an environment of its own:

```sh
for python in 3.12 3.13 3.14; do
  uv run --isolated --locked --python $python python -m pytest -q
done
```

### Optional compiler cross-check (`fontc`)

`googlefonts/fontc` is intentionally kept out of Fontcel's runtime dependencies and used only as a development cross-check via [scripts/crosscheck_fontc.py](scripts/crosscheck_fontc.py). It compiles representative Fontcel UFO 3 and Designspace 5 exports (static Latin with marks/composites/kerning/ligatures, starter `Forma`, and 2-axis `wght`+`wdth` variable font with `avar`, `STAT`, `rvrn`, sparse master, and variable kerning) with both Fontcel and `fontc`, validates both with OTS, and distinguishes expected compiler conventions (e.g. `gasp`/`GDEF` emission, `.notdef` geometry, `U+00A0` NBSP mapping, `STAT` AxisValue generation left to `gftools gen-stat` by `fontc`, sub-2-unit `cu2qu` vs `kurbo` curve tolerance) from actionable metric, `hmtx.lsb`, outline, or HarfBuzz shaping regressions:

```sh
FONTC_BIN=/path/to/fontc uv run --locked python scripts/crosscheck_fontc.py
FONTC_BIN=/path/to/fontc uv run --locked pytest -v tests/test_fontc_crosscheck.py
```

## Deploying the website

[fontcel.com](https://fontcel.com) is the `site/` folder, served by the Cloudflare Worker in `wrangler.site.json`. Deploy it by hand, once the change is on `main` and the checks above pass, on a machine where `wrangler login` was done:

```sh
git fetch origin
git diff --exit-code origin/main -- site wrangler.site.json
git status --short -- site wrangler.site.json
```

Both must print nothing: everything in `site/` is uploaded, so it has to be what is on `main`. Other local changes do not matter and can stay. If something is listed, find out whose work it is before going on. Then deploy, and compare the live page with the committed one:

```sh
wrangler deploy --config wrangler.site.json
curl -s https://fontcel.com/ | cmp - site/index.html && echo live
```

Open the site once in a browser too. To go back, run `wrangler rollback --config wrangler.site.json`.

A second Worker, `web/redirect.mjs`, sends `http://fontcel.com` and `www.fontcel.com` to `https://fontcel.com`. Deploy it only when that file or `wrangler.redirect.json` changes, then check that both addresses answer `301`:

```sh
wrangler deploy --config wrangler.redirect.json
curl -sI http://fontcel.com/ https://www.fontcel.com/ | grep -iE '^(HTTP|location)'
```

## Preparing a beta release

1. Match the Python version in `pyproject.toml` and `fontcel/__init__.py` with its SemVer equivalent in `package.json`. Refresh the lockfile, README wheel URL and [release notes](docs/releases/v0.1.0b1.md). Name the notes file after the tag, for example `docs/releases/v0.1.0b1.md`.
2. Run the checks above on every supported Python version. Then build, and test the wheel outside the checkout:

   ```sh
   out=$(mktemp -d)
   uv build --out-dir "$out/dist"
   uv venv --python 3.13 "$out/venv"
   uv pip install --python "$out/venv" "$out"/dist/*.whl
   (cd "$out" && FONTCEL_HOME="$out/home" venv/bin/python -I "$OLDPWD/scripts/smoke_wheel.py")
   ```

   Inspect the wheel and source archive in `$out/dist` for unexpected files.
3. After publication approval, tag the reviewed tip of `main` with `v` plus the Python version and push the tag. Make a **draft prerelease** with the files you just tested, built from that commit:

   ```sh
   tag=v0.1.0b1
   (cd "$out/dist" && shasum -a 256 *.whl *.tar.gz > SHA256SUMS)
   gh release create $tag --verify-tag --draft --prerelease \
     --title "Fontcel $tag" --notes-file docs/releases/$tag.md \
     "$out"/dist/*.whl "$out"/dist/*.tar.gz "$out/dist/SHA256SUMS"
   ```

4. Check the notes and hashes before publishing the draft on GitHub. Verify the published URL from a fresh environment. No PyPI upload is involved.
