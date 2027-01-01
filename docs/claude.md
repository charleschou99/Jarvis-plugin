# Jarvis in Claude

## Claude Desktop

1. Open **Settings → Desktop app**, then choose **Manage** next to **Extensions**. In older versions, open **Settings → Extensions**.
2. Download [jarvis.mcpb](../clients/claude/jarvis.mcpb) (or use `clients/claude/jarvis.mcpb` from a local clone), open **Advanced settings → Install Extension**, and select the file. Confirm the installation. The bundle includes the research tools, daily runtime, workflow guides, the general, software A/B, equity-event and index-options topics, and examples. Allow the first launch to finish downloading its Python dependencies.
3. Open a new chat, select **+ → Connectors**, and enable Jarvis. Ask “Use Jarvis to list the available research topics.” The `jarvis_list_topics` tool includes `equity-events` and `index-options` for new work, and `general` and `software-ab` for reading earlier research. The tool call appears with the answer. Connection status and logs are under **Settings → Desktop app → Extensions → Local MCP servers**. [Claude Desktop extensions](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop)

The extension manifest version is 0.8.5. The bundle includes the `daily` runtime, the ten workflow guides in `skills/` (including `skills/jarvis-daily/SKILL.md`), the research tools and examples. The server exposes 72 MCP tools. Claude Desktop reads `jarvis-daily` through `jarvis_get_skill`. Ask “Jarvis, good morning. What should we work on today?” `jarvis_daily` saves the ordered briefing, `jarvis_remember` stores an explicit priority, preference, or correction, and `jarvis_investigate` reads a numbered idea from that briefing. Claude Code also discovers `skills/jarvis-daily` natively from the plugin directory. `jarvis_view_evidence` exposes the MCP Apps resource `ui://jarvis/research-view.html` (`text/html;profile=mcp-app`), with a readable text and numerical fallback. Rendering inside Claude Desktop is not yet verified. The fallback is what is guaranteed. Use the same plugin version, folder, owner and workspace to resume a Cursor or ChatGPT agenda, see [Settings of the extension](#settings-of-the-extension). The colleague preview remains a checkout-only replay and stays out of the `.mcpb` extension. Background research jobs need a [worker started from a checkout](research-jobs.md#setting-up-the-worker); the extension cannot start one.

Use the [synthetic demo](../README.md#run-the-synthetic-demo) to try the workflow in a temporary journal. For chat-driven studies, review the exact brief and explicitly approve it in chat. No reviewer setup is required. Configure the [Windows launch environment](../README.md#set-the-windows-launch-environment) when sharing a journal with the optional [local review app](trusted-review.md) or approval CLI.

## Settings of the extension

Open the settings of Jarvis under **Extensions**. Every setting can stay empty. Then Jarvis works as before: without other settings it uses the folder `.jarvis-plugin` in your user folder, the owner `local` and the workspace `default`.

| Setting | What to choose | Variable for other apps |
| --- | --- | --- |
| Folder of the records | An existing folder. Jarvis does not create a missing one, so a typing error or a missing drive cannot start a second, empty set of records. Choose one outside `AppData`, because Windows can give an app its own copy there. | `JARVIS_STATE_DIR` |
| Owner | Lowercase letters, digits and `. _ @ + -`, for example `ana` | `JARVIS_PRINCIPAL` |
| Workspace | Same letters, for example `macro` | `JARVIS_WORKSPACE` |
| Research data | The folder with `manifest.json` and `train`, only for [research jobs](research-jobs.md) | `JARVIS_RESEARCH_DATA` |
| Python for the calculation | The Python with Qlib, only for research jobs | `JARVIS_RESEARCH_PYTHON` |
| List of datasets | The JSON file with [your own datasets](../README.md#register-study-snapshots) | `JARVIS_DATASETS_FILE` |
| Folder for new data files | One existing folder. A file in it can be [registered from a chat](custody.md#register-a-file). Without it no file can be. Long packets for a second calculation or a review can be written there too. Choose a list of datasets too. For a first one, save a text file `datasets.json` that holds only `{}` | `JARVIS_IMPORT_DIR` |
| Shared register of looks | One existing folder for all your record folders, outside each of them. Add the [earlier looks](../README.md#shared-register-of-looks) of each once. Jarvis keeps the file `jarvis-looks.sqlite3` there. Without it no result can be [validated](../README.md#shared-register-of-looks) | `JARVIS_EXPOSURE_FILE`, the full path of that file |
| Independent history checkpoint | Optional. Only for an [enrolled register](history.md). Choose the separate checkpoint after joining the records folder. Leave empty for an ordinary shared register. | `JARVIS_EXPOSURE_AUTHORITY` |
| Folder of your own methods | One reviewed folder with [calculation methods of your own](private-methods.md). Its code runs with your rights | `JARVIS_PRIVATE_METHODS` |
| Fingerprint of your own methods | The `catalog_sha256` of that folder. Without it nothing from the folder runs | `JARVIS_PRIVATE_METHODS_SHA256` |

**The same records in Claude and ChatGPT.** Give both the same folder, owner and workspace: in Claude in these settings, in ChatGPT as [variables](chatgpt.md#the-same-records-as-in-claude). Then quit Claude completely and open it again.

**What is in use.** Ask in the chat: "Which owner, workspace and folder does Jarvis use?" Claude reads it with `jarvis_memory_settings`, where `binding` has the owner and workspace, and `note` the folder. The path of the folder goes to the model like any other answer. Ask the same in ChatGPT and compare. With an access policy or `JARVIS_GRAPH=off` this tool is not available.

**Another folder** starts with whatever records it holds. An empty one starts empty, without a warning, and the old records stay where they are.

**A new owner or workspace** starts with empty notes. The old ones stay where they are. [Copy them once](research-jobs.md#for-the-person-at-the-host) from a checkout, if they are yours.

**When a variable with the same name exists on the computer:**

- The setting is empty: the variable counts, if Claude passes it on. Do not rely on that. Fill in the setting.
- Both have the same value: nothing to do.
- They differ: Jarvis does not start, because records could land in the wrong place. Leave the setting empty or make both the same.
- An access policy is configured: only the variables count. A setting that differs stops the start.

**When Jarvis does not start** after a change, one message in the log of the extension names each wrong setting. The log is under **Settings → Desktop app → Extensions → Local MCP servers**.

## Claude Code

Install `uv` as described in the [main README](../README.md). Run the following in PowerShell to add the GitHub marketplace and install Jarvis for your account (or pass a local checkout path instead of `charleschou99/Jarvis-plugin`).

```powershell
claude plugin marketplace add charleschou99/Jarvis-plugin
claude plugin install jarvis@jarvis-local
claude plugin details jarvis
```

The component inventory should list the `jarvis` MCP server. Start a new Claude Code session, open `/mcp` to check its connection, and ask for the available Jarvis research topics. To try a local clone for one session without installing, run `claude --plugin-dir .` from the cloned `Jarvis-plugin` directory. [Claude Code local plugins](https://code.claude.com/docs/en/plugins/create-marketplace)

## Updating the desktop bundle

After changing the server or the bundled research code in a local clone, run this command from the `Jarvis-plugin` root and install the resulting `clients/claude/jarvis.mcpb` in Claude Desktop again.

```powershell
python clients/claude/build_bundle.py
```
