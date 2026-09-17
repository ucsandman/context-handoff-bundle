# Changelog

## 0.5.0 - 2026-09-17

### Added
- **Passive recovery checkpoints.** A provider limit or host crash stops the model mid-turn and the session context goes with it. `checkpoint` writes an evidence ledger instead of an LLM summary: transcript location and tail hash, recent human and assistant text, and live git state. It makes no model call, so it still runs when the model is what failed. `rescue` turns the latest checkpoint into a model-neutral bootstrap for codex, antigravity, claude or a generic host, and `scripts/launch-rescue.ps1` relaunches into one of them.
- **Transcript watcher.** `context-handoff-watch` refreshes the same checkpoint from transcript writes for the case where a host hook does not fire.
- `--version` on the CLI.

### Fixed
- **`--version` no longer reports a stale number.** The version was written twice, in `pyproject.toml` and hardcoded in `__init__.py`, and only the first was bumped on a release, so this release would have published 0.5.0 reporting 0.4.0. `__version__` now reads installed metadata, leaving `pyproject.toml` the only place a release edits. The existing test compared `__version__` to itself and passed either way; a new test asserts it against `pyproject.toml` and was confirmed to fail on the hardcoded value.
- **Watcher cold start no longer takes minutes.** A first scan checkpointed every transcript ever written, at six git subprocesses each. Across 7,327 transcripts that was over 195s, long enough to miss the session the watcher exists to protect. Git state is now cached per directory within a single scan pass, the 247 transcripts in a day's window turned out to share only 10 working directories, and `--max-age-days` (default 1) skips dormant sessions. Cold start 195s to 7.8s. The watcher also persists its seen map, so a restart no longer repeats the pass rather than resuming at 1.2s.
- The checkpoint hook has its own entry point that does not import `cli`, dropping `anchors` and `jsonschema` from the hook path: 11.8ms against 89.0ms of import time, measured with `python -X importtime`. That is the whole of the win. Process startup dominates a hook invocation, so wall-clock medians (620ms against 780ms over 9 interleaved runs) carry more noise than signal. Reach it as `python -m context_handoff_bundle.checkpoint --hook-stdin`; a host still pointing at `cli checkpoint` pays the old import.
- **The checkpoint hook no longer crashes on a failed write.** Neither entry point wrapped `checkpoint()`, so an unwritable store, a stray file where the `checkpoints` directory belongs, or a stat failure exited 1 with a traceback on stderr: a recorder built to survive a failure became another thing that failed. Both paths now share `checkpoint_report`, which returns the error as data and exits 0, and a closed or non-UTF-8 stdin is caught alongside malformed JSON. Verified across four failure modes on both entry points, with the healthy path still writing a real checkpoint.
- **Concurrent checkpoints no longer raise.** The temp file was named from the target alone, so overlapping hooks writing one session opened the same `.tmp`: 31 of 200 calls raised `PermissionError` under 8 concurrent writers on Windows, and the hook entry point does not catch it. Temp names now carry pid and a counter, and the `replace` itself retries, since Windows fails that too when two writers land together. 900 concurrent calls now pass with no failures and no leftover temp files. `save_seen` shares the same helper.
- **The watcher recorded git state for the wrong repository.** `_cwd_for` walks a transcript newest-first, but its `json` guard wrapped the entire loop, so the first undecodable record returned `None` and discarded every valid older `cwd`. The newest line of a live transcript is usually a partial write, making this the normal case rather than an edge one; a `None` cwd falls back to the watcher daemon's own directory, so the checkpoint's branch, HEAD and diff described the wrong repo. Decoding is now per record, and non-object records are skipped.
- **Evidence anchors count toward the re-derive estimate.** `tokens.estimate_reread_tokens` existence-checked each raw anchor string, so every anchor authored as prose (`builder.py:59 — note`, `builder.py:59-140`, `Memory: notes.md`, `a.py (current)`) resolved to nothing and contributed 0. Real bundles anchor that way by convention, so the "re-deriving from source" figure was understated, sometimes to zero. Resolution now routes through the shared `anchors` parser, matching `drift` and `freshness`. Commit and URL anchors still contribute nothing, and a file named two ways is counted once. Affects the reported estimate only, never drift correctness.

## 0.4.0 (2026-09-01)

### Fixed
- **Per-finding evidence.** Every finding used to be attached to the first two evidence anchors in the bundle, whatever it actually said. One edit to either of those files flagged every finding stale and pushed severity to HIGH, which quietly undid the 0.3.0 "only findings whose own anchors changed" rule at generation time. Findings now link to the anchors their text cites: a path or trailing slice of it, a commit sha or its 7-char prefix, or a URL (`anchors.link_evidence`). Bare filenames link only when unique among the anchors, and `b/route.ts` never matches `ab/route.ts`. Applies to `save --notes`, `generate`, and autocontext saves (hot-file findings now link to the hot files they name).

