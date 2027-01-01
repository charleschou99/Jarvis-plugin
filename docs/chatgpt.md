# Jarvis for ChatGPT

## ChatGPT desktop on Windows

Install `uv` as described in the [main README](../README.md). In PowerShell, check `uv --version`, then add the GitHub marketplace with the Codex CLI (or pass the path to a local clone instead of `charleschou99/Jarvis-plugin`).

```powershell
codex plugin marketplace add charleschou99/Jarvis-plugin
codex plugin add jarvis@jarvis-local
```

Restart the ChatGPT desktop app. In a **local Work or Codex thread**, type `@`, select **Jarvis**, and ask “Use Jarvis to list my research topics.” The `jarvis_list_topics` tool includes `equity-events` and `index-options` for new work, and `general` and `software-ab` for reading earlier research, with their mandates. The plugin starts the bundled server on your PC. [OpenAI’s local plugin guide](https://developers.openai.com/plugins/build/plugins#install-a-local-plugin-manually)

Jarvis 0.8.5 discovers the ten workflow guides, including the native `jarvis-daily` guide, from `skills/` in this plugin directory. The same MCP server exposes 72 tools, including `jarvis_daily`, `jarvis_remember`, and `jarvis_investigate`. Ask “Jarvis, good morning. What should we work on today?” The saved briefing is what a later “Investigate the second idea” resolves. `jarvis_get_skill` returns that guide for a client that only has the MCP connection. `jarvis_view_evidence` exposes the MCP Apps resource `ui://jarvis/research-view.html` (`text/html;profile=mcp-app`), with a readable text and numerical fallback. Rendering inside ChatGPT is not yet verified. The fallback is what is guaranteed. Resume it in Cursor or Claude with this version and the same `JARVIS_STATE_DIR`. The colleague preview remains a checkout-only replay and stays outside the `.mcpb` extension.

If you use only the desktop UI, clone `https://github.com/charleschou99/Jarvis-plugin.git` and open the cloned `Jarvis-plugin` folder as a local project. Restart the app, open the Plugins directory for that project, select **Jarvis local plugins** and install **Jarvis**. [Repo marketplaces](https://developers.openai.com/plugins/build/plugins#build-your-own-curated-plugin-list)

Use the [synthetic demo](../README.md#run-the-synthetic-demo) to try the workflow in a temporary journal. For chat-driven studies, review the exact brief and explicitly approve it in chat. No reviewer setup is required. Configure the [Windows launch environment](../README.md#set-the-windows-launch-environment) when sharing a journal with the optional [local review app](trusted-review.md) or approval CLI.

## The same records as in Claude

Set the same values as in the [settings of the Claude extension](claude.md#settings-of-the-extension). In PowerShell, with your own values:

```powershell
[Environment]::SetEnvironmentVariable('JARVIS_STATE_DIR', 'C:\path\to\records', 'User')
[Environment]::SetEnvironmentVariable('JARVIS_PRINCIPAL', 'ana', 'User')
[Environment]::SetEnvironmentVariable('JARVIS_WORKSPACE', 'macro', 'User')
```

For your own data add `JARVIS_DATASETS_FILE`, `JARVIS_IMPORT_DIR` and `JARVIS_EXPOSURE_FILE` in the same way, and for [methods of your own](private-methods.md) their two variables. Leave out what you left empty in Claude. Then quit ChatGPT completely, also in the background, and open it again. These variables hold for every program of your Windows user. If the setting in Claude has another value, Jarvis does not start there and says so. For an [enrolled history](history.md) also set `JARVIS_EXPOSURE_AUTHORITY` to its independent checkpoint. Keep it unset for ordinary registers.

**Before 0.8.3 these variables did not reach Jarvis in ChatGPT.** The app hands a plugin only the variables that the plugin names, and earlier versions named none. So ChatGPT saw the examples only, used no shared register, and kept its records in `.jarvis-plugin`. If `JARVIS_STATE_DIR` names another folder, records that ChatGPT made before are still in `.jarvis-plugin`. Holdouts that were opened there are not in the shared register yet: [add them once](../README.md#shared-register-of-looks).

The plugin names the settings of Jarvis and `UV_PYTHON`, which says which Python `uv` uses. It names no key and no model, so `jarvis_discover` with your own provider does not work from ChatGPT.

To check, ask in both apps: "Which owner, workspace and folder does Jarvis use?" The answers must be the same.

## Update the plugin

ChatGPT runs a copy of the plugin and not your folder. After a new version, close ChatGPT completely. If you added the marketplace from GitHub, fetch it first:

```powershell
codex plugin marketplace upgrade
```

Then make the new copy, for a local folder too, and open ChatGPT again:

```powershell
codex plugin add jarvis@jarvis-local
```

**When Jarvis does not start in ChatGPT and Windows has Smart App Control switched on:** `uv` may have chosen a Python that Windows blocks. Install Python from [python.org](https://www.python.org/downloads/windows/), set the variable `UV_PYTHON` to its `python.exe` as above, and open ChatGPT again. Do not switch Smart App Control off.

## ChatGPT on the web

OpenAI’s Secure MCP Tunnel connects ChatGPT to the same 0.8.5 server over an outbound connection. `jarvis_view_evidence` returns the readable text and numerical fallback. Rendering of `ui://jarvis/research-view.html` inside ChatGPT on the web is not yet verified. The fallback is what is guaranteed. Only associate a workspace whose authorized plugin users may access the Jarvis state on the host PC. Calls use the same local account and state directory. [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)

1. Create a tunnel associated with your OpenAI Platform organization and your ChatGPT workspace. Copy the tunnel ID and create a restricted runtime key with **Tunnels Read + Use**. Creating the tunnel requires **Tunnels Read + Manage**. [Platform tunnel settings](https://platform.openai.com/settings/organization/tunnels)
2. Download the Windows `tunnel-client` for your architecture, extract the executable and place it on `PATH`. [Official tunnel-client releases](https://github.com/openai/tunnel-client/releases/latest)
3. Clone `https://github.com/charleschou99/Jarvis-plugin.git` if you have not already. From the cloned `Jarvis-plugin` directory in PowerShell, create the local `jarvis` profile once.

   ```powershell
   $jarvisServer = (Resolve-Path -LiteralPath .\server.py -ErrorAction Stop).Path -replace '\\', '/'
   $jarvisTunnelId = Read-Host 'Tunnel ID'
   tunnel-client init --sample sample_mcp_stdio_local --profile jarvis --tunnel-id $jarvisTunnelId --mcp-command "uv run --script `"$jarvisServer`""
   ```

4. Start the tunnel in PowerShell and leave it running while using Jarvis. Enter the runtime key at the masked prompt. Closing the terminal ends the session.

   ```powershell
   $jarvisTunnelKey = Read-Host 'Restricted tunnel key' -AsSecureString
   $jarvisTunnelCredential = [pscredential]::new('jarvis', $jarvisTunnelKey)
   $env:CONTROL_PLANE_API_KEY = $jarvisTunnelCredential.GetNetworkCredential().Password
   tunnel-client doctor --profile jarvis --explain
   tunnel-client run --profile jarvis
   ```

5. In **ChatGPT Plugins**, select **+ → Add custom MCP server**. Name it **Jarvis**, choose **Tunnel**, pick your tunnel ID and select **No authentication** for the Jarvis server. The tunnel client uses the restricted key to authenticate to OpenAI. Review the requested access, create the plugin and install it. In a new chat, select `@Jarvis` and ask for the list of research topics. Your workspace must permit custom MCP servers. [ChatGPT Plugins](https://chatgpt.com/plugins) · [OpenAI connection guide](https://developers.openai.com/api/docs/guides/custom-mcp-server)
