# Jarvis research plugin

Use the same equity and index research tools in ChatGPT, Claude and Cursor. Jarvis can challenge a research idea, draft a brief, run an approved paired-event study and retrieve the recorded evidence. The plugin includes the two desk profiles, five workflow guides and synthetic examples from the portable Jarvis factories.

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

The offline demo replays discovery, frames a brief, signs it with a disposable fixture key and runs the registered synthetic index-options study. Under `study.output`, expect four matched pairs, a mean excess change of −0.275 IV points and input provenance marked `synthetic`. The temporary journal and fixture keys are removed at the end. Choose `--profile equity-events` for the equity example or use `--state PATH` to retain a journal in a dedicated demo directory. Fixture signers are for demonstrations only.

## Install

- **ChatGPT** — Add the `charleschou99/Jarvis-plugin` marketplace for a desktop Work or Codex chat, or open a local clone. For chatgpt.com, connect the server through your workspace's OpenAI Secure MCP Tunnel. [ChatGPT setup](docs/chatgpt.md)
- **Claude Desktop** — Download and import the ready-made [Jarvis extension](clients/claude/jarvis.mcpb). Claude Code can add the `charleschou99/Jarvis-plugin` marketplace or load a local clone for one session. [Claude setup](docs/claude.md)
- **Cursor** — Clone this repository, open **Customize → Import from Disk** and select the cloned `Jarvis-plugin` folder. [Cursor setup](docs/cursor.md)

The first launch downloads the Python dependencies. Claude Desktop manages the extension runtime.

## Run a study from chat

