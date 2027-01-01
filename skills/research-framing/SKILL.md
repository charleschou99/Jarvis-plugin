---
name: research-framing
description: Turn a research question or selected discovery candidate into a brief for explicit human approval.
---

Brief approval is the first of two decisions. Ask all open questions together. Preserve the subject, observation window, measure, comparison, deliverable and distinguishing test. Infer `market` only from conversation. Leave undecided fields empty and list `open_questions`. Treat unverified premises as hypotheses. Publication dates and cutoffs cannot define observation windows.

Check the structured benchmark against the question and clarifications. Never assume topic defaults. Use the saved profile ID and revision. Change settings via `jarvis_revise_profile`. For unimplemented methods put a name and description in `analysis_method`, omit `module` and specify `implementation_requirements`. See `analysis-recipe` for installed methods.

A study that can run needs in its `request` `question`, `hypothesis`, `universe`, `population`, `event_definition`, `window`, `metric`, `unit`, `benchmark` (the same as in the method), `test`, `risk`, `deliverable`, `analysis_method`, `evidence_plan`, `specification`, and `validation_criteria` with the whole number `min_sample_size` and the decimal text `mean_excess_above`. For event trades include `round_trip_cost`.

Call `jarvis_frame_brief` with `request`. If `execution_readiness` is not `ready`, revise first unless implementation is pending. Then show the brief with profile ID, revision and hash, `test_markdown` under Test, `specification_markdown`, `protocol_markdown`, `evidence_plan_markdown` including chance, draft ID and `brief_sha256`. Call `jarvis_approve_brief(draft_id, brief_sha256, reviewer)` only when the person explicitly agrees to this exact brief. Drafting or continuing grants no approval. Record changes with `jarvis_request_changes`. Include `prior_draft_id` and seek fresh approval.

## The evidence plan

`evidence_plan` says beforehand what the study can show. Without one the holdout stays shut. Fill it from the conversation and records. Show the person the rates, sources and all variants on the existing two decisions.

| Field | Form |
| --- | --- |
| `study_type` | `event`, `portfolio` or `prediction`, as the method |
| `claim` | `confirm` or `estimate`. Only `confirm` can ever lead to a validated result. It needs an agreeing independent calculation before the holdout opens |
| `expected_effect` | The mean per observation honestly expected after costs, in the study's unit, as decimal text above 0. After a search take the mean of the later periods, not the research mean |
| `effect_basis` | Its source |
| `variability`, `variability_basis` | The standard deviation per observation in the same unit, above 0, and where it comes from |
| `expected_observations` | Independent observations in the holdout: events, or periods. Never rows |
| `earlier_looks` | `[{"what", "through", "by"}]`: every look at this data by anybody, with the last date seen, or `[]` |
| `attempts_elsewhere` | Set `count` to all tries outside `search`, including discarded variants, and explain it in `note`. Add `kept_best` (true or false) when known. Include later tries of the search and all variants from other tools and jobs. Too few keeps the holdout shut |
| `dataset` | When the observation file declares what trades, copy exactly `dataset_id`, `asset_class` and `sha256` from `jarvis_list_datasets`. The registered asset class decides the market. Never infer one from an unrelated file |
| `costs` | Copy known rates from their sources. Each object has decimal text `amount`, `unit` (bps, percent, fraction or study_unit), `basis` (one_side or round_trip for trading, per_period or per_year for holding), `group` (all, long, short or a list of exact instrument IDs) and `source`. State one total rate per group and role. Omit for ranking. Never invent a charge |
| `search` | `null`, or `{"job_id", "attempt"}` from `for_brief` of the research report |
| `result_type` | `ranking` (prediction), `event_effect` or `return_before_costs` (event), `return_after_costs` (portfolio, or event with a stated cost). A prediction study never shows a profit: test a portfolio with its costs |
| `data_version` | `{"state", "note"}`: `as_first_known`, `never_revised` (trade prices), `revised_later` (corrected values used as if known then: confirms nothing) or `unknown` (stops nothing). The note says how that is known. Never guess |

```json
{"study_type": "portfolio", "claim": "confirm", "expected_effect": "0.40", "effect_basis": "Later periods", "variability": "2.5",
 "variability_basis": "Training periods", "expected_observations": 200, "earlier_looks": [{"what": "Search", "through": "2015-12-31", "by": "assistant"}],
 "attempts_elsewhere": {"count": 3, "note": "Later tries.", "kept_best": false},
 "costs": [{"amount":"5", "unit":"bps", "basis":"one_side", "group":"all", "source":"Illustrative spread"}],
 "search": {"job_id": "0123456789abcdef0123456789abcdef", "attempt": 5},
 "result_type": "return_after_costs", "data_version": {"state": "never_revised", "note": "Closing prices."}}
```

Show the chance and how to improve it. The net mean must exceed `mean_excess_above` and clearly exceed zero. Otherwise chance is at most 50%. Flag `unlikely` before approval. Suggest more independent observations or `claim: estimate`. Never inflate expected effects.

## The specification

