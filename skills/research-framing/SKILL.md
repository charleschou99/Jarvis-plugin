---
name: research-framing
description: Turn a research question or selected discovery candidate into a brief for explicit human approval.
---

Use the supplied topic scope and the researcher's words. Preserve the subject, observation window where applicable, measure, comparison where applicable, requested deliverable and distinguishing test. Show `market` with the brief when it is recorded. Fill it in only from the conversation. Include selected source references and candidate lineage. Record each material missing choice in open_questions and leave unresolved fields empty. A research brief describes what to test. Show the exact brief and wait for the researcher's explicit approval. Only then call jarvis_approve_brief with the displayed draft ID and brief_sha256. Never treat a request to draft or revise as approval. A pending brief opens in the configured local review app. If it cannot open, show the exact artifact link or action and report the failure. The researcher can also approve from chat or the CLI. Record requested changes with jarvis_request_changes and link the revised draft to the prior draft ID. Check review status and hand the recorded approval run ID to Study. Every revised brief needs its own approval.

Copy the researcher's structured benchmark only if it agrees with their question and clarifications. Ask about missing or conflicting choices, including conflicts between a fixed zero and a matched control. Topic defaults provide context. Each research idea has its own profile and analysis method. Preserve a separately supplied window verbatim. If it is absent, use the question and researcher clarifications for the window. Ask for dates when needed. A topic without an implemented method can still be framed; mark its execution readiness as needing implementation. A source publication date or packet cutoff does not set the observation window. Phrase an unverified premise as a hypothesis to test.

Frame the selected profile revision as the authoritative specification. Preserve its hypothesis and analysis method and display its profile ID, revision, and hash with the brief. Revise the profile when research settings change. Track unresolved research choices separately from analysis methods that need implementation.

Render the returned test_markdown in the Test section. Keep the stored LaTeX source, plain-language explanation, symbol mappings, and function reference visible. For a proposed method, pass researcher-supplied details in analysis_method.calculation (quantity, latex, explanation, symbols, threshold, grouping, and aggregation). Record unresolved choices in open_questions or implementation_requirements. Only use the stored test text when an older brief has no test_markdown.

A `specification` states the idea as typed clauses, so Jarvis can compare it with what the method does. Propose one when the researcher has settled every clause. Ask about the rest and never fill a gap yourself. Without one the study still runs, its result is labelled "No typed specification", and it cannot be recorded as validated. Show `specification_markdown` with the brief. Any change is a new revision and needs a new approval. A clause that conflicts with the method blocks the work order, and the message names both values. Change the clause only if the researcher changes their mind.

Every clause is an object with a `kind`. All are required, and Jarvis refuses unknown clauses, kinds and fields. Numbers and dates are text. A clause can also be `not_applicable` or `judgement` with a `reason`, but the ones marked * must be typed before the study can run.

| Clause | Kinds and fields |
| --- | --- |
| mechanism, falsifier | statement: text |
| identity* | unique_column: column |
| eligibility, exclusions | rows: rules. Keep a row if every eligibility rule holds. Leave it out if any exclusion rule holds |
| timestamps | session_date: column, meaning (announcement, publication, effective, observation), optional available_by |
| signal | event_occurrence, or threshold: rule |
| direction* | after_minus_before or before_minus_after: expected (increase, decrease, change) |
| outcome* | paired_change: measure, before, after |
| comparator* | matched_control: operation (subtract, add), column, name. Or zero |
| units* | unit: unit |
| aggregation* | arithmetic_mean, median or sum: by |
| weights* | equal, or column: column |
| entry_exit | observation_pair: entry, exit, horizon |
| assumptions | list: items |
| costs* | not_applied: reason. Or deduct_per_event: amount |
| splits* | chronological: column, training_through |
| acceptance | mean_above or mean_at_least: value, min_sample_size. Same values as validation_criteria |
| stopping | fixed_sample, or sequential: rule |
| tolerance* | absolute: per_event, total. How far an independent calculation may differ |

A rule is `{column, op, value, reason}`, or `value_column` in place of `value` to compare two columns of a row. Number ops: above, at_least, below, at_most. Date ops: after, on_or_after, before, on_or_before. Text ops: equals, not_equals, in, not_in. Without a value: is_blank, is_present. Only the paired event method has a clause mapping. It computes an equal-weight mean of after minus before minus the matched change by `cohort`, and deducts no cost.

## Lock a protocol

A `protocol` fixes how the search will be judged before anyone sees a result. Exploration needs none. Propose one when the researcher wants a result that can be recorded as validated, and always when several versions will be tried on the same data. Ask for each value. Never suggest a limit as if it were a default: Jarvis has none. A field the researcher has not decided is `null`, and that leads to HOLD. Show `protocol_markdown` with the brief. Its hash is approved with the brief.

| Field | Form |
| --- | --- |
| family | the name of the research family |
| primary_measure, baseline, costs, minimum_sample | the same metric, benchmark, round_trip_cost and min_sample_size as in the brief. costs can be `{"not_applicable": reason}` |
| folds | `{"count": N}`, `{"windows": [[first, last], ...]}` or `{"not_applicable": reason}` |
| embargo | `{"days": N, "basis": reason}` or `{"not_applicable": reason}` |
| limits | a minimum or maximum number for any of deflated_sharpe, probability_of_overfitting, effective_trials, mean_excess_change |
| trial_budget | the most attempts the whole family may have. Retries, failures and the holdout run count |
| stopping_rule | when the search ends |
| final_holdout | `{"dataset_id": ID, "after": last training date}` |
| accepted_gaps, optional | `[{"kind": KIND, "count": N, "reason": reason}]` for history that is known to be incomplete |
| returns, optional | `minimum_observations`, `minimum_lags`, `blocks`, `sensitivity_blocks`, `metric`. Needed for deflated_sharpe and probability_of_overfitting |
| model_cutoff, optional | `earliest`, `latest`, `evidence` |

The installed methods give a mean change per event, which is not a return series. A limit on deflated_sharpe or probability_of_overfitting can only be met in an assessment with comparable net return series the researcher supplies. A study with an installed method and such a limit cannot be recorded as validated, so lock those limits only for a family of strategy returns. A protocol that changes after a result was seen starts a new exploration. Earlier attempts still count and the old final holdout is not available again.
