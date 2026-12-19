# Fontcel workflow measurements · 2026-12-18

These measurements compare development builds before and after each optimization. The original baselines predate this release. Use the commands below to measure a new baseline with scratch data.

## Repeat the runs

With the locked development environment, built bundles and Playwright Chromium already present, run from the checkout root on macOS or Linux.

```sh
scratch=$(mktemp -d)
export FONTCEL_HOME="$scratch/home"
export PYTHONPATH="$PWD"
.venv/bin/python scripts/benchmark_font.py 320 "$scratch/dense.ttf"
bun scripts/benchmark.mjs
bun scripts/benchmark.mjs "$scratch/dense.ttf"
.venv/bin/python scripts/benchmark_font.py 1000 "$scratch/million.ttf"
bun scripts/benchmark.mjs "$scratch/million.ttf"
```

Pass a local TTF with H and O as the argument for a natural workload. The runner creates a disposable home, copies any input there, starts a loopback server on a fresh port and removes its own data on exit. It asserts successful tool responses, revisions, partial updates and previews. Failed export QA exits nonzero and leaves the earlier JSON lines available. Set `BENCH_UI_ONLY=1` to stop after the second page. To compare two checkouts, run the same benchmark with identical input files and point `PYTHONPATH` at each checkout in turn.

Environment was a Mac16,7 with 14 CPUs, 48 GiB RAM, Darwin 27.2.0 arm64, CPython 3.13.2, Bun 1.4.5, Playwright 1.65.1 and Chromium 159.0.8154.6. Three rounds alternated baseline and candidate, each with a new process and database. Values are pooled medians for each operation. Do not infer significance from small differences. Other applications remained running, some checks ran concurrently and filesystem caches were uncontrolled.

* Startup runs from spawn to HTTP readiness, polled every 20 ms. Import, first summary, compact summary and three raw and scoped reads precede the first page. Cold open includes first compilation and analysis. Warm reopen uses a new page in the same server process.
* Open measures navigation until an active tile and editor canvas appear at 1280 × 820. Pick clicks alternating tiles four times per page, waiting for the editor label and two animation frames. Exact tile selectors avoid timing an accessibility tree scan by the test driver.
* Two advance edits each have an unchanged poll before them, then a delta, a warm comparison with Forma, review sheet and short text specimen. Edit plus delta is the median of paired sums. RPC times include response decoding and all continuations. Export includes binary QA.
* RSS is the median of each run's largest observed server sample from `ps`, excluding the browser and worker processes. Samples between operations miss transient peaks. Open bytes sum completed MCP resource bodies. Other byte counts are JSON-RPC response bodies, excluding headers.

## End-to-end results

Milliseconds before → after, except the last row. Forma has three glyphs. Dense imports 320 generated shapes with a single class rule as 322 glyphs and 102,400 specific pairs. Arial 5.010 is a local macOS font with 3,381 glyphs. No font files are bundled with this benchmark.

| Operation | Forma | Dense | Arial |
| --- | ---: | ---: | ---: |
| Startup | 383 → 384 | 383 → 404 | 383 → 404 |
| Import | — | 286 → 286 | 526 → 574 |
| First full summary | 4.8 → 4.2 | 77 → 72 | 143 → 164 |
| Raw glyph | 1.9 → 1.8 | 3.9 → 3.6 | 6.1 → 6.1 |
| Scoped characters and AV | 1.7 → 1.6 | 4.4 → 3.5 | 288 → 6.8 |
| First open | 75 → 81 | 2,342 → 1,340 | 5,263 → 4,353 |
| Reopen | 78 → 75 | 234 → 167 | 999 → 828 |
| Pick glyph | 31 → 31 | 31 → 32 | 48 → 37 |
| Unchanged poll | 2.0 → 1.7 | 1.9 → 1.8 | 2.0 → 1.9 |
| Edit plus delta | 7.6 → 7.0 | 464 → 213 | 5,383 → 1,662 |
| Warm comparison | 2.1 → 2.0 | 9.2 → 6.9 | 313 → 21 |
| Review sheet | 6.0 → 5.6 | 15.9 → 16.9 | 2,106 → 247 |
| Text specimen | 4.9 → 4.7 | 7.3 → 7.7 | 14.6 → 14.9 |
| First OTF export | 9.8 → 8.9 | 426 → 342 | QA failed both |
| Repeat OTF export | 7.9 → 7.7 | 247 → 241 | — |
| Sampled server MiB | 117 → 115 | 408 → 346 | 832 → 714 |

