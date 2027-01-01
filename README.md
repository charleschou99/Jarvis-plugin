# Jarvis research plugin

Use the same financial research tools in ChatGPT, Claude and Cursor. Jarvis 0.8.5 can recover your agenda, recall a saved outcome, search before framing, review the day's research, draft a brief, run an approved study and show the recorded evidence as a chart view with a text and numerical fallback. Rendering inside ChatGPT, Claude and Cursor is not yet verified; the fallback is what the tool result guarantees. The plugin includes built-in equity-event and index-options topics, ten workflow guides, 72 MCP tools and synthetic examples.

## Jarvis 0.8.5

This release candidate rechecks earlier attempts and access before using new evidence. It also checks that a saved portfolio estimate agrees with its supporting records. If Jarvis withholds an amount, preserve the original journal and reconcile the missing evidence. See the [study guide](docs/study-path.md) for modeled charges and the limits of these checks.

New studies can name exact costs, the variants tried and whether the best was kept. The review shows the selected sample and the resulting trial count. A conclusion can name the studies it depends on. When a supporting result changes, Jarvis checks those links again before presenting the conclusion. See [how to plan and revisit a study](docs/revisions.md).

Before sharing records, [read the history guide](docs/history.md). Preserve each shared register, its `.checkpoint` and its `.latest` file. Use verified copies for migration and keep the originals. The optional independent history can detect a restore of both the register and journals when its latest commit marker stays current.

