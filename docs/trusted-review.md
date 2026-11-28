# Review a brief in the browser

The optional review app runs on the same computer as Jarvis. It displays the stored brief, records approval or change feedback, and compares a revised draft with its predecessor. Chat approval is also available without starting this app.

## Start the review app

Use the same absolute `JARVIS_STATE_DIR` for the chat client and review app. Keep the existing directory to retain your history. The [Windows launch instructions](../README.md#set-the-windows-launch-environment) show how to save the setting.

From the repository directory, run:

```powershell
uv run --script server.py review-ui
```

The app listens on `127.0.0.1:8772`. Keep the terminal running while reviewing. Optionally pass `--reviewer "Your name"` to label decisions, or `--port PORT` to choose another port.

To have Jarvis include review links in chat, set `JARVIS_REVIEW_UI_PORT` to the same port in the environment that launches the chat client. On Windows:

```powershell
$env:JARVIS_REVIEW_UI_PORT = '8772'
[Environment]::SetEnvironmentVariable('JARVIS_REVIEW_UI_PORT', $env:JARVIS_REVIEW_UI_PORT, 'User')
```

Restart the chat client after changing its launch environment. For a draft already created, ask Jarvis to submit its draft ID for review, or open `http://127.0.0.1:8772/review/DRAFT_ID` on the computer running the app.

## Review the exact draft

1. Ask Jarvis to frame a brief and open its review link.
2. Read the stored question, benchmark, test, and observation window. The page identifies the exact draft and brief hash.
3. Select **Approve**, or select **Request changes** and explain the revision needed.
4. Return to chat and ask Jarvis to check review status. After changes are requested, Jarvis creates a new draft linked to the prior one. The new draft requires its own approval.
5. Once approved, ask Jarvis to create the work order and run the study. Checking status or clicking **Approve** does not start the study.

Approval records and earlier feedback stay in the journal and review queue. This is a personal workflow checkpoint, not an authenticated reviewer identity. The app uses loopback access and browser form checks; it does not require keys, passwords, a bridge process, or a separate device.

## Existing installations

Keep the current journal and review queue. Stop the old bridge and reviewer UI, then use `review-ui` with the same `JARVIS_STATE_DIR`. Old reviewer keys, registry settings, and reviewer config files are unused; this update does not delete them. Previously signed approvals retain their history and are checked against the exact stored draft as ordinary approval records.