| Response bytes | Forma | Dense | Arial |
| --- | ---: | ---: | ---: |
| First open | 27,630 → 27,630 | 7,123,210 → 692,755 | 15,212,488 → 2,521,126 |
| Edit delta | 19,139 → 19,111 | 4,673,594 → 15,524 | 1,541,525 → 452,168 |
| Warm comparison | 4,427 → 4,427 | 129,751 → 129,751 | 1,250,807 → 397,944 |

All six Arial exports stopped at the same vertical metrics gate. Windows ascent and descent were 1,854 and 434 against outline extents of 2,060 and 665. The hhea and typo metrics also differ. No repair or QA override was applied. The earlier font measurements completed. The evaluation script's smaller Arial core sample retained composite 61.8 and critique 81 with byte-identical critique and specimen PNGs.

## What moved the results

1. The baseline profiler attributed 930 of 936 ms for a scoped read to resolving the whole family. Cold snapshots resolved it three times. Restricting resolution to requested glyphs and dependencies and reading preview coverage directly cut scoped work. Queuing unique preview builds before waiting lets ready cards finish while slower cards retry. The UI keeps keyboard navigation and the full list of buttons.
2. After the first pass, an in-process Arial review still took 1,926 ms and the first post-edit poll took 2,967 ms. Sharing resolved geometry, reducing copies and sizing bounded geometry caches to 4,096 entries brought these intermediate probes to 357 and 731 ms. A 1,024-entry cache repeatedly cleared itself during scans. Capping the parsed-document cache too tightly then made a small comparison neighbor evict the million-pair project. Reserving room for neighbors restored warm reviews from over 600 ms to 34–38 ms. Full validation, revision checking and undo still run.
3. Large state duplicated the document in text and structured responses, and metric edits resent unchanged kerning. The apps negotiate gzip and structured parts of at most 360 KiB compressed each (480 KiB of base64). A transfer pins one revision. Only negotiated deltas can omit unchanged kerning. The original response remains available. The in-process transfer cache evicts old entries at a soft 32 MiB budget and allows a single larger snapshot. Eviction or server restart requires a refresh. Hosts without decompression support use the larger original format.
4. Dense kerning spent time and memory constructing Cartesian coverage and parsing millions of individual feature statements. Track coverage by class and emit repeated specific pairs with `enum pos` so pair precedence, explicit zero overrides and RTL handling survive. Avoid inferring new kerning classes from imported specific pairs.
5. The browser results above precede one final import change. Eight fresh processes per version in alternating order narrowed the Arial import difference to 505 → 522 ms without the browser. Reusing drawn subpaths for winding tests and skipping path construction for single closed contours then cut median role classification from 59 to 45 ms with identical roles for all 3,381 glyphs. The final eight-run comparison measured 507 → 494 ms for import and 142 → 144 ms for the first summary. These follow-ups called the server directly in separate homes. Treat startup and import as roughly flat.

## Scale and agent checks

* In a separate stdio MCP rollout per version, initialization took 367 → 353 ms. A script drew four glyphs in a new project, followed by a review, Dense import, summary, comparison, full state, scripted advance edit, raw glyph verification, undo, full specimen, validation and OTF export. Cold comparison took 1,784 → 778 ms, warm comparison 6 → 7 ms, state 369 → 145 ms and export 458 → 286 ms. The sandboxed embedded editor also loaded a multi-part snapshot and followed a remote edit and selection. Panel tests used simulated hosts. Real desktop connector limits remain unverified.
* On one Arial import the full and optional `read_font(compact=true)` summaries were 66,565 and 1,838 UTF-8 bytes, or 32,822 and 526 tokens using `o200k_base` on the compact JSON text block alone. This excludes structured duplicates, images, schemas and prompt overhead. The default full response is still available.
* The 1,000-shape generator produces 1,002 imported glyphs, one million pairs and a 25,326,255-character document. In one fresh Python process per version, import the scratch TTF, read the stored family, generate `spacing.kern_features` with export names, then call `font.font_bytes(family, timestamp=1700000000)` twice. Feature source shrank from 28,688,081 to 17,789 characters. First compilation took 17.952 → 7.096 s and repeat compilation 1.764 → 0.382 s. Process high-water RSS (`resource.getrusage` on macOS) fell from 2,374 to 1,224 MiB. The two 142,560-byte OTFs were identical, SHA-256 `0ebc894757fd350aa4bac30442548c253ddb861b5d640c6e4622b8a0c1bbdfcb`.
* The final million-pair browser run opened in 8.45 s with 4,795,095 MCP body bytes, reopened in 802 ms and exported with QA in 2.53 s and 2.24 s. Memory remains substantial. Full document validation, history writes, first analysis and thousands of mounted accessible buttons still cost time. Fonts beyond the bounded geometry caches may see repeated scans.

