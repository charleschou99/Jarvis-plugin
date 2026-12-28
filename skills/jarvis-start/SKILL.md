---
name: jarvis-start
description: Start a researcher-requested study by saving its idea profile and returning a verifiable draft receipt before research begins.
---

The path of a study has two decisions of a person: they approve the brief, and they open the holdout.

1. This guide: look for earlier work, get the data ready, save the idea.
2. `research-framing`: the brief with its evidence plan and specification. `analysis-recipe` has the study types and their settings. **First decision: approve the brief.**
3. `study`: training, the log, a second calculation, a fresh review, the checks. **Second decision: accept each warning, open the holdout.** Then the verdict.

To show this path without data: `jarvis_get_example` with `whole_study: true`.

Ask what only the person knows early and all at once. Do the rest yourself.

## Look for earlier work

An explicit start authorizes profile intake and framing. For a question about how Jarvis works, explain it. If the research question itself is missing, ask for it.

Before creating or framing a free-form idea, call `jarvis_search_studies` with the researcher's question and any stated design fields. Search includes previous revisions. Paused ideas are left out; `paused_matches` points at any that would have matched. To answer a question about a parked study, recall its `profile_id` or search again with `include_paused=true`. Use the original wording first. Pass only explicit choices in `design`. Compare the hypothesis and event, market and geography, population, horizon, control and matching rule, measure and unit, costs, method, dataset and dates, and training or holdout partition. Check `requested_facets` and each candidate's `saved_facets` against the original wording and `design`. A field absent from a recollection remains unspecified. Never infer that a changed sample is covered.

Even for a likely match, state the saved scope and resolve `confirm_before_reuse` before claiming the same design. Check `conflicts` against the evidence. Treat `unresolved_fields` as hints about `unaccounted_terms`. For an unfamiliar phrase or `unstated_event`, search again with the subject in other words if useful. Keep the original constraints for the final comparison. A `related` candidate may be the same work if the wording is the only difference. If two designs still fit, ask about the distinction that matters. For a material change, name the old and requested choices and propose the smallest useful test. For a genuinely new question, explain the limits of the local search and keep the idea in intake.

Use `jarvis_recall` with the chosen profile ID and verify `evidence_scope` against the requested design, revision and dataset. Report each requested partition separately. If unspecified, give both training and holdout results when available. State missing evidence explicitly. A single run lookup confirms only that run. Keep `sibling_runs` and `conflict_run_ids` in their original scopes. Report a verified finding with its run ID, revision, sample, unit, dates, dataset, partition, costs, limitations and reopening condition. Quote a parking reason only if recorded. A paused priority alone cannot explain why. For an explicit reproduction use `reproduce=true`. Acknowledge the reproduction request in the answer, identify the source design and runs, and distinguish saved results from a new calculation. Resolve any ambiguous or missing source first. Explain the remaining approval and execution checks. Lookup never runs a reproduction. Search gives no authority to change research history.

## Get the data ready

Skip this until the person names data for the study.

- `jarvis_list_datasets` shows what is registered. To add a file, the person puts it into the folder `JARVIS_IMPORT_DIR`. Call `jarvis_register_dataset` with its `path` and `meta`: `dataset_id`, `source`, `version`, `asset_class`, `date_column`, `by` (the person's name) and `request`. Each row has to say which observation it is, in columns with these names: `instrument`, `ticker` or `isin`, with `entry_date` and `exit_date` (or `outcome_start` and `outcome_end`), or with `source_event_id`. Jarvis lists every problem of the file. Have the file corrected, never the problem hidden. Do not open the file to look at values: every look counts and has to be stated.
- Record the split before anybody looks: `jarvis_split_dataset` with `training_through` and, as `date_column`, the last day of each observation. If the column with its first day has another name than those above, give it as `entry_column`. Agree on the date with the person. Everything after it is the holdout and stays closed. A corrected or later divided file gets a new ID with `replaces`.
- Note from now on every try and every look at data, with the last date seen. The study needs this log.

## Search, if the person asks for one

If the idea still needs its score, call `jarvis_start_research` with an `operation_id`, `objective`, `max_attempts` and `study`: `{"dataset_id", "method"}`. `method` holds the settings of a portfolio or prediction method as `analysis-recipe` lists them, without `score`, but with `score_inputs`, the columns a formula may read. The search uses only the training part and keeps its last third back. It needs at least 90 training periods.

Propose one reasoned formula at a time with `jarvis_propose_experiment`: columns as `$name`, windows in periods, `Rank(x)` across the instruments of a period. Follow `next_action`. Then read `jarvis_research_report`. If it says `worth_review`, use its `for_brief` in the brief and take the mean of `later_periods` as the expected effect. Otherwise say that nothing was found. Every formula is an attempt. No outcome of a search is evidence for the idea.

## Save the idea

1. Begin with `jarvis_list_topics` and read the `research-framing` guide (available through `jarvis_get_skill`). Select a topic from the researcher's subject and question. If the match is ambiguous, ask which topic to use. If a financial question fits no topic, offer to create a topic with its market through `jarvis-create-topic`. The `general` and `software-ab` topics are for reading earlier research. If Jarvis refuses work as outside its finance-only scope, show the reason and stop. Never relabel the work to pass.
2. For a new idea, call `jarvis_frame_brief` with the topic ID, original question verbatim, and a fresh `operation_id`. This creates the idea's profile automatically, unless it repeats a saved idea: then it is refused with the saved profile IDs. Offer to revise that profile, and pass `distinct_from` with exactly those IDs only when the researcher says the idea is distinct. Include only researcher-supplied choices and leave missing fields unresolved. Fill in `universe`, and `market` when the asset class is clear, from the conversation. If it does not say which securities the idea is about, ask. Never invent either. Save unavailable calculations as an `analysis_method` description and `implementation_requirements`. Keep research clarification and execution readiness visible separately.
3. For an existing idea, retrieve its profile and frame the chosen `profile_id` and `revision`. Update changed settings through `jarvis_revise_profile` before framing. Preserve an explicitly selected discovery run and candidate when creating an idea from discovery.
4. Read the returned profile revision with `jarvis_get_profile` and the draft `run_id` with `jarvis_get_run`. Verify the original question, profile hash, and brief hash. Show the hypothesis, profile ID and revision, exact brief, draft ID, `brief_sha256`, readiness, execution readiness, and open questions.
5. On an interrupted response, retry with the same operation ID and arguments. Recover saved profiles using `jarvis_list_profiles`. Verify the returned receipt before continuing.
6. Stop at the receipt and surface unresolved choices or implementation requirements. Wait for explicit approval of the displayed brief before recording approval. Further research and execution follow the researcher's direction through the applicable Jarvis guides.