1. In a connected chat, ask **“Use Jarvis to load the synthetic index-options example and draft its research brief. Show me the exact brief and its hash.”** You can also choose the `equity-events` desk.
2. Complete the one-time [reviewer setup](#configure-a-reviewer). For each ready draft, export the stored request, sign it on the trusted reviewer machine, and import the signature on the Jarvis host.
3. Give the chat the returned approval run ID and ask **“Create the work order for this approval. Run the study on the example dataset ID and show the result by cohort, with its limitations.”**

## Configure a reviewer

Use a separate trusted machine or account that the agent cannot access. Install uv and clone a trusted copy of this repository on the reviewer machine. OpenSSL generates a password-encrypted Ed25519 key and prompts for its password. The signing command uses uv to install the pinned dependency in an isolated environment.

```powershell
openssl genpkey -algorithm ED25519 -aes-256-cbc -out reviewer-private.pem
openssl pkey -in reviewer-private.pem -pubout -out reviewer-public.pem
```

Transfer the public PEM file to the Jarvis server operator. In a protected directory on the server host, create the public-key registry. The JSON property is the reviewer name used when signing.

```powershell
@{ 'Research reviewer' = (Get-Content -Raw reviewer-public.pem) } |
    ConvertTo-Json | Set-Content -Encoding utf8 reviewers.json
$env:JARVIS_REVIEWERS_FILE = (Resolve-Path reviewers.json).Path
```

Use the [Windows launch setup](#set-the-windows-launch-environment) to give the MCP server and the approval CLI the same registry and journal paths. Keep the private key and password exclusively in the reviewer environment.

### Sign each ready draft

For each ready draft, run the export from your `Jarvis-plugin` clone on the host, then transfer `request.json` to the reviewer environment.

```powershell
uv run --script server.py review DRAFT_ID -o request.json
```

On the reviewer machine, run the signer from the root of the trusted project copy. Check the draft ID and entire displayed brief, including the benchmark and test. Type `approve` only when the displayed content matches your decision, then enter the key password at the prompt.

```powershell
uv run --script factories/run.py sign-approval request.json --reviewer "Research reviewer" --private-key reviewer-private.pem --encrypted-key -o signed.json
```

Transfer `signed.json` back to the Jarvis host and import it. The returned run ID identifies the verified approval. Jarvis rechecks the signature when creating a work order and when running a study. Historical unsigned approvals and their work orders remain readable. To execute a historical brief, frame and sign it again.

```powershell
uv run --script server.py approve DRAFT_ID --signature signed.json
```

## Set the Windows launch environment

For a personal installation, run the following from the directory containing your reviewer registry. This sets the paths for the current shell and saves them for future launches under your Windows account. Use your existing journal directory if you already have one.

```powershell
$env:JARVIS_STATE_DIR = Join-Path $env:USERPROFILE '.jarvis-plugin'
$env:JARVIS_REVIEWERS_FILE = (Resolve-Path -LiteralPath reviewers.json -ErrorAction Stop).Path
[Environment]::SetEnvironmentVariable('JARVIS_STATE_DIR', $env:JARVIS_STATE_DIR, 'User')
[Environment]::SetEnvironmentVariable('JARVIS_REVIEWERS_FILE', $env:JARVIS_REVIEWERS_FILE, 'User')
```

Fully quit the desktop client, including its background process, then reopen it so the server inherits the saved environment. If its launcher still has the old environment, sign out of Windows and back in. A server or tunnel started directly from the configured PowerShell inherits the session paths immediately.

For a protected deployment, configure these variables in the protected verifier's service or launcher. Use a separate account or host whenever the agent can run arbitrary code under the verifier's identity. Protect the launch configuration, server and factory code, runtime dependencies, desk profiles and recipes, journal, reviewer registry, dataset registry and snapshots from agent writes. Launch the CLI used to export and import approvals with the same protected registry and journal configuration.

## Tools

- `jarvis_list_desks` provides the desk mandates and recipe inputs. The plugin includes five native workflow skills under `skills/`. Clients connected only through MCP can read the same guides with `jarvis_get_skill`.
- `jarvis_get_example` returns the selected desk's synthetic request and observation dataset ID. `jarvis_list_datasets` returns registered snapshot metadata. `jarvis_replay_discovery` runs the included, fingerprinted Orion Index discovery replay.
- `jarvis_discover` sends a dated source packet to the operator's configured model for a lead and a separate challenge. To work with the model in your current chat, ask it to apply the `idea-discovery` and `outsmart` guides.
- `jarvis_frame_brief` records a draft. `jarvis_create_work_order` takes the ID of a verified approval. `jarvis_run_study` calculates benchmark-adjusted results from an observation snapshot and can reconcile a ledger snapshot against an independent daily marks snapshot.
- `jarvis_list_runs` and `jarvis_get_run` retrieve recent work, evaluations and evidence fingerprints from the shared journal.

## Data and model configuration

The plugin bundles [adapted Jarvis factories](factories/README.md) based on revision `4dc0a3f54001817247bb29fe6a05943ce9d85aed`. It starts with a fresh journal in `~/.jarvis-plugin/journal.sqlite3`. To choose another directory, set `JARVIS_STATE_DIR` to the same absolute path for the MCP server and the approval CLI. All clients pointed at that directory share its research records.

Only live discovery needs a model provider. Supply `JARVIS_MODEL` and `JARVIS_API_KEY` through the server process environment or a protected `factories/.env` alongside the running factory code. Process variables take precedence. Set `JARVIS_API_BASE_URL` for an OpenAI-compatible endpoint. A loopback endpoint can run without a key. Jarvis sends the supplied packet to that provider and records the resulting research run. The other ten tools work locally with tracing disabled. Returned tool results are visible to the chat client that requested them.

### Register study snapshots

Put a prepared UTF-8 observation CSV on the Jarvis server with the work order's required columns. Use a distinct dataset ID for each version and retain the CSV to rerun that version. Create or extend a JSON registry under the server operator's control. This PowerShell example creates a registry for one snapshot in the current directory.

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

Set `JARVIS_DATASETS_FILE` in the trusted MCP launch environment and protect the registry from agent writes. Ask Jarvis to list datasets, then run the verified work order with `dataset_id: "index-events-2026-11-25-v1"`. To reconcile P&L, register both a `ledger` and a `marks` entry and pass their IDs as `ledger_dataset_id` and `marks_dataset_id`. Rerun with the same work order and IDs. Jarvis checks the SHA-256 of the bytes consumed for every registered input and records source, version and hash in `output.input_provenance`. Bundled examples hash CSV content with LF newlines and identify their provenance as synthetic.

Jarvis requires registered snapshots by default. For a legacy workflow, the operator can set `JARVIS_ALLOW_UNVERIFIED_ROWS=1` in the trusted process launch environment. The MCP caller must also supply `allow_unverified_rows: true` with inline `rows` and include both `ledger` and `marks` for P&L. Direct factory studies using CSV paths require the same operator setting. The journal and report label these inputs as unverified. Each study uses either registered IDs throughout or unverified inputs throughout.

## Verify the installation

Ask **“Use Jarvis to list my research desks.”** A successful tool call returns `index-options` and `equity-events`. To exercise framing, approval and both study recipes from the terminal, run the integration test from this folder. It uses a disposable journal.

```powershell
uv run --with 'mcp==2.3.0' --with 'cryptography==50.0.2' --with 'python-dotenv==1.2.4' --python '>=3.11' python -B tests/test_plugin.py
```
