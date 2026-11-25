# Jarvis in Claude

## Claude Desktop

1. Open **Settings → Desktop app**, then choose **Manage** next to **Extensions**. In older versions, open **Settings → Extensions**.
2. Open **Advanced settings → Install Extension** and select [jarvis.mcpb](../clients/claude/jarvis.mcpb). Confirm the installation. The bundle includes the factory code and examples. Allow the first launch to finish downloading its Python dependencies.
3. Open a new chat, select **+ → Connectors**, and enable Jarvis. Ask “Use Jarvis to list the available research profiles.” The tool call appears with the answer. Connection status and logs are under **Settings → Desktop app → Extensions → Local MCP servers**. [Claude Desktop extensions](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop)

Use the [synthetic demo](../README.md#run-the-synthetic-demo) to try a signed example in a temporary journal. For chat-driven studies, configure the [Windows launch environment](../README.md#set-the-windows-launch-environment) and complete [reviewer setup](../README.md#configure-a-reviewer). The export and signing commands work in Windows PowerShell 5.1 and later.

## Claude Code

Install `uv` as described in the [main README](../README.md). Run the following in PowerShell to register this folder and install Jarvis for your account.

```powershell
claude plugin marketplace add E:\Jarvis-plugin
claude plugin install jarvis@jarvis-local
claude plugin details jarvis
```

The component inventory should list the `jarvis` MCP server. Start a new Claude Code session, open `/mcp` to check its connection, and ask for the available Jarvis research profiles. To try the plugin for one session, use `claude --plugin-dir E:\Jarvis-plugin`. [Claude Code local plugins](https://code.claude.com/docs/en/plugins/create-marketplace)

## Updating the desktop bundle

After changing the server or the bundled factories, run this command in PowerShell and install the resulting `jarvis.mcpb` in Claude Desktop again.

```powershell
python E:\Jarvis-plugin\clients\claude\build_bundle.py
```
