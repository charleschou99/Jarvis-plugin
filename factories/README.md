# Jarvis factories

To try Discovery and Study in Codex, Claude Code, or Cursor, paste the prompt from [Run the manual harness trials](HARNESS-TRIALS.md) into a fresh chat. Each harness writes its own answers to the same two cases.

After reviewing a run, you can [test a lesson from your correction](HARNESS-TRIALS.md#try-a-lesson-from-a-real-correction) on fresh material and compare the first answers across harnesses.

From this directory, use uv to run the synthetic research demo with a temporary journal and disposable signing key. The output includes the synthetic study report. Choose `--profile equity-events` to try the equity desk or provide `--state PATH` to retain a dedicated demo journal.

```powershell
uv run --script demo_factories.py --research-only
```

The full demo also exercises the engineering factory in a temporary Git checkout. Install Git for this path. To view a report after the full demo, use the study run ID printed in the summary.

```powershell
uv run --script demo_factories.py
uv run --script run.py --state var/demo show STUDY_RUN_ID --markdown
```

To give someone a clean editable project, export the starter into a new directory under an existing parent. The export includes the factory code, skills, recipes and shareable examples. Local journals, environments and credentials stay in the source workspace.

```shell
python export.py ../my-desk
```

## Customize a desk

Start with one of the JSON profiles in `profiles/`. Set the desk scope, signal units, P&L currency, eligible population and most consequential risk. The profile points to a study recipe. Copy a recipe and specify its measure, benchmark rule, data columns, proposed method and checks. To implement another calculation, add a Python module under `recipes/` exposing `evaluate(order, rows)` and set the recipe's `module` to that name. The shared runner handles approvals, P&L reconciliation, trace delivery and journaling. Choose the profile with `--profile PATH` before the factory command. Use the same profile through framing, work-order creation and study execution. Protect the profile and its recipe code on the verifier host.

Use `{"kind":"zero"}` for a fixed zero or `{"kind":"matched_control","name":"…","column":"…"}` for a named control and its CSV column. Enter the rule explicitly in the research request and review it in the hashed brief. The rule and metric must agree with the recipe at both work-order creation and Study execution. For a zero-benchmark variant of the reference recipe, set its benchmark to zero, remove the control column from its required inputs, and update the method and checks. Historical briefs and work orders with a prose benchmark require a fresh framing and approval.

Five editable skills live in `.agents/skills/`. Jarvis is model-agnostic—you can wire any model, provider, or coding harness to these factories. The two Discovery prompts and the live Framing prompt use those skill files directly (`idea-discovery`, `outsmart`, `research-framing`). The Study and Engineering skills (`study`, `engineering`) guide the researcher or coding agent using the checked tools. The interactive framing menu also accepts a profile through `JARVIS_DESK_PROFILE`.

## Run the four factories

1. **Discovery.** A desk theme and dated packet produce a lead, an Outsmart challenge, citations and a falsification test. Run `python run.py discovery examples/packet.json` for one live lead call and one live challenge call. For an explicit replay, add `--fixture examples/discovery-replay.json`. The replay checks the packet fingerprint.
2. **Framing.** Run `python run.py framing examples/index-request.json`. To select an idea, add `--from-run DISCOVERY_ID --candidate alternative` or choose `lead`. Selecting both means starting two briefs. A structured request works offline. For model-assisted drafting, add `--live` and provide the `question` and explicit `benchmark` in the request. Give the observation window in the question, the separate `window` field, or a `clarifications` array of researcher statements. A live draft that passes the initial guards goes through one independent rubric review before it can be approved. If it has open questions, revise the request and start a new draft. Use the signed approval procedure below for a ready draft.
3. **Study.** Run `python run.py order --approval APPROVAL_ID` to obtain the work order and inspect its proposed inputs, risks, and checks. Run the bundled example with `python run.py study ORDER_ID --dataset-id synthetic-index-events` or choose `synthetic-equity-events` for an equity-events order. The reference recipe checks unique observations and reconciles raw and benchmark-adjusted changes. It reports results by event cohort, concentration sensitivity and limitations. Use `python run.py show STUDY_ID --markdown` to render the report. Inside the original Jarvis checkout, `order --legacy-session SESSION_ID` can produce a historical planning record. Execution requires a new signed approval and work order for the current recipe.
4. **Engineering.** Use the engineering skill to implement a ticket in a Git worktree. Package the selected changes with `python run.py engineering --repo PATH --ticket "DESCRIPTION" --file PATH_TO_CHANGED_FILE --check '["python","-m","unittest"]'`. Repeat `--file` for additional files. The runner applies the captured diff to a temporary checkout of the recorded base, runs the supplied check there, then confirms the selected diff is still current. Use a trusted local check command whose project inputs are available in the base or the selected patch.

## Sign a research brief

Use a trusted reviewer machine or account outside the agent's control. Install uv and keep a trusted copy of these factories there. The signing command resolves its pinned signing dependency in an isolated uv environment. Generate an encrypted Ed25519 key with OpenSSL and transfer only the public PEM to the verifier operator.

```shell
openssl genpkey -algorithm ED25519 -aes-256-cbc -out reviewer-private.pem
openssl pkey -in reviewer-private.pem -pubout -out reviewer-public.pem
```

On the verifier host, set `JARVIS_REVIEWERS_FILE` to an absolute path outside agent control. The file is a JSON object mapping each reviewer's name to the public PEM text. For example, PowerShell can build it with `@{ 'Research reviewer' = (Get-Content -Raw reviewer-public.pem) } | ConvertTo-Json | Set-Content -Encoding utf8 reviewers.json`. Protect the launch environment, registry, verifier code and desk recipes from agent modification. If an agent can execute arbitrary code under the verifier account, deploy the verifier under an account or host that the agent cannot control.

Export the stored brief on the verifier host with `uv run --script run.py approval-request FRAMING_ID -o request.json`. Transfer the request to the trusted reviewer machine.

```shell
uv run --script run.py sign-approval request.json --reviewer "Research reviewer" --private-key reviewer-private.pem --encrypted-key -o signed.json
```

Read the entire displayed brief. Type `approve` when the exact draft matches your decision and enter the private key password. Return only the signature file to the verifier host. Import it with `python run.py approve FRAMING_ID --signature signed.json` and record the returned approval ID. Study reconstructs the order from the draft and signature using the trusted current profile. Historical unsigned approvals and work orders can still be read in the journal. To use a historical brief for execution, frame and sign it again.

## Resolve study snapshots

Set `JARVIS_DATASETS_FILE` to the absolute path of an operator-controlled JSON object that maps dataset IDs to snapshots. Each entry contains `kind` (`observations`, `ledger`, or `marks`), `source`, `version`, `path`, and lowercase `sha256`. Use an absolute CSV path or a path relative to the registry file. Compute the hash with `Get-FileHash -Algorithm SHA256 -LiteralPath snapshot.csv` in PowerShell or `sha256sum snapshot.csv` in a POSIX shell. Store the digest in lowercase and use a new ID for a new version. Retain the old CSV and registry entry so the same order and dataset IDs can be rerun.

Run `python run.py list-datasets` to display the metadata. Run Study with `--dataset-id OBSERVATIONS_ID` and, if needed, both `--ledger-dataset-id LEDGER_ID` and `--marks-dataset-id MARKS_ID`. The report records each snapshot's provenance in `output.input_provenance`. Bundled synthetic hashes use LF newlines. Registered operator snapshots use the hash of the file's exact bytes. By default studies require registered datasets. To permit legacy unverified paths, set `JARVIS_ALLOW_UNVERIFIED_ROWS=1` in the operator-controlled process environment before launching the factory. Use the positional observation path and optional paired `--ledger` and `--marks` paths for that workflow. Reports label those inputs as unverified.

## Langfuse per factory

Install the optional live dependencies with `python -m pip install -r requirements-live.txt`. Inside Jarvis the existing framing virtual environment and repository environment file work directly. In an exported project, use a local `.env` or `--env-file PATH`. Environment variables take precedence.

Each entry in `factories.json` controls the factory's trace name, tags, environment and credentials prefix. With the existing shared credentials, the four factories appear as distinct tagged trace groups in the same project. To route a factory to another project, set all three variables for that factory's prefix in `.env.example`. Partial overrides produce a recorded tracing error. The local journal location is independent of every trace destination.

Use `--trace off` for fully local execution, `--trace on` to require an explicit trace status, or the default `auto` to send when configured. Live telemetry includes redacted factory inputs, outputs, generations and contract checks. A trace outage is visible alongside the work product. Run `python run.py verify-trace RUN_ID` to check the exact root, factory identity, tags, environment, model calls and eval against Langfuse through the official npm CLI. It can be retried after ingestion. To exercise configured tracing with only synthetic fixture inputs and zero model calls, run `python demo_factories.py --trace-fixtures`.

## P&L, risk and evidence

Add `--ledger-dataset-id synthetic-ledger --marks-dataset-id synthetic-marks` when trying P&L with the bundled index example. Use a consistent reporting currency and precision across both files. Ledger lines identify date, trade and lifecycle (entry, hold, exit). Fees are positive charges, carry is positive for a cost, and dividends are signed cash flows. A source providing only net marks can set `basis=net_mark` and omit the gross components. The report identifies those contributions as unallocated net. Supply independent portfolio marks for each day, including idle days. A failed reconciliation records a material issue. The report explains consecutive gain, drawdown, recovery and flat periods and shows the contributing trades, lifecycle totals and cash flows for each. These phases describe the recorded equity path.

All four factories use `var/journal.sqlite3` by default. Set `--state DIR` to isolate a desk or fixture. The journal holds completed and failed runs, provisional evals, trace IDs, issues and human reviews. `show` gives the evidence fingerprint and open issues. Export all events as JSON Lines using `python run.py journal`; add `--run ID` to filter. Capture a missed error, verify its correction and record a separate review of the machine eval with the following commands.

```shell
python run.py issue RUN_ID --expected "..." --observed "..." --affected "..." --detector "researcher"
python run.py resolve ISSUE_NUMBER --verified-by-run CORRECTED_RUN_ID --correction "..." --reviewer NAME
python run.py review RUN_ID --hash EVIDENCE_SHA256 --decision verify --reviewer NAME --note "..."
python -m unittest discover -s tests -v
```

Human review and brief approval each have their own record. The original failed eval remains inspectable after a successful rerun. A researcher owns the interpretation of sources, any generalization beyond the studied sample and the decision to pursue a hypothesis.
