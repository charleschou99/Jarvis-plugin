# Research memory, reflection and charts

## Upgrade and recovery

1. Close the clients sharing the journal. Copy the entire state directory to a private backup, including the SQLite files, profile revisions, topics, notes and reviews. Use a separate copy for a rehearsal. Do not point a demo at the live journal.
2. Install the same build in each client and point each launcher at the same absolute `JARVIS_STATE_DIR`. Keep the original plugin and backup together. Older versions do not display new interpretation or reflection records.
3. Ask **“Backfill my saved research outcomes and report any unreadable records.”** The host calls `jarvis_rebuild_memory`. The operation indexes supported historical studies in the existing local journal. It does not import another directory, recreate a missing study, infer an interpretation or change an approval. Retry after an interrupted transaction. Repeating a successful backfill adds no duplicates.
4. Verify one older case with `jarvis_recall` and compare its evidence hash with `jarvis_get_run`. For missing or mismatched evidence, stop relying on that result. Recover the original records from a trusted backup. If only the derived projection is damaged, rerun backfill. It cannot bless altered source records that have a different receipt.
5. To roll back, close all clients, retain a copy of the upgraded state for later investigation, restore the complete pre-upgrade backup to another directory and point the original client versions at that directory. Changes made after the backup remain in the upgraded copy. Never merge SQLite files by hand.

## A fresh chat after an unsuccessful study

With a disposable journal, ask Jarvis to frame the bundled synthetic index-options question. Inspect the exact revision and brief before approving. Ask it to create a work order, split `synthetic-index-events` through 2026-06-04 and use only training. Four pairs produce a mean of −0.275 IV points. No freeze or holdout is needed. A completed calculation starts as inconclusive.

For a demonstration, state **“Record my interpretation as unsupported for this synthetic training sample because the observed mean was negative. Revisit if a separately authorized sample changes the estimate. Pause this idea.”** Only an explicit instruction records a conclusion. The interpretation is tied to a run and evidence hash. Pausing leaves the evidence intact and removes the idea from future agendas, default search results and free-text recall. Duplicate checks still include it.

Start a fresh chat immediately. Ask **“Why did we park the one-month ATM implied volatility study around index weight announcements? Use the saved study only.”** Search leaves paused ideas out, so the host sees the study in `paused_matches` and then recalls it by `profile_id` (or searches with `include_paused=true`). Expect a source run, revision, dataset, partition, estimate, limitations and the stated reopening condition. The study count should stay constant. Ask for competing results if more than one scope is relevant.

## Search before framing

For a numbered item, resolve its saved position first. For a free-form question, search local studies before creating an idea. The host can pass explicit design fields alongside the original wording. An idea profile may be untested. Only a verified, completed run can supply a measured result. Compare the event definition, population, market, controls, dates, costs, method, snapshot and partition. Request the smallest distinction that changes the next step. A requested reproduction still requires the usual review and execution checks.

### Compare a recollection with the saved study

For example, ask **“Did we ever look at what happened when stocks opened away from the previous close?”** If the journal contains both a matched-peer study and an unadjusted one, the distinction that matters is the comparator. If you say **“Matched peers, but hold for ten sessions this time,”** Jarvis should name the prior horizon and describe the extra test. It should leave the old profile and evidence intact.

1. Send the original wording to `jarvis_search_studies`. Supply only explicit `design` choices. A nested constraint such as `{"benchmark":{"kind":"matched_control"}}` checks the kind while leaving the matching column open. A named column, implementation hash, dataset ID, coverage boundary or partition ID must agree. An omitted value makes no assertion.
2. Inspect the leading candidates, including `sibling_runs`. Compare `requested_facets`, `saved_facets` and the saved `design` with the words used. `matched_fields` lists satisfied explicit constraints. `conflicts` flags differences or unavailable requested values. `unresolved_fields` gives possible roles for unexplained wording. These are search hints. Review `unaccounted_terms` and `unstated_event` before deciding a study changed. If necessary, try a second description while retaining the original constraints.
3. For a possible match, resolve `confirm_before_reuse`. An excess return alone leaves the comparator open. A single session may need a precise exit time. Ask only if different interpretations would change the answer. A match identifies a design and can still have evidence withheld.
4. Call `jarvis_recall` by profile ID. Match each entry in `evidence_scope.verified_runs` to its source and check the evidence hash. Give the result, run ID, revision, coverage, sample, units, costs and limitations separately for each requested partition. When no partition was specified, cover training and holdout if both exist. State any `missing_partitions`. A lookup by run ID covers only that run. Preserve conflicting findings and their scopes. Give the recorded conclusion, rationale and reopening condition. A pause alone supplies no rationale.
5. Keep a new question open for intake. For an explicit reproduction, set `reproduce=true`. Acknowledge the requested reproduction in the first answer, identify the source design and verified runs and label those results as historical. If several designs fit, clarify the source. Explain any remaining approval and execution steps. Search and recall cannot authorize or execute a new study, split, freeze or holdout.