`specification` enables independent calculation, review and validation against the method. Give exactly these clauses as objects with `kind`, using text for numbers and dates. Except for * fields, allow `not_applicable` or `judgement` with a `reason`. Conflicts block the order and name both values. Only change an agreed clause on instruction.

Common to all study types:

| Clause | Kinds and fields |
| --- | --- |
| mechanism, falsifier | statement: text |
| eligibility, exclusions | rows: rules. Keep a row if every eligibility rule holds. Leave it out if any exclusion rule holds. Never by something known only later |
| units* | unit: unit |
| assumptions | list: items |
| splits* | chronological: column, training_through. The column is the last day of each observation |
| acceptance | mean_above: value, min_sample_size. The same values as `validation_criteria` |
| tolerance* | absolute: per_event, total. How far an independent calculation may differ: only rounding, such as 0.000000001 |

A rule is `{column, op, value, reason}`, or `value_column` in place of `value`. Number ops: above, at_least, below, at_most. Date ops: after, on_or_after, before, on_or_before. Text ops: equals, not_equals, in, not_in. Without a value: is_blank, is_present.

**Event** studies have no `study_type` in the specification:

| Clause | Kinds and fields |
| --- | --- |
| identity* | unique_column: column |
| timestamps | session_date: column, meaning (announcement, publication, effective, observation), optional available_by. Dates such as 2025-01-31, or full times with a UTC offset |
| signal | event_occurrence, or threshold: rule |
| direction* | after_minus_before: expected (increase, change) |
| outcome* | paired_change: measure (the `metric`), before, after |
| comparator* | matched_control: operation (subtract), column, name. Or zero |
| aggregation* | arithmetic_mean: by (cohort) |
| weights* | equal |
| entry_exit | observation_pair: entry (the `before` column), exit (the `after` column), horizon |
| costs* | not_applied: reason |
| stopping | fixed_sample |

The installed event method compares the mean to `round_trip_cost` in study units without deducting it. Every method requires a positive mean. If a fall is expected, swap the `before` and `after` columns and turn the sign of the control.

**Portfolio** and **prediction** studies have `"study_type": "portfolio"` or `"prediction"` beside the clauses. One observation is one period:

| Clause | Portfolio | Prediction |
| --- | --- | --- |
| identity* | panel: instrument, period (the splits column), missing (refuse, leave_out) | the same |
| timestamps* | decision: decision, optional available_by | the same |
| score* | column: column. Or formula: formula, inputs | the same |
| direction* | higher_score_long: expected (positive) | score_with_outcome: expected (positive) |
| outcome* | period_return: measure (the `metric`), column | later_value: measure, column |
| comparator* | zero, or column: column | zero |
| aggregation* | arithmetic_mean: by (year) | the same |
| weights* | long_short: per_side. sign. long_only: count | equal |
| entry_exit* | period_dates: entry, exit, horizon | the same, with the outcome's start and end |
| costs* | columns: trade, last_exit, hold, between (`sold`, `held`). Omit what the data lacks, never null. Or not_applied: reason | not_applied: reason |
| stopping* | fixed_sample | the same |

Give `available_by` if a column says when the information was public. A trading claim without costs keeps the holdout shut. These two types take no `round_trip_cost`.

## A protocol, when there was a search

A result picked from a search can only be recorded as validated under a locked `protocol`. Propose one when a research job or several versions came first. Ask for each value, never suggest a limit. `null` means undecided and leads to HOLD.

| Field | Form |
| --- | --- |
| family | the name of the research family |
| primary_measure, baseline, costs, minimum_sample | the metric, benchmark, round_trip_cost and min_sample_size of the brief. costs can be `{"not_applicable": reason}` |
| folds | `{"count": N}`, `{"windows": [[first, last], ...]}` or `{"not_applicable": reason}` |
| embargo | `{"days": N, "basis": reason}` or `{"not_applicable": reason}` |
| limits | such as `{"mean_excess_change": {"minimum": 0.2}}`. Names: deflated_sharpe, probability_of_overfitting, effective_trials, mean_excess_change |
| trial_budget | the most attempts the whole family may have, with retries, failures, the tries of research jobs, those stated as made elsewhere and the holdout run |
| stopping_rule | when the search ends |
| final_holdout | `{"dataset_id": ID, "after": last training date}` |
| accepted_gaps, optional | `[{"kind": KIND, "count": N, "reason": reason}]` for history that is known to be incomplete, such as `searches_not_counted` |
| returns, optional | minimum_observations, minimum_lags, blocks, sensitivity_blocks, metric. Needed for deflated_sharpe and probability_of_overfitting |
| model_cutoff, optional | earliest, latest, evidence |

Lock deflated_sharpe or probability_of_overfitting only where the study gives a return series. A protocol changed after a result starts a new exploration.

## What the result can reach

- `exploratory`: something blocks, or the holdout was seen before.
- `historical_holdout`: a fresh holdout from before the approval, the most that existing data can give.
- `confirmed`: the claim is `confirm` and every observation starts after the approval of the design. Only this can be recorded as `validated`.

Say the highest possible one before the approval. Never promise that a past holdout is protected or will be validated, nor profit, monitoring or trading: Jarvis does none.
