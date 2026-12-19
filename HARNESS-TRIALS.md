# Try Jarvis from Codex, Claude Code, or Cursor

Open your `Jarvis-plugin` checkout in the harness you want to try. Start a fresh chat and paste this prompt. Use the same prompt in the other two harnesses.

> Run the two manual Jarvis trials described in HARNESS-TRIALS.md. Use this chat's model to answer both tasks. Work only from each printed case and use local arithmetic if helpful. Keep the first submission for each task, even if a check fails. Tell me both run IDs, the checks, and where I can inspect the answers. Leave the human review to me.

## Run the trials

1. Work from the Jarvis-plugin repository root. Use the current harness label (`codex`, `claude-code`, or `cursor`). Use the model name shown by the client if available. A fresh directory under `var/trials/` for each session keeps answer files from different attempts separate. If an older session used `factories/var/trials`, move `factories/var` to `var` at the repository root, or pass that directory with `--state`.
2. Run `trial-prompt discovery`. Using just the printed packet and instructions, write the lead, then challenge it. Save the JSON as `discovery.json` in the session directory. Submit it once through `trial-discovery`.
3. Run `trial-prompt study`. Using just the four supplied observations and the stated method, calculate the overall and cohort means and explain the result. Save the answer as `study.json` in the same directory and submit it through `trial-study`. The fixture answers, verifier, and other trial results are for use after submission.
4. Return the first attempt ID for each case, its verdict, any failed check, and the trace link or local inspection command. A retry gets its own run ID.

Run these PowerShell commands from the `Jarvis-plugin` repository root. Set `$harness` to the active client. Add `--model "DISPLAYED MODEL"` to each submission if the client identifies it.

~~~powershell
$py = 'python'
$harness = 'codex'
$attempt = New-Item -ItemType Directory -Path "var/trials/$harness/$([guid]::NewGuid())" -Force

& $py run.py --state var/trials trial-prompt discovery
# Write the Discovery answer to "$attempt/discovery.json".
& $py run.py --state var/trials --trace off trial-discovery "$attempt/discovery.json" --harness $harness

& $py run.py --state var/trials trial-prompt study
# Write the Study answer to "$attempt/study.json".
& $py run.py --state var/trials --trace off trial-study "$attempt/study.json" --harness $harness
~~~

Both pipelines and their checks use the Python standard library. To send traces to Langfuse, install the optional dependencies and credentials described in the [development guide](docs/development.md#langfuse-per-factory), set `$py` to that Python environment, and replace `--trace off` with `--trace on`.

## Read the evidence

~~~powershell
& $py run.py --state var/trials trial-results
& $py run.py --state var/trials show RUN_ID
& $py run.py --state var/trials verify-trace RUN_ID
~~~

`trial-results` lists each attempt with its harness, reported model, case fingerprint, machine verdict, latest human review and trace link. Compare runs with the same case fingerprint. `show` displays the task, submitted answer, machine check and evidence hash. In the Jarvis Langfuse project, filter by `manual-trial` and `harness-codex`, `harness-claude-code` or `harness-cursor`. `verify-trace` checks delivery after ingestion. You can inspect the local journal offline.

For **Discovery**, the machine checks the candidate fields, citation IDs and consensus labels. Read the cited sources to decide whether they support the argument and whether the proposed test could distinguish the lead and challenge. For **Study**, the machine checks each mean against the paired-event analysis method and requires an interpretation and a limitation. Judge whether the explanation represents what four synthetic observations can establish.

To record your decision about the machine verdict, take `evidence_sha256` from `show` and use `review RUN_ID --hash HASH --decision verify --reviewer NAME --note "..."` with the same `--state var/trials`. Use `reject` if the verdict missed a material problem. Use a note to record what you liked or would change. Jarvis traces the submitted case, answer and factory checks. Time spent in the chat, client tool calls, tokens and cost require separate harness telemetry.

## Try a lesson from a real correction

Keep one Discovery and one Study first attempt from each of the three harnesses. If the six answers give you no correction worth repeating, the baseline completes the experiment.

**Draft and approve.** Pick a run, inspect it with `show`, and record your correction using `review`. Write what the answer got wrong and what you expected. The review decision refers to the machine verdict. For example, use `verify` if a machine failure correctly caught an error. Run `show` again to get the review's `event_id`. Give the source run ID and event ID to a harness with this prompt.

> Read this Jarvis trial and my review. Draft one reusable instruction scoped to that factory and one observable criterion for judging it on fresh material. Save them with draft-lesson, show me the exact wording and draft hash, and leave approval to me.

The following examples use the same journal as the baseline. Replace the uppercase placeholders with the recorded IDs, text and hashes.

~~~powershell
$runner = @('run.py', '--state', 'var/trials')
& $py @runner draft-lesson RUN_ID --review REVIEW_EVENT_ID --instruction "INSTRUCTION" --criterion "OBSERVABLE OUTCOME"
& $py @runner show-lesson LESSON_ID
& $py @runner approve-lesson LESSON_ID --hash DRAFT_SHA256 --reviewer "YOUR NAME"
~~~

**Run a paired comparison.** Choose the lesson's factory. In separate fresh chats on the same harness and model, give one chat the control prompt and the other the lesson prompt. Use only the prompt for that chat. Record its first submission, including a failed check. Repeat both arms in a second harness. Keep the criterion in the researcher's review, outside the chats answering the task.

~~~powershell
# Example for Discovery. Use study and trial-study for a Study lesson.
& $py @runner trial-prompt discovery --case holdout
& $py @runner --trace off trial-discovery CONTROL_ANSWER.json --prompt CONTROL_PROMPT_SHA256 --harness codex --model "DISPLAYED MODEL"

& $py @runner trial-prompt discovery --case holdout --lesson LESSON_ID
& $py @runner --trace off trial-discovery LESSON_ANSWER.json --prompt LESSON_PROMPT_SHA256 --harness codex --model "DISPLAYED MODEL"
~~~

Copy both fingerprints printed by the prompt into each holdout answer. Pass that chat's `prompt_sha256` to `--prompt`. Jarvis grades the saved prompt even if the on-disk case later changes. The two arms have the same `case_sha256` and different `prompt_sha256` values. Pass `--trace on` instead of `--trace off` when Langfuse is configured. If the client hides its model name, omit `--model` from both submissions and note how you kept the model setting fixed.

**Decide whether to keep it.** Inspect the four answers against the approved criterion. Keep a lesson if it corrects the behavior on the fresh case, preserves the factory checks and transfers to the second harness. Record what changed in each pair using `--note`.

~~~powershell
& $py @runner trial-results
& $py @runner adopt-lesson LESSON_ID --pair FIRST_CONTROL FIRST_LESSON --pair SECOND_CONTROL SECOND_LESSON --reviewer "YOUR NAME" --note "OBSERVED BEHAVIOR IN EACH PAIR"
& $py @runner show-lesson LESSON_ID
~~~

`adopt-lesson` checks the first attempts, harness and model labels, prompt identities and machine verdicts. Your note records the judgment about the answers. Lessons stay scoped to their factory and can be reused explicitly with `--lesson LESSON_ID`. Keep using the default prompt for comparable baselines.
