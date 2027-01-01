# Jarvis 0.8.5 public study fields

Every new field below is optional for old studies. Put these in the existing request's `evidence_plan` before framing. Their exact content is part of the approved brief. Jarvis compares their implications with the actual charges, registered dataset and attempt count. A bad shape may be refused earlier than a mismatch.

* `costs` is a nonempty list of charge objects. Each one has exactly `{"amount":"6","unit":"bps","basis":"one_side","group":"all","source":"Synthetic schedule 1"}`. Amounts are nonnegative decimal **strings**. Units are `bps`, `percent`, `fraction` or `study_unit`. A basis of `one_side` or `round_trip` specifies trading. Round trips cover both sides at half the amount each. An event's `round_trip_cost` is for both sides, in its study unit. A holding charge uses `per_period` or `per_year`, the latter divided by the method's explicit `periods_per_year`. Predictions have no costs. A single-cost event permits just one trading charge for all. Each charge names a nonblank source. Use an aggregate for components of a single rate.
* For each role, `group` is `"all"`, or `"long"` / `"short"`, or lists of exact instrument IDs such as `["A","B"]`. Use one grouping scheme per role, with no overlaps. Cover every traded side explicitly. Holding without an applicable quote must cost zero. Missing or extra payments fail. Untraded rows owe nothing. No sentence is required for these checks. Existing sentence-only studies with `cost_basis` still work.
* `attempts_elsewhere` retains `count` and `note` and may include boolean `kept_best`. The count includes unsuccessful and discarded variants. At log attachment, each existing log entry may include both `variants_tried` (nonnegative integer, positive if a result was seen) and `kept_best` (boolean). Selecting a best requires at least two variants and a seen result. Distinct structured steps contribute their full counts, even under the same design label. A smaller approved total blocks. A `kept_best: false` declaration cannot conceal an outside selection the log records. Old entries without either field remain valid.
* `dataset` optionally binds the observation dataset at design time. Copy the three fields `{"dataset_id":"...","sha256":"<64 lower-case hex>","asset_class":"equities"}` from an accessible registration. When it declares what trades, that declaration decides finance scope. It must match the topic, declared market, method and training/holdout observation dataset. Later confirmation may use a different file in the same market. Without a declared dataset use the existing topic and wording route.

Older versions may not understand new fields. Keep existing required fields such as the `round_trip_cost` scalar for an event, the cost columns for a portfolio, and `result_seen` on each log entry.

## Identify earlier experiments and correct the log

Report each grid once in `jarvis_attach_log`. Include failed and discarded variations in its `variants_tried` total. Two grids evaluated on the same day with the same description and different `design` labels count separately. A grid of two and a grid of five require seven outside attempts whether submitted together, one at a time or on successive training runs of the idea.

Without an ID, a counted step is identified by the exact combination of `at`, `what` and `design`. If two experiments share all three, give each a distinct, stable `step_id` from the first submission. Include the count and selection fields with the ID. Use 1 to 128 ASCII letters, digits, dots, underscores or hyphens, beginning with a letter or digit. The ID is scoped to the idea across its training runs. For example, these are two separate experiments on the same design.

```json
[
  {"step_id":"fit-1","at":"2015-06-01","what":"Compared windows","design":"A","rows_through":"2014-12-31","result_seen":true,"variants_tried":2,"kept_best":false},
  {"step_id":"fit-2","at":"2015-06-01","what":"Compared windows","design":"A","rows_through":"2014-12-31","result_seen":true,"variants_tried":5,"kept_best":true}
]
```

* To retry, resend the same entries, even a subset in a different order. Keep the same identifiers. Adding or dropping an ID changes the identity. Each training run still requires its own response about earlier work.
* To correct a counted step, send its complete updated entry with the original identity, date, description and design. Give the new cumulative count for that step. Correcting `fit-1` from two to three raises the outside total to eight. Both versions are recorded for review. You cannot reduce a recorded count, withdraw a selection or undo seeing a result.
* Send each identity at most once per submission. An ambiguous batch is refused in full. A later submission with the same identity is a correction or retry. If you ran a new experiment, identify it separately. Older entries without counts can still be completed by date and description.

