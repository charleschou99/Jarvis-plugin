# Research memory, reflection and charts

## Upgrade and recovery

1. Close the clients sharing the journal. Copy the entire state directory to a private backup, including the SQLite files, profile revisions, topics, notes and reviews. Use a separate copy for a rehearsal. Do not point a demo at the live journal.
2. **Before** the upgrade, ask for the backfill described in step 4 with the version you have, if it archives analysis methods (see [Results after an analysis method changes](#results-after-an-analysis-method-changes)). It saves the code behind older studies while that code is still installed.
3. Install the same build in each client and point each launcher at the same absolute `JARVIS_STATE_DIR`. Keep the original plugin and backup together. Older versions do not display new interpretation or reflection records.
4. Ask **“Backfill my saved research outcomes and report any unreadable records.”** The host calls `jarvis_rebuild_memory`. The operation indexes supported historical studies in the existing local journal. It does not import another directory, recreate a missing study, infer an interpretation or change an approval. Retry after an interrupted transaction. Repeating a successful backfill adds no duplicates.
5. Verify one older case with `jarvis_recall` and compare its evidence hash with `jarvis_get_run`. For missing or mismatched evidence, stop relying on that result. Recover the original records from a trusted backup. If only the derived projection is damaged, rerun backfill. It cannot bless altered source records that have a different receipt.
6. To roll back, close all clients, retain a copy of the upgraded state for later investigation, restore the complete pre-upgrade backup to another directory and point the original client versions at that directory. Changes made after the backup remain in the upgraded copy. Never merge SQLite files by hand.

### Results after an analysis method changes

A completed study keeps a copy of the code that produced it: the recipe, the calculation code that runs it and the Jarvis modules they import, with a hash for each file and the Python version. The copy is stored in the journal in the same transaction as the result. If it cannot be stored, the study does not complete.

`jarvis_recall` first uses the installed code. When an upgrade changed or removed the recipe, or changed other code so that the result is no longer reproduced, it runs the saved code in a separate process and compares that result with the stored one. The `replay` field of a verified finding shows which code reproduced it: `runtime` is `installed` or `archived`, and `archive` is `study` (saved when the study ran), `backfill` (saved later) or null. If the recipe is unchanged but the installed code no longer reproduces the result, `replay.warning` says so. Look into that before you rely on new studies, because the upgrade changed how the same method calculates. A result reproduced by archived code is historical evidence. It does not approve the new method, which needs its own profile revision and approval.

| `evidence_status` | Meaning |
| --- | --- |
| `verified` | The installed or the archived method reproduced the stored result. |
| `mismatch` | The study, its receipt or its saved code was altered, or the result was not reproduced. |
| `unavailable` | The method or the code around it changed and there is no saved code to run, or part of it was removed. |
| `unverifiable` | The check did not complete, for example because the saved code crashed or took too long. Without saved code and a settled receipt, it can also mean that Jarvis cannot tell changed code from changed evidence. |

Studies from before this feature have no saved code. The backfill adds it only for a study that verifies at that moment with the installed method, so run it **before** an upgrade that changes recipes. Afterwards the original code is gone and those studies are reported as `unavailable`.

Saved code is run from a data file. Its hashes are tied to the approved brief and, for studies archived when they ran, to the outcome receipt, so damage and partial edits are caught before anything runs. Someone who can rewrite the whole journal can also rewrite the hashes. The separate process does not receive your credentials or settings, but it is not a sandbox. Set `JARVIS_ARCHIVED_REPLAY=0` before opening a journal from somebody whose code you would not run. Those studies are then reported as `unavailable`. Third-party packages and data files that a custom recipe reads are not saved.

Studies with the same saved code share one process, and other programs can use the journal while it runs. The server reuses the calculations until it restarts. One study may take 30 seconds and one request 45 seconds in total. Studies beyond that limit are `unverifiable` with a reason, and the next request continues with them. Saved code that crashes or takes too long for a study is not tried again for that study until Jarvis restarts.

### Damaged records

One damaged record does not stop the others. Lists, recall, briefings, reviews and the graph show the rest, and most name what could not be read in `unreadable`. `jarvis_get_run` shows the readable parts of a damaged run with the status `unreadable` and without an evidence hash, so nothing can be recorded or approved on it.

- A damaged record supports nothing. If a later conclusion about a study cannot be read, the earlier one is not used in its place. Record it again.
- No count becomes smaller without a word. A damaged attempt is still counted, and the history is `incomplete`, so nothing in that family can be recorded as `validated`. The same holds if the status of a study in the journal does not fit the recorded ending of its attempt (`doubtful_endings`). If an entry of the exposure register was changed or is gone, no holdout is called new. For this Jarvis reads the whole register once after each change of the file, about 0.6 seconds for a million rows and events.
- One bad item of personal memory is left out and named in `missing`, without its text. The line gives the ID and the version with which you can still forget it. If a note about priority cannot be read, it is unknown whether the idea is paused, and `jarvis_research_gaps` proposes nothing for it.
- Where Jarvis cannot go on safely, it refuses and says so. Then restore the state folder from a backup.
- `jarvis_review_research` writes no new review once a record that an earlier review used was changed or damaged, also if only one record is concerned. This is a check against tampering, so it does not leave the record out and go on. If the review itself is damaged, reading it and the list of lessons are refused too.
- A request that cannot be read gets an error at once if it is one request with an `id` that Jarvis can repeat. No answer comes to a list of requests in one line, to a notification, to the answer of a client, or if the `id` is missing, damaged, a number with a decimal point such as 7.0, longer than 1,000 characters or holds characters that cannot be printed.

**Known limit:** if the newest recorded conclusion is deleted from `interpretations.sqlite3`, nothing in that file shows it, and the conclusion before it is in force again. The loss of an earlier entry is noticed. In a register that several journals share, the loss of the newest look of another journal, together with its rows, is not noticed either.

## A fresh chat after an unsuccessful study

With a disposable journal, ask Jarvis to frame the bundled synthetic index-options question. Inspect the exact revision and brief before approving. Ask it to create a work order, split `synthetic-index-events` through 2026-06-04 and use only training. Four pairs produce a mean of −0.275 IV points. No freeze or holdout is needed. A completed calculation starts as inconclusive.

For a demonstration, state **“Record my interpretation as unsupported for this synthetic training sample because the observed mean was negative. Revisit if a separately authorized sample changes the estimate. Pause this idea.”** Only an explicit instruction records a conclusion. The interpretation is tied to a run and evidence hash. Pausing leaves the evidence intact and removes the idea from future agendas, default search results and free-text recall. Duplicate checks still include it.

Start a fresh chat immediately. Ask **“Why did we park the one-month ATM implied volatility study around index weight announcements? Use the saved study only.”** Search leaves paused ideas out, so the host sees the study in `paused_matches` and then recalls it by `profile_id` (or searches with `include_paused=true`). Expect a source run, revision, dataset, partition, estimate, limitations and the stated reopening condition. The study count should stay constant. Ask for competing results if more than one scope is relevant.

## Search before framing

For a numbered item, resolve its saved position first. For a free-form question, search local studies before creating an idea. The host can pass explicit design fields alongside the original wording. An idea profile may be untested. Only a verified, completed run can supply a measured result. Compare the event definition, population, market, controls, dates, costs, method, snapshot and partition. Request the smallest distinction that changes the next step. A requested reproduction still requires the usual review and execution checks.

### Compare a recollection with the saved study

For example, ask **“Did we ever look at what happened when stocks opened away from the previous close?”** If the journal contains both a matched-peer study and an unadjusted one, the distinction that matters is the comparator. If you say **“Matched peers, but hold for ten sessions this time,”** Jarvis should name the prior horizon and describe the extra test. It should leave the old profile and evidence intact.

**Known limit:** the search also shows the holdout results of related ideas. Whoever reads one and then changes an idea on the same data has seen that holdout. Jarvis counts looks at data, not what somebody has read.

1. Send the original wording to `jarvis_search_studies`. Supply only explicit `design` choices. A nested constraint such as `{"benchmark":{"kind":"matched_control"}}` checks the kind while leaving the matching column open. A named column, implementation hash, dataset ID, coverage boundary or partition ID must agree. An omitted value makes no assertion.
2. Inspect the leading candidates, including `sibling_runs`. Compare `requested_facets`, `saved_facets` and the saved `design` with the words used. `matched_fields` lists satisfied explicit constraints. `conflicts` flags differences or unavailable requested values. `unresolved_fields` gives possible roles for unexplained wording. These are search hints. Review `unaccounted_terms` and `unstated_event` before deciding a study changed. If necessary, try a second description while retaining the original constraints.
3. For a possible match, resolve `confirm_before_reuse`. An excess return alone leaves the comparator open. A single session may need a precise exit time. Ask only if different interpretations would change the answer. A match identifies a design and can still have evidence withheld.
4. Call `jarvis_recall` by profile ID. Match each entry in `evidence_scope.verified_runs` to its source and check the evidence hash. Give the result, run ID, revision, coverage, sample, units, costs and limitations separately for each requested partition. When no partition was specified, cover training and holdout if both exist. State any `missing_partitions`. A lookup by run ID covers only that run. Preserve conflicting findings and their scopes. Give the recorded conclusion, rationale and reopening condition. A pause alone supplies no rationale.
5. Keep a new question open for intake. For an explicit reproduction, set `reproduce=true`. Acknowledge the requested reproduction in the first answer, identify the source design and verified runs and label those results as historical. If several designs fit, clarify the source. Explain any remaining approval and execution steps. Search and recall cannot authorize or execute a new study, split, freeze or holdout.

The evidence scope groups verified successful runs from the same profile revision and data snapshot. A requested partition ID, date range or dataset digest can narrow it further. Other runs remain discoverable in `sibling_runs`. When an input digest is missing, search avoids inferring that siblings share inputs. Inspect the individual records before drawing conclusions. A successful lookup can identify a prior design even if a source result is withheld.

## Repeated lookups

Jarvis 0.8.0 keeps a bounded cache in the running server. Restarting the server clears it. Upgrading from 0.6.2 or 0.6.3 requires no journal migration or external search service.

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
