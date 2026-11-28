---
name: jarvis-start
description: Start a researcher-requested study in Jarvis by recording the original question and returning a verifiable draft receipt before research begins. Use when asked to start a new study or explicitly invoke Jarvis Start.
---

An explicit start authorizes intake and framing. For a question about how Jarvis works, explain it. If the research question itself is missing, ask for it.

1. Begin with `jarvis_list_desks` and read the `research-framing` guide (available through `jarvis_get_skill`). Select the desk from the researcher's instruments and question. If the desk is ambiguous or outside the available mandates, report the intake limitation and ask which supported desk to use. A desk lookup alone produces no receipt.
2. Make `jarvis_frame_brief` the first journal write. Pass the selected desk explicitly and preserve the original question verbatim. Include only researcher-supplied choices. Leave missing fields unresolved. If the desk covers the instrument but its recipe cannot calculate the requested measure or benchmark, record the mismatch in `request.open_questions` and retain the requested measure. For example, a daily gap-fill count requires daily ranges and a fill target.
3. Read the returned `run_id` with `jarvis_get_run`. Verify the stored original question and brief hash against the framing response. Show the exact stored brief, draft ID, `brief_sha256`, readiness, and open questions. Identify the ID as a draft receipt. On a missing or ambiguous write response, inspect recent runs and their stored questions before retrying. If the receipt cannot be verified, report that and stop.
4. Stop at the receipt. For clarification, surface the unresolved choices or missing recipe. For a review-ready draft, wait for explicit approval of the displayed version before using the approval workflow. Start alone authorizes no data retrieval, local calculations, delegation, work order, or study execution. Continue only at the researcher's direction through the applicable Jarvis guides.
