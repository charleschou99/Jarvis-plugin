# Jarvis in Cursor

1. Run `uv --version` in PowerShell. If Windows cannot find it, run `winget install --id astral-sh.uv -e` and restart Cursor so it picks up the new `PATH`. The first launch downloads the Python dependencies. [Install uv](https://docs.astral.sh/uv/getting-started/installation/#winget)
2. In Cursor’s **Customize** sidebar, choose **Import from Disk** and select `E:\Jarvis-plugin`. You can also copy the plugin contents into `%USERPROFILE%\.cursor\plugins\local\jarvis` and run **Developer: Reload Window**. Choose one installation method. Managed workspaces may require an administrator to enable **Allow Local Plugin Imports**. [Cursor local plugins](https://cursor.com/docs/plugins#test-plugins-locally)
3. In **Customize**, find the Jarvis MCP server and enable it if prompted. Open a new Agent chat and ask, “Use Jarvis to list the available research desks.” The `jarvis_list_desks` tool returns `index-options` and `equity-events`.

The Cursor manifest points to `.mcp.json`, which uses Cursor’s supported `${CLAUDE_PLUGIN_ROOT}` placeholder. The portable Agent Plugins manifest uses `mcp.json` and starts `server.py` with the plugin root as its working directory. Both layouts expose the five guides in `skills/`. [Cursor plugin reference](https://cursor.com/docs/reference/plugins#mcp-servers) · [Agent Plugins runtime](https://agent-plugins.org/plugin-authors/mcp-servers)

Use the [synthetic demo](../README.md#run-the-synthetic-demo) to try a signed example in a temporary journal. For chat-driven studies, configure the [Windows launch environment](../README.md#set-the-windows-launch-environment) and complete [reviewer setup](../README.md#configure-a-reviewer). The export and signing commands work in Windows PowerShell 5.1 and later.
