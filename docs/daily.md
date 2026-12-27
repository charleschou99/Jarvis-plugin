# Morning briefing

Ask in a fresh chat, with Jarvis connected:

> Jarvis, good morning. What should we work on today?

Jarvis numbers the ideas it just saved. Use those numbers. You do not paste a transcript, edit JSON, or run a benchmark. The same plugin version and the same `JARVIS_STATE_DIR` share this desk across Cursor, ChatGPT, and Claude. Setup is in [Cursor](cursor.md), [ChatGPT](chatgpt.md), and [Claude](claude.md).

To continue, in this chat or a new one:

> Investigate the second idea. Challenge my assumptions and come back with what you find.

"Second" means item 2 of the saved list, even if you changed priorities afterward. A fresh chat defaults to the latest saved briefing. If another briefing has been created since the one you mean, name the earlier briefing ID or identify the idea by its question.

If a reply stops, ask Jarvis to retry that request. A new "good morning" records a new briefing.

## What you should see

Expect a short numbered list, a recommended next step and the reason for it. Jarvis can trace each idea to a profile revision and its evidence. On the first briefing there is nothing earlier to compare. When nothing material changes, expect a short update. You can ask for the full list or the exact records.

An empty desk stays empty until you save an idea. To try this on a separate demonstration desk, ask: “Use the two bundled synthetic examples to save one profile each for index options and equity events. Don't frame, approve or run anything.” Then start a fresh chat and ask for the morning briefing.

A paused idea leaves the next morning's list. It is still that number on the briefing that included it.

## What you can ask it to remember

Say what you want remembered. Notes and briefing snapshots are stored locally in `daily.sqlite3` in the shared state directory. They are visible to clients using that directory. A correction with the same key and scope replaces the saved preference; earlier records remain in history.

- A preference, such as "Remember that I want gross margin, not net."
- A correction, such as "Correction: the control is the matched name, not the sector."
- A priority on one idea: `high`, `normal`, `low`, or `paused`. For example, "Set the supplier idea to high" or "Pause item 2."

The latest value replaces the earlier one for the same kind of note, the same key, and the same scope. A note on one idea does not replace a global note. Another idea's notes stay out of this investigation. Saving the same value again leaves the note as it is and counts as one more entry of its history.

A later chat on the same state directory can recall the note. The note does not rewrite the profile, accept a method, or approve a brief. To change the research design, revise the profile and approve the new brief.

## What stays yours

Jarvis reports whether an idea can be shown for review and whether its installed method can run. Reviewable means you can look at a brief. It is not an approval, and a pending review stays pending. A method that is ready still waits for your approval of that exact revision, then the usual split and freeze before any holdout. A missing method stays blocked. Jarvis names the blocker and does not borrow an answer from the benchmark.

If the installed method measures something different from your question, expect a description of the mismatch. For example, a sector-adjusted equity return is not a change in credit spreads. The dataset list describes registered sources, not proof that they contain the right observations.

You approve a specific draft and hash. A changed brief needs a new approval. Notes do not authorize a study, a trade, a payment, or a message. Use the synthetic examples or data you have explicitly authorized.

## Recall and search

Ask about an earlier study in this chat or a fresh one. `jarvis_recall` reads verified findings before the next daily review. A paused idea is reached by `profile_id` or `run_id`; a question alone leaves it out and reports `paused_left_out`. Expect the revision, dataset, partition, estimate, limitations and any reopening condition. The study count stays the same.

Before framing a free-form question, `jarvis_search_studies` searches saved revisions. Resolve a numbered briefing item with `jarvis_investigate` first. A missing local match says nothing about other journals. Search does not approve a brief or start a study.

## Review today's research

> Jarvis, review today's research.

That calls `jarvis_review_research`. If you have not explicitly authorized chat history, the review reports journal-only coverage and leaves quiet periods quiet. `jarvis_get_reflection` reads a saved revision. To put an earlier revision back, ask for that restore. `jarvis_restore_reflection` copies it forward and keeps the history. A restore does not change which lessons are adopted.

Lessons are sourced proposals in a recorded scope. `jarvis_list_lessons` does not adopt them. `jarvis_review_lesson` records your explicit decision to approve, adopt, challenge, retire or supersede a lesson. `jarvis_lesson_trial` returns the synthetic transfer case for a control or lesson arm and writes nothing. `jarvis_record_lesson_attempt` stores the first scripted attempt after that decision. A scripted attempt is not a native-host result, and it does not approve a brief or authorize a study.

## Visual evidence

> Why did we park this idea?

`jarvis_view_evidence` reads the saved records and returns a chart view at `ui://jarvis/research-view.html` (`text/html;profile=mcp-app`), plus a readable text and numerical fallback. Rendering inside Cursor, ChatGPT, and Claude is not yet verified. The fallback is what is guaranteed. The call starts no study and does not change an approval or a priority. The synthetic `packet-v1` and `packet-v2` comparison is in [Research memory, reflection & charts](research-memory.md).

## Not the week preview

The ten-day preview in [A week with Jarvis](colleague.md) is a scripted journal in its own database. This page is the conversation with the plugin. A scripted pass is not a test of this chat. This walkthrough does not report a live Cursor, ChatGPT, or Claude session.

If the connected server has no morning tools, Jarvis should say so and stop. Recent runs are not a substitute agenda.
