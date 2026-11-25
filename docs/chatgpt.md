# Jarvis for ChatGPT

## ChatGPT desktop on this Windows PC

Install `uv` as described in the [main README](../README.md). In PowerShell, check `uv --version`, then add the included local marketplace with the Codex CLI.

```powershell
codex plugin marketplace add E:\Jarvis-plugin
codex plugin add jarvis@jarvis-local
```

Restart the ChatGPT desktop app. In a **local Work or Codex thread**, type `@`, select **Jarvis**, and ask “Use Jarvis to list my research desks.” The `jarvis_list_desks` tool returns `index-options` and `equity-events` with their mandates. The plugin starts the bundled server on this PC. [OpenAI’s local plugin guide](https://developers.openai.com/plugins/build/plugins#install-a-local-plugin-manually)

If you use only the desktop UI, open `E:\Jarvis-plugin` as a local project. Restart the app, open the Plugins directory for that project, select **Jarvis local plugins** and install **Jarvis**. [Repo marketplaces](https://developers.openai.com/plugins/build/plugins#build-your-own-curated-plugin-list)

Use the [synthetic demo](../README.md#run-the-synthetic-demo) to try a signed example in a temporary journal. For chat-driven studies, configure the [Windows launch environment](../README.md#set-the-windows-launch-environment) and complete [reviewer setup](../README.md#configure-a-reviewer). The export and signing commands work in Windows PowerShell 5.1 and later.

## ChatGPT on the web

OpenAI’s Secure MCP Tunnel connects ChatGPT to the same server over an outbound connection. Only associate a workspace whose authorized plugin users may access the Jarvis state on this PC. Calls use the same local account and state directory. [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)

1. Create a tunnel associated with your OpenAI Platform organization and your ChatGPT workspace. Copy the tunnel ID and create a restricted runtime key with **Tunnels Read + Use**. Creating the tunnel requires **Tunnels Read + Manage**. [Platform tunnel settings](https://platform.openai.com/settings/organization/tunnels)
2. Download the Windows `tunnel-client` for your architecture, extract the executable and place it on `PATH`. [Official tunnel-client releases](https://github.com/openai/tunnel-client/releases/latest)
3. In PowerShell, create the local `jarvis` profile once.

   ```powershell
   $jarvisTunnelId = Read-Host 'Tunnel ID'
   tunnel-client init --sample sample_mcp_stdio_local --profile jarvis --tunnel-id $jarvisTunnelId --mcp-command 'uv run --script E:/Jarvis-plugin/server.py'
   ```

4. Start the tunnel in PowerShell and leave it running while using Jarvis. Enter the runtime key at the masked prompt. Closing the terminal ends the session.

   ```powershell
   $jarvisTunnelKey = Read-Host 'Restricted tunnel key' -AsSecureString
   $jarvisTunnelCredential = [pscredential]::new('jarvis', $jarvisTunnelKey)
   $env:CONTROL_PLANE_API_KEY = $jarvisTunnelCredential.GetNetworkCredential().Password
   tunnel-client doctor --profile jarvis --explain
   tunnel-client run --profile jarvis
   ```

5. In **ChatGPT Plugins**, select **+ → Add custom MCP server**. Name it **Jarvis**, choose **Tunnel**, pick your tunnel ID and select **No authentication** for the Jarvis server. The tunnel client uses the restricted key to authenticate to OpenAI. Review the requested access, create the plugin and install it. In a new chat, select `@Jarvis` and ask for the list of research desks. Your workspace must permit custom MCP servers. [ChatGPT Plugins](https://chatgpt.com/plugins) · [OpenAI connection guide](https://developers.openai.com/api/docs/guides/custom-mcp-server)
