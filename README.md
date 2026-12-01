# Jarvis research plugin

Use the same equity and index research tools in ChatGPT, Claude and Cursor. Jarvis can challenge a research idea, draft a brief, run an approved paired-event study and retrieve the recorded evidence. The plugin includes two built-in research topics, nine workflow guides and synthetic examples from the portable Jarvis factories.

## Run the synthetic demo

Clone this repository and run the demo from the `Jarvis-plugin` folder in Windows PowerShell 5.1 or later. Install uv first if it is missing, then reopen PowerShell. [Install uv](https://docs.astral.sh/uv/getting-started/installation/#winget)

```powershell
winget install --id astral-sh.uv -e
```

```powershell
git clone https://github.com/charleschou99/Jarvis-plugin.git
Set-Location Jarvis-plugin
uv run --script factories/demo_factories.py --research-only
```

The offline demo replays discovery, frames a brief, asks the presence helper to sign that staged hash, and runs the registered synthetic index-options study. Under `study.output`, expect four matched pairs, a mean excess change of −0.275 IV points and input provenance marked `synthetic`. The temporary journal is removed at the end. Choose `--profile equity-events` for the equity example or use `--state PATH` to retain a journal in a dedicated demo directory. The demo signature is this user on this machine. A same-user program can still invoke the helper or replace it.

## Install

- **ChatGPT** — Add the `charleschou99/Jarvis-plugin` marketplace for a desktop Work or Codex chat, or open a local clone. For chatgpt.com, connect the server through your workspace's OpenAI Secure MCP Tunnel. [ChatGPT setup](docs/chatgpt.md)
- **Claude Desktop** — Download and import the ready-made [Jarvis extension](clients/claude/jarvis.mcpb). Claude Code can add the `charleschou99/Jarvis-plugin` marketplace or load a local clone for one session. [Claude setup](docs/claude.md)
- **Cursor** — Clone this repository, open **Customize → Import from Disk** and select the cloned `Jarvis-plugin` folder. [Cursor setup](docs/cursor.md)

The first launch downloads the Python dependencies. Claude Desktop manages the extension runtime.

## Start a new study

Invoke the `jarvis-start` skill with your research question. Jarvis records a draft and returns the exact brief, draft ID, hash, and readiness before research begins. MCP-only clients can request the same guide with `jarvis_get_skill("jarvis-start")`.

## Run a study from chat

1. In a connected chat, ask **“Use Jarvis to load the synthetic index-options example and draft its research brief. Show me the exact brief and its hash.”** You can also choose the `equity-events` topic.
2. Read the exact brief and bind it with `assert-presence` for that draft. Jarvis accepts only the presence helper's signature over that draft and hash. You can also request changes; a revised draft needs a fresh signature.
3. Ask **“Record the example dataset's suggested split, create the work order for this approval, and show the training result by cohort with its limitations.”**

## Approve a research brief

Framing stages a draft and its `brief_sha256`. `jarvis_approve_brief`, `approve --hash`, and the [local review page](docs/trusted-review.md) (including an HTTP POST to its approve action) do not bind a receipt. A work order accepts only a signature from the presence helper for that exact draft and hash.

Inspect the stored brief, then bind it on this computer:

```powershell
uv run --script server.py review DRAFT_ID
uv run --script server.py assert-presence DRAFT_ID --reviewer "Research reviewer"
```

The reviewer label defaults to `Researcher`. It is a label for this user on this machine, not a different person. The helper signs with a key this Jarvis process cannot mint or copy. The private key is kept outside the journal directory and is not written beside the sealed holdout. Set `JARVIS_AUTHENTICATOR=windows-hello` on Windows to use Windows Hello as the platform authenticator for this same user. The portable helper is the default on every system.

A same-user program can still invoke the authenticator API, or replace the same-user helper. A signature minted inside the Jarvis process, a terminal prompt, a loopback POST, or a raw insert into the journal does not verify and is not approval.

The review page can still request changes and compare a draft with its predecessor. A revised draft needs its own signature. Old certificates can remain in the history; they are not a signature.

## Set the Windows launch environment

To share research records between chat and the optional CLI or browser review app, use the same absolute `JARVIS_STATE_DIR` in each process. Keep your existing journal directory if already configured. For a personal installation:

```powershell
$env:JARVIS_STATE_DIR = Join-Path $env:USERPROFILE '.jarvis-plugin'
[Environment]::SetEnvironmentVariable('JARVIS_STATE_DIR', $env:JARVIS_STATE_DIR, 'User')
```

Fully quit the desktop client, including its background process, then reopen it so the server inherits the setting. If its launcher still has the old environment, sign out of Windows and back in. A process started directly from the configured PowerShell inherits the session path immediately.

## Tools

- `jarvis_list_topics` lists topic scope, general rules, and optional defaults. The plugin includes nine native workflow skills under `skills/`. Clients connected only through MCP can read the same guides with `jarvis_get_skill`.
- `jarvis-create-topic` creates a topic file with shared context and defaults. `jarvis-create-profile` saves a distinct profile for one research idea. Each profile records its hypothesis, test design, and analysis method. A stated idea setting overrides the topic default, and a setting left out or blank inherits it. To clear an inherited setting, revise the profile with that setting blank.
- `jarvis_list_profiles` returns a short summary of each idea, most recently saved first, and `jarvis_get_profile` returns the full profile. `jarvis_revise_profile` creates immutable numbered revisions. Starting a new study through `jarvis_frame_brief` creates its profile automatically. Pass an existing profile ID and revision to resume, and reuse the same operation ID when retrying an interrupted request.
- A brief names the exact profile revision by ID, revision and hash, and its approval binds that revision. An unsupported calculation is saved with its implementation requirements and the message **Analysis method needs implementation.**
- An installed analysis method takes its name and description from the module that runs it, so the brief and the review page show what will be calculated along with the idea's own measure, columns and benchmark. If that module changes after a profile is saved, for example in a Jarvis update, the work order reports that the method no longer matches its installed implementation. Save a new profile revision to bind the current implementation and approve its brief.
- `jarvis_get_example` returns a built-in topic's synthetic request and observation dataset ID. `jarvis_list_datasets` returns registered snapshot metadata. `jarvis_replay_discovery` runs the included, fingerprinted Orion Index discovery replay.
- `jarvis_discover` sends a dated source packet to the operator's configured model for a lead and a separate challenge. To work with the model in your current chat, ask it to apply the `idea-discovery` and `outsmart` guides.
- `jarvis_frame_brief` records a draft for review. `jarvis_approve_brief` can check the displayed id and hash but cannot bind approval; `jarvis_request_changes` records feedback. Bind the staged hash with `assert-presence`. `jarvis_review_status` returns the decision and approval ID. `jarvis_create_work_order` takes that helper-signed approval ID. `jarvis_run_study` calculates benchmark-adjusted results from an observation snapshot and can reconcile a ledger snapshot against an independent daily marks snapshot.
- `analysis-recipe` turns an idea profile's implementation requirements into a verified candidate. It records the configuration, module, diff, and synthetic verification in the journal. The built-in daily range-gap recipe shows the workflow.
- `jarvis_list_runs` and `jarvis_get_run` retrieve recent work, evaluations and evidence fingerprints from the shared journal.

## Data and model configuration

The plugin bundles [adapted Jarvis factories](factories/README.md) based on revision `4dc0a3f54001817247bb29fe6a05943ce9d85aed`. It starts with a fresh journal in `~/.jarvis-plugin/journal.sqlite3`. To choose another directory, set `JARVIS_STATE_DIR` to the same absolute path for the MCP server and the approval CLI. All clients pointed at that directory share its research records.

ChatGPT, Claude and Cursor can each run their own installed copy against one state directory. A topic, profile, brief or approval saved from one client can be continued in another, whether the copy came from a Git checkout or the Claude Desktop bundle. Keep the copies on the same Jarvis version, since a profile is bound to the analysis method code that was installed when it was saved.

Only live discovery needs a model provider. Supply `JARVIS_MODEL` and `JARVIS_API_KEY` through the server process environment or a protected `factories/.env` alongside the running factory code. Process variables take precedence. Set `JARVIS_API_BASE_URL` for an OpenAI-compatible endpoint. A loopback endpoint can run without a key. Jarvis sends the supplied packet to that provider and records the resulting research run. The other tools work locally with tracing disabled. Returned tool results are visible to the chat client that requested them.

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
        evidence = 'operator_registered'
    }
} | ConvertTo-Json -Depth 3 | Set-Content -Encoding utf8 datasets.json
$env:JARVIS_DATASETS_FILE = (Resolve-Path datasets.json).Path
```

For a personal Windows desktop installation, also save the dataset registry path and relaunch the client.

```powershell
[Environment]::SetEnvironmentVariable('JARVIS_DATASETS_FILE', $env:JARVIS_DATASETS_FILE, 'User')
```

Set `JARVIS_DATASETS_FILE` in the MCP launch environment and protect the registry from agent writes. Every snapshot must set `evidence` to `synthetic`, `operator_registered`, or `live`. Jarvis does not fill in or rename a missing label. Study provenance reports the label that was registered.

1. Before exploring or calculating features, use `jarvis_split_dataset` with the dataset ID, the date column, and the inclusive `training_through` cutoff. Jarvis verifies the source hash and records the training partition only. Holdout rows, counts, session counts, and hashes stay sealed until a freeze. The registered source file is removed from the workspace after the split; packaged example files stay in the installation. Ledger and marks require their own splits at the same cutoff. For bundled paired-event examples, use the cutoff returned by `jarvis_get_example`.
2. Run the approved work order on the registered dataset ID. The default `training` run reads the stored training partition and reports both source and partition fingerprints in `output.input_provenance`. Existing inline or local CSV inputs need registration and a split before they can be used again.
3. Once the researcher freezes the choices, call `jarvis_freeze_training` with the successful training run ID. Use the same work order and dataset IDs with `partition: "holdout"`. The freeze binds the input set in that journal to the selected training run and method.

## Verify the installation

Ask **“Use Jarvis to list my research topics.”** A successful tool call includes `index-options` and `equity-events`. To exercise framing, approval and both study analysis methods from the terminal, run the integration test from this folder. It uses a disposable journal.

```powershell
uv run --with 'mcp==2.3.0' --with 'python-dotenv==1.2.4' --python '>=3.11' python -B tests/test_plugin.py
```
