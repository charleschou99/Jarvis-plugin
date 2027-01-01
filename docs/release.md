# Jarvis release checks

Run [Jarvis release checks](../.github/workflows/jarvis-benchmark.yml) on every pull request and every `v*` tag. The workflow also supports a manual run and a reusable workflow call. **Jarvis release gate** is the single required status. A failing, skipped, cancelled or incomplete matrix blocks a GO. A release is valid only for the tested plugin commit and the recorded Claude bundle SHA-256.

## Repository setup

Jarvis-plugin contains the product, its test fixtures and the release workflow. Jarvis-benchmark contains the evaluator, its own integration tests, packs and grading rules. On the measurement runner, plugin tests run before CI checks out the evaluator. A separate runner independently collects historical observations. A third runner reviews both jobs.

The present release reference is 0.8.1 at `ef89f7fae0144a1f67dfa90e2fd32c3e765245e0`. Update the workflow's release base to the last shipped commit for the next release. PR runs compare their tested merge commit against the PR base. Keep the tag `jarvis-0.4.2-baseline` at `82bb593c4bb6803c13ca5ec2a20c0c44e4bdeb8f` in the plugin repository. Clone with full history and tags.

Before enabling this workflow on GitHub:

1. Publish the reviewed standalone checkout to `charleschou99/Jarvis-benchmark` at the exact tag printed by `python -B release/checks.py ref`. Protect the tag against changes. The tag is `bench-` followed by the full [content digest](../release/benchmark.sha256). The workflow checks the files against that digest both before and after evaluation and records the resolved Git commit.
2. For a private benchmark, make a read-only repository credential available as the Actions secret `JARVIS_BENCHMARK_READ`. Run only trusted code with private fixtures. Fork pull requests without access stay blocked. Use a reviewed trusted branch for those runs. The default token suffices for a public evaluator.
3. Require **Jarvis release gate** in the plugin repository's ruleset. Protect release tags and restrict publishing to the release process. A separate publication workflow must call this workflow and depend on its success for the same commit. These read-only checks do not publish releases or change GitHub settings.
4. Keep the separately reviewed verification commit on its own protected ref in Jarvis-benchmark. Set the administrator-controlled repository variable `JARVIS_GATE_COMMIT` to its complete 40-character Git revision. The verification checkout contains the runner, approved control hashes, tool inventory and historical source. It must be readable with the same read-only credential. Keep this ref separate from the evaluator tag. The pinned evaluator revision is `b4dbcdf23dd460a2804b05ea6bd06127b1c7961e`.
5. Require independent approval for both workflow files and all release controls. Protect the required workflow itself against replacement. A status name alone does not establish who ran the check. Inspect the verifier commit and its policy on each control change. Never derive the approved revision from a pull request or its artifacts.

### How the jobs fit together

The [per-environment workflow](../.github/workflows/jarvis-environment.yml) keeps the artifact IDs and commitments for each matrix cell separate. The measuring job retains the ordinary base comparison, test IDs, tool and view checks, retrieval and morning replay. The historical job records six public synthetic modes, including the raw responses, subprocess logs, journals and first attempts. Its baseline is `6c5c268c97307c34fe9c110acf864438173aad8a`. Its candidate must be the same tested commit. Neither job can issue an approval.

The clean verifier receives the two artifact IDs and three SHA-256 commitments through job outputs. It checks the downloads, runner, attempts, source trees, evaluator, bundle and release controls, then regrades the public evidence. Only then does it supply `JARVIS_EXTERNAL_CAPTURE`, `JARVIS_EXTERNAL_AUTHORITY` and `JARVIS_EXTERNAL_AUTHORITY_SHA256` to the final checker. The authority binds the historical run and receipts. The ordinary comparison remains in the reports directory. Verification requires the same Python executable path and exact version as the capture. Missing or mismatched inputs leave the release on hold.

Windows behavior tests require an ordinary account. The launcher starts a worker under the same account with administrator and backup rights disabled. Before the long suites, a preflight checks the worker's account, checkout and ability to write reports. It also runs the custody status tests and the guide's vault and inbox checks on temporary files. The full behavior suite must repeat these tests to produce evidence. The job fails if the worker cannot start or still has those rights. Never skip the custody assertions. Require the Windows-specific tests on Windows and the registry permissions test on Linux.

To upgrade the benchmark, review the change separately, including any changes to cases, answers or floors. Compute the new digest from a clean, LF-normalized checkout with `python -B release/checks.py digest ../Jarvis-benchmark`. The digest covers relative file names and bytes for every file except Git metadata, including any local output left in the checkout. Update the pin as a reviewed change, publish the matching immutable tag, then rerun every check. Never refresh the pin automatically during a release.

## Local rehearsal

