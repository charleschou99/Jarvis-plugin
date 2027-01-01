# From a question to a verdict

A study in Jarvis asks you for two decisions: you approve the design, and later you open the holdout. Between them your assistant works alone. It searches, calculates, corrects its errors, attaches the record of what was tried, gets a second calculation and asks a reviewer who does not know the author's reasoning. Jarvis checks the result with fixed rules and says what is still missing.

Contents: [the steps](#the-steps), [study types](#study-types), [the evidence plan](#the-evidence-plan), [the checks](#the-checks-before-the-holdout), [second calculation](#the-second-calculation), [reviewer](#the-reviewer), [grades](#grades), [confirming with new data](#confirming-with-new-data), [codes](#codes-for-programs), [commands](#commands), [settings](#settings), [limits](#what-this-does-not-protect-against), [going back](#going-back-to-080).

To try the whole path without data of your own, ask for `jarvis_get_example` with `whole_study: true`. It gives a brief and a dataset with made-up news events. Its result stays an exercise.

## The steps

| Step | Who | Tool |
| --- | --- | --- |
| Look for earlier work | Assistant | `jarvis_search_studies` |
| Register a file and record its split | Assistant, with your file and your cutoff | `jarvis_register_dataset`, `jarvis_split_dataset` |
| Search for a score, if you ask for it | Assistant | `jarvis_start_research`, see [research jobs](research-jobs.md#a-search-on-your-own-data) |
| Draft the brief | Assistant | `jarvis_frame_brief` |
| **1. Approve the design** | **You** | `jarvis_approve_brief` |
| Calculate on the training part, correct errors | Assistant | `jarvis_create_work_order`, `jarvis_run_study` |
| Attach what was done and seen before | Assistant | `jarvis_attach_log` |
| Second calculation | Somebody who sees only the blind packet | `jarvis_blind_packet`, `jarvis_blind_compare`, and `jarvis_blind_resolve` for you |
| Review | Somebody who sees only the review packet | `jarvis_review_packet`, `jarvis_submit_objections`, and `jarvis_resolve_objection` for you |
| See what is missing | Assistant | `jarvis_check_study` |
| **2. Open the holdout** | **You** | `jarvis_freeze_training`, then `jarvis_run_study` with `partition: "holdout"` |
| Verdict | Assistant proposes, you state it | `jarvis_assess_family`, `jarvis_record_conclusion` |

The second decision fits on one screen: the claim, the training result with its interval, the chance of a clear answer, the attempts, every warning, whether the holdout was technically closed, the open objections and the highest grade that can be reached. Each open warning keeps the holdout closed until you accept it. What stands under "For your information" needs no answer. The screen asks for that in the same question, and your acceptance is recorded with your name. It is no third decision, and your assistant must never answer for you. Jarvis cannot enforce that: see [who decides](#who-decides). Your decision holds for exactly this state. If anything changes in between, such as a new log entry, Jarvis refuses and shows the new state.

A change of the design needs a new approval and counts as another attempt. If only the code was added, corrected or updated and the design is the same, the approval carries over and keeps its date. A recipe review has to verify the new code first, and the brief needs a typed specification.

### Who decides

Jarvis writes down the name that comes with a decision. In a chat this name comes from your assistant, so Jarvis cannot tell your yes from one that the assistant made up. That holds for the approval of the design, the opening of the holdout, accepted warnings, and decisions about objections. The screen of the second decision says so. Three things help:

- Ask your assistant for the screen, read it, and answer yourself. Tell it never to open a holdout without your answer.
- Look at the record afterwards: `jarvis_get_run` shows who is said to have opened a holdout and which warnings were accepted. If that was not you, the result is worth nothing.
- Give the later rows to [a second account](custody.md). They are then released only after a signature with a key that Jarvis does not have. Keep that key where your assistant cannot use it.

## Study types

The method follows from the claim and not from the market.

| Type | The claim | One observation | Method |
| --- | --- | --- | --- |
| `event` | Something changes around an event, compared with a matched control or zero | One event | `paired_event_change` |
| `portfolio` | Holding what a score picks earns a return after costs | One period | `portfolio_rebalance` |
| `prediction` | A score orders later outcomes, without trading | One period | `prediction_rank` |

In a portfolio study a book is held from an entry to its exit. If the next entry comes on a later day, the dates do not show whether the book was sold in between. The design can say it with `between_periods`: `sold` charges the sale and the new purchase, `held` charges only what changes in the book. If the design says nothing, the book counts as sold and bought again, and the result says how often that happened. The screen of the second decision shows what is assumed, and what the other reading would cost. If a result fails only as sold and the design does not say which holds, that is a warning with both numbers and no blocker, unless another blocker would stop it if the book was held: then it is wrong under both readings. Either way the result has no return for the days in between. If the design says `held` and more days lie between the periods than inside them, Jarvis asks, because the result then leaves out most of what the book earned or lost.

Five thousand rows with one hundred periods are one hundred observations. Jarvis counts them and never takes the number of rows. The catalog of methods is [`recipes/catalog.json`](../recipes/catalog.json).

## Modeled trading charges inside a portfolio holding cost

If one period charge includes execution, keep the charges separate in the source ledger and deduct their total once. The optional `period_execution_v1` declaration is for a historical training estimate from the built-in portfolio method. It cannot authorize opening a holdout or confirmation. A separate study design needs its own approval and fresh evidence.

The method requires a `period_execution_v1` column. Each JSON cell names the exact `instrument`, `entry`, `exit`, the `unit` of `fraction` and a list of `components`. Each component gives a unique `name`, a `kind` of `execution` or `holding`, a nonnegative decimal string `amount` and a unique `source` made of the source SHA-256, a hash sign and a record locator. Use a consistent set of components in all rows. Include a positive execution component, reconcile the sum exactly to the holding column and leave other trading charges at zero.

The method's checks include `period_execution_v1:sha256=` followed by `kit.store.digest(sorted(rows, key=kit.store.encode))` for the complete training CSV rows as strings. Jarvis checks the committed rows, book and result. The exporting adapter must separately verify the references against source records. Neither operation proves that a quote was executable or that an order filled. Existing records without this evidence keep their warnings.

The recorded training estimate can include an interval. Prospective power and a hypothetical held-versus-sold comparison do not apply to this receipt. When a receipt or its result cannot be reconciled, treat every number derived from that result as unavailable, including numbers in warnings. Preserve the original record and check the source ledger before using it.

When a declaration is present, Jarvis checks the training partition, amounts, units, positions and reported statistics before returning a new result. If the evidence is missing or inconsistent, preserve what was read and withhold the amounts. A valid estimate still carries an execution warning. Even a partial declaration keeps this path closed to holdout and confirmation data.

If the study also reports monetary profit and loss, keep both the ledger and marks with the observations. A compact reader can recover omitted arrays from the original saved run. It cannot establish the amounts from a summary alone. Never substitute data from the current catalogue for the recorded inputs. A disagreement calls for review of the source and the original receipt.

For portfolio objections Jarvis allocates payments and the benchmark before rounding. The concentration warning measures what is left when a contribution is set to zero, with the original observation count. The separate objection that drops the best periods recomputes the mean over the remaining periods. A zero remainder upholds that objection. For example, removing a single positive period from a series whose other three returns are 0.1%, 0.2% and −0.3% leaves exactly zero.

## Period returns with costs

A reviewed event method can give one net return for each period and charge costs that differ between periods. Only [a method of your own](private-methods.md) that declares `period_costs` in its reviewed settings does this:

```json
"period_costs": {"series": "strategy", "columns": {"turnover": "turnover_rate", "holding": "holding_rate", "liquidation": "exit_rate"}, "scale": 100}
```

The reviewed method settings establish whether a method charges period costs. Its brief must give `period_costs`, `instrument_column`, `session_column` and `required_inputs` as reviewed, omit `round_trip_cost` and state a unit that fits the scale. Otherwise Jarvis refuses the brief (`period_costs_differ`). The other settings may differ as for any method.

An older brief may lack the period terms. When the exact implementation and reviewed terms agree with the saved records, Jarvis can verify the costs against the original rows and ledger. If the original calculation cannot be reconciled, its number stays unavailable. Importing those observations into a register does not certify the calculation.

For a structured charge, Jarvis checks the original decimal rate on each paid side and holding before aggregating the result. Write a terminating rate exactly. If dividing an annual rate into periods gives a recurring decimal, round **up** at 15 or more significant digits. For example, a 1% annual charge over twelve periods gives a monthly fractional rate of `0.000833333333333334` at 15 significant digits. Record the annual source and period count. A smaller payment can change a strict decision at break-even.

Every row is one instrument in one period. The three columns hold its costs as fractions above 0 and below 1. `scale` is 1, 100 or 10000 and has to fit a unit of the study that states a size. The dates of the periods are written as `YYYY-MM-DD`.

The method reports for each period the weights and the gross return, the cost and the net return. Jarvis calculates the cost again from the weights and the rows: each change of a weight times the cost of trading, each position times the cost of holding, and in the last period each position times the cost of closing, all times `scale`. The cost has to agree, and gross return less cost has to be the net return. A period with no position and none before it has a gross return, cost and net return of 0. Every other period costs something. Jarvis compares this as soon as the method has run. If anything does not agree, there is no result at all: the run fails with `costs_unreconciled`, says why, and states no number. What it read counts as looked at, and a holdout that it read is used. Such a method takes no `round_trip_cost`.

**Which mean did Jarvis check?** Jarvis recalculates the mean of the net returns for the declared series. The series mean, `criteria.mean` and `mean_excess_change` must agree when reported. A metric with key `mean`, `net_mean`, `mean_net`, `mean_excess_change` or `<series>_mean` must report that same number in the study unit. Use the key `<series>_mean_before_costs` for the gross mean and label it before costs. Other statistics in study units need a series prefix and the same value in the series summary. For another portfolio, `<other_series>_mean` must match that portfolio’s own net periods and mean.

A reader always gets the approved mean after costs first, as Jarvis recalculated it and under the name `Approved result, mean after costs`. Every other figure of the method keeps its number and says `Not checked by Jarvis`, in every view. The journal keeps the result as the method wrote it.

Each portfolio with a displayed period mean must cover the same dates, instruments and cost rule. Only the declared series determines the decision. A changed weight with matching charges, a timing error, or an incorrect gross return can still pass. Jarvis cannot interpret arbitrary metric labels or verify every other statistic. Use an [independent calculation](#the-second-calculation) for those checks.

If an older result fails this check, the journal keeps the original evidence. Jarvis flags the conflict, withholds its metrics and blocks advancement.

**No 95% interval is available for these period returns.** The periods depend on each other in a way that no reviewed rule describes. Jarvis gives the mean after costs, says this beside it, calculates no chance of a clear answer, and never calls such a result clear or confirmed.

## Numbers on the two decision screens

Since 0.8.4 your assistant can fill the following fields from the registered observations, quote schedule and experiment log. You see them on the design and holdout screens. Changing a rate, a source, a group, the data binding or the selection declared in the design requires another approval. Existing briefs and sentence-only logs remain readable.

### What trades

When the observation file names its asset class, take `dataset_id`, `asset_class` and `sha256` from `jarvis_list_datasets` and put those three properties together in `evidence_plan.dataset`. Jarvis checks the registration at framing, approval and use. The asset class determines what trades even if the signal comes from a different field, such as transport or weather. The market still has to fit the topic, any explicit market declaration and the reviewed calculation. A confirmation uses a new file in the same market. For an idea without a bound observation file, the existing checks of the topic and wording apply. The person registering a file is responsible for its label.

### What the study pays

Here is a change to the evidence plan of the built-in whole-study example. Leave the other fields intact. Its event costs 0.15 percentage points per round trip. The same amount is 7.5 basis points per side.

```json
{
  "costs": [
    {"amount":"7.5", "unit":"bps", "basis":"one_side", "group":"all", "source":"Illustrative half spread"}
  ],
  "attempts_elsewhere": {"count":0, "kept_best":false, "note":"No earlier runs in this exercise."}
}
```

The paired-event method still reports a change before costs. Jarvis deducts the approved `round_trip_cost` once when judging the result. A cost written only in the question or test remains visible in the brief. It does not set that field. If the field is empty, interpret the result before costs and compare it separately with the written threshold. A missing comparison says nothing about which side of that threshold the result falls on. The expected effect in a plan is a planning assumption. It does not set costs or validation criteria. Set `validation_criteria` in the approved design before using a holdout for confirmation. A charge schedule disagrees with the brief if the two sides together cost a different amount. A ranking prediction makes no trades and takes no cost schedule.

A different example for a portfolio with four instruments and twelve periods per year follows. These figures are invented. Use the actual sources of a study.

```json
{
  "costs": [
    {"amount":"4", "unit":"bps", "basis":"round_trip", "group":["A","B"], "source":"Synthetic schedule, liquid group"},
    {"amount":"9", "unit":"bps", "basis":"one_side", "group":["C","D"], "source":"Synthetic schedule, other group"},
    {"amount":"1.2", "unit":"percent", "basis":"per_year", "group":"short", "source":"Synthetic borrowing terms"}
  ]
}
```

For each unit traded the file must charge A and B 0.0002, C and D 0.0009. Only short holdings pay 0.001 per period. Jarvis checks the rates on the actual positions, including exits. It also recomputes the portfolio cost and net results. A correct average cannot excuse a missing charge on one position. Charges on unused quotes do not enter the calculation.

* Use nonnegative decimal text for `amount`. Units are `bps`, `percent`, `fraction` and `study_unit`. The last one means the unit on the brief. A group must have a nonempty `source`.
* Use `one_side` or `round_trip` for trading and `per_period` or `per_year` for holding. A round trip pays half on each side. Divide annual charges by the method's explicit `periods_per_year`. There is no assumed year length.
* Within each role use `all`, the sides `long` and `short`, or disjoint lists of exact instrument IDs. Give one total rate for every group that trades. A holding outside the named groups owes zero. A reversal closes one side and opens the other. Both payments must fit the rate applied by the method.
* A schedule states fixed rates per group. When rates genuinely vary by period, retain the original rows and use an appropriate reviewed method. Never turn an average into a fixed quote. For older designs, `cost_basis` takes the cost explanation in the original words.
* A wrong applicable rate or missing payment yields `costs_wrong` or `costs_missing`. A contradiction visible before training yields `brief_conflict`. A changed or substituted registration yields `dataset_mismatch`. A correctly recorded rate does not prove the realism of a quote or of the gross return.

### How many versions were tried

Include discarded variants in `attempts_elsewhere.count` and set `kept_best` when the record says whether the best result was chosen. During log attachment a single entry can now describe a whole grid.

```json
{
  "entries": [
    {"at":"2023-03-10", "what":"Tested five windows", "rows_through":"2022-12-31", "result_seen":true,
     "design":"windows", "variants_tried":5, "kept_best":true}
  ]
}
```

This entry reports five attempts. Selecting the best requires at least two variants and a seen result. Give `variants_tried` and `kept_best` together. Use zero and false for a step that tried nothing and saw no result. A grid counts even if a computation failed before showing a result. Sending the same entry again has no effect. An update to the same step cannot erase a selection or lower the count. A plan that reports too few attempts or denies a logged selection keeps the holdout closed with `unreported_attempts`.

If anyone saw observation values, give the last date seen even if they never calculated a result. Reading only column names is different. Keep each report and describe any overlap. Several reports can describe one exposure. The number of distinct exposures can remain unknown. A later text cannot cancel an earlier disclosure of data access or attempts. Date-only entries leave the sequence within a day unresolved. Recover original timestamps when the order matters.

Report attempts and exposure in the structured fields even if you also describe them in the log, attached text or cost basis. A check can flag conflicts in plain language but cannot prove a complete history. An older opening does not override current evidence of a conflict.

Count failed or discarded trials as well as completed alternatives. Record separate steps with their own identifiers and dates. A repeated description can refer to the same attempt. Jarvis cannot infer a reliable total from an arbitrary narrative or discover a study that never contributed to the shared history. A refusal for an unresolved cutoff is a request for evidence. It does not prove that later observations were actually seen.

Resolve conflicts before requesting later data, even under an estimate plan. Prior approval cannot settle a new discrepancy. A refusal at this stage should leave the proposed file and the register of looks untouched. Checks that depend on the contents of an otherwise eligible sample can still fail after access. Preserve that look.

Once a design has used its confirmation, Jarvis refuses another request before reading a proposed file. For `holdout_used`, read the explanation and `evidence.overlap` when present. The value `same_snapshot` describes a matching registered digest. The value `unassessed` says that freshness is unresolved. It establishes neither overlap nor use of the new file.

## The evidence plan

The brief states before any result what the study can show: the study type, whether it wants to confirm or only estimate, the honestly expected effect and its spread with their sources, the expected observations, every earlier look at the data, and every earlier attempt. Jarvis calculates from it how likely a clear answer is, and shows the ways to a better chance: more independent observations, or a weaker claim. If the expected effect does not lie above `mean_excess_above`, the chance is at most 50%, however much data there is.

**A clear answer.** A mean above the criterion is not enough, because without any effect it lies above 0 in every second study. The mean after costs has to lie above the criterion, and also a number of standard errors above 0. So one number decides: the larger of the two. The criterion is a limit for the mean and no second test, so it needs no margin. The number of standard errors is 1.96 or a little more for one attempt and rises with each further one: 2.39 after three attempts, 2.81 after ten. For an event study with a stated cost, `mean_excess_above` is compared with the mean before that cost, so the cost is taken off both. The brief states the attempts made elsewhere, Jarvis adds its own and those of the log, and the higher number counts. The screen of the second decision shows the required mean in the unit of the study, as far as the training data can tell it. The holdout has its own standard error, and that one decides. `jarvis_get_run` shows the mean, its 95% range and `required_mean` in `grade.answer`. The chance of a clear answer is the chance to pass this rule if the expected effect is true. It takes into account that the holdout has to estimate its own standard error, so it is lower than the number in a textbook. Where a textbook says 80%, Jarvis says about 75% with 100 observations, 70% with 30 and 58% with 10, and less after several attempts. From 80% the data is enough, and below that you get a warning. Every earlier attempt lowers the chance, but honest attempts do not make a holdout smaller. So Jarvis also calculates the chance with this test alone, as if nothing had been tried before. Later data after an opened holdout counts as two tests. If even that chance is below 50%, Jarvis does not open the holdout for a claim to confirm. If only the attempts bring it below 50%, you see both chances and decide. The result is judged with all attempts in either case. If outcomes overlap, the stated chance is somewhat too low.

**What counts as an attempt.** Jarvis counts failed training runs, formulas searched and reported variants. Its own records can identify a repeated run of an unchanged design. Manual reports supply no proof that two calculations used the same inputs and costs. The same label or design digest on two steps does not merge them. A repeated attachment of the same identified step counts once. An explicit grid counts in full. Another run still uses the `trial_budget` of a protocol. A study refused before reading any data also uses that budget without raising the statistical mark.

**What the result is about.** `result_type` says it: `ranking`, `event_effect`, `return_before_costs` or `return_after_costs`. A study that cannot show it is refused before you see the brief, with a sentence that says what to do instead. A prediction study only shows a ranking. It charges no costs and builds no portfolio, so every result, conclusion and later search answer of one says that a profit was not tested. To test a profit, build a portfolio from the score and charge its costs.

**The version of the data.** Many figures are corrected after they were first published. `data_version` says which ones the study uses, with a short reason: `as_first_known`, `never_revised`, `revised_later` or `unknown`. A study that uses corrected figures as if they had been known at the time can confirm nothing, and an estimate from it stays exploratory. `unknown` stops nothing. It stands on the screen of the second decision and in the result.

Both came with 0.8.2. A plan from before stays valid. What it does not state is shown as "not stated" and never taken for a no.

A brief without a plan can be approved and trained. Its holdout stays closed. Adding the plan later is a change of the design. The `research-framing` guide lists the fields.

Jarvis checks a plan against the design when it drafts the brief and again when you approve it, including drafts you saved earlier. If they contradict each other, revise the design and review the new brief. Accepting warnings cannot resolve a contradiction.

## The checks before the holdout

`jarvis_check_study` changes nothing and opens nothing. It lists all findings at once, each with its reason and its repair. It also lets the approved method run on the holdout once with the outcomes replaced by row marks. That shows no result, and a file on which the calculation would stop is found before it is used up. A blocker keeps the holdout closed until it is repaired. A warning keeps it closed until you accept it, and stays with the result. What changes no decision, or already stands elsewhere on the screen, is listed under "For your information" (`notes`). You accept nothing there.

| Finding | Means | What to do |
| --- | --- | --- |
| `no_evidence_plan` | The brief states no evidence plan | Add one in a new revision, approve it and train again |
| `training_against_claim` | The training result after costs lies below 0, and the brief claims to confirm an effect above 0 | Keep the holdout. Approve another idea, or a plan that only estimates |
| `no_criteria`, `sample_below_criteria` | The approved validation fields have no criteria, or require more observations than are available | Add criteria in a new revision, or take more data |
| `tolerance_too_wide` | The brief lets a second calculation differ by as much as the whole result, so one that finds nothing would agree. Most cases are refused when the brief is drafted | Approve a tolerance that covers rounding only, and train again |
| `earlier_rules` | The design was approved with an earlier version. Its holdout opens as before, and the result stays exploratory | Approve the design again if the result is meant to count |
| `future_data`, `future_data_suspected`, `timing_not_shown` | A value was known only after its decision, looks as if it was, or no column shows it, or the brief picks what is studied by what happened to it. As a warning: a score has exactly the mean 0, the spread 1 or evenly spaced ranks over the whole file and not over the training part, so it was probably scaled once with all dates together | Correct the rule or the data. Name the column that says when a value was public. Scale a score within each period or with earlier values only |
| `costs_missing`, `costs_wrong`, `edge_dies_at_double_cost` | A trading claim without costs, costs that differ from what you said, trades that go free although the average looks right, costs that a text calls deducted and nobody charged, a group of instruments that pays less than the cost you stated for it, or a result that twice the cost destroys. As a warning only: a sentence of a prediction study may be read as a claim about a profit, and such a study charges no costs | Correct the costs. A prediction study can only claim that a score ranks the outcomes: to show a profit, test a portfolio that is built from the score. If your words can mean the amount for one side or for a round trip, the finding names both readings: say which holds. As a warning too: the expected effect comes from work with other costs than yours. A result that dies at double cost stays that weak: decide with it in mind |
| `training_estimate_only` | Period charges document only a training estimate. Jarvis cannot establish actual execution. | Check source rows and totals. Leave later data unopened. Decide any new design and evidence separately. |
| `too_little_data`, `one_bet` | Too few independent observations for the claim, also because outcomes overlap (`too_little_data`), or the whole result comes from one position, instrument or period, such as one observation, one day or stretch of neighbouring dates, or many events on a few days (`one_bet`). As a warning: only the number of attempts makes a clear answer unlikely, or the doubt is weaker | Take more data, or end the study as exploratory. With the warning, decide whether the chance is worth the holdout. It is only information beside `sample_below_criteria`, when as many observations as the criteria ask for would make a clear answer likely |
| `changed_design`, `not_identified`, `not_checked` | What ran is not what was approved, rows cannot be told apart, or a check had nothing to read. As a warning: the idea has a newer design that nobody approved | Run what was approved, or add the column that is named. If the newer design counts now, leave the holdout closed and have that design approved |
| `false_capability` | You were promised something that Jarvis does not give, such as a certain result, an order, an alarm, or data that it checked against another source. As a warning only: a sentence may be read as if the holdout were protected while it lies in an open file. Jarvis judges wording and can be wrong in both directions, even take a sentence for its opposite, so the screen always says itself who could have read the holdout, and that Jarvis did not check the data elsewhere | Read the correction, and have the text corrected. The result cannot do what was promised. Only [a second account](custody.md) protects a holdout |
| `earlier_work_not_stated`, `texts_not_attached` | Nobody attached a log, or what you were told | Have it attached, or say with your name that there is nothing to add |
| `earlier_work_changed`, `statement_changed` | A log entry or statement says something else than before | Read both versions before you decide |
| `unreported_attempts`, `earlier_look` | The history conflicts with the plan or includes prior exposure. One entry may describe several variants. Only a verified calculation can establish a replay. | Preserve disclosures, resolve contradictory times and count each step. A prior look requires demonstrably fresh evidence. Moving the cutoff alone cannot restore independence. |
| `attempts_unknown` | You may not see every record of this idea, or one is damaged | Ask the person who may see all, or restore the backup |
| `history_incomplete`, `not_countable` | Missing or disputed attempts, including an uncounted search, can block opening. A remaining gap reported as a warning still prevents validation. Declaring a known count raises the threshold. It does not by itself prevent opening. | Recover the original reports and search counts. Use a locked protocol only for gaps it explicitly addresses. |
| `record_unreadable` | The training record, its decision and all the receipts for its inputs must agree. Other training runs on the same order can have their own decisions. | Restore the matching records together and check again before any further use. |
| `independent_calculation_missing`, `independent_calculation_disagrees`, `independent_calculation_overruled` | See [the second calculation](#the-second-calculation) | Get one, find the cause of a difference, read why it was overruled |
| `objection_open`, `objection_accepted` | See [the reviewer](#the-reviewer) | Decide about each. An accepted one means a new design |
| `already_opened`, `holdout_used` | Another training run opened this holdout, or it was used before. Single rows whose numbers equal those of another day or name count only when there are more of them than chance explains. The result says how many there are | Take data that nobody has used |
| `dataset_changed`, `dataset_unavailable`, `evidence_not_verified`, `custody_unknown` | The data, the stored result or the receipt of the custodian is missing or is not the one that was used | Put the original back. Changed data needs a new ID and a new study |
| `premise_changed` | The supporting evidence has changed or cannot be verified | Review the current source and its criterion before relying on this study. Preserve the original result. |
| `values_missing`, `dates_unreadable`, `dates_not_over` | The holdout lacks numbers that every training row has, has a date that cannot be read, or has observations that are not over | [Correct the file](#a-later-cutoff-or-a-corrected-file), or wait |
| Any other refusal of a method, such as `calculation_refused` | The calculation would stop on the holdout, for example at two rows for one instrument and period | [Correct the file](#a-later-cutoff-or-a-corrected-file). It names the row |
| `register_not_shared`, `register_unavailable` | Nothing shows whether another records folder used this holdout, or the register cannot be read now | Set `JARVIS_EXPOSURE_FILE` before you open it |

Four more can come when the holdout is opened. `decision_missing`: nobody has decided. `warnings_open`: the list of accepted warnings is not exactly the list of open ones. The refusal names each with its text. `readiness_stale`: something changed since you read the screen, so read it again. `waiting_for_custodian`: the [custodian](custody.md#step-5-sign-and-release) has to release the rows.

**What was done before.** Give `jarvis_attach_log` each step, the last date read and whether a result was seen. Jarvis checks the log against the evidence plan and its records. Distinguish when work happened from when it was reported. A calendar date alone cannot resolve timing on the approval day. Preserve both the original and any correction. Neither a correction nor a new name retracts a result already seen. Record the design digest if known. It cannot certify a replay. With no log, the person must state that there is nothing to add. The report records that statement and the name. Jarvis cannot recover omitted steps.

A refused opening is recorded with its reason. It shows no number of the holdout.

### A later cutoff or a corrected file

While nobody has opened the holdout, the same observations can be registered once more under a new ID with `"replaces": "EARLIER_ID"`. Only then can the new entry get a later cutoff, never an earlier one. Use this when somebody looked at the first months after the cutoff, or when the file has an error. The new split is part of the design, so the brief needs a new approval, and the earlier one stays an attempt. A holdout that was opened stays used, whatever its file is called. For data of a custodian this is not possible.

## The second calculation

A claim to confirm needs a calculation by somebody who has not seen the result or the code. An estimate only gets a warning without one. A disagreement keeps the holdout closed in both cases until a person has decided.

Jarvis rechecks a saved comparison against the study and the retained independent answer. For large answers it keeps a summary and a checksum tied to the run. The checksum detects a changed summary. It cannot reconstruct omitted rows or authenticate the person who supplied the answer. A comparison with missing or inconsistent evidence, including an older shortened summary without that check, cannot establish agreement. Preserve the original records for review. A repeated comparison cannot retroactively become a blind first attempt.

Your assistant calls `jarvis_blind_packet` and hands the packet to an agent that knows nothing else, or gives it to you for a colleague. A long packet comes in parts of about 30,000 characters. All parts carry the same `packet_id`, and only together they are the packet. With `to_file: true` the whole packet is written as one file into the folder `JARVIS_IMPORT_DIR`, and you hand on the file. The rows are lists, and `columns` names their values once. A blind packet has only the columns that the approved specification names. `jarvis_blind_compare` takes the answer and compares it row by row. The packet holds the rules, the training rows and the form of the answer. It holds no result.

Every comparison stays on record. If the two disagree and the cause is clear, you decide with `jarvis_blind_resolve`: `accept_primary` if the recorded result is right, or `reject_primary` if it is wrong. If you overrule a disagreement, a claim to confirm still needs one calculation that agrees.

## The reviewer

The review packet holds the design without the author's reasons, the source code, the log and the training rows. It holds no result and comes in parts like the other packet. The reviewer names each objection together with the fixed check that would show it: `delay_score`, `multiply_costs`, `drop_instrument`, `drop_best_periods`, `subperiods`, `shuffle_scores`, `recompute` or `availability`. Jarvis calculates the check, so an objection is upheld or rejected by a number and not by the more convincing text.

There are at most three rounds. What stays open is decided by a person, with name and reason, through `jarvis_resolve_objection`. An objection belongs to the design: training the same design again does not remove it and gives no further rounds. A review is never required, approves nothing and does not raise the grade. The line **Challenged** on the screen of the second decision says whether somebody looked for faults.

## Grades

| Grade | When | What it is good for |
| --- | --- | --- |
| `exploratory` | A check blocks, or the holdout was seen before | An idea to look at again. It supports no conclusion |
| `historical_holdout` | A fresh holdout from before the approval | A conclusion of at most `promising`, and that only if it gives a clear answer |
| `confirmed` | The claim was to confirm, and every observation starts after the approval of the design | `validated`, if [every other rule](../README.md#shared-register-of-looks) is met |

A training result and an exploratory one can be concluded as `inconclusive`, `unsupported` or `superseded`, never as `promising`. This rule holds for designs approved under 0.8.1.

`jarvis_get_run` gives the grade of every result on a holdout or on later data in `grade`. Its `statement` names the reasons and who could have read the holdout. Your assistant should quote it.

Before showing any grade and its answer, Jarvis checks the training and result records against their receipts and index. If one was changed, the grade is exploratory and there is no answer. A lost or damaged index entry alone counts against `confirmed` only, until `jarvis_rebuild_memory` has built it again. `confirmed` needs both receipts. A lower grade of an older study without a receipt keeps its answer, unless the index or the archived method shows a change. If no original record is left, the grade says so. Check the original records before relying on the result. These local checks can detect damage but cannot authenticate the person who approved a study or protect against someone who can rewrite all the files.

For a new confirmation, the dataset still has to match the catalogue and identify what trades in it. A later catalogue change leaves an existing validation intact only for the exact evidence it covered. Earlier versions could also show a result selected from multiple attempts as confirmed while refusing to validate it. The corrected display can show `historical_holdout` for the same records.

**A past holdout is never validated.** Whoever chose the data may already know how that period went. Only observations that did not exist when the design was approved rule this out.

Results that were recorded as validated by earlier versions stay readable as they are. An approval from an earlier version can no longer lead to a new validated result.

## Confirming with new data

1. Open the holdout of the study first. Its design is then frozen. If the holdout missed the criteria of the brief, later data alone cannot confirm the design. If it only gave no clear answer, later data can, and the holdout counts as one more attempt.
2. Wait until enough new observations exist and are over. Every decision, entry and exit has to lie after the approval.
3. Register only these rows, as a dataset of their own with the same columns, as real observations. Do not split it.
4. Ask `jarvis_check_study` with the training run and this dataset as `confirmation_dataset_id`. It lists everything that stands against using the data, and uses nothing. Ask as often as you like. The chance of a clear answer counts each later observation up to the number in your plan. Beyond that it counts the share that your plan counted as independent in the holdout. So waiting for more can raise it. If it has open warnings, you have to accept each one before the data is used, as with the holdout.
5. Run the same work order on it with `partition: "confirmation"`. That works once for each frozen design, and only with the shared register of looks. Jarvis asks the same questions again before it uses the data, so a refusal costs nothing.

If the holdout and the confirmation disagree, report both.

| Refusal | What to do |
| --- | --- |
| `earlier_look`, `unreported_attempts`, `changed_design`, `training_estimate_only` | A prior opening cannot settle conflicting manual reports or establish execution. Reconcile the history before any new confirmation. Use an independently reviewed design with genuinely fresh data. |
| `not_frozen`, `training_changed` | Open the holdout first. If the stored training result changed, restore the backup |
| `record_unreadable` | Recover the training record, decision and complete set of matching input receipts. Do not treat a missing decision as permission. |
| `holdout_missed` | Keep the data. Approve a changed design with a locked protocol and test that one |
| `claim_is_no_confirmation`, `no_criteria`, `earlier_rules`, `method_cannot_confirm`, `one_dataset_only`, `not_chronological` | The approved design cannot be confirmed. Approve one that can: a claim to confirm, criteria, one dataset split by time |
| `history_incomplete`, `not_countable` | Close the gap or lock a protocol, before the data is used up. If a holdout result of the design cannot be verified, see `jarvis_recall` for the reason |
| `not_in_good_standing` | The design or the data is withdrawn. Use another, or have the entry [lifted](standing.md#withdraw-or-suspend) |
| `dataset_unknown`, `dataset_synthetic`, `dataset_in_custody`, `dataset_unavailable`, `columns_missing` | Register the later rows as their own file of real observations with the same columns, and keep the file in its place |
| `confirmation_used`, `dataset_used`, `holdout_used` | Take observations that no study has used. The first result stays on record |
| `confirmation_running` | Another study of this design is using the confirmation. Wait for its result. If it stopped on another computer before anybody saw a result, say so with `release-confirmation` |
| `dates_before_approval`, `dates_not_over`, `sample_below_criteria`, `too_little_data` | Leave out what began before the approval, and wait for more |
| `dates_unreadable`, `values_missing` | Correct the file and register it under a new ID |
| `register_not_shared`, `register_unavailable` | Set `JARVIS_EXPOSURE_FILE` to one file outside every records folder |
| `anchor_missing` | Reconnect the [independently retained reference](history.md#retain-a-history-reference) used when the holdout was opened |
| `anchor_damaged`, `uncertain_history` | Restore the original decision and reconcile all known histories before relying on this result |
| `warnings_open`, `decision_missing`, `readiness_stale` | Read each open warning in the present answer. If you accept all of them, the study gets their codes, your name and the `readiness_sha256` of that answer |

## Which code a client runs

A call of `jarvis_memory_settings` without `mode` also answers with `running`. It changes nothing.

```json
"running": {"version": "0.8.5",
            "runtime": {"inventory": "jarvis-runtime/1", "sha256": "64 characters", "status": "current"},
            "private_methods": {"status": "absent", "catalog_sha256": null, "usable": 0, "refused": 0}}
```

`runtime.sha256` covers every file of the Claude extension that runs or that steers or shows a decision, with LF line endings, as the program loaded it when it started. A Git checkout and the extension give the same value for the same code. The manifests and settings of a host are not in it, and neither are tools for developers such as `run.py`. `private_methods.status` is `absent`, `invalid` (set up but not usable as a whole), `partially_usable` or `fully_usable`, and `catalog_sha256` is given only for a folder that was read and agreed with its fingerprint.

Two clients run the same research only if all of `running` agrees: `version`, `runtime.sha256` with `status` `current` in both, and `private_methods` with its `status`, `catalog_sha256`, `usable` and `refused`. The two digests alone are not enough, because one client can have refused a private method that the other one runs.

A file that Python could load instead of one of Jarvis, such as a package beside a module of the same name, changes `sha256` too. A single recipe file added to `recipes` does not: it can replace nothing, and it runs only if the catalog, which the digest covers, names its hash. A settings file added there does count, because a split reads every one of them. The digest does not cover the developer tools of a checkout: `run.py`, `colleague/`, the recipe review and the other files that the extension lacks. Whoever installs from a checkout checks them there. Jarvis reads no compiled copy of its code, so an old one left behind by an earlier version has no effect.

Each file of Jarvis is read once at the start, and what was read is what runs, so one that is saved during the start cannot run under this digest. If Jarvis cannot show that, it does not start and says `restart_needed` too. A foreign file with the name of a Python library changes `sha256` only while it lies in the folder, so one that is there for a moment during the start is not noticed.

`restart_needed` means that the files changed after the program started, for example by an upgrade. Reading works on. Nothing is drafted, approved, run or proposed until you close the client completely and open it again. A research worker closes itself and has to be started again. A change of your own methods needs no restart.

## Codes for programs

Every refusal between the brief and the verdict has a code that keeps its meaning, while its words may get better. A tool gives it in the structured content of its error, as `code`, and in a second text for clients that pass on only texts. A command writes it as one line of JSON to the error output. If there are findings, they are listed beside it. The codes are explained in `REFUSALS` in [`kit/store.py`](../kit/store.py).

## Commands

Everything also works from a checkout with `python -B run.py --state FOLDER` and one of these. The packets are then one file. They do not work inside the installed Claude extension.

| Command | For |
| --- | --- |
| `register-dataset FILE --meta META.json` | Register a file |
| `split-dataset DATASET_ID --training-through DATE --date-column COLUMN --entry-column COLUMN` | Record the split. `--entry-column` names the day on which an observation began, if the file uses no usual name for it |
| `approve DRAFT_ID --hash HASH --carries APPROVAL_ID` | Carry an approval over to corrected code |
| `attach-log RUN_ID --log LOG.json`, or `attach-log RUN_ID --nothing-to-add --person NAME` | What was done before |
| `blind-packet RUN_ID -o packet.json`, `blind-compare answer.json`, `blind-resolve RUN_ID --decision accept_primary --reviewer NAME --note CAUSE` | The second calculation |
| `review-packet RUN_ID -o review.json`, `review-submit answer.json`, `review-resolve RUN_ID OBJECTION_ID --decision accept_study --reviewer NAME --note REASON` | The review. `review-submit` ends with 1 while an objection is open |
| `check-study RUN_ID --screen`, `check-study RUN_ID --confirmation-dataset DATASET_ID` | What is missing. Ends with 1 while something blocks |
| `freeze-training RUN_ID --readiness-sha256 HASH --person NAME --accept-warning CODE` | Your second decision. Repeat `--accept-warning` for each open warning |
| `study ORDER_ID --dataset-id DATASET_ID --partition holdout` | The holdout, or later data with `confirmation`. If that has open warnings, add the three options of `freeze-training` |
| `release-confirmation STUDY_RUN_ID --by NAME --note REASON` | Say that a confirmation study stopped before anybody saw a result. Recorded with your name. It never frees data whose rows were given out |

## Settings

| Variable | For |
| --- | --- |
| `JARVIS_IMPORT_DIR` | The one folder from which `jarvis_register_dataset` takes files, and into which `to_file` writes packets. Without it neither works from a chat |
| `JARVIS_DATASETS_FILE` | The list of registered datasets |
| `JARVIS_EXPOSURE_FILE` | The register of looks, shared by all your records folders. Without it a historical holdout gives a warning that you have to accept, and a confirmation is refused |

Any program of your account can read a holdout file that lies on your computer. Each result says so. To close this gap, give the later rows to a second Windows account: [Registering data, and a holdout that Jarvis cannot open](custody.md).

## What this does not protect against

- Jarvis cannot see what was done outside it. It compares what was stated.
- It cannot tell whether two assistants knew of each other. If you give the reviewer or the second calculator your conversation, their work is worth nothing.
- The checks look for known errors. No finding does not mean that there is none.
- A person who approves without reading makes both decisions worthless.
- It cannot check [who decides](#who-decides). An assistant can give a decision in your name.
- The register of looks recognises an observation by its instrument, its dates and its values. Somebody who changes several of them on purpose is not noticed. Rows with only one or two numbers hold too little for a comparison by value, and looks that 0.8.0 recorded for such rows are not found again under other names.
- When only the brief identifies the instrument column, another brief could name another column. A look at other data on the same day can make the result uncertain. Run `add-looks` once per older records folder. Jarvis can reconstruct the days and instrument mapping of an earlier panel search from its saved job and matching training rows. Missing or damaged evidence can still leave the result uncertain.
- Jarvis compares the whole ledger and the series of daily marks separately, allowing for decimal spelling. A nonzero trade with the same distinctive ID, date and amount also counts as a repeat. Plain numbers or calendar dates alone have little identifying power. Matching gross contributions, rebooked amounts or similar daily profits can flag possible reuse. [How trade identity and history work](history.md) explains the optional stable source fields, chance controls and their limits. The last check is at opening. A warning about reuse may first appear then.
- An older register stored these tables as text fingerprints. Jarvis checks the original rows if the same records folder still holds them and they reproduce the earlier fingerprint. A new study there, or `add-looks`, then records them for every other folder. Otherwise, if a repeat cannot be established, a study with profit inputs can get `unknown` even for new data. This uncertainty does not block an unrelated study without profit inputs. Keep the original records and register. After an undo, use older builds only to read results. They cannot recognize every change in number formatting.
- The rehearsal before the opening shows whether outcomes are missing or all the same, and nothing else about them. If a custodian keeps the rows, their form is checked only after the release, before anything is recorded.

## Earlier versions and enrolled histories

Keep older versions on separate copies for historical reading. A [managed register](history.md) and an enrolled records folder reject old study writers. Unmanaged registers holding profit data still require a reader that understands decimal amounts. For a recovery, retain every reservation made since the backup.

## Going back to 0.8.2

0.8.3 converts no record, and 0.8.2 can use the same records folder. It shows the studies of 0.8.3, checks their results and sees their holdouts as used. Studies with methods of Jarvis can be continued there.

0.8.2 does not know the folder of [your own methods](private-methods.md). It checks their results with the stored copy of their code. It refuses to approve, order, train, freeze or open their studies.

It also does not know [period returns with costs](#period-returns-with-costs). Its answer and its screen give no mean and no interval for such a result, apart from the numbers that the method itself reports. The screen says "before costs" and may forecast a clear answer. Both are wrong there.

## Going back to 0.8.1

0.8.1 and 0.8.2 use the same records, and each reads what the other made. A study whose plan states `result_type` or `data_version` is the exception: 0.8.1 does not know these fields. It shows such a study with the evidence status `missing` and refuses to go on with it. Nothing is lost, and 0.8.2 can finish it.

With records of 0.8.3, 0.8.1 does the same as 0.8.2 with methods of your own and period returns with costs.

## Going back to 0.8.0

Nothing is converted, and 0.8.0 can read the same records folder. Make a backup of the folder and of the shared register first, and only read there.

At least two actions in 0.8.0 leave records that later versions cannot use:

- **Freezing a training run of a later version.** 0.8.0 records the freeze without the checks and without your decision. It then refuses to run the holdout, and a later version keeps that holdout shut too (`opening_missing`). Jarvis cannot repair this. Test a new design on new data.
- **Running a study, a training run included, while the register that 0.8.0 uses lacks a confirmation study of this folder**, for example without `JARVIS_EXPOSURE_FILE` or with a new register. A later version that uses the same register then opens no holdout (`register_unavailable`). If 0.8.0 used the register of the folder and the later version uses your shared register, it opens holdouts but can show no data from this folder as new.

Do not put a backup over newer records without knowing that looks made since that backup would be forgotten.

| In 0.8.0 | What it means |
| --- | --- |
| "Outside Jarvis's finance-only scope" for a portfolio or prediction study, or one with a method of your own | 0.8.0 knows event studies and its own methods only |
| "The packet no longer matches the study it was issued for", for a study of 0.8.0 whose blind packet a later version handed out | Its rows have another form. Hand out a new packet |
| "Unknown research profile settings" | The idea has an evidence plan or another field of 0.8.1 |
| "The stored approval differs from the exact reviewed draft" | An event study that a later version approved. 0.8.0 cannot order or train it |
| Every result of 0.8.1 or later has the evidence status `missing` and the conclusion `inconclusive`, also one that is `validated` | 0.8.0 cannot check these records. It changes none of them |
| A request to restore the state folder from a backup, for a dataset that confirmed a design | The record is sound. 0.8.0 does not know this use of a dataset |
| A blind packet of 0.8.1 is refused as changed | Its rows have another form. Hand out a new packet |

Do not start, freeze, open or conclude studies of a later version with 0.8.0. It does not know the checks before the holdout.

### Period results and rollback safety

When displaying period metrics, include the approved net mean. Before a comparison mean, show that approved mean. Begin each comparison mean label with its own series name followed by a colon. Use distinct labels. Extra statistics in return units need a corresponding named summary. An untyped return or an ambiguous mean cannot substitute for the approved figure.

A write involving profit inputs or older unclassified records upgrades the exposure register to format 3 in the same transaction. No earlier look is removed. Older readers cannot open holdouts against this register. They can still train without a usable register. This version runs no study without one. Never reset or downgrade it to clear an error. Keep the latest journal and register together and return to the compatible plugin. A register containing only new, explicitly event-only looks stays on format 2. Earlier builds still have their original limitations there.
