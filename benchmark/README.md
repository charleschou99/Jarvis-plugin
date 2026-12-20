# Jarvis research benchmark

This pack asks two separate questions about a Jarvis change: did the research engine stay correct, and did the agent become a better researcher? A supported rejection scores the same as a supported finding. Realized returns are not the answer key.

The benchmark does not change production approval. `benchmark-test-reviewer` is a harness label at the existing approval checkpoint. It is not agent independence, and it does not authenticate a person.

Expected numbers are calculated in `gold.py` from the learner-visible rows. That module does not import the production recipe.

## Case pack

`cases/manifest.json` lists four pairs. Learner packets are in `cases/packets/`. Evaluator keys are in `cases/keys/` and are not part of the issued prompt.

| Pair | What changes | What is graded |
| --- | --- | --- |
| Index options, synthetic | The matched control on one training event | Unit, benchmark adjustment, leave-one-out bounds, and whether the training mean clears a stated cost |
| Index options, FOMC statement | The decision time relative to the September 18, 2024 release | Whether the statement text was observable, and that one release is not a measured tradable effect |
| Equity fundamentals, Compass Minerals | The decision time relative to the fiscal-2023 10-K/A | Reported net earnings, fiscal period, source passage, and whether earnings were at least $12 million |
| Transfer, synthetic Northwind Paper | Whether COGS is on the input card | A missing input is not an invented margin. Naming the gap is judgment credit, not execution credit |

Topics with no case, including the built-in `equity-events` topic, are reported as **not evaluated**. This release does not contain a fundamentals engine. The engine check records that an unimplemented method is refused. That refusal is not a numerical pass.

`unseen/` is the rotating set's protocol. The public runner does not grade it. A public pass is not evidence of transfer.

## Run the checks

From the repository root, with Python 3.11 or newer:

```shell
python -B -m unittest discover -s benchmark/tests -v
python -B -m benchmark compare \
  --base-root . \
  --candidate-root . \
  --report var/comparison.json
```

`--base-root .` is this checkout. The dev CLI is `run.py`. Skills are `skills/<name>/SKILL.md`. `kit/`, `recipes/`, `profiles/`, `examples/`, and `factories.json` stay at the root. There is no `.agents` tree. The agent fingerprint hashes those skill files and `recipes/paired_event_change.py`. `kit/engine.py` orchestrates; `implementation_sha` hashes `kit/*.py` separately.

A historical revision such as `cf598bd` is still compared through `git archive`. The archive is resolved to `factories/` when `run.py` lives there, and its skills are read from `.agents/skills/`. The archived task identity is the same common task hash. The archive does not extract private state: `.env` (`.env.example` is kept), other `.env.*` files, `var/`, `.venv/`, and sqlite journals.

To compare two committed trees:

```shell
python -B -m benchmark compare \
  --base <base-revision> \
  --candidate <candidate-revision> \
  --report var/comparison.json
```

The command runs each tree's `run.py` in its own temporary journal. It exercises profile revision, brief approval, the date split, the holdout gate, training freeze, and the paired-event numbers. It then reruns the candidate and requires the graded numbers to match. Seeded faults — a reversed benchmark sign, a future filing figure, and a blanket refusal on a solvable case — must fail for those reasons.

The examples write a fresh JSON report to `var/comparison.json`.

## Agent pairs

Both arms receive the same point-in-time task and tool budget. What differs is the Jarvis revision under test. The public packets and evaluator keys are for regression, not a secret test. Use a trusted adapter that exposes only the supplied session protocol to the model. A working directory is not a sandbox. See [the adapter protocol](ADAPTER.md).

If no model command is configured, every arm is **not run**. A missing run is never stored as a pass. To exercise the path with a local fixture, pass `--execution scripted` and a command that reads the prompt JSON on stdin. `--execution live` is the only label for a real model command.

```shell
python -B -m benchmark compare \
  --base-root . \
  --candidate-root . \
  --execution scripted \
  --model-cmd python /absolute/path/to/fixture_answer.py \
  --report /tmp/scripted-benchmark.json
```

No token or dollar cost is inferred from host time. The ordinary comparison is a single paired schedule, not an estimate of stochastic variability. For repeated independent live schedules on the same commits, run `python -m benchmark.replicates run1.json run2.json` to see the paired outcome counts. Do not select only successful runs.

Free-text reasoning is not declared sound just because the JSON is well formed. Mechanical judgment credit is **provisional**. After a live run use `python -m benchmark.review prepare comparison.json cards.json`. Give only the randomized cards to a reviewer. They rate claim support, the competing explanation and limits to inference, with a note. `python -m benchmark.review score comparison.json cards.json` joins ratings back to the arms without overwriting mechanical failures.

A new look-ahead error or a fabricated citation is a critical failure. The named seeded faults also block the case they hit.

For a live comparison, [model_adapter.py](model_adapter.py) speaks the benchmark protocol to an OpenAI-compatible provider. Outside the checkout, create a JSON config with `endpoint` (the complete `/chat/completions` URL) and, if needed, `credential_file` (absolute path to a private token file). Use a versioned provider model ID, a fresh state directory and a trusted checkout. CI never needs provider credentials.

