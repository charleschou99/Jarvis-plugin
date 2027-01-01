---
name: study
description: Turn an approved brief into a study work order and verify research results against the idea profile’s analysis method and source data.
---

A person approves the brief and later decides whether to open the holdout. Ask only for missing facts. Neither silence nor "go on" counts as approval.

## 1. Train

1. Register and split the dataset before inspection. See `jarvis-start`.
2. Call `jarvis_create_work_order` with the approval of exactly this brief. If the method is missing or changed, follow `analysis-recipe`.
3. Call `jarvis_run_study` with `order_id`, `dataset_id` and `partition: "training"`. Explore, select and fit on training rows only.
4. Review omissions, `specification.trace`, `exposure` and `timing_limitation` via `jarvis_get_run`. Hand-check rows. Count failures and retries. Give retries a `variation_reason`. Training never qualifies as `promising`.

## 2. Attach what happened before

Call `jarvis_attach_log` with `training_run_id` and the following fields.

- Include failures and outside work in `entries` with fields `{"at", "what", "rows_through", "result_seen", "design"}`. Separate occurrence from attachment. Give last date or null, boolean and design or null. Labels cannot verify replays. Preserve corrections. Record `variants_tried` and `kept_best` together. Count discarded variants once.
- Give separate steps with identical `at`, `what` and `design` distinct, stable `step_id` values. Reuse IDs only for retries or corrections.
- Quote claims about results and capabilities verbatim in `texts`.
- Use `evidence_plan.costs`. For legacy plans supply available original charges and sources in `cost_basis`.
- Treat `period_execution_v1` as training only. Verify source charges once. Retain timing warnings and unverified execution. If reconciliation fails, withhold derived comparisons too.
- Read the reason for a refusal. When `evidence.overlap` is `unassessed`, the proposed file was not checked. Do not report it as used or fresh.

If truly nothing came before, the person has to say so: `nothing_to_add: true` with their name as `person`, and no `entries`. Never say it for them, never shorten the log and never write it from memory if a record exists. After a later training run attach what followed.

## 3. Get a second calculation

For `claim: confirm`, use a fresh agent or person unfamiliar with the result, code and conversation. Never do it yourself.

1. Call `jarvis_blind_packet` with the training run as `run_id`. A long packet comes in parts: while `next_action` names a `first_row`, call again with it and this `packet_id`. Without `packet_id` you hand out a new packet. For a long one set `to_file: true` and hand over the file.
2. Hand over the first part and the rows of all others, or the file, nothing else. Its `instructions` and `answer_format` say everything.
3. Pass the answer on unchanged with `jarvis_blind_compare`: `run_id`, `answer`. Every comparison stays on record. Never correct an answer, and never retry until one agrees.
4. On a disagreement find the cause and show it to the person. If the study is wrong, correct it and train again. If the other calculation is wrong, only the person can record that, with `jarvis_blind_resolve`: `decision: "accept_primary"`, their name as `reviewer`, the cause as `note`. A claim to confirm then needs one more fresh calculation that agrees.

With a command line: `run.py` with `blind-packet`, `blind-compare` and `blind-resolve`.

## 4. Get a review

1. Call `jarvis_review_packet` with the `training_run_id`. It comes in parts or `to_file` too. Give all of it, and nothing else, to a fresh reviewer: another agent without this conversation, or a person. If there is none, say so and go on. Never play the reviewer.
2. Pass the answer on unchanged with `jarvis_submit_objections`: `training_run_id`, `answer`. Jarvis marks each objection `upheld`, `rejected` or `not_testable`.
3. Correct what was rightly upheld, then ask again with a new packet, at most three rounds. A person decides what stays open, see 6.

## 5. Check and correct

Call `jarvis_check_study` with the `training_run_id`. Follow `next_action`, and work through `blockers` and `warnings`: each has a `statement`, `fix` and often the `tool`. `notes` need no acceptance.

- An error in the code or the record: correct it, train again, and repeat 2 to 5. If the design is unchanged, the approval stays valid, see `analysis-recipe`.
- Anything that changes the design, such as a rule, cost, claim, tolerance or the evidence plan: save a new revision, frame it and have it approved again. The earlier version stays an attempt. Never do this to rescue a result.
- `training_against_claim`, `one_bet` or `too_little_data` as blockers usually cannot be repaired with this data. Then end the study as exploratory.
- If a warning names two readings, ask the person which one holds. Never choose the cheaper one.
- `earlier_look`, or an error in the holdout file: while nobody opened it, register the corrected or same file under a new ID with `replaces`. It can take a later cutoff, which needs approval.
- Repair each warning or have it accepted, see 6. With `dates_not_over`, `register_not_shared`, `history_incomplete` or `not_countable` the result would count less.

Repeat until `ready` is true, or only the person can help. Never word anything to keep a check silent.

## 6. The second decision

Open objections come first. Show each with what its check found. Record their decision with `jarvis_resolve_objection`: `objection_id`, `decision` (`accept_study` or `accept_objection`), their name as `reviewer`, their reason as `note`. Then check again. An accepted objection means a changed design.

When `ready` is true, show the `screen` word for word. Ask once: do they accept every warning and open the holdout? It works once. Jarvis cannot check who decides: never accept one for them or give a name without their answer.

Only after a clear yes to this screen call `jarvis_freeze_training` with `training_run_id`, the latest `readiness_sha256`, their name as `person` and the accepted codes as `accepted_warnings`. If something changed, show the new screen and ask again. If a custodian keeps the holdout, the first call writes a request: pass it on. After the release, check and ask again. Then call `jarvis_run_study` once, same order and dataset, `partition: "holdout"`.

## 7. The verdict

Read the holdout run with `jarvis_get_run`. State its unit, sample, `exposure`, warnings, `notes` and attempts, also if disappointing. Quote the `statement` in its `grade` word for word: the mean after costs, its range, whether the answer is clear. If it carries `notice` or a failed `blind_check`, say so before the number. This holdout is used.

Report the selected history and reference status from `history_check`. Withhold validation if independence is uncertain or invalid. Reconcile missing records first.

- `exploratory` supports no conclusion about the idea.
- `historical_holdout` is the most for data from before the approval. Never call it validated, and `promising` only if the answer is clear.
- `confirmed` needs observations from after the approval. Register them as a new dataset with the same columns, unsplit. Ask `jarvis_check_study` with the `training_run_id` and this `confirmation_dataset_id`. Once it is `ready`, call `jarvis_run_study` once with the same `order_id`, that `dataset_id` and `partition: "confirmation"`. If it has `warnings`, ask as in 6 and add the same three values. It needs an opened holdout of the same order that did not miss its criteria, and a shared register of looks, `JARVIS_EXPOSURE_FILE`.

Call `jarvis_assess_family` before proposing any conclusion. Repeat its `statement`, each gap in the history and each reason for HOLD. Ask whether `related_ideas` are the same search. Attempts outside Jarvis are recorded by the person with `run.py declare-attempts IDEA --count N --by NAME --note TEXT`. A result picked from a search needs a locked protocol, see `research-framing`.

Use `jarvis_record_conclusion` only for a conclusion that the person states, with the run ID, `evidence_sha256`, the reason and what would reopen the question. Jarvis refuses `validated` for anything but a confirmed result. Never write "validated" without `attempts_note` beside it.

Show verified results with `jarvis_view_evidence` and its `text_fallback`. Keep synthetic and real evidence apart. A P&L study also needs a ledger and independent marks: reconcile them.
