# Jarvis in Claude

## Claude Desktop

1. Open **Settings → Desktop app**, then choose **Manage** next to **Extensions**. In older versions, open **Settings → Extensions**.
2. Download [jarvis.mcpb](https://github.com/charleschou99/Jarvis-plugin/releases/latest/download/jarvis.mcpb) from the latest release. Open **Advanced settings → Install Extension** and select the file. To use a build from a local clone instead, see [Updating the desktop bundle](#updating-the-desktop-bundle). Confirm the installation. The bundle includes the research tools, daily runtime, workflow guides, the general, software A/B, equity-event and index-options topics, and examples. Allow the first launch to finish downloading its Python dependencies.
3. Open a new chat, select **+ → Connectors**, and enable Jarvis. Ask “Use Jarvis to list the available research topics.” The `jarvis_list_topics` tool includes `general`, `software-ab`, `equity-events` and `index-options`. The tool call appears with the answer. Connection status and logs are under **Settings → Desktop app → Extensions → Local MCP servers**. [Claude Desktop extensions](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop)

To have Jarvis label how far every number on a page was checked, and by whom, switch on **Show how each number was checked** in the Jarvis extension's settings and restart Claude Desktop; in Claude Code the same option is asked for when the plugin is enabled. It is off by default, and with it off nothing changes. [Claim receipts](receipts.md)

The extension manifest version is 0.7.0. The bundle includes the `daily` runtime, the ten workflow guides in `skills/` (including `skills/jarvis-daily/SKILL.md`), the research tools and examples. The server exposes 39 MCP tools, or 60 with **Show how each number was checked** on. Claude Desktop reads `jarvis-daily` through `jarvis_get_skill`. Ask “Jarvis, good morning. What should we work on today?” `jarvis_daily` saves the ordered briefing, `jarvis_remember` stores an explicit priority, preference, or correction, and `jarvis_investigate` reads a numbered idea from that briefing. Claude Code also discovers `skills/jarvis-daily` natively from the plugin directory. `jarvis_view_evidence` exposes the MCP Apps resource `ui://jarvis/research-view.html` (`text/html;profile=mcp-app`), with a readable text and numerical fallback. Rendering inside Claude Desktop is not yet verified for 0.7.0. The fallback is what is guaranteed. Use the same plugin version and `JARVIS_STATE_DIR` to resume a Cursor or ChatGPT agenda. The colleague preview remains a checkout-only replay and stays out of the `.mcpb` extension.

Use the [synthetic demo](../README.md#run-the-synthetic-demo) to try the workflow in a temporary journal. For chat-driven studies, review the exact brief and explicitly approve it in chat. No reviewer setup is required. Configure the [Windows launch environment](../README.md#set-the-windows-launch-environment) when sharing a journal with the optional [local review app](trusted-review.md) or approval CLI.

## Claude Code

Install `uv` as described in the [main README](../README.md). Run the following in PowerShell to add the GitHub marketplace and install Jarvis for your account (or pass a local checkout path instead of `charleschou99/Jarvis-plugin`).

```powershell
claude plugin marketplace add charleschou99/Jarvis-plugin
claude plugin install jarvis@jarvis-local
claude plugin details jarvis
```

The component inventory should list the `jarvis` MCP server. Start a new Claude Code session, open `/mcp` to check its connection, and ask for the available Jarvis research topics. To try a local clone for one session without installing, run `claude --plugin-dir .` from the cloned `Jarvis-plugin` directory. [Claude Code local plugins](https://code.claude.com/docs/en/plugins/create-marketplace)

## Updating the desktop bundle

The extension file is not stored in the repository. Each release carries it as a download. To build it from a clone, or after changing the server or the bundled research code, run this command from the `Jarvis-plugin` root. It writes `clients/claude/jarvis.mcpb`, which Git ignores. Install that file in Claude Desktop again.

```powershell
python clients/claude/build_bundle.py
```