The evidence scope groups verified successful runs from the same profile revision and data snapshot. A requested partition ID, date range or dataset digest can narrow it further. Other runs remain discoverable in `sibling_runs`. When an input digest is missing, search avoids inferring that siblings share inputs. Inspect the individual records before drawing conclusions. A successful lookup can identify a prior design even if a source result is withheld.

## Repeated lookups

Jarvis 0.7.0 keeps a bounded cache in the running server. Restarting the server clears it. Upgrading from 0.6.2, 0.6.3 or 0.6.4 requires no journal migration or external search service.

Each lookup takes a fresh read-only SQLite snapshot when possible. Jarvis verifies results against the same snapshot it fingerprints. A changed journal triggers fresh verification. Reuse also requires the bundled recipe source to match the shipped implementation, the same rounding and credential-masking settings, and verified results for all selected studies. A custom method, an unbound implementation or an unreadable result prevents reuse of the verification result. A study recorded as failed does not, because nothing is recomputed for it.

Agenda lookups also check the review database and saved profile contents. Search checks the current candidates, including any paused matches. A pause, a correction or a new interpretation can change the answer without changing the study itself.

Snapshots over 256 MiB, pending rollback journals, WAL databases and SQLite builds without snapshot support fall back to direct reads. Set `JARVIS_VERIFY_CACHE=0` before starting the server to bypass verification, agenda and search-result caching. The server still reuses pure text normalization work.

Search separates requests to recall a study from the conditions being studied. For example, a comparison with zero can describe a benchmark, while zero fees describe a cost. A new or unexplained qualifier can still produce a conservative `related` match. Check `conflicts` for detected design differences and `unaccounted_terms` for wording the matcher couldn't resolve. An empty conflict list alone doesn't establish equivalence. Compare the leading study and alternatives with the original question, then check the verified run and requested partition before reuse.

The search is local. A missing match says nothing about other journals or conversations. No text in a saved note, source, reflection or chart can approve a brief, accept a method or release a holdout.

## Review today's research

Ask **“Jarvis, review today's research.”** `jarvis_review_research` writes a reflection from the journal. Conversation text is included only when you explicitly authorize those records. Otherwise the result reports journal-only coverage. Quiet periods stay quiet. `jarvis_get_reflection` reads the latest revision, or one you name. `jarvis_restore_reflection` copies an earlier revision forward and leaves the older revisions readable. Retry an interrupted review with the same operation ID. The reflection does not change a brief, a method or an approval. A review keeps a summary of each study and leaves the observation rows in the journal. A conversation record that a review has already used cannot be replaced with different text under the same ID. Restoring a reflection does not change which lessons are adopted. Those follow the recorded lesson decisions.

## Lessons

A review can surface a scoped lesson. It remains a proposal with a source, a scope and an observable success criterion. `jarvis_list_lessons` lists proposals, or the adopted lessons in one exact scope. `jarvis_review_lesson` records an explicit decision: approve, adopt, challenge, retire or supersede. That decision does not approve a brief. `jarvis_lesson_trial` returns the synthetic transfer case for a control or lesson arm and writes nothing. `jarvis_record_lesson_attempt` stores the first scripted attempt after the human decision. A scripted trace does not show that a native host followed the lesson, and it does not authorize research.

## Visual evidence

Ask **“Why did we park this idea?”** The host calls `jarvis_view_evidence`. The call reads saved runs and selects a chart. Leave the view on `auto` unless you name one. It creates no new study and leaves approvals and priorities unchanged.

On the synthetic parked-idea comparison, the saved view records training snapshot `packet-v1` at 0.45 IV points and `packet-v2` at 0.15. The round-trip cost is 0.30 IV points. The original mean clears that cost and the revised mean does not. Event `e1` is the changed event: its matched control moves from 0.10 to 1.30. `jarvis_view_evidence` returns the resource `ui://jarvis/research-view.html` (`text/html;profile=mcp-app`). OpenUI builds the dashboard from `openui_lang`. The bundled OpenUI Lang parser resolves the component tree and tab order. Jarvis decodes each component’s data as JSON and checks every field against `view_spec` before drawing the chart. Missing or mismatched layouts show a warning and use the saved structured record. Charts load on first use and stay available when switching tabs. No network access or Node.js installation is required to view the dashboard. Rendering inside a native host is not yet verified. The tool result always includes the same figures in the readable `text_fallback`. An idea with no verified run is labeled preliminary and is not plotted as a result. A chart confers no approval or execution authority.

### Reproducing the offline parser

The single-file resource in `ui_assets/research_view.html` embeds the MIT-licensed `parse` export from `@openuidev/lang-core`. To reproduce the inline `var OpenUI` block, run these commands in an empty scratch directory.

```sh
npm init -y
npm install --ignore-scripts --no-audit --no-fund @openuidev/lang-core@0.4.1 esbuild@0.25.12
echo 'export { parse } from "@openuidev/lang-core"' | npx --no-install esbuild --bundle --minify --format=iife --global-name=OpenUI --outfile=parser.js
```

Keep the package license above the block. After an update, run `tests/check_view_host.py` from the checkout and rebuild the Claude extension with `python clients/claude/build_bundle.py`. The browser checks compare direct OpenUI parsing with the dashboard’s faster JSON decoding path.
