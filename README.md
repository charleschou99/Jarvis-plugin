# Jarvis research plugin

Use the same research tools across topics in ChatGPT, Claude and Cursor. Jarvis 0.7.0 can recover your agenda, recall a saved outcome, search before framing, review the day's research, draft a brief, run an approved study and show the recorded evidence as a chart view with a text and numerical fallback. Rendering inside ChatGPT, Claude and Cursor is not yet verified; the fallback is what the tool result guarantees. The plugin includes built-in general, software A/B, equity-event and index-options topics, ten workflow guides, 39 MCP tools and synthetic examples.

## Jarvis 0.7.0

With **Show how each number was checked** switched on, a page Jarvis builds says how far each number on it was checked and who did each step: Jarvis, the assistant in the chat, or you on a review page in your browser. Jarvis prints each number itself from a calculation it ran. It is off by default, and with it off nothing changes. It is experimental: the labels help when the assistant is working honestly, they do not prove a number is right, and four independent tests each found ways to make a page say more than is true. [Show how each number was checked](#show-how-each-number-was-checked)

Import this working copy in [Cursor](docs/cursor.md). In a fresh chat, ask **“Jarvis, good morning. What should we work on today?”** With saved ideas, follow up in the same or a new chat: **“Investigate the second idea. Challenge my assumptions and come back with what you find.”** On an empty desk, start by saving an idea; Jarvis won't invent an agenda.

The `jarvis-daily` guide uses the host model for judgment. `jarvis_daily` records the ordered briefing, `jarvis_remember` stores an explicit preference, priority or correction, and `jarvis_investigate` resolves a numbered follow-up. Numbered ideas refer to a saved briefing, not a newly sorted list. Explicit preferences, priorities and corrections carry across chats sharing the same `JARVIS_STATE_DIR`. They don't change the approved research design or authorize execution. [Researcher walkthrough](docs/daily.md)

`jarvis_recall` returns a verified outcome immediately, including before the next daily review. `jarvis_record_conclusion` stores a conclusion only when you state it, tied to that run and evidence hash. `jarvis_rebuild_memory` backfills the local outcome index from studies already in the journal. It does not rerun a study or change an approval.

Try **“Did we ever look at shares opening away from yesterday’s close? What did we find against similar stocks?”** Before framing a new idea, `jarvis_search_studies` searches local revisions and leaves paused ideas out, listing them in `paused_matches` (search again with `include_paused=true` to include them). A `related` hit can be a paraphrase. The host compares controls, timing and sample with your request and confirms the result through `jarvis_recall`. A reproduction still needs the usual approval and execution checks.

Judge duplicate recognition by the host's first answer after checking the evidence. A single saved study can have separate training and holdout results. Ask about either partition or leave it open for a summary of both. When you ask to reproduce a study, Jarvis should identify the prior design and source runs and explain what remains before execution.

**“Jarvis, review today's research.”** calls `jarvis_review_research`. Without explicitly authorized chat history, coverage is journal-only. `jarvis_get_reflection` reads a saved revision. `jarvis_restore_reflection` copies an earlier revision forward and keeps the history. Scoped lessons stay proposals until a human decision: `jarvis_list_lessons`, `jarvis_review_lesson`, `jarvis_lesson_trial` and `jarvis_record_lesson_attempt`. A reflection or lesson does not approve a brief or authorize a study.

**“Why did we park this idea?”** calls `jarvis_view_evidence`. The result includes a chart view at the MCP Apps resource `ui://jarvis/research-view.html` (`text/html;profile=mcp-app`) and a readable text and numerical fallback. OpenUI builds the dashboard by default. The offline page checks each component against `view_spec` and loads charts as you open their tabs. Rendering inside each host is not yet verified, and the fallback is what is guaranteed. The view reads saved evidence only. It starts no study and grants no approval.

The upgrade, recall, review and chart walkthrough is in [Research memory, reflection & charts](docs/research-memory.md).

## Run the synthetic demo

Clone this repository and run the demo from the `Jarvis-plugin` folder in Windows PowerShell 5.1 or later. Install uv first if it is missing, then reopen PowerShell. [Install uv](https://docs.astral.sh/uv/getting-started/installation/#winget)

```powershell
winget install --id astral-sh.uv -e
```

```powershell
git clone https://github.com/charleschou99/Jarvis-plugin.git
Set-Location Jarvis-plugin
uv run --script demo.py --research-only
```

The offline demo replays discovery, frames a brief, records an explicit synthetic approval and runs the registered synthetic index-options study. Under `study.output`, expect four matched pairs, a mean excess change of −0.275 IV points and input provenance marked `synthetic`. The temporary journal is removed at the end. Choose `--profile equity-events` for the equity example or use `--state PATH` to retain a journal in a dedicated demo directory. Synthetic approvals are for demonstrations only.

To run the synthetic software A/B example, including a frozen holdout:

```shell
uv run --script demo.py --profile software-ab --research-only
```

The bundled data yields 62 training users (8/31 conversions in A, 9/31 in B) and 38 holdout users (2/19 in A, 7/19 in B). The descriptive treatment-minus-control differences are approximately 3.2258 and 26.3158 percentage points respectively; the demo does not establish random assignment or causal effects. In a connected chat, request `jarvis_get_example` with `topic="software-ab"` to retrieve the request, dataset ID and user split settings.


## Install

- **ChatGPT** — Add the `charleschou99/Jarvis-plugin` marketplace for a desktop Work or Codex chat, or open a local clone. For chatgpt.com, connect the server through your workspace's OpenAI Secure MCP Tunnel. [ChatGPT setup](docs/chatgpt.md)
- **Claude Desktop** — Download the ready-made [Jarvis extension](https://github.com/charleschou99/Jarvis-plugin/releases/latest/download/jarvis.mcpb) and open it in Claude Desktop. Claude Code can add the `charleschou99/Jarvis-plugin` marketplace or load a local clone for one session. [Claude setup](docs/claude.md)
- **Cursor** — Clone this repository, open **Customize → Import from Disk** and select the cloned `Jarvis-plugin` folder. [Cursor setup](docs/cursor.md)

The first launch downloads the Python dependencies. Claude Desktop manages the extension runtime.

## Start a new study

Invoke the `jarvis-start` skill with your research question. Jarvis records a draft and returns the exact brief, draft ID, hash, and readiness before research begins. MCP-only clients can request the same guide with `jarvis_get_skill("jarvis-start")`.

## Run a study from chat

1. In a connected chat, ask **“Use Jarvis to load the synthetic index-options example and draft its research brief. Show me the exact brief and its hash.”** You can also choose the `equity-events` topic.
2. Read the exact brief and explicitly approve it in chat. Jarvis records your decision against that draft ID and hash. You can also request changes; a revised draft needs a fresh approval.
3. Ask **“Record the example dataset's suggested split, create the work order for this approval, and show the training result by cohort with its limitations.”**

## Approve a research brief

Chat approval needs no reviewer setup. After showing the full brief, the assistant waits for your explicit decision before calling `jarvis_approve_brief`. The journal records the reviewer label, draft ID, brief hash, and decision. Work orders and studies check that the approval still matches the stored brief.

For a browser workflow, [start the local review app](docs/trusted-review.md). It supports **Approve**, **Request changes**, and comparison with the prior draft.

To approve from a terminal, first inspect the stored brief:

```powershell
uv run --script server.py review DRAFT_ID
```

After reviewing it, use the displayed `brief_sha256`:

```powershell
uv run --script server.py approve DRAFT_ID --hash BRIEF_SHA256 --reviewer "Research reviewer"
```

The returned `approval_id` can be used to create a work order. The reviewer label defaults to `Researcher` when omitted. Approval is a workflow checkpoint; it does not authenticate the reviewer or prevent someone with write access to the app or journal from changing records.

Existing journals and review history are retained. Previously signed approvals can be used as ordinary approval records when their draft and hash still match; their old certificates remain in the history. Reviewer key files, passwords, registries, and bridge configuration are no longer used. Stop any old review bridge or reviewer UI and restart the client to load the new tools.

## Show how each number was checked

Off by default. Switch on **Show how each number was checked** in the Jarvis extension's settings in Claude Desktop, or in the plugin's options in Claude Code, and restart the app.

Jarvis then prints every number on a page itself, from a calculation it ran on your data, and refuses to build a page with a number it cannot account for. A box at the top of the page says how far the numbers were checked: calculated once, run again with the same result, matched by a second calculation, or signed by a person. Under Receipts, each number, quote and opinion has a line that says who did each step and how. A yes you give in the chat is recorded as given by the assistant, because Jarvis cannot tell your yes from the assistant's. Only a decision you make on the review page, a page Jarvis opens in your browser on this computer, is recorded as yours, and only there can you sign a number. Where a calculation leaves something out of its description, Jarvis adds a note for you to read. A number is quoted only from a source saved as plain text, because Jarvis does not read a saved web page the way your browser shows it.

Everything happens in the chat window and on the review page. There is no command to type. Jarvis checks numbers written as digits, not what the words say, and an assistant that can control your computer can imitate a click on the review page. Four independent tests of this feature each found ways to make a built page say more than is true. The last one tested the version before this one, and the fixes made since have not been tested independently. So treat a built page as labels that help your own checking, not as proof. Read [what it cannot tell you](docs/receipts.md#what-it-cannot-tell-you) before relying on it. [Claim receipts](docs/receipts.md)

## Set the Windows launch environment

To share research records between chat and the optional CLI or browser review app, use the same absolute `JARVIS_STATE_DIR` in each process. Keep your existing journal directory if already configured. For a personal installation:

```powershell
$env:JARVIS_STATE_DIR = Join-Path $env:USERPROFILE '.jarvis-plugin'
[Environment]::SetEnvironmentVariable('JARVIS_STATE_DIR', $env:JARVIS_STATE_DIR, 'User')
```

Fully quit the desktop client, including its background process, then reopen it so the server inherits the setting. If its launcher still has the old environment, sign out of Windows and back in. A process started directly from the configured PowerShell inherits the session path immediately.

## Move an existing checkout

Keep the journal the chat server already uses. That journal stays in `JARVIS_STATE_DIR`, or in `~/.jarvis-plugin` when the variable is unset. If the variable pointed at `factories/var`, move that directory and set `JARVIS_STATE_DIR` to its new absolute path.

The standalone CLI now defaults to `var/` at the repository root, next to `run.py`. Move an older `factories/var` journal there, including `var/trials` when you have harness sessions. To leave those files where they are, pass the old absolute directory as `--state`.

Move `factories/.env` to `.env` at the repository root. `run.py` reads that file for live model and tracing credentials. Process environment variables still take precedence. An explicit `--env-file` can keep another path.

`demo.py`, `run.py`, `recipes/`, `profiles/`, `examples/`, `kit/`, `skills/`, and `benchmark/` are at the repository root. The portable starter export is retired; use this repository. Workflow guides in `skills/` are the canonical copies.

## Tools

- `jarvis_daily` records an ordered agenda and compares it with the previous one. `jarvis_remember` records explicit instructions. `jarvis_investigate` retrieves a numbered item, current evidence references and feasibility without running a study. Briefings and notes live in `daily.sqlite3`, separate from the research journal and offline preview.
- `jarvis_recall` returns verified findings for a profile, run or question; a paused idea needs its profile or run ID. `jarvis_record_conclusion` stores an explicit interpretation against a run and evidence hash. `jarvis_rebuild_memory` indexes supported studies already in the journal. `jarvis_search_studies` searches saved revisions before a free-form idea is framed. None of these calls runs a study.
- `jarvis_review_research` saves the day's research review. `jarvis_get_reflection` reads a revision. `jarvis_restore_reflection` copies an earlier revision forward and keeps history. `jarvis_list_lessons`, `jarvis_review_lesson`, `jarvis_lesson_trial` and `jarvis_record_lesson_attempt` handle scoped lesson proposals under an explicit human decision.
- `jarvis_view_evidence` returns a chart view through the MCP Apps resource `ui://jarvis/research-view.html` (`text/html;profile=mcp-app`), plus a readable text and numerical fallback. Rendering inside ChatGPT, Claude and Cursor is not yet verified. The fallback is what is guaranteed.
- `jarvis_list_topics` lists topic scope, general rules, and optional defaults. Clients connected only through MCP can read the native `skills/` guides with `jarvis_get_skill`.
- `jarvis-create-topic` creates a topic file with shared context and defaults. `jarvis-create-profile` saves a distinct profile for one research idea. Each profile records its hypothesis, test design, and analysis method. A stated idea setting overrides the topic default, and a setting left out or blank inherits it. To clear an inherited setting, revise the profile with that setting blank.
- `jarvis_list_profiles` returns a short summary of each idea, most recently saved first, and `jarvis_get_profile` returns the full profile. `jarvis_revise_profile` creates immutable numbered revisions. Starting a new study through `jarvis_frame_brief` creates its profile automatically. Pass an existing profile ID and revision to resume, and reuse the same operation ID when retrying an interrupted request.
- A brief names the exact profile revision by ID, revision and hash, and its approval binds that revision. An unsupported calculation is saved with its implementation requirements and the message **Analysis method needs implementation.**
- An installed analysis method takes its name and description from the module that runs it, so the brief and the review page show what will be calculated along with the idea's own measure, columns and benchmark. If that module changes after a profile is saved, for example in a Jarvis update, the work order reports that the method no longer matches its installed implementation. Save a new profile revision to bind the current implementation and approve its brief.
- `jarvis_get_example` returns a built-in topic's synthetic request and observation dataset ID. `jarvis_list_datasets` returns registered snapshot metadata. `jarvis_replay_discovery` runs the included, fingerprinted Orion Index discovery replay.
- `jarvis_discover` sends a dated source packet to the operator's configured model for a lead and a separate challenge. To work with the model in your current chat, ask it to apply the `idea-discovery` and `outsmart` guides.
- `jarvis_frame_brief` records a draft for review. `jarvis_approve_brief` records explicit approval of its ID and hash; `jarvis_request_changes` records feedback. `jarvis_review_status` returns the decision and approval ID. `jarvis_create_work_order` takes that approval ID. `jarvis_run_study` calculates benchmark-adjusted results from an observation snapshot and can reconcile a ledger snapshot against an independent daily marks snapshot.
- `analysis-recipe` turns an idea profile's implementation requirements into a verified candidate. It records the configuration, module, diff, and synthetic verification in the journal. The built-in daily range-gap recipe shows the workflow.
- `jarvis_list_runs` and `jarvis_get_run` retrieve recent work, evaluations and evidence fingerprints from the shared journal.

## Data and model configuration

Recipes, profiles, examples, and the standalone `run.py` commands live in this repository. Developer commands are in [Develop Jarvis](docs/development.md). The chat server starts with a fresh journal in `~/.jarvis-plugin/journal.sqlite3`. To choose another directory, set `JARVIS_STATE_DIR` to the same absolute path for the MCP server and the approval CLI. All clients pointed at that directory share its research records.

ChatGPT, Claude and Cursor can each run their own installed copy against one state directory. A topic, profile, brief or approval saved from one client can be continued in another, whether the copy came from a Git checkout or the Claude Desktop bundle. Keep the copies on the same Jarvis version, since a profile is bound to the analysis method code that was installed when it was saved.

Only live discovery needs a model provider. Supply `JARVIS_MODEL` and `JARVIS_API_KEY` through the server process environment or a protected `.env` at the repository root. Process variables take precedence. Set `JARVIS_API_BASE_URL` for an OpenAI-compatible endpoint. A loopback endpoint can run without a key. Jarvis sends the supplied packet to that provider and records the resulting research run. The other tools work locally with tracing disabled. Returned tool results are visible to the chat client that requested them.

### Register study snapshots

Put a UTF-8 observation CSV on the Jarvis server with the work order's required columns and a YYYY-MM-DD session key. For a precomputed observation, use the last session contributing data to that row as its split key. Use a distinct dataset ID for each version and retain the CSV to rerun that version. Create or extend a JSON registry under the server operator's control. This PowerShell example creates a registry for one snapshot in the current directory.

```powershell
$jarvisCsv = (Resolve-Path .\event-observations.csv).Path
@{
    'index-events-2026-11-25-v1' = @{
        kind = 'observations'
        source = 'Research data export, daily index panel'
        version = '2026-11-25/v1'
        path = $jarvisCsv
        sha256 = (Get-FileHash -Algorithm SHA256 $jarvisCsv).Hash.ToLowerInvariant()
    }
} | ConvertTo-Json -Depth 3 | Set-Content -Encoding utf8 datasets.json
$env:JARVIS_DATASETS_FILE = (Resolve-Path datasets.json).Path
```

For a personal Windows desktop installation, also save the dataset registry path and relaunch the client.

```powershell
[Environment]::SetEnvironmentVariable('JARVIS_DATASETS_FILE', $env:JARVIS_DATASETS_FILE, 'User')
```

Set `JARVIS_DATASETS_FILE` in the MCP launch environment and protect the registry from agent writes. A verification fixture registered by the operator can use the optional `evidence: "synthetic"` field.

1. Before exploring or calculating features, use `jarvis_split_dataset` with the dataset ID, the date column, and the inclusive `training_through` cutoff. For the software A/B example, use `user_column="user_id"` and `training_percent=70` instead to partition consistently by user. Jarvis verifies the source hash and records the rule, counts and hashes of both partitions. Ledger and marks require their own splits at the same cutoff. For bundled paired-event examples, use the cutoff returned by `jarvis_get_example`.
2. Run the approved work order on the registered dataset ID. The default `training` run reads the stored training partition and reports both source and partition fingerprints in `output.input_provenance`. Existing inline or local CSV inputs need registration and a split before they can be used again.
3. Once the researcher freezes the choices, call `jarvis_freeze_training` with the successful training run ID. Use the same work order and dataset IDs with `partition: "holdout"`. The freeze binds the input set in that journal to the selected training run and method.

## Research benchmark

`benchmark/` compares two revisions of the research engine on a fixed case pack and can record paired agent attempts. Production approval is unchanged. A model call that did not run is reported as not run, not as a pass. From the repository root:

```shell
python -B -m unittest discover -s benchmark/tests -v
python -B -m benchmark compare --repo . --base origin/main --candidate HEAD --report var/comparison.json
```

The case pack, evidence notes, and limitations are in [benchmark/README.md](benchmark/README.md).

### A week with Jarvis (offline preview)

Run `python -B -m benchmark.week` to replay ten synthetic mornings in ten fresh processes. Jarvis remembers a correction, explains a result that changes after a matched control is revised, and stays quiet when nothing changes. This is a deterministic preview, not a live agent or scheduled message service. It requires the tag `jarvis-0.4.2-baseline` (`82bb593`), so clone with tags. [Keep the agenda and try a follow-up](docs/colleague.md).

## Verify the installation

Ask **“Use Jarvis to list my research topics.”** A successful tool call includes `index-options` and `equity-events`. To exercise framing, approval and both study analysis methods from the terminal, run the integration test from this folder. It uses a disposable journal.

```powershell
uv run --with 'mcp==2.3.0' --with 'python-dotenv==1.2.4' --python '>=3.11' python -B tests/test_plugin.py
```
