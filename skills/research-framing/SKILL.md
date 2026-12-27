---
name: research-framing
description: Turn a research question or selected discovery candidate into a brief for explicit human approval.
---

A brief says what will be tested and how it will be judged. Its approval is the first of only two decisions, so ask everything that is still open at once, before you show it. Preserve the subject, observation window, measure, comparison, deliverable and distinguishing test. Fill in `market` only from the conversation. Never invent a choice: record it in `open_questions` and leave the field empty. Phrase an unverified premise as a hypothesis. A publication date or packet cutoff is no observation window.

Copy a structured benchmark only if it agrees with the question and the clarifications. Topic defaults are context, not choices. Frame a saved profile by its ID and revision, and change settings with `jarvis_revise_profile`, never in the brief alone. A method that does not exist yet goes into `analysis_method` as a name and description without a `module`, with the work in `implementation_requirements`. `analysis-recipe` has the installed methods.

A study that can run needs in its `request`: `question`, `hypothesis`, `universe`, `population`, `event_definition`, `window`, `metric`, `unit`, `benchmark` (the same as in the method), `test`, `risk`, `deliverable`, `analysis_method`, `evidence_plan`, `specification`, and `validation_criteria` with the whole number `min_sample_size` and the decimal text `mean_excess_above`. An event study that is about a trade also needs `round_trip_cost`.

Call `jarvis_frame_brief` with the `request`. `readiness: review` only says that nothing is left open. If `execution_readiness` is not `ready`, the study cannot run: correct what it names in a new revision before the person sees the brief, unless the method still has to be written. Then show the brief, exactly: profile ID, revision and hash, `test_markdown` in the Test section, `specification_markdown`, `protocol_markdown`, `evidence_plan_markdown` with its chance, the draft ID and `brief_sha256`. Say which grade the result can reach at most (see the end). Call `jarvis_approve_brief(draft_id, brief_sha256, reviewer)` only when the person explicitly agrees to this brief. A request to draft or to go on is no approval. Record requested changes with `jarvis_request_changes`, and give `prior_draft_id` with the revised draft. A changed brief needs its own approval. 

## The evidence plan

`evidence_plan` says what the study can show, before there is a result. Without one a study can be trained, but its holdout stays shut. Every field is stated.

| Field | Form |
| --- | --- |
| `study_type` | `event`, `portfolio` or `prediction`, as the method |
| `claim` | `confirm` or `estimate`. Only `confirm` can ever lead to a validated result. It needs an agreeing independent calculation before the holdout opens |
| `expected_effect` | The mean per observation that is honestly expected after costs, in the study's unit, as decimal text above 0. After a search take the mean of the later periods, not the research mean |
| `effect_basis` | Its source |
| `variability`, `variability_basis` | The standard deviation per observation in the same unit, above 0, and where it comes from |
| `expected_observations` | Independent observations in the holdout: events, or periods. Never rows |
| `earlier_looks` | `[{"what", "through", "by"}]`: every look at this data by anybody, with the last date seen. `[]` if none |
| `attempts_elsewhere` | `{"count", "note"}`: every try whose result was seen and that `search` does not count. After a search that is at least `tries` of the report minus the number of the chosen attempt, plus everything in other tools and jobs. Too few keeps the holdout shut. Each raises the mark to pass |
| `search` | `null`, or `{"job_id", "attempt"}` from `for_brief` of the research report |

```json
{"study_type": "portfolio", "claim": "confirm", "expected_effect": "0.40", "effect_basis": "Mean of the later periods of the search", "variability": "2.5",
 "variability_basis": "Training periods", "expected_observations": 200, "earlier_looks": [{"what": "Search on the training part", "through": "2015-12-31", "by": "assistant"}],
 "attempts_elsewhere": {"count": 3, "note": "Three later tries of the same job."},
 "search": {"job_id": "0123456789abcdef0123456789abcdef", "attempt": 5}}
```

Show the chance and how to improve it. The mean after costs has to lie above `mean_excess_above`, and far enough above 0 to be clear. An effect not above that criterion has at most 50%. If it is `unlikely`, say so before the approval: more independent observations, or `claim: estimate`. Never raise the expected effect for a better chance.

## The specification

`specification` states the idea as typed clauses that Jarvis compares with what the method does. Without one there is no independent calculation, review or validation. Every clause is an object with a `kind`. All are required, no others, and numbers and dates are text. A clause can also be `not_applicable` or `judgement` with a `reason`, but not those marked *. A conflict blocks the work order and names both values. Change the clause only if the person changes their mind.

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

The installed event method deducts no cost itself. State the cost as `round_trip_cost` in the study's unit: the mean has to be above it. Every method looks for a mean above 0. If a fall is expected, swap the `before` and `after` columns and turn the sign of the control in the data.

**Portfolio** and **prediction** studies have `"study_type": "portfolio"` or `"prediction"` beside the clauses. An observation is one period:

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

A result picked from a search can only be recorded as validated under a locked `protocol`. Propose one whenever a research job or several versions came first. Ask for each value and never suggest a limit as if it were a default. `null` means undecided and leads to HOLD.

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

Lock deflated_sharpe or probability_of_overfitting only where the study gives a return series. A protocol that changes after a result was seen starts a new exploration.

## What the result can reach

- `exploratory`: something blocks, or the holdout was seen before.
- `historical_holdout`: a fresh holdout from before the approval, the most that existing data can give.
- `confirmed`: the claim is `confirm` and every observation starts after the approval of the design. Only this can be recorded as `validated`.

Say this before the approval. Never promise that a past holdout is protected or will be validated, nor profit, monitoring or trading: Jarvis does none.