Use `tests/test_large_workflows.py` for deterministic work bounds, chunk integrity, cache isolation and GPOS equivalence. Comparison, winding and sandboxed editor regressions live in `tests/test_compare_fonts.py`, `tests/test_import_roles.py` and `tests/browser.mjs`. Keep machine-specific timings out of pass/fail gates.

## Follow-up measurements · 2026-12-18

The second pass compared the first optimized build with further changes on the same hardware and workloads. Each build used an isolated database and identical scratch inputs. To compare two local versions, run these synthetic stdio trials in each checkout.

```sh
.venv/bin/python scripts/benchmark_agent.py
.venv/bin/python scripts/benchmark_agent.py --compact
```

### Compact responses

With 204 synthetic glyphs, the optional `run_glyph_script(compact=true)` response reduced each receipt from 2,294 to 164 text bytes. Median `o200k_base` counts in a separate three-session trial were 1,456 → 57 per text block. This excludes images, schemas, structured duplicates and other prompt content. Warnings, measured faults and script output remain available. Default calls still return both ID lists.

### Browser and agent measurements

Before → after in milliseconds, except where indicated. Medians pool operations as in the first report. Each trial uses a fresh server. Five alternating pairs covered Forma, three covered Dense and Arial, and the table shows the first pair for the million-pair stress case. Small differences are sensitive to scheduling.

| Workload | Forma | Dense | Arial | Million pairs |
| --- | ---: | ---: | ---: | ---: |
| Startup | 404 → 404 | 405 → 383 | 405 → 405 | 382 → 405 |
| Import | — | 296 → 280 | 536 → 560 | 1,662 → 1,705 |
| First full summary | 5.1 → 5.3 | 80.2 → 65.3 | 164 → 168 | 652 → 556 |
| First open | 87.7 → 79.2 | 1,346 → 843 | 4,392 → 3,930 | 8,457 → 3,066 |
| Reopen | 78.7 → 80.3 | 177 → 170 | 836 → 402 | 783 → 896 |
| Pick glyph | 31.1 → 31.0 | 30.9 → 31.3 | 47.3 → 41.4 | 31.1 → 31.0 |
| Scoped read | 1.8 → 1.9 | 4.3 → 4.7 | 7.1 → 7.2 | 18.0 → 18.3 |
| Edit | 4.4 → 4.9 | 175 → 175 | 943 → 808 | 1,365 → 1,246 |
| Edit plus delta | 7.5 → 7.9 | 214 → 191 | 1,687 → 1,158 | 1,489 → 1,293 |
| Warm comparison | 2.0 → 2.4 | 7.1 → 7.5 | 22.2 → 19.6 | 23.8 → 23.5 |
| Review sheet | 5.9 → 6.3 | 16.7 → 14.7 | 270 → 26.5 | 38.2 → 33.0 |
| Text specimen | 4.9 → 5.2 | 7.7 → 8.1 | 15.4 → 14.1 | 25.1 → 24.9 |
| First OTF export | 9.7 → 10.6 | 355 → 285 | QA failed both | 2,527 → 2,543 |
| Repeat export | 8.3 → 8.8 | 260 → 252 | — | 2,268 → 2,371 |
| Sampled server MiB | 117 → 115 | 344 → 297 | 716 → 680 | 1,348 → 1,101 |

The stdio benchmark launched a fresh server, created a project, opened the editor, scripted two batches, rendered review and text specimens after each, exported OTF, TTF and WOFF2 twice, undid the last batch and validated the result. Across five alternating sessions per version, median summed time for the 16 calls fell from 666 to 597 ms, excluding initialization. The six exports together fell from 287 to 205 ms. WOFF2 reused the TTF from the same document and timestamp, reducing median time from 62 to 36 ms. Every exported binary still went through QA.

The first script took 206 → 197 ms, but the second rose from 62 to 89 ms. A separate three-batch probe measured 35–38 ms in the warmed worker and a 27–32 ms full garbage collection during the second call on both builds. Adding a pause between batches still showed a difference. The exact cause of the stdio regression remains unresolved. No worker isolation or garbage collection settings changed.