Use Python 3.11 or 3.14, Git and uv. The examples start at the plugin root. Keep disposable state and generated reports outside both source trees. Set `UV_PYTHON` to a working interpreter if needed. The strict suite runner fails on empty discovery, missing mandatory test IDs, duplicates, errors, failures, an expected failure that is no listed [known gap](#local-rehearsal), or a skip that [release/may-skip.txt](../release/may-skip.txt) does not name.

That list holds the suite, the test and the exact reason. Its tests need Qlib, RD-Agent, an earlier version of the plugin or another operating system, or repeat a part that runs anyway. The report names each one under `not_run`, and the log shows `NOT RUN`. They count as untested, so run them on a computer that has what they need before a release. A mandatory test can never be in the list. A test whose name ends in `known_gap` shows a fault that this version misses. It is an expected failure: the report lists it under `known_gaps`, the log shows `KNOWN GAP`, and it never counts as passed. The run fails if the gap is closed and the test keeps its name, or if it fails for another reason. The browser tests are not in it: without Chromium the suite fails. A test for one operating system runs in the other half of the matrix.

The reviewed inventories in [release](../release/) list mandatory plugin, behavior and benchmark test IDs. Every discovered test must succeed, except the skips and known gaps named above. When adding or renaming a required test, review its new ID against the old coverage and update the corresponding sorted `*-tests.txt` file in the same change. CI never regenerates these lists. After adding tests, `python release/checks.py inventory tests` shows what differs, and `--write` adds the new IDs to the list (use `behavior_tests` for the other suite). Test IDs that are gone stay in the list and are named. Only `--removed` takes them off, so read them first. The final check matches each suite's successful IDs and count against its inventory. The browser inventory records group, width, payload and check names, with `-` for an ungrouped row and `both` for both widths. Review changes to that coverage alongside the browser harness.

```powershell
$plugin = (Get-Location).Path
$evaluator = (Resolve-Path ../Jarvis-benchmark).Path
$reports = Join-Path $env:TEMP ("jarvis-release-" + [guid]::NewGuid())
python -B release/checks.py check-pin $evaluator
uv run --no-project --python python --with mcp==2.3.0 --with python-dotenv==1.2.4 --with playwright==1.66.0 python -B release/checks.py suite tests
uv run --no-project --python python --with mcp==2.3.0 --with python-dotenv==1.2.4 python -B release/checks.py suite behavior_tests
$env:JARVIS_PLUGIN_ROOT = $plugin
Push-Location $evaluator
try {
    uv run --no-project --python python --with mcp==2.3.0 --with python-dotenv==1.2.4 python -B "$plugin/release/checks.py" suite benchmark/tests
    python -B -m benchmark compare --base ef89f7fae0144a1f67dfa90e2fd32c3e765245e0 --candidate-root $plugin --report "$reports/compare.json"
    python -B -m benchmark.week --report "$reports/week.json"
    uv run --no-project --python python --with mcp==2.3.0 --with python-dotenv==1.2.4 python -B -m benchmark.retrieval --report "$reports/retrieval.json" --enforce-floors
    python -B -m benchmark.retrieval --verify-report "$reports/retrieval.json"
} finally {
    Pop-Location
    Remove-Item Env:JARVIS_PLUGIN_ROOT -ErrorAction SilentlyContinue
}
```

This rehearsal can evaluate uncommitted working files. Only CI on a clean, identified commit can produce the release status. See the workflow for the complete commands, including the separate client and browser checks.

## Required evidence

All four combinations of Ubuntu and Windows with Python 3.11 and 3.14 must pass.

| Check | Acceptance |
| --- | --- |
| Plugin and behavior suites | All tests in `tests/` and `behavior_tests/` pass without the benchmark present, except those that `may-skip.txt` allows to be skipped. These cover approval, holdouts, evidence, research methods, memory, cache safety, daily work and views. |
| Package and client contracts | The committed bundle matches the rebuilt artifact byte for byte. Manifests, launchers and version agree. `check_mcp.py` passes for source and bundle with matching contracts. `check_daily_clients.py` preserves the saved briefing across launchers. |
| Research view | Both widths pass all 13 seeded payloads and at least 200 distinct fuzz cases each. All 751 fixed and six checks per fuzz case per width must pass. The served resource must match and the server process must record the same Python version as the driver and final validator. |
| Evaluator | Pinned checkout and historical baseline available. All evaluator tests pass, including the three-pack duplicate decision test. |
| Saved-study retrieval | All 100 frozen and 38 near-miss cases must be present in order with a passing reproduction check and no research writes. The final evidence check rechecks the evaluator pin, rescores the recorded responses against pinned cases, verifies the summaries and enforces the floors again. Release additionally requires at least 97/100 frozen answers and all 38 near misses correct. |
| Research engine | Correct candidate and base, independent gold match, deterministic repeat, no critical failures and all three seeded faults detected for their intended reasons. Recalculate the mean and each training and holdout event from both public panels. |
| Ten mornings | All ten first attempts pass against the pinned 0.4.2 baseline. Rebuild the ordered inputs and grade the receipts again. |

Each environment retains separate reports, capture and verdict artifacts keyed by run, attempt, OS and Python version. Verdicts identify the exact product and bundle. The final gate requires all four distinct verdicts for the same commit, base and bundle. Rerun all jobs together after an interruption. Mixed attempts cannot qualify. The offline checks make no claims about live model performance, native host rendering, latency improvements or researcher productivity.