Both decision screens quote cost sources and show exact instrument lists. `["X, Y"]` is one instrument and `["X","Y"]` is two. Repeated spaces use JSON space escapes so a browser cannot hide the distinction.

### Reporting the same look in the plan and the log

If you already disclosed a look in `earlier_looks`, use the same description in `what` and the same last data day in `rows_through` when logging that event. Jarvis pairs reports across the plan and log only when the wording and last data day agree. Each report can match at most once. A plan report and two logged steps with distinct IDs therefore show at least two looks. A different date or description stays separate.

Any look past the training cutoff still keeps the holdout closed. In the `earlier_look` finding, `number_of_reports` counts dated disclosures past the cutoff and `number_of_looks` counts matching pairs once. If the reports could overlap, `number_of_looks_is_minimum` is true. The plan has no shared event ID to prove that the reports describe the same event. The evidence shows up to ten individual reports with the original dates and any log IDs. A seen result with an unknown last data day is listed separately and still blocks opening.

## Refusals

Use `kit.store.described(exc).get("code")` on a refused operation and inspect `readiness.check(...)["blockers"]` by code. A successful study step alone does not imply a ready holdout.

* Malformed fields are `evidence_plan_invalid` (message names the field), or `log_invalid` for a malformed variant pair. These codes alone are not evidence of identifying a semantic fault.
* A conflict with the method identified before training is `brief_conflict` with `costs:` or a `result_type:` explanation about costs. Differences between the approved numerical costs and the payments are `costs_wrong` or `costs_missing`. They can stop training itself. This applies to estimates as well as confirmations.
* An understating or contradictory log is `unreported_attempts` in `readiness.check` blockers. The log must first be attached to the successful training run.
* A dataset that disagrees with the topic, market or method is `source_market` (or `market_outside_topic` for incompatible explicit market). An inaccessible, changed or substituted observation registration is `dataset_mismatch`. A registration may also be refused earlier for an invalid asset class.

## Connect a decision to its evidence

Read each source with `jarvis_get_run`. Give `jarvis_record_conclusion` the reviewed study's run ID and evidence hash, the person's explicit interpretation and a list of supporting studies in `depends_on`. Each link is an object with exactly `run_id` and `evidence_sha256`. Include the evidence actually used in the decision. A similar study in the same subject is no substitute.

For a correction, preserve both original and corrected runs. Record an inconclusive, unsupported or superseded conclusion on the earlier training run, with `replacement` containing the corrected run ID and evidence hash. The replacement must be a new version for the same order, cohort and dates. Evidence below or exactly at the strict threshold, a withdrawn source, a missing receipt or an unusable link can suspend a dependent recommendation. The historical result stays in the record. A correction grants no new observation, approval or grade.

## Plan one next step

Use `jarvis_daily` with `include_plan=true` for research suggestions alongside the existing ordered agenda. Suggestions are deterministic. The operator can also review a plan in a local, ungoverned workspace. Replace the variables below with identifiers from that workspace. Omit the basis flag for work with no prerequisites. Repeat it for each supporting result.

```powershell
python -B -m kit.research_cycle --state $folder plan
python -B -m kit.research_cycle --state $folder preview --order $order --dataset $data --basis "$source/$hash"
python -B -m kit.research_cycle --state $folder approve --order $order --dataset $data --basis "$source/$hash"
python -B -m kit.research_cycle --state $folder status --digest $digest
```

Read the entire preview and the exact training split. Interactive approval requires typing `APPROVE` and the displayed digest separated by a space. This local operator acknowledgment is unauthenticated. Governed work uses the host's signed route. A local approval is limited to one training experiment and expires after 48 hours. It grants zero holdouts, model calls or spending.

An unused approval can be cancelled with `python -B -m kit.research_cycle --state $folder revoke --digest $digest`. To consume it use `python -B -m kit.research_cycle --state $folder run --digest $digest`. The runner checks prerequisites and claims permission durably before releasing data. A lost response can be recovered from a single matching, verified training commit. Its status includes `recovered_from_journal`. If the evidence is absent or ambiguous, the claim remains spent and needs inspection. No automatic retry is authorized. No scheduler is installed.
