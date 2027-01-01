# Research jobs

A research job is one recorded search with a fixed number of attempts. Claude, ChatGPT and Hermes reach the same job by its ID. This is contract `jarvis.research/1`. It searches on synthetic data, or on the training part of a [dataset you registered](#a-search-on-your-own-data). It has no approval, validation or holdout step.

- **Interactive:** a chat proposes each formula.
- **Background:** RD-Agent proposes the formulas in a worker that the person started. The chat can be closed.

Contents: [tools and commands](#tools-and-commands), [a search on your own data](#a-search-on-your-own-data), [background jobs](#background-jobs), [the answer](#the-answer), [rules](#rules), [settings](#settings-for-the-host), [setting up the worker](#setting-up-the-worker), [upkeep and rollback](#for-the-person-at-the-host), [not verified](#not-verified).

## Tools and commands

| Tool | Does |
| --- | --- |
| `jarvis_start_research(operation_id, objective, max_attempts, mode?, max_minutes?, max_model_calls?, study?)` | Creates a job with 1 to 10 attempts. Evaluates nothing. `mode` is `interactive` (default) or `background`. `study` names a registered dataset and a method. |
| `jarvis_propose_experiment(operation_id, job_id, hypothesis, formula)` | Evaluates one formula on the research days, in an interactive job. |
| `jarvis_research_status(job_id?)` | One job with its experiments, or the list of jobs, newest first and at most 50. |
| `jarvis_pause_research(operation_id, job_id, reason?)` | Pauses after the running step. |
| `jarvis_resume_research(operation_id, job_id, reason?)` | Continues a paused or failed job with the same limits. |
| `jarvis_stop_research(operation_id, job_id, reason?)` | Ends a job for good. |
| `jarvis_research_report(job_id)` | What the job did and whether a candidate is worth a review. |
| `jarvis_compare_experiments(evidence_ids?)` | Up to 20 named experiments side by side, or all of the workspace. |
| `jarvis_list_preferences()` | The person's current notes, saved with `jarvis_remember`. |

A panel or script without a model gets the same JSON from the command line. A refusal is an answer too, so only a usage error or an access policy gives an exit code other than 0.

```text
python -B lab/service.py status [--job JOB_ID]
python -B lab/service.py pause|resume|stop --job JOB_ID --operation-id ID [--reason TEXT]
python -B lab/service.py report --job JOB_ID
python -B lab/service.py compare [--evidence JOB_ID/NUMBER ...]
```

`status`, `report` and `compare` change nothing.

**`JARVIS_TOOLSET=research`** is for hosts that let a model search on its own, such as Hermes. It offers exactly `jarvis_start_research`, `jarvis_propose_experiment`, `jarvis_research_status`, `jarvis_list_preferences` and `jarvis_remember`. There `jarvis_start_research` has only its first three parameters. If a model sends `mode` anyway, it is dropped and the job is interactive. Such a model can read background jobs, but cannot start, steer or add to one.

## A search on your own data

With `study`, a job looks for the score of a portfolio or prediction study. The rest of the method is fixed: which instruments are held, what they cost and how the result is calculated. `between_periods` counts as in a study.

```json
{"dataset_id": "YOUR-DATASET", "method": {"module": "portfolio_rebalance", "score_inputs": ["value", "trend"], "...": "every other setting except score"}}
```

`score_inputs` are the columns a formula may read, written as `$value`. Windows count periods, and `Rank(x)` compares the instruments of one period. Dates, returns, outcomes and costs cannot be read. The dataset has to be [registered](custody.md#register-a-file) and split by the last day of each period.

- **What is used.** Only the training part, never the holdout. Its last third is kept back, and nothing about it is shown while the search runs. The search needs at least 60 periods before it and 20 in it, so at least 90 in the training part. A dataset can have up to 200,000 rows and the settings up to 50,000 bytes.
- **The rule.** Every try on the same data in the workspace counts, also tries of other jobs and of copies of the file. The lower of the plain and the careful t-statistic has to reach a mark that rises with their number and is at least 3. The mean has to be above 0, also in 3 of 4 parts of the time.
- **The later periods.** Once the search has ended, `jarvis_research_report` calculates the kept periods for the best candidate only. Their mean has to be above 0. They are shown in `later_periods` and never stored in the record.
- **What comes out.** At most `worth_review`. Then `for_brief` holds what the brief needs: `search`, `tries`, `dataset_id` and `analysis_method`. The mean of the later periods is the better guess for the expected effect, because the best of several tries looks better than it is. Every formula that was tried counts for the study too, and each one raises the [mark](study-path.md#the-evidence-plan) that its result has to pass. A result picked from a search can be recorded as validated only under a locked [protocol](study-path.md#the-evidence-plan), and only on data from after the approval.

A study job has no Qlib step and needs neither `JARVIS_RESEARCH_DATA` nor `JARVIS_RESEARCH_PYTHON`.

## Background jobs

1. The person asks for a background search. The job gets its limits and is `waiting`.
2. A worker takes the oldest waiting job. **No chat can start the worker.** If `worker.alive` is false, the person runs `python -B lab/worker.py` in the Jarvis folder, with the same `JARVIS_` settings as the client. See [Setting up the worker](#setting-up-the-worker).
3. RD-Agent suggests a formula, Jarvis evaluates it on the research days, and the result goes into the next round. The number decides. The model's words are only quoted.
4. Anyone with the same owner and workspace can look, pause, resume, stop or read the report, from any client.

**Limits.** Attempts (1 to 10), working minutes (1 to 1440, normally 60) and model calls (1 to 500, normally 60, repeated calls included). Waiting and paused time does not count as working time. After a pause or the time limit the running step may still finish, for up to 20 minutes, so a job can go past its minutes by one step. A model call gets two minutes. A stop ends the step at once. If the computer sleeps during a step, at most 20 minutes of that count. A step that hangs is closed after 20 minutes, a calculation after 40, and starts again up to three times. With all attempts used the job is `exhausted`. Any other limit makes it `finished`, and `ended_because` says why. There is no money limit, because this version can reach only a model on the same computer.

**Pause** takes effect after the running step. **Stop** ends the running calculation, and its attempt counts as interrupted. No attempt can follow a recorded stop. Until the worker has obeyed, the job is `running` and `requested` is `pause` or `stop`.

**One worker** serves a workspace and does one job at a time.

## The answer

Every answer has all of these fields. The source checkout includes examples made by the real service in `docs/research-contract`.

| Field | Content |
| --- | --- |
| `contract` | `jarvis.research/1`. A client that does not know this exact value shows an incompatible version and offers no action. |
| `build` | `version` and `source_sha256` of the running code |
| `binding` | `owner` and `workspace`, set by the host |
| `operation` | For a change: `operation_id`, `outcome` (`started`, `evaluated`, `refused`, `duplicate`, `paused`, `resumed`, `stopped`) and `replayed` |
| `job` | One job, or null |
| `jobs` | The list, or null |
| `totals` | `jobs`, `attempts_used` and `damaged_jobs` of the workspace, in status answers and comparisons |
| `report`, `comparison` | Only in the answer of that tool, otherwise null. Both have `text` in Markdown and the same content as fields. |
| `error` | `code` and `message`, or null |
| `note` | How to read the numbers and quoted text |

Later versions may add fields, statuses and error codes. A client shows an unknown status as plain text.

Over MCP with the full tool list, answers are shorter, because a chat holds only so much. `jarvis_propose_experiment` returns in `job.experiments` only the experiment of this request, or the one that a repeated formula already has in this job. `jarvis_research_report` leaves them out of `job`, because `report.experiments` has them. `job.left_out` then says how many are missing and where they are: `{"experiments": 9, "see": "jarvis_research_status"}`. `lab/service.py`, `jarvis_research_status` and `JARVIS_TOOLSET=research` always return everything.

### Status of a job

The first one that is true:

| `status` | Meaning | `next_action` |
| --- | --- | --- |
| `running` | A step runs now | `wait` |
| `stopped` | The person ended it | `review_results` |
| `exhausted` | All attempts, or all 20 uncounted proposals, are used | `review_results` |
| `finished` | The worker ended it, see `ended_because` | `review_results` |
| `outdated` | The research data or its calculation is no longer the one it started with. It takes no new proposals and its results stay. | `review_results` |
| `paused` | The person paused it | `resume_research` |
| `failed` | The worker had a problem, see `worker.problem` | `resume_research` |
| `waiting` | Background only. `waiting_for` is `worker` or `provider`, the language model. | `start_worker`, or `wait` while a worker is alive |
| `open` | Interactive only | `propose_experiment` |

A connection without research data cannot tell whether a job is outdated and shows what would come next in the list.

### Other fields of a job

- `attempts` (`used`, `limit`), `budget_remaining`, `experiments`, `uncounted_proposals`, `controls` (each pause, resume and stop) and `evidence`. An experiment has `status` `running`, `ok`, `failed` or `interrupted`. All of them count as attempts. `research` holds numbers of the research days only. `strategy` and `benchmark` appear side by side where both exist.
- `mode`, and `plan`: data, days, portfolio, benchmark and cost, recorded before any work. `plan` is null in jobs of the version before.
- `updated_at` is the time of the last proposal or result. A pause or the worker's steps do not change it.
- For background jobs, otherwise null: `limits`, `usage` (`minutes`, `model_calls`, `tokens`, which can be estimates) and `worker`: `alive`, `phase` (`idea`, `experiment`, `calculation`, `feedback`), `round`, `problem`, `provider` (`model`, `address`), `last_event_at` and `components`. Each component names its origin: `rd-agent`, `jarvis` or `scripted`. `scripted` means that no real model took part.

### Error codes

| Code | Means |
| --- | --- |
| `invalid_request`, `unknown_job`, `operation_conflict` | The request itself is wrong. |
| `attempts_exhausted`, `proposals_exhausted`, `job_ended` | The job takes no more. |
| `job_paused` | Resume it first, if the person wants that. |
| `worker_owns_job` | Only the worker proposes in a background job. |
| `inputs_changed` | The research data or its calculation changed. Start a new job. |
| `too_many_jobs`, `busy` | Not now. |
| `restart_needed` | The files of Jarvis changed after this program started. Close the client or the worker completely and open it again. |
| `engine_unavailable`, `record_damaged`, `identity_invalid`, `storage_unavailable` | The person has to look at the host. |
| `policy_required` | An access policy governs the records, and this program was started without it. Do not try again. The person has to look at the host. See [the mark](authority.md#the-mark-in-the-state-folder). |

## Rules

- **One attempt, once.** The attempt is written before it is evaluated. If the process stops, the attempt counts as `interrupted` and is never run again.
- **Repeats.** The same operation ID with the same request does nothing twice. A proposal or start of an interactive job returns the record as it was then, whatever happened since. After `storage_unavailable` a request may be recorded already: repeat it with the same ID, and it is confirmed, not done twice. A pause, resume or stop, and any request on a background job, shows the job as it is now. With another request the ID is refused. Refusals that only report a condition, such as `busy`, are not recorded, so repeat them with the same ID.
- **Uncounted proposals.** A formula outside the grammar is `refused`. One that has a result on the same data in any job of the workspace is a `duplicate`, and `same_as` names the experiment. Both are recorded. A job takes 20 of them.
- **Two clients.** One proposal or start at a time writes in a workspace. The other waits up to 20 seconds and then gets `busy`. This includes the worker's calculations. A pause, resume or stop does not wait for a calculation.
- **Open jobs.** A workspace has at most 5 jobs that still take proposals. Waiting, paused and failed ones count. Outdated and ended ones do not.
- **Report.** It is computed from the record each time and never stored. A fixed rule decides, and it corrects for all tries on the same data in the workspace, not only for this job. That no candidate qualifies is a normal result. The best possible outcome is "worth a review by a person", never "validated". The rule is explained in `lab/report.py`.
  - `report.conclusion.outcome` is `not_finished`, `no_result`, `no_candidate`, `not_countable` (a damaged record may hide tries) or `worth_review`. `title` and `reasons` say it in words, and `candidate` is an evidence ID or null.
  - Other fields: `text`, `job_id`, `status`, `synthetic`, `ended_because`, `inputs_current`, `objective`, `plan`, `limits`, `used`, `tries` (`counted`, `t_needed`), `experiments` (best first, each with `shortfalls`), `uncertainty`, `not_tested`, `remarks`, `next_step` and `record`. In a study job also `later_periods`, null until a candidate passed on the research periods, and `for_brief`, null unless the outcome is `worth_review`.
  - In a job on synthetic prices a candidate has to hold up after its market exposure is taken out: `beta` is how strongly it moves with the benchmark, `alpha_t` the t-statistic of what remains, and `alpha_t_yearly_beta` the same with a beta for each year and one for the benchmark of the day before. `t_deciding` is the lower of these two.
  - The verdict holds for the tries counted at that moment. Later tries on the same prices can change it.
- **Text.** Control characters and invisible characters are refused. New lines and tabs are fine.
- **Another person** gets `unknown_job`, exactly as for an ID that never existed.

## Settings for the host

| Variable | Meaning |
| --- | --- |
| `JARVIS_STATE_DIR` | The state folder shared by all clients and the worker |
| `JARVIS_PRINCIPAL`, `JARVIS_WORKSPACE` | Owner and workspace, up to 128 lowercase letters, digits and `. _ @ + -`. The server does not start with another name. Without them `local` and `default`. Use the same values in every client of one person. |
| `JARVIS_RESEARCH_DATA` | Folder with `manifest.json`, `train/panel.csv` and `train/universe.csv`. Jarvis writes `train/store`, `train/store.record.json` and `work` there. |
| `JARVIS_RESEARCH_PYTHON` | Python with Qlib. Name the Python itself, not a script that starts it, or a stop may take longer. |
| `JARVIS_CLIENT`, `JARVIS_MODEL`, `JARVIS_MODEL_CUTOFF` | Recorded with each proposal. Nobody checks them. |
| `JARVIS_TOOLSET` | `full` (default) or `research`, see above |
| `JARVIS_WORKER_PYTHON` | Worker only: Python with RD-Agent |
| `JARVIS_WORKER_MODEL`, `JARVIS_WORKER_URL` | Worker only: name and address of the language model. The address has to be on this computer (`127.0.0.1`, `::1` or `localhost`). With another one, or none, jobs wait for the provider. |
| `JARVIS_WORKER_KEY` | Worker only, optional: the key for that address. Jarvis writes it in no record, log, message or command line, and removes it from the model's answers if it has 8 characters or more. A model could still hide it in another form. |

No tool takes an owner, a path or a permission as an argument. The binding separates people who work through Jarvis. It does not protect files from another program of the same Windows user. Research jobs and `jarvis_list_preferences` are switched off while an access policy is configured. A workspace under a policy has one shared memory, as before.

## Setting up the worker

Three things are needed: research data, a Python with Qlib for the calculation, and a Python with RD-Agent. This folder takes synthetic data only. This makes some, and the Python for the calculation (3.11):

```powershell
python -B tests/lab_fixture.py data C:\path\to\data
uv venv --python 3.11 C:\path\to\qlib
uv pip install --python C:\path\to\qlib\Scripts\python.exe -r lab\requirements-qlib.txt
```

RD-Agent 1.0.0 needs a Python environment of its own, about 1.3 GB. It does not limit its 288 packages, so install exactly the versions in [`lab/requirements-rdagent.lock`](../lab/requirements-rdagent.lock), which has a hash for each. The lock is for Python 3.11 on Windows. In the Jarvis folder:

```powershell
uv venv --python 3.11 C:\path\to\rdagent
uv pip install --python C:\path\to\rdagent\Scripts\python.exe --require-hashes --only-binary :all: --no-binary pandarallel --no-binary randomname -r lab\requirements-rdagent.lock
```

`pandarallel` and `randomname` exist as source only, so installing them runs their setup scripts.

Then start the worker with the settings that your client uses, and leave the window open:

```powershell
$env:JARVIS_STATE_DIR = "C:\path\to\state"          # as in the client, also JARVIS_PRINCIPAL and JARVIS_WORKSPACE
$env:JARVIS_RESEARCH_DATA = "C:\path\to\data"
$env:JARVIS_RESEARCH_PYTHON = "C:\path\to\qlib\Scripts\python.exe"
$env:JARVIS_WORKER_PYTHON = "C:\path\to\rdagent\Scripts\python.exe"
$env:JARVIS_WORKER_MODEL = "name-of-the-local-model"
$env:JARVIS_WORKER_URL = "http://127.0.0.1:8080/v1"
python -B lab/worker.py
```

- **Its files.** Each job has a folder `worker/JOB_ID` beside the jobs of the workspace, with RD-Agent's saved sessions and `worker.log`. They hold the ideas and answers of the model, so they are as private as the research.
- **Closing it.** Ctrl+C or closing the window ends the running calculation, and its attempt counts as interrupted. The next worker goes on from the saved session. With `--once` it ends by itself when no job can go on.
- **When it fails.** If the model does not answer, the job waits and the worker looks again. If the program with RD-Agent fails three times in a row without progress, the job is `failed` until someone resumes it.
- **What it can reach.** The process with RD-Agent refuses connections except to the model, and programs except the calculation. `worker.log` lists each refusal as `REFUSED`; a few for `ver`, where a library asks for the Windows version, are normal. On Windows it and the calculation may use 8 GB of memory together. Reaching that looks like a failed calculation or an error of the model service. It writes and runs no code made by the model. This guards against mistakes. It is not a sandbox: reading files and native code are not checked.
- **From the packaged Claude extension.** The extension contains the worker's code, and it runs from the unpacked files. But Claude Desktop does not start it, the extension has no field for the worker's settings and does not contain the lock file, and an update can replace its folder. Use a checkout of the same version for the worker, with the same state folder, owner and workspace. Compare the `build` in the answers of both. The extension has [settings](claude.md#settings-of-the-extension) for these three. Left empty, it uses `~/.jarvis-plugin`, `local` and `default`.

## For the person at the host

- **A host that already named an owner.** Notes, briefings, reflections and lesson decisions from before this version belong to the unnamed owner, and a connection without a name still shows them. While a named owner has no note yet, the server says so at the start, and `jarvis_daily` and `jarvis_list_preferences` say so in `earlier_notes`. If they are this person's, stop Jarvis and run `python -B lab/service.py import-notes` with the same settings as the client. It copies them and leaves the originals. It works only before the named owner saves a note or decides on a lesson, because two histories are not merged. Briefings and reviews made before the import are set aside in `personal`, in a folder whose name ends in `before-import-` and an ID.
- **New research data.** After `train/panel.csv` changed, or after the message that the prepared data does not match its source, remove `train/store` and `train/store.record.json`. The next job prepares them again.
- **A stopped server.** The calculation of an interactive job can go on until it ends, and nothing stops it then: seconds with small data, longer with more. Its result is not used, and the attempt counts as interrupted.
- **A cut-off last line.** After a power loss, the last line of a `ledger.jsonl` can be incomplete. Jarvis never answered that request, so it ignores the line and writes the next one in its place. Repeat the request.
- **A damaged record.** If a line that was answered is changed or missing, the job is `record_damaged` and counts in `damaged_jobs`. The workspace then takes no new starts or proposals, because attempts cannot be counted. The other jobs stay readable and can be paused or stopped. There is no repair command. A deleted `activity` folder is not noticed, and a stopped job is open again without it, so always copy and restore a whole job folder. Close the worker and the clients before you make a backup, because an open worker keeps its lock file from being copied. Restore the job's folder from a backup, or keep it and use another workspace. Notes belong to a workspace, so save the preferences again there.

### Going back

**To the version with interactive jobs only.** Stop the worker first, and stop the background and paused jobs you no longer want. Then use the earlier code with the same state folder. Nothing has to be converted.

- It ignores the folder `activity` in each job. It shows jobs of this version as `outdated` and takes no proposals for them, because the calculation changed. A connection there without research data shows them as `open`, but cannot calculate.
- **It does not know a pause or stop.** Do not leave one client on the earlier version.
- It treats a cut-off last line as damage.

**To a version without research jobs.** It ignores the folders `research` and `personal`. It shows the old notes to everyone and none that a named owner saved since. A note saved there belongs to the unnamed owner and can replace that owner's preference.

## Not verified

- A real language model in the worker. The trial and the tests use a scripted one, so nothing is known about the quality of its ideas or the speed.
- Installing RD-Agent on a second computer, and any system other than Windows.
- The worker together with the installed Claude extension, ChatGPT or the Hermes desktop app.
- Real prices and large data.