The million-pair warm reopen slowed in both orders. Reversing the order reproduced the cold gain (9,051 → 3,136 ms), warm slowdown (864 → 930 ms) and lower sampled RSS (1,345 → 1,099 MiB). Repeat export took 2,379 → 2,476 ms. Four direct warm server reads took 26–27 → 18–22 ms to prepare and 95–97 → 94–97 ms to compress and split, with about 4.79 MB of base64 in either version. Those stages do not explain the browser regression. The remaining transport, parsing and render costs need separate profiling. No QA checks were disabled.

### Decisions and limits

* Profiling the first Arial snapshot showed two full component expansions, repeated drawing and thousands of stroke and path measurements. The compiler now accepts the studio's resolved geometry. The analysis reuses measured stems with the same contours and scan height. Outline checks skip work only where the check cannot apply. Editing still validates the complete serialized family and runs stale-revision and undo checks. Validating explicit kerning keys now recognizes two known glyph IDs directly and retains the detailed error path for malformed keys and classes.
* A first pass deferred some ink measurements, but the next review rose from 246 to 277 ms. Holding all expanded drawings brought review to 49 ms and raised sampled server RSS from 717 to 753 MiB. Reusing just the measured bounds, stems and issues from the exact document improved both. Weight and location overrides still measure their own instance. Repeated database reads share one immutable document string across caches. No expanded family is added to the review cache.
* For one million pairs, eliminating a second layout serialization reduced first compilation from 7.187 to 5.306 s but left peak memory near 1,220 MiB. Large, generated, left-to-right specific-pair lookups now compile each distinct row once, then restore full glyph coverage and specific pair sets in glyph order. Mixed classes, RTL and hand-authored feature code retain the existing compilation path. A fixed-timestamp OTF remained byte-identical to the reference above. Final first and repeat compilation took 1.898 and 0.317 s, down from 7.187 and 0.420 s. Peak process RSS fell from 1,221 to 594 MiB. Each compiler probe ran once in a fresh process.
* The full Arial import was replayed from one serialized copy to keep identifiers fixed. Fixed-timestamp OTF and TTF bytes, the critique report, studio bearings and issues, review PNGs and metadata for pages 1, 5 and 30 matched. Whole-project export still failed the same vertical metrics QA described above on both versions. The timing driver treats the failure as an error. Successful exports in other trials include QA and OTS.
* An earlier standalone initialization experiment produced 74.7 → 74.1 ms first open over ten launches per version. The earlier 75 → 81 ms difference varied across runs. The UI experiment was discarded. Full-document validation, first analysis, large snapshot decoding and binary QA remain visible costs. Desktop host behavior was exercised through sandboxed embeds and simulated hosts without connecting to any live editor.

## Review and proof workflows

The editor and agent fixtures ran in a separate checkout and disposable Fontcel homes using the existing macOS environment. These tests used the same serialized 3,381-glyph Arial fixture as above. No prior editor snapshot or critique warmed the review cache.

For each build, register the same scratch Family with `ufo.register` in a fresh process, then use the SDK's in-process `Client(server.mcp)` to call `render_specimen(mode="review", page=n)` for pages 1 through 32 in order. Time each awaited call, excluding setup and registration. The three paired trials ran baseline first, candidate first, then baseline first. Medians of the three sums were **11.79 s → 3.91 s**. Median time across pages 3–32 was **315 → 24 ms**. All 32 PNGs and existing metadata matched in every trial, excluding the two added pagination fields from comparison.

Three additional alternating pairs exercised just the first two pages. Across all six launches per version, the median cold first page was **3.08 → 3.14 s** and the second was **313 → 21 ms**. The first-page difference is small relative to the observed spread. A trial that ran full critique on page two took 1.17 s for that page and 4.88 s for the 32 calls. Instead, the standalone review keeps only the last exact document key, drawn IDs, reference stems and weight issues. It expands and checks the visible page on subsequent calls. A studio critique, when present, still takes priority. Instance overrides bypass both caches.

The original tool rejected page 33. Traversing the updated tool through page 121 returned 3,366 distinct exported drawings with no duplicates. Filtering for `HOno` went from 712 matches across 26 pages to four on one page. Glyphs with an empty primary character previously matched every string. The synthetic equivalent in `tests/test_large_workflows.py` checks access beyond page 32, secondary Unicode mappings, unencoded glyph selection, status filtering and cache invalidation.

In Chromium, a two-master HOHO fixture at a 100 px trial size measured 260 px at every weight before the change. With two HO pairs and a Black adjustment of −120 units per pair at 1,000 UPM, the live proof measured 260, 248 and 236 px at weights 400, 650 and 900. The browser regression uses a different advance with the same 12 px steps and checks the saved pair through MCP. A separate test checks the compiled widths of an explicit zero exception and its class neighbor at all three weights.
