# Parallel work and several agents on one font

Choose the lightest level of concurrency that fits the job. Do not force subagents when one agent with batched scripts and parallel tool calls is faster and more consistent.

## Server guarantees vs. host capabilities

**What the Fontcel server guarantees (every host):**
- Disjoint glyph edits (`run_glyph_script` or `apply_edit`) from the same `expected_revision` auto-merge side by side. Each reply returns the new `revision` and `also_changed_since_you_read` listing concurrent updates.
- Conflicting edits to the same glyph fail with `STALE_REVISION` (naming the other author). Reread that glyph and redo the edit.
- Family-wide edits (`set_metrics`, `set_info`, `auto_space`, kerning, `build_accents`) require an up-to-date revision and return `WIDE` if another edit landed first.
- Concurrent SQLite writes return `BUSY`. Send the exact same call again.
- Distinct `author` names enable safe undo: `history_step(direction="undo", glyph_ids=["K"])` rolls back only those glyphs, and plain undo refuses to undo another author's step unless `include_others=true` is explicitly requested.
- Script execution runs in pre-warmed isolated workers and read/render/critique calls reuse compiled font caches, so parallel calls speed up both drawing and inspection.

**What depends on the host (check what your environment actually has):**
- **Parallel tool calls** (available in most MCP hosts): one agent emits multiple tool calls in a single turn.
- **Subagents / worker agents** (available in coding/agent harnesses like Claude Code or multi-agent Codex; usually *not* available in standard desktop chat): separate model contexts call Fontcel concurrently with distinct `author` names.

## Choosing the right pattern

1. **Up to ~35 glyphs or targeted refinements — stay in one agent.**
   - Draw 6–12 related glyphs per `run_glyph_script` so they share constants and helper functions.
   - When your host supports parallel tool calls, send 2–3 disjoint `run_glyph_script` batches in one turn from the same `expected_revision` with `include_critique=false` on intermediate calls, then run `render_specimen(mode="review")`, `critique_family`, and `render_critique` in parallel in the review turn.
   - Keeping small families in one context avoids subagent startup overhead and prevents style drift.

2. **Large repertoires (50+ glyphs, or full multi-master passes) — optional subagent fan-out when the host supports subagents.**
   - **Lead locks the DNA first.** Before spawning any worker, open `live_panel`/`open_editor`, set metrics and face info, and draw + visually approve `H`, `O`, `n`, and `o` (plus `0` if drawing figures) using `render_critique`.
   - **Assign strictly disjoint slices (2–4 workers max).** Give each worker its own character set and its own `author` name (such as `Agent caps`, `Agent lowercase`, `Agent figures`, `Agent punctuation`). Never overlap characters across workers.
   - **Keep family-wide state with the lead.** Only the lead changes metrics, face info, `auto_space`, kerning, `build_accents`, or exports. Changing metrics invalidates every worker's open revision.
   - **Give every worker the same numeric contract.** Include `project_id`, the locked `revision`, assigned characters, `author`, exact stem/bar/diagonal widths, overshoot, curve tension, terminal style, and the `render_specimen(mode="review")` + `render_critique` review requirement for its own slice.
   - **Lead runs the unified final pass.** After all workers finish, the lead reads the latest `revision`, runs `auto_space` and kerning, inspects every page of `render_specimen(mode="review")` plus `mode="text"` word proofs to fix weight or width drift between slices, and exports.
