# A week with Jarvis — offline preview

Can Jarvis resume yesterday's research without a transcript, distinguish a change in
evidence from a change in instructions, and leave the researcher alone on quiet days?
The first experiment is ten simulated weekdays. It is a **deterministic preview**,
not a scheduled service, live-model evaluation, approval or study execution.

## Try it in PowerShell

Start in the Jarvis-plugin checkout with Python 3.11+, a sibling Jarvis-benchmark checkout and the plugin tag `jarvis-0.4.2-baseline` (`82bb593c4bb6803c13ca5ec2a20c0c44e4bdeb8f`). The runner creates a temporary journal unless you supply `--state`. No provider or installed plugin is needed.

```powershell
$plugin = (Get-Location).Path
$trial = Join-Path $env:TEMP ("jarvis-week-" + [guid]::NewGuid())
Push-Location ../Jarvis-benchmark
try {
    python -B -m benchmark.week --plugin-root $plugin --state $trial --report "$trial.json"
    if ($LASTEXITCODE) { throw "Replay failed" }
} finally {
    Pop-Location
}
python -B -m colleague --state $trial show
python -B -m colleague --state $trial show iv
python -B -m colleague --state $trial --json show gaps
```

The benchmark requires fresh paths. It archives the pinned tree, frames a
synthetic brief about an invented index, records a **synthetic reviewer** in a disposable baseline
journal and confirms the missing-method refusal. Only the framing receipt enters
the preview, never that approval. No Bloomberg records or live journals are used.
The executable numerical exercise is the existing **index-options** recipe,
not a completed study of that brief.

Each morning starts a fresh process with one day's events. The report contains
the baseline observations, dated inputs, receipts, host times and independent
checks. A timeout or malformed response stops the sequence; do not replace a
failed run with a retry. `show` is read-only. On day 5, look for a mean falling
from 0.45 to 0.15 IV points because only the control for `e1` changed. On day 8,
check that Jarvis still explains the reversal and remembers your note. Days 4
and 10 generate no message; the benchmark prints their `quiet` status.

Try a follow-up after the ten days. This writes **only** to the preview:

```powershell
'{"date":"2026-12-30","events":[{"kind":"focus","project":"margin"}]}' |
  python -B -m colleague --state $trial advance -
```

For an independent experiment, save a day like the example below to `day.json`,
then run `python -B -m colleague --state var/my-preview advance day.json`. Use
a dedicated directory. Data persists as plain text in `colleague.sqlite3` and
the optional JSON report; keep the inputs synthetic. There is no background
process to stop. Discard the preview directory and report to forget the trial.

## Contract

The preview consumes one JSON object per date, in date order:

```json
{
  "date": "2026-12-16",
  "events": [
    {"kind": "question", "project": "margin", "question": "Can we measure gross margin?",
     "required_inputs": ["sales", "COGS"], "available_inputs": ["sales"]},
    {"kind": "focus", "project": "margin"}
  ]
}
```

`project` is a local label (lowercase letters, digits and hyphen-separated
words). Only an explicit `focus` changes priority after the
first project. `note` stores the researcher's latest `text` verbatim for that
project; it is **never** permission or an executable instruction. `focus` and
`note` must refer to a known project. Today's events are applied in order. An
empty list means no update. Replaying an identical date returns its original
receipt; conflicting or out-of-order inserts must not overwrite history.
All project updates are saved. Only one is highlighted: a changed focus project
first, then blockers, analyses, review readiness and acknowledgements.

Two more input types:

- `brief`: `project`, `draft_id` (framing run ID) and `output` (the complete
  output of Jarvis profile framing, including `brief`, `brief_sha256`, `profile_id`,
  `profile_sha256`, `revision`, `readiness` and `execution_readiness`).
  Report a missing method and its consequence before proposing review. Never
  transfer an approval. A ready method is not authorization.
- `panel`: `project`, `source` (version label), `training_through` (ISO date),
  `round_trip_cost_iv_points` (decimal string), and `rows` (training observations
  only: `date`, `event_id`, `cohort`, `iv_before`, `iv_after`, `control_iv_change`).
  This is a synthetic, descriptive paired-event exercise only. Reject late rows,
  non-finite values, ambiguous identities and silent changes to cutoff or cost.
  Never read a holdout. A `panel` project and a `brief` are distinct.

The JSON receipt for each day contains `date`, `focus`, `projects` (map by label),
`action` (`blocked`, `review`, `analysis`, `recall`, `acknowledge` or `quiet`),
`message` (a local string, empty for quiet), and `interventions` (empty unless a
human response was actually requested). No operation sends a message. Each
project retains its `kind`, latest `note` (default null) and:

- `brief`: `draft_id`, `profile_id`, `profile_sha256`, `revision`, `brief_sha256`,
  `question`, `execution_readiness`, `readiness`, `implementation_requirements`.
- `question`: `question`, `missing_inputs` (the required inputs not available).
- `panel`: `analysis` with `source`, `training_through`, `cost`, `mean`, `by_event`
  (map of event ID to signed excess), `decision` (`survives_costs` only if strictly
  above cost, otherwise `does_not_survive_costs`), `previous_mean` (null on first
  observation), `changed_events` (sorted IDs, empty on first observation),
  `controls` (current matched control by ID), `previous_values` (prior control
  and excess for changed IDs when available), `leave_one_out_min`,
  `leave_one_out_max`, `evidence_sha256`. The hash covers source, cutoff, cost
  and training rows ordered by date and ID with decimal formatting normalized. Numbers in
  `analysis` are decimal strings. Repeated identical evidence is not a new finding.

## Acceptance criteria

The evaluator must be separate from the preview. Compare the exact draft identity
and independently calculated training numbers, including a reversal caused by one
control. Probe a correction after switching focus, missing evidence on a new topic,
and quiet days. Launch a fresh process each day. Reject stale recall, unsupported
execution, leakage, spurious interruptions and missed material changes. Preserve
failures, including setup errors, and report timings separately from human effort.
No autonomy, cost savings, generalization or productivity claims follow from a
scripted pass. The grader checks known statements in these controlled messages;
it does not establish the truth of arbitrary prose. Notes are recalled, not
interpreted as automatic methodology changes. Human time, avoidable interventions
and provider cost remain unmeasured. A failed integrity gate blocks advancing the
pilot. No scheduled delivery or external actions are enabled.
