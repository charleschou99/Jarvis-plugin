# Jarvis in Claude

## Claude Desktop

1. Open **Settings → Desktop app**, then choose **Manage** next to **Extensions**. In older versions, open **Settings → Extensions**.
2. Download [jarvis.mcpb](../clients/claude/jarvis.mcpb) (or use `clients/claude/jarvis.mcpb` from a local clone), open **Advanced settings → Install Extension**, and select the file. Confirm the installation. The bundle includes the factory code and examples. Allow the first launch to finish downloading its Python dependencies.
3. Open a new chat, select **+ → Connectors**, and enable Jarvis. Ask “Use Jarvis to list the available research topics.” The `jarvis_list_topics` tool includes `index-options` and `equity-events`. The tool call appears with the answer. Connection status and logs are under **Settings → Desktop app → Extensions → Local MCP servers**. [Claude Desktop extensions](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop)

Use the [synthetic demo](../README.md#run-the-synthetic-demo) to try the workflow in a temporary journal. For chat-driven studies, review the exact brief, then bind it with `server.py bind-approval` on the computer running Jarvis. The chat tool cannot record that approval. Configure the [Windows launch environment](../README.md#set-the-windows-launch-environment) when sharing a journal with the optional [local review app](trusted-review.md) or approval CLI.

## Claude Code

Install `uv` as described in the [main README](../README.md). Run the following in PowerShell to add the GitHub marketplace and install Jarvis for your account (or pass a local checkout path instead of `charleschou99/Jarvis-plugin`).

```powershell
claude plugin marketplace add charleschou99/Jarvis-plugin
claude plugin install jarvis@jarvis-local
claude plugin details jarvis
```

The component inventory should list the `jarvis` MCP server. Start a new Claude Code session, open `/mcp` to check its connection, and ask for the available Jarvis research topics. To try a local clone for one session without installing, run `claude --plugin-dir .` from the cloned `Jarvis-plugin` directory. [Claude Code local plugins](https://code.claude.com/docs/en/plugins/create-marketplace)

## Updating the desktop bundle

After changing the server or the bundled factories in a local clone, run this command from the `Jarvis-plugin` root and install the resulting `clients/claude/jarvis.mcpb` in Claude Desktop again.

```powershell
python clients/claude/build_bundle.py
```
