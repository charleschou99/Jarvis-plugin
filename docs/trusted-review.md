# Review a brief in the browser

The optional review app runs on the same computer as Jarvis. It displays the stored brief, records change feedback, and compares a revised draft with its predecessor. It does not bind approval. Approval is a signature from the presence helper over the staged draft and hash.

## Start the review app

Use the same absolute `JARVIS_STATE_DIR` for the chat client and review app. Keep the existing directory to retain your history. The [Windows launch instructions](../README.md#set-the-windows-launch-environment) show how to save the setting.

From the repository directory, run:

```powershell
uv run --script server.py review-ui
```

The app listens on `127.0.0.1:8772`. Keep the terminal running while reviewing. Optionally pass `--reviewer "Your name"` to label decisions, or `--port PORT` to choose another port.

To have Jarvis open exact reviews in the default browser and include links in chat, set `JARVIS_REVIEW_UI_PORT` to the same port in the environment that launches the chat client. On Windows:

```powershell
$env:JARVIS_REVIEW_UI_PORT = '8772'
[Environment]::SetEnvironmentVariable('JARVIS_REVIEW_UI_PORT', $env:JARVIS_REVIEW_UI_PORT, 'User')
```

Restart the chat client after changing its launch environment. For a draft already created, ask Jarvis to submit its draft ID for review, or open `http://127.0.0.1:8772/review/DRAFT_ID` on the computer running the app.

## Review the exact draft

1. Ask Jarvis to frame a brief. When it becomes pending, the configured review app opens the stored brief. If launching fails, use the exact link or the CLI action returned in chat.
2. Read the stored question, benchmark, test, and observation window. The page identifies the exact draft and brief hash.
3. Select **Request changes** and explain the revision needed, or bind the staged hash from a terminal with `assert-presence DRAFT_ID`. The page's approve action does not bind a receipt.
4. Return to chat and ask Jarvis to check review status. After changes are requested, Jarvis creates a new draft linked to the prior one. The new draft opens automatically and requires its own signature. The prior draft links to it and displays its superseded status.
5. Once the helper has signed that draft and hash, ask Jarvis to create the work order and run the study. Checking status does not start the study.

A verified recipe opens its configuration, implementation and diff on the same review app. Each link is tied to the stored verification run and its hash. After accepting a recipe, review and explicitly approve the new brief that binds it.

Change requests stay in the review queue. A work order accepts only a helper signature for the exact staged draft and hash. The signing key belongs to this user on this machine. Windows Hello can be selected with `JARVIS_AUTHENTICATOR=windows-hello`; that is still this user, not a different person. The Jarvis process cannot mint or copy the private key, and the key is not stored beside the sealed holdout.

A same-user program can still invoke the authenticator API, or replace the same-user helper. A loopback POST, a terminal prompt, an in-process signature, or a raw journal insert does not verify.

## Existing installations

Keep the current journal and review queue. Stop the old bridge and reviewer UI, then use `review-ui` with the same `JARVIS_STATE_DIR`. Old reviewer keys, registry settings, and reviewer config files are unused; this update does not delete them. Previously signed approvals retain their history and are checked against the exact stored draft as ordinary approval records.
