# Benchmark model adapter

The benchmark runner starts one adapter process per arm. The adapter is a trusted executable outside the agent host. It is not an operating-system sandbox: the runner does not claim to hide the journal directory from a process that already has a filesystem. What the runner does guarantee is the protocol below.

Both arms receive the same first message, the same tool list, and the same model version. Neither message contains evaluator keys, key-file paths, or the factories directory. Each tool call is executed in that arm's own factories tree and journal. A changed skill file or recipe is visible only through those tool results.

## Command

If the adapter is a Python script, pass the interpreter first and the script's absolute path second. A first argument that is absolute, begins with `.`, or contains a slash is resolved before the process starts. A bare name such as `python3` stays on `PATH`.

```bash
python -B -m benchmark compare \
  --base-root . \
  --candidate-root /absolute/path/to/other/plugin \
  --execution scripted \
  --model-cmd /usr/bin/python3 /absolute/path/to/adapter.py \
  --state /absolute/path/to/benchmark-state \
  --report /absolute/path/to/report.json
```

`--base-root .` is the plugin root when that directory contains `run.py`. On a historical checkout with no root `run.py`, it is the `factories/` directory. The path is made absolute before any command uses it. Git archives omit private state (`.env` other than `.env.example`, `var/`, `.venv/`, and sqlite journals).

`--execution live` also requires `--model-version`. The version is recorded and is not inferred from the adapter. A live run without it is rejected before any attempt starts.

`--state` keeps the journals. Live comparisons default to a fresh `.state` directory beside the report. Scripted and engine-only comparisons default to temporary journals. Git archives are temporary. A failed or interrupted attempt cannot be overwritten.

## Protocol `jarvis-benchmark-adapter/v1`

Messages are UTF-8 JSON objects, one per line. Flush every line. The runner writes the first line to the adapter's stdin:

```json
{"protocol":"jarvis-benchmark-adapter/v1","type":"task","execution":"scripted","model":null,"model_version":null,"task_sha256":"<common task hash>","max_rounds":8,"tools":[],"task":{}}
```

`task_sha256` covers the case, objective, pre-cutoff packet, instructions, and tool list. It does not cover skill files, the recipe, the model version, or which arm is running. The packet's `case_sha256` equals that hash. Copy it into the final answer.

Reply with either:

```json
{"type":"tool_call","id":"1","name":"jarvis_get_skill","arguments":{"name":"study"}}
```

or:

```json
{"type":"final","answer":{"case_sha256":"<from the task>","decision":"..."}}
```

A tool result comes back on stdin:

```json
{"protocol":"jarvis-benchmark-adapter/v1","type":"tool_result","id":"1","ok":true,"output":{}}
```

The conversation allows 8 tool calls. The runner then expects a final answer. Unknown tools return `ok: false` and do not count as using the workflow.

Allowlist: `jarvis_get_skill`, `jarvis_list_topics`, `jarvis_list_profiles`, `jarvis_get_profile`, `jarvis_list_datasets`, `jarvis_list_runs`, `jarvis_get_run`, `jarvis_create_work_order`, `jarvis_split_dataset`, `jarvis_run_study`, `jarvis_freeze_training`.

`jarvis_get_skill` reads that arm's `skills/<name>/SKILL.md`. On a historical factories tree it reads `.agents/skills/<name>/SKILL.md`. `jarvis_run_study` runs that arm's `run.py` on the training partition only. A holdout partition is refused. For a synthetic panel, the harness has already approved the brief with `benchmark-test-reviewer`, registered the snapshot, and recorded the split. That approval is an intervention with `counts_as_agent_autonomy: false`. It is not agent independence.

The synthetic learner packet omits rows after `training_through`. The on-disk snapshot still has a later session, because the production split requires both sides. That file is not part of this protocol. The adapter is not given its path.

No API keys are placed in the adapter environment. `JARVIS_API_KEY` and `DEEPSEEK_API_KEY` are not forwarded.

## What is retained

The runner inserts the attempt and a claim event before it starts the adapter. These become a failed first attempt, and a later call for the same arm and case raises instead of replacing them:

- the executable cannot be started
- the conversation exceeds `--timeout-seconds`
- a line is not JSON, or is neither a tool call nor a final object

Calling a metadata tool alone is not research. The synthetic panel requires a successful training study; cases without a numerical study require consulting `study`, `research-framing`, `idea-discovery`, or `outsmart`. An unexercised workflow earns no execution or independence credit. A harness-approved study cannot get a fully independent score. `not_run` has no grade and no score. The final envelope may include provider `usage` with `prompt_tokens` and `completion_tokens`; missing counts are not treated as zero cost.

Reports record `requested_execution` alongside the attempt's `execution` and `model_started`. A live schedule with no answers is `attempted_no_answer`, including when adapter launch fails. The repeated-run summary counts the failed attempt.

The adapter's current working directory is an empty session except for `task.json`, which is the same object as the first protocol message. Do not read parent directories. The runner does not prevent it.

## Minimal adapter

```python
import json
import sys

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

def receive():
    return json.loads(sys.stdin.readline())

task = receive()
send({"type": "tool_call", "id": "1", "name": "jarvis_get_skill", "arguments": {"name": "study"}})
skill = receive()
send({"type": "final", "answer": {
    "case_sha256": task["task"]["case_sha256"],
    "decision": "mechanism_without_measured_edge",
    "alternative": "The skill was read and no measured edge was claimed.",
    "citations": [],
}})
```

Save it outside the repository if the run must not see benchmark keys. Point `--model-cmd` at that absolute path.