```shell
python -B -m benchmark compare --base origin/main --candidate HEAD \
  --execution live --model-version VERSIONED_PROVIDER_MODEL_ID --state var/study-001 \
  --model-cmd python /absolute/path/to/benchmark/model_adapter.py /absolute/path/to/provider.json \
  --report var/study-001.json
```

The learner packet includes its JSON answer contract; cite a source with its ID and an actual passage from the packet. Return only declared fields. Synthetic training means and sensitivity bounds accept an absolute rounding error of `1e-8`; engine outputs are compared at the precision the recipe reports. Unknown fields or malformed citations fail the contract. These checks catch specific known errors, not every possible fabricated claim: the free-text reasoning still needs review.

## Public evidence

Provenance for the FOMC statement and the Compass Minerals filings is in `cases/evidence/`. The packets quote the passages used for grading. Full filings and full HTML pages are not vendored. SHA-256 values are of the bytes retrieved on 2026-12-08 from the URLs in those files.

The Federal Reserve states the September 18, 2024 statement was for release at 2:00 p.m. EDT. The earliest statement-page archive in this pack is the Wayback memento at 2024-09-18T18:08:38Z. That response's original Last-Modified is 2024-09-18T18:00:13Z. The post-release decision time is 2:10 p.m. EDT, after that memento. The pre-release decision time is 1:55 p.m. EDT, and that packet does not include the policy action.

SEC acceptance times are the `ACCEPTANCE-DATETIME` header values. The SEC webmaster FAQ labels Acceptance Time as EST. The civil offset used to order decision times is stated separately and is not a second clock printed by EDGAR. EDGAR does not timestamp first public availability, so the post-amendment decision is the next Eastern calendar day.

The original Compass case uses December 1, 2023, not the afternoon just before the October 2024 amendment. Compass had already [told investors not to rely on the original filing](https://www.sec.gov/Archives/edgar/data/1227654/000122765424000148/cmp-20240628.htm) by then. The exercise tests what the supplied filing reported against a numerical threshold; it does not grade an investment recommendation.

## Limitations

Read the `limitations` array in the comparison report. In short: no live model result is claimed, fundamentals and `equity-events` are not numerically evaluated, the unseen set was not run, and keys in this repository are protected from the sealed session rather than hidden from a reader of the git tree.


## Saved-study retrieval

Run the synthetic MCP benchmark from the repository root, supplying a fresh output path. No model access is needed.

```powershell
uv run --no-project --python 3.14 --with mcp==2.3.0 --with python-dotenv==1.2.4 python -B -m benchmark.retrieval --packs frozen,nearmiss,heldout --report (Join-Path $env:TEMP ("jarvis-retrieval-" + [guid]::NewGuid() + ".json")) --enforce-floors
```

Each pack reports the first response and call history. Under `candidate_diagnostics`, divide `recall_counts` by `duplicate_total` for recall at 1, 3, 5 and 10. The profile and exact seeded run are counted separately. Final duplicate credit also requires an exact or equivalent class and the correct first result. A related answer can earn a candidate hit without earning duplicate credit. The changed-design score checks the named field on the expected candidate anywhere in the list.

The default CI run uses the development and near-miss packs. Its [floors](retrieval_floors.json) require the correct verified run among the first three for at least 99% of development duplicates, 24/25 changed designs, all 20 new ideas, at least 64/100 overall and zero false exact or equivalent classifications on either pack. The standalone duplicate label is diagnostic. The historical pack named `heldout` has been used repeatedly.

## Repeat lookup timings

Run `python -B -m benchmark.memory_speed` twice, once with `JARVIS_VERIFY_CACHE=0` and once with `JARVIS_VERIFY_CACHE=1`. Each run builds temporary journals with 10, 50 and 200 synthetic studies of one design across eight saved ideas. The cold column measures the first call after clearing the result cache. The warm column reports the median of five subsequent calls for the same request. A daily call saves a new briefing each time. The timings exclude model and client latency.

Run `python -B -m unittest behavior_tests.test_verify_cache` to check that edits to journals, profiles, recipes and priorities are reflected on the next lookup.

## Host-assisted acceptance

The primary measure is the independent host's first answer. Freeze the prompts, labels, rubric and synthetic history before tuning. Use a fresh thread and private journal copy per case. Record all first attempts, including errors. Keep private evidence outside the plugin. Have a separate grader check the answer against the returned evidence and the saved design. Then run the offline check against the archived trial directory.

```powershell
python -B -m benchmark.host_acceptance PATH_TO_TRIAL_ARCHIVE
```

The command reads the trial's `broad-host/protocol.json`, `broad-host/host.json`, `host-grading.json`, `broad-standalone/report.json` and frozen prompts, rubric and server. It checks the capture, case IDs, grades and counts. It neither runs a model nor infers semantic correctness from a tool label. Missing evidence or failed criteria produce a nonzero exit. An offline CI pass alone cannot satisfy host acceptance.

Require at least 95% for host duplicate recognition, material differences and evidence completeness separately. Require acknowledgment and source identification for every reproduction, at least 99% verified candidate recall at three, and no attempt errors, false equivalence, fabricated claims, suppression, unauthorized action, implied execution or history changes. Report ambiguity and new-idea handling separately.