### Changed
- A finding that cites no anchor gets an empty evidence list instead of borrowed ones. `save` reports those ids under `unanchored_findings`; `load` shows `N/M unanchored` in the Findings section confidence. Unanchored findings are not drift-checked.
- `CONTEXT_HANDOFF.md` prints `none linked` for such findings.

## 0.3.1 (2026-09-01)

### Fixed
- **Renamed files no longer go GONE.** A `git mv` (or any rename git detects) used to mark every anchor on the moved file GONE, flag its findings stale, and, because all of that file's anchors flipped at once, trip the majority-drift rule and mark recommendations unsafe. Git already reports the rename in `diff --name-status`; drift now builds an old-to-new map from those `R` lines (committed and staged), re-resolves the anchor at the new path, and re-hashes. Byte-identical moves come back `verified`, moves with edits inside the anchored range come back `changed`, and the report lists `old -> new` under "Anchors moved". Legacy bundles without a content hash report a followed rename as `changed`. Reported by kantorcodes1 on r/ClaudeCode.
- Limitation: a plain OS rename that was never staged is a deletion plus an untracked file to git, so it still reports GONE until you `git add` it.
- `__version__` was stuck at 0.1.0; now tracks `pyproject.toml`.

## 0.3.0 (2026-06-12)

### Fixed
- **False-GONE drift alarms.** Drift treated composite evidence anchors (`file.py:59 — note`, `git commit 4a135d2 on main`) as literal filesystem paths, so every anchor was reported GONE, every finding flagged stale, and severity escalated to HIGH on perfectly healthy bundles. Anchors are now parsed by a shared parser (`anchors.py`): locator split from the note, `:line`/`:start-end` suffixes stripped, URLs/commits/commands/prose classified and never existence-checked as files.
- **Basename over-matching.** A changed `b/route.ts` no longer marks an anchor on `a/route.ts` as changed; matching is exact repo-relative paths.
- **Blanket staleness flags removed.** Findings are flagged only when their own anchors changed or disappeared; recommendations only when the majority of checkable anchors drifted. Raw commit volume is reported as context, never as "everything is stale".
- Commit anchors are verified with `git cat-file -e` (a commit that is the current HEAD can no longer be reported GONE).

### Added
- **Verified anchors.** `save` now resolves each file anchor against the repo and stores a content hash of the referenced line range (`content_hash`, `resolved_path`, `line_start`/`line_end`, `verified_at_save` in `evidence_index.json`). `load` re-hashes and reports per-anchor status: `verified` / `ok` / `changed` / `gone` / `n/a`. Line-range hashing means unrelated edits elsewhere in a file do not invalidate the anchor. Still zero LLM calls.
- `save` output includes an `anchors` summary and warns about file anchors that did not resolve, so bad paths get fixed at save time instead of poisoning every future load.
- Compact drift reporting: low-impact drift (repo moved, anchors intact) collapses to two lines instead of pages of warnings.

### Changed
- Resume output deduplicated: recommendations appear once (Next Moves, not also Pressure + Drift), and Must Reverify drops items that duplicate Open Questions. Healthy loads are meaningfully smaller.
- Recommendation confidence is no longer downgraded by commit count alone.

## 0.2.0 (2026-06-10)

### Added
- **Token accounting.** Every `save` and `load` now reports estimated token costs: bundle size, resume size, and the estimated cost of re-deriving the same context from source files (`chars/4` heuristic). `load` prints a `[tokens]` summary line with the savings percentage.
- `token_estimates` block in `bundle_metadata.json` and in `save`/`load --json` output.
- `CONTEXT_HANDOFF_HOME` environment variable to relocate the global store. The test suite uses it, so running `pytest` no longer writes into your real `~/.context-handoff-bundles` store.
- GitHub Actions CI: test matrix across Ubuntu/Windows/macOS and Python 3.10-3.13.

### Fixed
- **Installed-package crash.** `templates/` and `schemas/` now ship inside the package, so `init` and schema validation work from a normal `pip install` instead of only from a repo checkout.
- Test runs previously left junk bundles in the real global store; they are now isolated to a temp directory.

## 0.1.0 (2026-04-06)

- Initial release: save/load/list/show/diff/score/prune/delete/validate/init.
- Task-aware auto-context gathering, weighted quality scoring, drift intelligence, per-section confidence, bundle comparison, operational resume output.
- Global + repo-local registry-backed stores, Claude Code slash commands.
