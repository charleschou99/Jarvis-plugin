# Develop Jarvis

The Jarvis plugin is the product. From the repository root, these commands run its research engine: discovery, framing, study, and engineering. `run.py`, `demo.py`, `recipes/`, `profiles/`, `examples/`, `kit/` and `skills/` are in that root.

To try Discovery and Study in Codex, Claude Code, or Cursor, paste the prompt from [Run the manual harness trials](../HARNESS-TRIALS.md) into a fresh chat. Each harness writes its own answers to the same two cases.

After reviewing a run, you can [test a lesson from your correction](../HARNESS-TRIALS.md#try-a-lesson-from-a-real-correction) on fresh material and compare the first answers across harnesses.

## Move an existing factories checkout

The standalone CLI defaults to `var/` at the repository root. Move an older `factories/var` journal there, including `var/trials` when you have harness sessions. To leave those files where they are, pass the old absolute directory as `--state`. If `JARVIS_STATE_DIR` pointed at `factories/var`, set it to the directory you keep. The chat server still uses `JARVIS_STATE_DIR`, or `~/.jarvis-plugin` when that variable is unset.

Move `factories/.env` to `.env` at the repository root. Process environment variables still take precedence over that file. An explicit `--env-file` can keep another path.

The portable starter export is retired. Use this repository. The canonical workflow guides are `skills/` at the repository root.

To prepare a recipe, run `server.py prepare-recipe` in the Git checkout. The Claude extension can review the resulting record if both clients use the same `JARVIS_STATE_DIR`. It does not include Git verification tools, benchmarks, trial fixtures or telemetry exporters.

## Verify the migration

With a clean pre-change checkout at `../jarvis-base` and the server dependencies installed, run the following from the new checkout. The comparison uses disposable synthetic journals. It checks the original approved drafts and frozen training IDs before comparing holdout evidence and tamper failures.

```shell
python tests/compare_versions.py --base ../jarvis-base --candidate .
python tests/check_mcp.py . --save var/contracts.json
python clients/claude/build_bundle.py
python tests/check_mcp.py clients/claude/jarvis.mcpb --compare var/contracts.json
python tests/check_daily_clients.py
```

Compare the bundle's tool contracts to the same alpha checkout, not to 0.4.2, which lacks the daily tools. The last check starts fresh servers using the Cursor, Claude Desktop bundle and portable MCP launch configurations against one temporary state directory. It tests transport and continuity, not native model behavior.

## Run the synthetic demo

From the repository root, use uv to run the synthetic research demo with a temporary journal and explicit synthetic approval. The output includes the synthetic study report. Choose `--profile equity-events` to try the equity desk or provide `--state PATH` to retain a dedicated demo journal.

```powershell
uv run --script demo.py --research-only
```

The full demo also exercises the engineering factory in a temporary Git checkout. Install Git for that example. Both demos use fresh temporary journals by default. To keep a report, choose a new state directory and use the study run ID printed in the summary. Reusing the same directory for the same idea will trigger the duplicate check.

```powershell
uv run --script demo.py --state var/demo-01
uv run --script run.py --state var/demo-01 show STUDY_RUN_ID --markdown
```

## Customize a research topic

A topic groups research ideas and holds optional defaults. Create a topic definition with `topic_id`, `name`, `scope`, `rules`, and `defaults`, then run `python run.py --state DIR create-topic topic.json`. Read it with `list-topics`.

Each idea has a distinct profile. Creation is refused when the idea repeats a saved design (by saved-study search) or a saved hypothesis in the same topic, paused ideas included; the refusal lists the profile IDs, and `distinct_from` (CLI `--distinct-from ID`, once per ID) must name exactly those IDs to save it anyway. Run `python run.py --state DIR --topic TOPIC_ID create-profile request.json --operation-id REQUEST_ID`, or start a study with `python run.py --state DIR --topic TOPIC_ID framing request.json --operation-id REQUEST_ID`. Reuse the same operation ID for retries. Research requests can include a hypothesis, population, window, measure, benchmark, test, risk, deliverable, analysis method, and implementation requirements. A setting left out or blank inherits the topic default. To clear an inherited setting, revise the profile with that setting blank.

Use `list-profiles` for a short summary of each idea, `--profile PROFILE_ID --revision N get-profile` to read a revision and `--profile PROFILE_ID --revision N framing` to frame it. Use `--profile PROFILE_ID revise-profile changes.json --expected-revision N --operation-id REQUEST_ID` to save changes. Profiles are stored as immutable numbered JSON files under the selected state directory. A revision file can also be passed to `--profile`. Older topic-shaped configuration files remain readable.

The profile’s `analysis_method` defines the calculation. For an unavailable method, save its description and `implementation_requirements`. For a custom comparison awaiting implementation, use `benchmark_description`. To implement a calculation, add a module under `recipes/` exposing `evaluate(order, rows)` and reference it from `analysis_method.module`. Begin the module with a docstring: its first line names the method and the rest describes the calculation. Jarvis records that name and description in the profile, replacing any wording in the request, so a brief shows what the module computes. The method definition supplies the measure, benchmark, required inputs, and checks. Save the implementation in a new profile revision and obtain approval of the revised brief.

For a proposed method, put the known formula details in `analysis_method.calculation`. For an installed custom recipe, declare them in the module as a literal `REVIEW_CALCULATION` dictionary so Jarvis can read them without running the module. Use `quantity`, `latex` (without math delimiters), `explanation`, and `symbols` (a mapping from symbols to input fields or definitions). Include `threshold`, `grouping`, and `aggregation` where they apply. Jarvis snapshots this description with the profile revision and shows it under **Test** alongside the study benchmark and observation window.

A profile is bound to the module's content, compared with LF newlines so that Git checkouts and bundles agree. After the module changes, framing reports that the method no longer matches its installed implementation and work orders stop. Save a new profile revision, which binds the current module, and frame it. If only the code differs and a recipe review verified it, the earlier approval [carries over](study-path.md#the-steps). Otherwise obtain approval of the new brief. Completed studies keep [the code that produced them](research-memory.md#results-after-an-analysis-method-changes). That copy follows `import` statements, so import helpers normally and not by a computed name.

Use `{"kind":"zero"}` for a fixed zero or `{"kind":"matched_control","name":"…","column":"…"}` for a named control and its CSV column. Enter the rule explicitly in the research request and review it in the hashed brief. The rule and metric must agree with the analysis method at both work-order creation and Study execution. For a zero-benchmark variant of the reference analysis method, set its benchmark to zero, remove the control column from its required inputs, and update the method and checks. Historical briefs and work orders with a prose benchmark require a fresh framing and approval.

The canonical guides live in `skills/` at the repository root. `jarvis-daily` guides the host through a morning briefing and follow-up. `jarvis-create-topic` sets up a research topic, `jarvis-create-profile` saves each research idea, and `jarvis-start` records a draft receipt before research begins. The two Discovery prompts use those skill files directly (`idea-discovery`, `outsmart`). The Study and Engineering skills (`study`, `engineering`) guide the researcher or coding agent using the checked tools. The interactive framing menu also accepts a profile through `JARVIS_DESK_PROFILE`.

## Run the four factories

1. **Discovery.** A desk theme and dated packet produce a lead, an Outsmart challenge, citations and a falsification test. Run `python run.py discovery examples/packet.json` for one live lead call and one live challenge call. For an explicit replay, add `--fixture examples/discovery-replay.json`. The replay checks the packet fingerprint.
2. **Framing.** Run `python run.py framing examples/index-request.json`. To select an idea, add `--from-run DISCOVERY_ID --candidate alternative` or choose `lead`. Selecting both means starting two briefs. A structured request works offline. For an independent model review of a completed profile, add `--live`. Give the observation window in the request's `window` field. With `--live`, a brief that is ready for review goes through one independent rubric review, and the run fails with the reviewer's questions if any remain. If a draft has open questions, revise the profile and frame its new revision. Use the approval procedure below for a ready draft.
3. **Study.** Run `uv run --script run.py order --approval APPROVAL_ID` to obtain the work order and inspect its proposed inputs, risks, and checks. Record the example split with `python run.py split-dataset synthetic-index-events --training-through 2026-06-04`. Run the bundled example with `uv run --script run.py study ORDER_ID --dataset-id synthetic-index-events` or choose `synthetic-equity-events` for an equity-events order. The reference analysis method checks unique observations and reconciles raw and benchmark-adjusted changes. It reports results by event cohort, concentration sensitivity and limitations. Use `python run.py show STUDY_ID --markdown` to render the report.
   To check a specified study independently, a chat uses `jarvis_blind_packet`, `jarvis_blind_compare` and `jarvis_blind_resolve`. At the command line, export it with `python run.py blind-packet RUN_ID -o packet.json`. Give the file to someone who has not seen the result. Compare their answer with `python run.py blind-compare answer.json`. If it fails, find the cause and record it with `python run.py blind-resolve RUN_ID --decision accept_primary --reviewer NAME --note "CAUSE"`, or `reject_primary` if the recorded result is wrong. A claim to confirm needs this before its holdout opens, see [the second calculation](study-path.md#the-second-calculation).
4. **Engineering.** Use the engineering skill to implement a ticket in a Git worktree. Package the selected changes with `python run.py engineering --repo PATH --ticket "DESCRIPTION" --file PATH_TO_CHANGED_FILE --check '["python","-m","unittest"]'`. Repeat `--file` for additional files. The runner applies the captured diff to a temporary checkout of the recorded base, runs the supplied check there, then confirms the selected diff is still current. Use a trusted local check command whose project inputs are available in the base or the selected patch.

## Check the model and prompt configuration

`uv run --script server.py configuration` lists everything that shapes a model's answer and gives it one digest. It calls no model and changes nothing. `discovery` describes the calls Jarvis makes with your configured provider. `chat_client` describes what Jarvis serves to a chat client.

A changed character in any part changes the digest and the hash of that part. Line endings do not count. Jarvis lists what it cannot see as `unknown`, with the reason, and then `can_qualify` is false. A model name counts as exact only when it contains a release date or a content hash, or when the provider answers with such a name. A discovery run keeps this fingerprint in `output.configuration` and in its telemetry record. The code is in `kit/configuration.py`.

## Approve a research brief

Inspect the stored brief and its hash:

```shell
uv run --script run.py approval-request FRAMING_ID
```

After reviewing the full brief, record your decision using the displayed hash:

```shell
uv run --script run.py approve FRAMING_ID --hash BRIEF_SHA256 --reviewer "Research reviewer"
```

The returned run ID is the approval ID. The reviewer label defaults to `Researcher`. Work-order creation and Study recheck the recorded approval against the exact draft and reconstruct the order using the approved profile snapshot. A changed brief or profile requires a fresh approval. Open questions must be resolved before approval.

Approval is a personal workflow checkpoint and does not authenticate reviewer identity. Existing records remain readable; historical certificates are retained as evidence but are not checked. Previously signed approvals remain usable when their draft and hash match.

## Resolve study snapshots

Set `JARVIS_DATASETS_FILE` to the absolute path of an operator-controlled JSON object that maps dataset IDs to snapshots. Each entry contains `kind` (`observations`, `ledger`, or `marks`), `source`, `version`, `path`, and lowercase `sha256`. `collection` and `data_class` are optional and needed only under an [access policy](authority.md). Use an absolute CSV path or a path relative to the registry file. Compute the hash with `Get-FileHash -Algorithm SHA256 -LiteralPath snapshot.csv` in PowerShell or `sha256sum snapshot.csv` in a POSIX shell. Store the digest in lowercase and use a new ID for a new version. Retain the old CSV and registry entry so the same order and dataset IDs can be rerun.

Run `python run.py list-datasets` to display source metadata. Use `python run.py split-dataset DATASET_ID --training-through YYYY-MM-DD` before examining results. The split key defaults to `date` and can be set with `--date-column`. Run Study with `--dataset-id OBSERVATIONS_ID` and, if needed, both `--ledger-dataset-id LEDGER_ID` and `--marks-dataset-id MARKS_ID`. The report records the source and partition hashes in `output.input_provenance`. Use `python run.py freeze-training TRAINING_RUN_ID` once training choices are final. A design approved with 0.8.1 also needs the hash of its check and the name of the person who opens the holdout, see [the steps](study-path.md#the-steps). The freeze reads the holdout from the original file. The code for dataset identity and the exposure register is in `kit/exposure.py`.

A holdout event is `repeated` when it is on record, and `unknown` when it may be. It may be when a recorded row has the same instrument or issuer on the same day, whatever its type, source ID or times. It also may be when a row has the same measured values on the same day, or the same measured values for the same instrument on any day. Measured values are the numeric cells of a row without its names, IDs and times. They are compared as numbers, and only when there are at least three. Daily data whose values repeat exactly for one instrument is therefore `unknown`.

A nonzero ledger trade with a distinctive trade ID, day and net amount already on record is `repeated`. Plain numeric or calendar IDs alone have little identifying power. Use a stable source pair when possible. Changed fees, booking dates or IDs can still leave evidence of reuse. See [the matching rules, checkpoint and migration guide](history.md).

"Fresh" says only that this register has no earlier look at the data. Another register is not known to it.

Known limits: an event whose instrument was renamed and whose values were also altered passes as new. So does an event moved to another day with altered values. An added or removed numeric column also changes the measured values. Run the same order and input IDs with `--partition holdout`. The bundled demo command records its predefined splits before running the study. Bundled CSV hashes use LF newlines and operator snapshots use the hash of the file's exact bytes.

## Langfuse per factory

Install the optional live dependencies from the repository root with `python -m pip install -r requirements-live.txt`. Copy `.env.example` to `.env` in that root and fill in the credentials, or pass `--env-file PATH`. Environment variables take precedence.

Each entry in `factories.json` controls the factory's trace name, tags, environment and credentials prefix. With the existing shared credentials, the four factories appear as distinct tagged trace groups in the same project. To route a factory to another project, set all three variables for that factory's prefix in `.env.example`. Partial overrides produce a recorded tracing error. The local journal location is independent of every trace destination.

Use `--trace off` for fully local execution, `--trace on` to require an explicit trace status, or the default `auto` to send when configured. Live telemetry includes redacted factory inputs, outputs, generations and contract checks. A trace outage is visible alongside the work product. Run `python run.py verify-trace RUN_ID` to check the exact root, factory identity, tags, environment, model calls and eval against Langfuse through the official npm CLI. It can be retried after ingestion. To exercise configured tracing with only synthetic fixture inputs and zero model calls, run `python demo.py --trace-fixtures`.

## P&L, risk and evidence

Ledger CSVs can include `source_ledger_id` and `source_entry_id`. Supply both for a row or leave both empty. Each nonempty pair must be unique in the submitted partition, ignoring case, Unicode spelling and redundant spaces. Preserve that pair for the same source entry across exports and corrections. Every entry needs its own ID, including separate lifecycle rows for the same trade. These checks apply when a new study asks for data. Replaying a historical calculation uses its original ledger.

Add `--ledger-dataset-id synthetic-ledger --marks-dataset-id synthetic-marks` when trying P&L with the bundled index example. Use a consistent reporting currency and precision across both files. Ledger lines identify date, trade and lifecycle (entry, hold, exit). Fees are positive charges, carry is positive for a cost, and dividends are signed cash flows. A source providing only net marks can set `basis=net_mark` and omit the gross components. The report identifies those contributions as unallocated net. Supply independent portfolio marks for each day, including idle days. A failed reconciliation records a material issue. The report explains consecutive gain, drawdown, recovery and flat periods and shows the contributing trades, lifecycle totals and cash flows for each. These phases describe the recorded equity path.

All four factories use `var/journal.sqlite3` at the repository root by default. Set `--state DIR` to isolate a desk or fixture. The journal holds completed and failed runs, provisional evals, trace IDs, issues and human reviews. `show` gives the evidence fingerprint and open issues. Export all events as JSON Lines using `python run.py journal`; add `--run ID` to filter. Under an access policy the first line says what the list covers, and only issues have a number. Capture a missed error, verify its correction and record a separate review of the machine eval with the following commands.

Every study is also an attempt in the register, in the tables `attempts`, `attempt_events` and `attempt_keys` of the same journal. `python run.py assess-family --idea PROFILE_ID` reads a whole research family and changes nothing. `--run RUN_ID` judges one study, `--all` lists every attempt and `--returns FILE` adds comparable net return series: `{"measure": {"kind": "periodic_strategy_return", "unit": "fraction_of_capital", "net_of_costs": true, "capital_base": TEXT}, "frequency": "daily", "selected": NAME, "series": {NAME: [[date, return], ...]}}`. A name is an attempt ID, or `DECLARATION_ID/1` and so on for declared work. `kit/attempts.py` describes how attempts are joined into families and what counts as a gap. Similar wording never joins two families. The assessment lists such ideas in `related_ideas` with the command that links them. The duplicate check behind it compares saved wording and misses an idea whose question and hypothesis were both reworded.

```shell
python run.py issue RUN_ID --expected "..." --observed "..." --affected "..." --detector "researcher"
python run.py resolve ISSUE_NUMBER --verified-by-run CORRECTED_RUN_ID --correction "..." --reviewer NAME
python run.py review RUN_ID --hash EVIDENCE_SHA256 --decision verify --reviewer NAME --note "..."
python -B -m unittest discover -s behavior_tests -v
```

A full run of either suite ignores every Jarvis setting of the machine, an access policy included. `test_hermetic.py` clears them, so running a single file or module on a machine with a policy needs an environment without it. Otherwise its tests stop with `Denied`.

Human review and brief approval each have their own record. The original failed eval remains inspectable after a successful rerun. A researcher owns the interpretation of sources, any generalization beyond the studied sample and the decision to pursue a hypothesis.

## Research benchmark

The separate Jarvis-benchmark checkout owns the runner, packets, evaluator keys and grading. Follow the [release guide](release.md) to select a plugin revision and run the checks. Offline evaluations leave live model status at `not_run`.

## Research methods and generic metrics

A method is an installed `recipes/<module>.py` with an `evaluate(order, rows)` function and a module docstring. A topic's recipe JSON records the module, measure, required input columns, checks, and any method-specific settings. Profile creation binds the module's content hash, and a later implementation change requires a new revision and approval. `recipes/index-options.json` and `recipes/paired_event_change.py` are a working example. A method must also be in the catalog `recipes/catalog.json`, which lists its study type, version hashes, markets, measures, units, input roles and allowed evidence. Add the new hash there when a module changes. Until then Jarvis refuses the method. A method that is not meant for everybody goes into a [folder of its own](private-methods.md) and never into this repository.

Methods default to chronological splits. No cataloged method splits by user, so `user_column` is refused; earlier user splits stay readable. Register a dataset and record the split before training. Freeze the training run before evaluating holdout. [From a question to a verdict](study-path.md) lists the checks in between.

For generic evidence views, return a nonnegative integer `n` and a `metrics` list with unique `key`, human-readable `label`, decimal-text `value`, and `unit` for each metric. Include limitations. The display verifies the saved provenance and projects these fields, but custom metric calculations remain the method's responsibility. Add a literal `REVIEW_CALCULATION` mapping for a formula to appear in the review brief where applicable.