You can keep [calculation methods of your own](docs/private-methods.md) in a folder outside the plugin and still install every new version unchanged. Jarvis runs only the code that you reviewed. In ChatGPT the [settings of your computer](docs/chatgpt.md#the-same-records-as-in-claude) now reach Jarvis, which they did not before.

Since 0.8.2 a study says [what its result is about](docs/study-path.md#the-evidence-plan) and which version of its data it uses. A study that cannot show what it claims, such as a profit from a mere ranking, is refused before you see it. What changes no decision is shown as information, so fewer findings ask you to accept something.

Since 0.8.1 a study needs [two decisions from you](docs/study-path.md): approve the design, then open the holdout. Between them your assistant calculates, corrects itself, attaches the record of what was tried, and has the study calculated again by somebody who does not know the result. A fresh reviewer can look for its faults, and the screen for your second decision says whether one did. It also names every open warning, and the holdout opens only if you accept each of them. Fixed checks keep the holdout closed while they find something missing, and say how to repair it.

**Jarvis cannot check who decides.** Without a [signed policy](docs/authority.md) it writes down the name it is given, for the approval and for the opening. An assistant that does not ask you can give both decisions itself. The guides tell it never to do that, but nothing enforces it. A [second account](docs/custody.md) that keeps the later rows and releases them only after a signature is the way to make the second decision yours.

Also new since 0.8.0: portfolio and prediction studies beside event studies, a [search on your own data](docs/research-jobs.md#a-search-on-your-own-data), [registering data from a chat](docs/custody.md#register-a-file), and a holdout that [Jarvis cannot open itself](docs/custody.md). Only a result on data from after the approval can be recorded as `validated`. A past holdout gives a [historical result](docs/study-path.md#grades) at most. The checks find most faults in data, logs and changed designs, but miss most faults that stand only in words, so read the texts yourself. The [changelog](CHANGELOG.md) has every change and the [known limits](CHANGELOG.md#081).

Jarvis now checks new ideas against saved research, including paused work. When it finds a duplicate, it names the profiles to compare before you decide whether to revise an idea or save a distinct one. Repeated lookups can reuse verified findings while the journal and bundled methods are unchanged. [How verification works](docs/research-memory.md#repeated-lookups)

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

Jarvis takes new research about financial markets only. The market comes from the topic and from the universe you state, such as "US-listed airlines" or "S&P 500 index options". You can also set `market`, a list of asset classes within the topic's market. It appears in the brief you approve. If neither names what trades, Jarvis asks which securities you mean. A question about something else, such as patients' blood pressure, is refused even when its universe says "US equities". Work that runs must use a method from the [catalog](recipes/catalog.json), such as a paired event study, a rebalanced portfolio or a rank prediction. See [study types](docs/study-path.md#study-types). A refusal comes before anything is saved, and the message says what to change. The check cannot catch every false description, such as a question about bees filed under US equities, so the human review of the brief still matters. Research saved earlier under `general`, `software-ab` or a custom topic stays readable and verifiable. To continue a financial idea from `general`, save it under a supported topic. If Jarvis reports it as a repeat, pass the earlier profile ID in `distinct_from`. To use an older custom topic, create it again with the same ID, name and scope plus its `market`.


## Install

- **ChatGPT** — Add the `charleschou99/Jarvis-plugin` marketplace for a desktop Work or Codex chat, or open a local clone. For chatgpt.com, connect the server through your workspace's OpenAI Secure MCP Tunnel. [ChatGPT setup](docs/chatgpt.md)
- **Claude Desktop** — Download and import the ready-made [Jarvis extension](clients/claude/jarvis.mcpb). Claude Code can add the `charleschou99/Jarvis-plugin` marketplace or load a local clone for one session. [Claude setup](docs/claude.md)
- **Cursor** — Clone this repository, open **Customize → Import from Disk** and select the cloned `Jarvis-plugin` folder. [Cursor setup](docs/cursor.md)

The first launch downloads the Python dependencies. Claude Desktop manages the extension runtime.

## Start a new study

Invoke the `jarvis-start` skill with your research question. Jarvis records a draft and returns the exact brief, draft ID, hash, and readiness before research begins. MCP-only clients can request the same guide with `jarvis_get_skill("jarvis-start")`.

## Run a study from chat

1. In a connected chat, ask **“Use Jarvis to load the synthetic index-options example and draft its research brief. Show me the exact brief and its hash.”** You can also choose the `equity-events` topic.
2. Read the exact brief and explicitly approve it in chat. Jarvis records your decision against that draft ID and hash. You can also request changes; a revised draft needs a fresh approval.
3. Ask **“Record the example dataset's suggested split, create the work order for this approval, and show the training result by cohort with its limitations.”**

A brief can also carry a `specification`, the idea as typed clauses: which events count, the comparison, the weights, the costs, the split and so on. Jarvis compares each clause with what the method does before it runs, stops at a conflict, and shows how each row led to the reported number. A study without one still runs. Its result is labelled "No typed specification" and cannot be recorded as validated.

A brief also carries an `evidence_plan`: what the study can show, how likely a clear answer is, and what was looked at and tried before. Without one the study can be trained, but its holdout stays closed. [From a question to a verdict](docs/study-path.md) explains both decisions.

## Approve a research brief

Chat approval needs no reviewer setup. After showing the full brief, the assistant waits for your explicit decision before calling `jarvis_approve_brief`. The journal records the reviewer label, draft ID, brief hash, and decision. Work orders and studies check that the approval still matches the stored brief.

For a browser workflow, [start the local review page](docs/trusted-review.md). It supports **Approve**, **Request changes**, and comparison with the prior draft.

To approve from a terminal, first inspect the stored brief:

```powershell
uv run --script server.py review DRAFT_ID
```

After reviewing it, use the displayed `brief_sha256`:

```powershell
uv run --script server.py approve DRAFT_ID --hash BRIEF_SHA256 --reviewer "Research reviewer"
```

The returned `approval_id` can be used to create a work order. The reviewer label defaults to `Researcher` when omitted. Approval is a workflow checkpoint; it does not authenticate the reviewer or prevent someone with write access to the app or journal from changing records.

Existing journals and review history are retained. Previously signed approvals can be used as ordinary approval records when their draft and hash still match; their old certificates remain in the history and are not checked.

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

`demo.py`, `run.py`, `recipes/`, `profiles/`, `examples/`, `kit/` and `skills/` are at the repository root. The portable starter export is retired; use this repository. Workflow guides in `skills/` are the canonical copies.

## Tools

- `jarvis_daily` records an ordered agenda and compares it with the previous one. `jarvis_remember` records explicit instructions. `jarvis_investigate` retrieves a numbered item, current evidence references and feasibility without running a study. Briefings and notes live in `daily.sqlite3`, separate from the research journal and offline preview.
- `jarvis_recall` returns verified findings for a profile, run or question; a paused idea needs its profile or run ID. `jarvis_record_conclusion` stores an explicit interpretation against a run and evidence hash. `jarvis_rebuild_memory` indexes supported studies already in the journal. `jarvis_search_studies` searches saved revisions before a free-form idea is framed. None of these calls runs a study.
- `jarvis_review_research` saves the day's research review. `jarvis_get_reflection` reads a revision. `jarvis_restore_reflection` copies an earlier revision forward and keeps history. `jarvis_list_lessons`, `jarvis_review_lesson`, `jarvis_lesson_trial` and `jarvis_record_lesson_attempt` handle scoped lesson proposals under an explicit human decision.
- `jarvis_view_evidence` returns a chart view through the MCP Apps resource `ui://jarvis/research-view.html` (`text/html;profile=mcp-app`), plus a readable text and numerical fallback. Rendering inside ChatGPT, Claude and Cursor is not yet verified. The fallback is what is guaranteed.
- `jarvis_list_topics` lists topic scope, general rules, and optional defaults. Clients connected only through MCP can read the native `skills/` guides with `jarvis_get_skill`.
- `jarvis-create-topic` creates a topic file with shared context and defaults. `jarvis-create-profile` saves a distinct profile for one research idea. Each profile records its hypothesis, test design, and analysis method. A stated idea setting overrides the topic default, and a setting left out or blank inherits it. To clear an inherited setting, revise the profile with that setting blank.
- `jarvis_list_profiles` returns a short summary of each idea, most recently saved first, and `jarvis_get_profile` returns the full profile. `jarvis_revise_profile` creates immutable numbered revisions. Starting a new study through `jarvis_frame_brief` creates its profile automatically. Pass an existing profile ID and revision to resume, and reuse the same operation ID when retrying an interrupted request.
- A brief names the exact profile revision by ID, revision and hash, and its approval binds that revision. An unsupported calculation is saved with its implementation requirements and the message **Analysis method needs implementation.**
- An installed analysis method takes its name and description from the module that runs it, so the brief and the review page show what will be calculated along with the idea's own measure, columns and benchmark. If that module changes after a profile is saved, for example in a Jarvis update, the work order reports that the method no longer matches its installed implementation. Save a new profile revision to bind the current implementation and frame it. If the design is the same, the approval [carries over](docs/study-path.md#the-steps). Otherwise approve the new brief.
- `jarvis_get_example` returns a built-in topic's synthetic request and observation dataset ID. With `whole_study` it gives a made-up study that goes the whole path to an opened holdout. `jarvis_list_datasets` returns registered snapshot metadata. `jarvis_replay_discovery` runs the included, fingerprinted Orion Index discovery replay.
- `jarvis_discover` sends a dated source packet to the operator's configured model for a lead and a separate challenge. To work with the model in your current chat, ask it to apply the `idea-discovery` and `outsmart` guides.
- `jarvis_frame_brief` records a draft for review. `jarvis_approve_brief` records explicit approval of its ID and hash; `jarvis_request_changes` records feedback. `jarvis_review_status` returns the decision and approval ID. `jarvis_create_work_order` takes that approval ID. `jarvis_run_study` calculates benchmark-adjusted results from an observation snapshot and can reconcile a ledger snapshot against an independent daily marks snapshot.
- `jarvis_attach_log` records what was done and seen before a study. `jarvis_check_study` lists everything that keeps its holdout closed, and opens nothing. With `confirmation_dataset_id` it says whether later data can confirm the study. `jarvis_blind_packet` and `jarvis_blind_compare` get a second calculation from somebody who does not know the result, and `jarvis_blind_resolve` records your decision about a disagreement. `jarvis_review_packet` and `jarvis_submit_objections` let a reviewer without your conversation object, and `jarvis_resolve_objection` records your decision about what stays open. `jarvis_freeze_training` takes your decision to open the holdout. See [From a question to a verdict](docs/study-path.md).
- `jarvis_register_dataset` registers a file from the folder `JARVIS_IMPORT_DIR`, or lists what is wrong with it. `jarvis_split_dataset` records its split.
- `analysis-recipe` turns an idea profile's implementation requirements into a verified candidate. It records the configuration, module, diff, and synthetic verification in the journal. `jarvis_review_recipe` summarizes such a record and gives the exact texts in parts. The built-in daily range-gap recipe shows the workflow.
- `jarvis_monitoring` counts failures, disagreements and results that no longer verify against limits you set. `run.py withdraw`, `preflight`, `record-alerts` and `incident` are described in [Withdrawals, monitoring and incidents](docs/standing.md).
- `jarvis_start_research` creates a research job with a fixed number of attempts, on synthetic data or on the training part of a registered dataset, shared by all your clients. You propose formulas in the chat, or ask for a background job that a worker on your computer runs with RD-Agent. `jarvis_research_status`, `jarvis_pause_research`, `jarvis_resume_research`, `jarvis_stop_research`, `jarvis_compare_experiments` and `jarvis_research_report` work from any client. See [Research jobs](docs/research-jobs.md).
- `jarvis_graph_search`, `jarvis_graph_expand`, `jarvis_graph_connect` and `jarvis_research_gaps` answer what is known, how it is connected and what is open, with record IDs. You can note questions, link records, and correct or forget what Jarvis keeps about you. See [Research graph and memory](docs/research-graph.md).
- `jarvis_list_runs` and `jarvis_get_run` retrieve recent work, evaluations and evidence fingerprints from the shared journal. A result on a holdout or on later data also has its [grade](docs/study-path.md#grades).

## Data and model configuration

Recipes, profiles, examples, and the standalone `run.py` commands live in this repository. For developer commands, see `docs/development.md` in the source checkout. The chat server starts with a fresh journal in `~/.jarvis-plugin/journal.sqlite3`. To choose another directory, set `JARVIS_STATE_DIR` to the same absolute path for the MCP server and the approval CLI. All clients pointed at that directory share its research records.

ChatGPT, Claude and Cursor can each run their own installed copy against one state directory. A topic, profile, brief or approval saved from one client can be continued in another, whether the copy came from a Git checkout or the Claude Desktop bundle. Keep the copies on the same Jarvis version, since a profile is bound to the analysis method code that was installed when it was saved.

Only live discovery and the developer command `run.py framing --live` need a model provider. Supply `JARVIS_MODEL` and `JARVIS_API_KEY` through the server process environment or a protected `.env` at the repository root. Process variables take precedence. Set `JARVIS_API_BASE_URL` for an OpenAI-compatible endpoint. A loopback endpoint can run without a key. Jarvis sends the supplied packet to that provider and records the resulting research run. The other tools work locally with tracing disabled. Returned tool results are visible to the chat client that requested them.

### Register study snapshots

The short way is `jarvis_register_dataset`: set `JARVIS_IMPORT_DIR` to one folder, put the CSV there and ask Jarvis to register it. It checks the file and [records who asked](docs/custody.md#register-a-file). The rest of this section is the way by hand.

Put a UTF-8 observation CSV on the Jarvis server with the work order's required columns and a YYYY-MM-DD session key. For a precomputed observation, use the last session contributing data to that row as its split key. Use a distinct dataset ID for each version and retain the CSV to rerun that version. Create or extend a JSON registry under the server operator's control. This PowerShell example creates a registry for one snapshot in the current directory.

```powershell
$jarvisCsv = (Resolve-Path .\event-observations.csv).Path
@{
    'index-events-2026-11-25-v1' = @{
        kind = 'observations'
        source = 'Research data export, daily index panel'
        version = '2026-11-25/v1'
        path = $jarvisCsv
        asset_class = 'listed-options'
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

`asset_class` says what trades in the file: `equities`, `etfs`, `equity-indexes`, `listed-options`, `volatility-futures`, `commodities`, `rates`, `credit`, `fx` or `crypto`. If it is not in the market of the topic, the study is refused. It can be left out, but then no result on this data can be marked `validated`. You can add it at any time: it is not part of the recorded source. Update every copy of Jarvis that uses this list first, because an older one refuses the whole list when it meets `asset_class`. The `kind`, `source`, `version`, `sha256` and `evidence` of an entry may not change after the split.

1. Before exploring or calculating features, use `jarvis_split_dataset` with the dataset ID, the date column, and the inclusive `training_through` cutoff. Market data is split by date; user splits are refused. Jarvis verifies the source hash and records the rule, counts and hashes of both partitions. Only the training rows are saved; the holdout stays in your file, so keep that file. The same data has one split under every dataset ID, also after its rows or columns are reordered or a column is added. When the method has entry and exit dates, rows held across the cutoff are left out and listed under `intervals`. Ledger and marks require their own splits at the same cutoff. For bundled paired-event examples, use the cutoff returned by `jarvis_get_example`.
2. Run the approved work order on the registered dataset ID. The default `training` run reads the stored training partition and reports both source and partition fingerprints in `output.input_provenance`. Existing inline or local CSV inputs need registration and a split before they can be used again.
3. When `jarvis_check_study` finds nothing that blocks and you decide to open the holdout, call `jarvis_freeze_training` with the training run ID, the `readiness_sha256` of that check, your name and in `accepted_warnings` the code of each open warning. The holdout stays closed until you accept all of them. If anything changed since, nothing opens. Use the same work order and dataset IDs with `partition: "holdout"`. The freeze binds the input set in that journal to the selected training run and method. It opens every holdout together from the original files. If one file or registry entry changed, nothing is frozen and all stay sealed.

Each study result has an `exposure` field. It says whether the holdout is `fresh`, `repeated` or `unknown`, how many earlier looks at the data and the holdout are on record, and what was checked. A look counts from the moment the holdout is opened, even if the study then fails. Only a fresh holdout of data from after the approval can be marked `validated`, and only if it was compared with a [shared register](#shared-register-of-looks). To be recognised as new, each event needs an instrument or issuer, and either a `source_event_id`, or an `event_type` with an `available_at` that includes its time zone, or a holding period (`entry_date` and `exit_date`). An event stays `unknown` when an earlier study had the same instrument on the same day, or a row with the same measured values on that day or for that instrument. A renamed instrument with altered values cannot be recognised and passes as new.

#### Shared register of looks

Looks are kept in `exposure.sqlite3` in the state directory, which covers that journal only. Another journal could have used the same holdout before, so without a shared register no result can be `validated`, and data for a [confirmation](docs/study-path.md#confirming-with-new-data) is not opened at all. Setting it after a holdout was opened does not help that holdout.

When you start to use a shared register, run `python -B run.py --state FOLDER add-looks` once for each records folder you already have, with `JARVIS_EXPOSURE_FILE` set. Until then the others cannot know what was looked at there. A folder also adds its earlier looks itself with its next study. Do the same for a folder with studies or research jobs of an earlier version: it adds what that version did not record about trades and daily profits, and changes no old entry. Until then a new study with a ledger or daily marks in another folder stays `unknown`, and the message says how many older studies are the cause. The register has to lie outside every records folder. Inside one it counts as that folder's own.

To compare across journals and workspaces, set `JARVIS_EXPOSURE_FILE` to one absolute file path in every process. Its folder must exist. If the register cannot be opened or written, no study runs and no holdout is released. The message says what to repair, and the same study can run after that. Earlier studies stay readable. The holdout file itself stays readable for other programs of your account. [A second Windows account](docs/custody.md) closes that gap. The file holds digests, not names, dates or values, but keep it private: someone who has it can test guesses. Keep it with your backups, because deleting it forgets the looks of other journals.

## Research benchmark

The independent **Jarvis-benchmark** repository compares plugin revisions against fixed cases, scores saved-study retrieval and replays ten synthetic mornings. Plugin installation, research, and plugin tests work without it. The source checkout lists required versions, checkout layout and evidence in `docs/release.md`.

### A week with Jarvis (offline preview)

The preview remembers a correction, explains a changed result after a matched control is revised, and stays quiet when nothing changes. It runs locally in fresh processes and needs the plugin's historical tag `jarvis-0.4.2-baseline`. [Run the preview and try a follow-up](docs/colleague.md).

## Verify the installation

Ask **“Use Jarvis to list my research topics.”** A successful tool call includes `index-options` and `equity-events`. To exercise framing, approval and both study analysis methods from the terminal, run the integration test from this folder. It uses a disposable journal.

```powershell
uv run --with 'mcp==2.3.0' --with 'python-dotenv==1.2.4' --python '>=3.11' python -B tests/test_plugin.py
```
