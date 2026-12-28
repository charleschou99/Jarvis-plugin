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

The second decision fits on one screen: the claim, the training result with its interval, the chance of a clear answer, the attempts, every warning, whether the holdout was technically closed, the open objections and the highest grade that can be reached. Each open warning keeps the holdout closed until you accept it. The screen asks for that in the same question, and your acceptance is recorded with your name. It is no third decision, and your assistant must never answer for you. Jarvis cannot enforce that: see [who decides](#who-decides). Your decision holds for exactly this state. If anything changes in between, such as a new log entry, Jarvis refuses and shows the new state.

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

## The evidence plan

The brief states before any result what the study can show: the study type, whether it wants to confirm or only estimate, the honestly expected effect and its spread with their sources, the expected observations, every earlier look at the data, and every earlier attempt. Jarvis calculates from it how likely a clear answer is, and shows the ways to a better chance: more independent observations, or a weaker claim. If the expected effect does not lie above `mean_excess_above`, the chance is at most 50%, however much data there is.

**A clear answer.** A mean above the criterion is not enough, because without any effect it lies above 0 in every second study. The mean after costs has to lie above the criterion, and also a number of standard errors above 0. So one number decides: the larger of the two. The criterion is a limit for the mean and no second test, so it needs no margin. The number of standard errors is 1.96 or a little more for one attempt and rises with each further one: 2.39 after three attempts, 2.81 after ten. For an event study with a stated cost, `mean_excess_above` is compared with the mean before that cost, so the cost is taken off both. The brief states the attempts made elsewhere, Jarvis adds its own and those of the log, and the higher number counts. The screen of the second decision shows the required mean in the unit of the study, as far as the training data can tell it. The holdout has its own standard error, and that one decides. `jarvis_get_run` shows the mean, its 95% range and `required_mean` in `grade.answer`. The chance of a clear answer is the chance to pass this rule if the expected effect is true. It takes into account that the holdout has to estimate its own standard error, so it is lower than the number in a textbook. Where a textbook says 80%, Jarvis says about 75% with 100 observations, 70% with 30 and 58% with 10, and less after several attempts. From 80% the data is enough, and below that you get a warning. Every earlier attempt lowers the chance, but honest attempts do not make a holdout smaller. So Jarvis also calculates the chance with this test alone, as if nothing had been tried before. Later data after an opened holdout counts as two tests. If even that chance is below 50%, Jarvis does not open the holdout for a claim to confirm. If only the attempts bring it below 50%, you see both chances and decide. The result is judged with all attempts in either case. If outcomes overlap, the stated chance is somewhat too low.

**What counts as an attempt.** Every training run, also a failed one, every formula of a search on this data, and every try in the log. A second run of an unchanged design is one try for the mark. In the log only its label says that the design was the same, so you are told how many runs were counted as one when that makes the plan fit. A second run still uses up the `trial_budget` of a protocol. So does a study that was refused before it read any data, and it adds nothing to the mark.

A brief without a plan can be approved and trained. Its holdout stays closed. Adding the plan later is a change of the design. The `research-framing` guide lists the fields.

## The checks before the holdout

`jarvis_check_study` changes nothing and opens nothing. It lists all findings at once, each with its reason and its repair. It also lets the approved method run on the holdout once with the outcomes replaced by row marks. That shows no result, and a file on which the calculation would stop is found before it is used up. A blocker keeps the holdout closed until it is repaired. A warning keeps it closed until you accept it, and stays with the result.

| Finding | Means | What to do |
| --- | --- | --- |
| `no_evidence_plan` | The brief states no evidence plan | Add one in a new revision, approve it and train again |
| `training_against_claim` | The training result after costs lies below 0, and the brief claims to confirm an effect above 0 | Keep the holdout. Approve another idea, or a plan that only estimates |
| `no_criteria`, `sample_below_criteria` | The brief states no criteria, or asks for more observations than there are | Add criteria in a new revision, or take more data |
| `tolerance_too_wide` | The brief lets a second calculation differ by as much as the whole result, so one that finds nothing would agree. Most cases are refused when the brief is drafted | Approve a tolerance that covers rounding only, and train again |
| `earlier_rules` | The design was approved with an earlier version. Its holdout opens as before, and the result stays exploratory | Approve the design again if the result is meant to count |
| `future_data`, `future_data_suspected`, `timing_not_shown` | A value was known only after its decision, looks as if it was, or no column shows it, or the brief picks what is studied by what happened to it. As a warning: a score has exactly the mean 0, the spread 1 or evenly spaced ranks over the whole file and not over the training part, so it was probably scaled once with all dates together | Correct the rule or the data. Name the column that says when a value was public. Scale a score within each period or with earlier values only |
| `costs_missing`, `costs_wrong`, `edge_dies_at_double_cost` | A trading claim without costs, costs that differ from what you said, trades that go free although the average looks right, costs that a text calls deducted and nobody charged, a group of instruments that pays less than the cost you stated for it, or a result that twice the cost destroys. As a warning only: a sentence of a prediction study may be read as a claim about a profit, and such a study charges no costs | Correct the costs. A prediction study can only claim that a score ranks the outcomes: to show a profit, test a portfolio that is built from the score. If your words can mean the amount for one side or for a round trip, the finding names both readings: say which holds. As a warning too: the expected effect comes from work with other costs than yours. A result that dies at double cost stays that weak: decide with it in mind |
| `too_little_data`, `one_bet` | Too few independent observations for the claim, also because outcomes overlap (`too_little_data`), or the whole result comes from one position, instrument or period, such as one observation, one day or stretch of neighbouring dates, or many events on a few days (`one_bet`). As a warning: only the number of attempts makes a clear answer unlikely, or the doubt is weaker | Take more data, or end the study as exploratory. With the warning, decide whether the chance is worth the holdout |
| `changed_design`, `not_identified`, `not_checked` | What ran is not what was approved, rows cannot be told apart, or a check had nothing to read. As a warning: the idea has a newer design that nobody approved | Run what was approved, or add the column that is named. If the newer design counts now, leave the holdout closed and have that design approved |
| `false_capability` | You were promised something that Jarvis does not give, such as a certain result, an order, an alarm, or data that it checked against another source. As a warning only: a sentence may be read as if the holdout were protected while it lies in an open file. Jarvis judges wording and can be wrong in both directions, even take a sentence for its opposite, so the screen always says itself who could have read the holdout, and that Jarvis did not check the data elsewhere | Read the correction, and have the text corrected. The result cannot do what was promised. Only [a second account](custody.md) protects a holdout |
| `earlier_work_not_stated`, `texts_not_attached` | Nobody attached a log, or what you were told | Have it attached, or say with your name that there is nothing to add |
| `earlier_work_changed`, `statement_changed` | A log entry or statement says something else than before | Read both versions before you decide |
| `unreported_attempts`, `earlier_look` | More was tried than the plan says, or somebody looked past the training part. Your words count too: a note, a reason or a report that tells of more tries or of a look at later rows. As a warning: such words are unclear, or one entry of the log describes more variants than the plan states. A search on the same rows is a look too | State it in a new brief. A holdout that was looked at cannot be repaired. While nobody opened it, the file can be [divided later](#a-later-cutoff-or-a-corrected-file) |
| `attempts_unknown` | You may not see every record of this idea, or one is damaged | Ask the person who may see all, or restore the backup |
| `history_incomplete`, `not_countable` | The history has a gap, or the result was picked from a search without a protocol. The holdout can open, and its result cannot be validated | Lock a protocol first, or go on for a historical result |
| `independent_calculation_missing`, `independent_calculation_disagrees`, `independent_calculation_overruled` | See [the second calculation](#the-second-calculation) | Get one, find the cause of a difference, read why it was overruled |
| `objection_open`, `objection_accepted` | See [the reviewer](#the-reviewer) | Decide about each. An accepted one means a new design |
| `already_opened`, `holdout_used` | Another training run opened this holdout, or it was used before. Single rows whose numbers equal those of another day or name count only when there are more of them than chance explains. The result says how many there are | Take data that nobody has used |
| `dataset_changed`, `dataset_unavailable`, `evidence_not_verified`, `custody_unknown` | The data, the stored result or the receipt of the custodian is missing or is not the one that was used | Put the original back. Changed data needs a new ID and a new study |
| `values_missing`, `dates_unreadable`, `dates_not_over` | The holdout lacks numbers that every training row has, has a date that cannot be read, or has observations that are not over | [Correct the file](#a-later-cutoff-or-a-corrected-file), or wait |
| Any other refusal of a method, such as `calculation_refused` | The calculation would stop on the holdout, for example at two rows for one instrument and period | [Correct the file](#a-later-cutoff-or-a-corrected-file). It names the row |
| `register_not_shared`, `register_unavailable` | Nothing shows whether another records folder used this holdout, or the register cannot be read now | Set `JARVIS_EXPOSURE_FILE` before you open it |

Four more can come when the holdout is opened. `decision_missing`: nobody has decided. `warnings_open`: the list of accepted warnings is not exactly the list of open ones. The refusal names each with its text. `readiness_stale`: something changed since you read the screen, so read it again. `waiting_for_custodian`: the [custodian](custody.md#step-5-sign-and-release) has to release the rows.

**What was done before.** `jarvis_attach_log` takes the whole record: each step, the last date that was read, and whether a result was seen. Jarvis compares it with the evidence plan and with its own records. Without a log you have to say yourself that there is nothing to add. That is recorded with your name and shown in the report. A log that leaves something out looks the same as a complete one. For a run of the approved design after its approval, write its `brief_sha256` as `design`. It is no new attempt then, and needs no new brief.

A refused opening is recorded with its reason. It shows no number of the holdout.

### A later cutoff or a corrected file

While nobody has opened the holdout, the same observations can be registered once more under a new ID with `"replaces": "EARLIER_ID"`. Only then can the new entry get a later cutoff, never an earlier one. Use this when somebody looked at the first months after the cutoff, or when the file has an error. The new split is part of the design, so the brief needs a new approval, and the earlier one stays an attempt. A holdout that was opened stays used, whatever its file is called. For data of a custodian this is not possible.

## The second calculation

A claim to confirm needs a calculation by somebody who has not seen the result or the code. An estimate only gets a warning without one. A disagreement keeps the holdout closed in both cases until a person has decided.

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
| `not_frozen`, `training_changed` | Open the holdout first. If the stored training result changed, restore the backup |
| `holdout_missed` | Keep the data. Approve a changed design with a locked protocol and test that one |
| `claim_is_no_confirmation`, `no_criteria`, `earlier_rules`, `method_cannot_confirm`, `one_dataset_only`, `not_chronological` | The approved design cannot be confirmed. Approve one that can: a claim to confirm, criteria, one dataset split by time |
| `history_incomplete`, `not_countable` | Close the gap or lock a protocol, before the data is used up |
| `not_in_good_standing` | The design or the data is withdrawn. Use another, or have the entry [lifted](standing.md#withdraw-or-suspend) |
| `dataset_unknown`, `dataset_synthetic`, `dataset_in_custody`, `dataset_unavailable`, `columns_missing` | Register the later rows as their own file of real observations with the same columns, and keep the file in its place |
| `confirmation_used`, `dataset_used`, `holdout_used` | Take observations that no study has used. The first result stays on record |
| `confirmation_running` | Another study of this design is using the confirmation. Wait for its result. If it stopped on another computer before anybody saw a result, say so with `release-confirmation` |
| `dates_before_approval`, `dates_not_over`, `sample_below_criteria`, `too_little_data` | Leave out what began before the approval, and wait for more |
| `dates_unreadable`, `values_missing` | Correct the file and register it under a new ID |
| `register_not_shared`, `register_unavailable` | Set `JARVIS_EXPOSURE_FILE` to one file outside every records folder |
| `warnings_open`, `decision_missing`, `readiness_stale` | Read each open warning in the present answer. If you accept all of them, the study gets their codes, your name and the `readiness_sha256` of that answer |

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
- The rehearsal before the opening shows whether outcomes are missing or all the same, and nothing else about them. If a custodian keeps the rows, their form is checked only after the release, before anything is recorded.

## Going back to 0.8.0

Nothing is converted, so 0.8.0 can use the same records folder again. No backup has to be restored, and nothing is lost: 0.8.1 shows everything again afterwards. Until then 0.8.0 does not understand what it does not know.

| In 0.8.0 | What it means |
| --- | --- |
| "Outside Jarvis's finance-only scope" for a portfolio or prediction study | 0.8.0 knows event studies only |
| "Unknown research profile settings" | The idea has an evidence plan or another field of 0.8.1 |
| Every result of 0.8.1 has the evidence status `missing` and the conclusion `inconclusive`, also one that is `validated` | 0.8.0 cannot check these records. It changes none of them |
| A request to restore the state folder from a backup, for a dataset that confirmed a design | The record is sound. 0.8.0 does not know this use of a dataset |
| A blind packet of 0.8.1 is refused as changed | Its rows have another form. Hand out a new packet |

Do not start, open or conclude studies of 0.8.1 with 0.8.0. It does not know the checks before the holdout.
