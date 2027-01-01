---
name: analysis-recipe
description: Implements and verifies a Jarvis analysis recipe when a saved research idea has calculation requirements that need code.
---

## Use an installed method if it fits

Most studies need settings and no code. Choose by what the person claims:

| Study type | Claim | Module | Example settings |
| --- | --- | --- | --- |
| `event` | Something changes around an event, against a matched control or zero | `paired_event_change` | `recipes/index-options.json` |
| `portfolio` | Holding what a score picks earns a return after costs | `portfolio_rebalance` | `recipes/portfolio_rebalance.json` |
| `prediction` | A score orders later outcomes. Nothing is traded | `prediction_rank` | `recipes/prediction_rank.json` |

`recipes/catalog.json` lists each method. Copy the example into `analysis_method` and set every column to its name in the data, or null. Without the files, write the settings below. Every method needs:

- `module` and `measure`, which is the same text as the `metric` of the brief.
- `required_inputs`: every column that is read.
- `checks` and `outputs`: lists of sentences on what must hold and what is reported.

- **Event**: `event_id` and `cohort` are fixed column names. Settings are `before`, `after` and `benchmark`: `{"kind": "matched_control", "name", "column"}` or `{"kind": "zero"}`. It charges no cost itself. The `metric` has to be a kind of return, price, spread, volatility or liquidity.
- **Portfolio**: `instrument_column`, `decision_column`, `available_column`, `entry_column`, `session_column` (the end of the period), `return_column`, `trade_cost_column`, `hold_cost_column`, optional `exit_cost_column`, `periods_per_year`, `benchmark` (`{"kind": "zero"}` or `{"kind": "column", "column"}`), and `weighting`: `long_short` with `per_side`, `long_only` with `count`, or `sign`. Returns and costs are decimal fractions. Optional `between_periods` (`held` or `sold`): for a next entry on a later day than an exit. Without it the book is sold and bought again. The unit is `percentage points per period`.
- **Prediction**: `instrument_column`, `decision_column`, `available_column`, `outcome_column`, `outcome_start_column`, `outcome_end_column`, `entry_column` equal to the start, `session_column` equal to the end, and `benchmark` `{"kind": "zero"}`. The unit is `rank correlation`.
- `score` of the last two: `{"kind": "column", "column": NAME}`, or `{"kind": "formula", "formula": TEXT}` with `score_inputs`. Dates, returns, outcomes and costs cannot be in it.
- If an instrument can lack a row in a period, set `allow_missing: true`. It goes with `missing: leave_out` in the specification.
- The higher score is always held long. For the opposite, turn the sign: `0 - $name`.

## Write a method only if none fits

1. Read the exact profile with `jarvis_get_profile`. Ask about open choices first.
2. Write `recipes/<module>.py` with a docstring and `evaluate(order, rows)`. If something is fitted, add `fit(order, training_rows)` and use `evaluate(order, rows, fitted_parameters)`: the freeze then pins the fitted values for the holdout. Write a recipe JSON beside it: `id`, `module` and everything else exactly as in `analysis_method`. Add the reviewed version to `recipes/catalog.json`, and what it does for each clause to `METHODS` in `kit/specification.py`. Without these the method and its typed briefs are refused. Private methods: see `docs/private-methods.md`.
3. Test it on made-up data, registered with `evidence: "synthetic"` in `meta` and split on the date in the brief. Cover missing values, equal scores, wrong dates and one hand calculation. Never test on a real holdout.
4. From the repository root, with the MCP dependencies: `python server.py prepare-recipe --profile PROFILE_ID --revision REVISION --recipe RECIPE.json --dataset-id DATASET_ID --file TEST_PATH --check CHECK_JSON`. `CHECK_JSON` is the test command as a JSON list. Standalone: `uv run --script run.py recipe-review`. `jarvis_review_recipe` gives a summary for its `run_id`. Read `implementation` and `patch` through `part`, then `configuration_text` and `synthetic_result`, before you explain the code.

## When a new approval is needed

Save the method in a new revision with `jarvis_revise_profile` and frame it with `jarvis_frame_brief`.

- **The design is unchanged**, only the code was added, corrected or updated: after a passed recipe review of exactly this method, also its `id` and `outputs`, call `jarvis_approve_brief` with the new draft, its hash and `carries`, the ID of the earlier approval. No new decision is made: the approval keeps its person and date. Jarvis compares the designs and names what differs.
- **Anything else changed**, also one setting, or there was no typed specification: the person approves the new brief.

A passed review is evidence about code, not about the idea.
