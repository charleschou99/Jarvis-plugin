---
name: jarvis-start
description: Start a researcher-requested study by saving its idea profile and returning a verifiable draft receipt before research begins.
---

An explicit start authorizes profile intake and framing. For a question about how Jarvis works, explain it. If the research question itself is missing, ask for it.

1. Begin with `jarvis_list_topics` and read the `research-framing` guide (available through `jarvis_get_skill`). Select a topic from the researcher's instruments and question. If the match is ambiguous, ask which topic to use. If the question is outside the available mandates, ask whether to create a topic with `jarvis-create-topic`.
2. For a new idea, call `jarvis_frame_brief` with the topic ID, original question verbatim, and a fresh `operation_id`. This creates the idea's distinct profile automatically. Include only researcher-supplied choices and leave missing fields unresolved. Save unavailable calculations as an `analysis_method` description and `implementation_requirements`. Keep research clarification and execution readiness visible separately.
3. For an existing idea, retrieve its profile and frame the chosen `profile_id` and `revision`. Update changed settings through `jarvis_revise_profile` before framing. Preserve an explicitly selected discovery run and candidate when creating an idea from discovery.
4. Read the returned profile revision with `jarvis_get_profile` and the draft `run_id` with `jarvis_get_run`. Verify the original question, profile hash, and brief hash. Show the hypothesis, profile ID and revision, exact brief, draft ID, `brief_sha256`, readiness, execution readiness, and open questions.
5. On an interrupted response, retry with the same operation ID and arguments. Recover saved profiles using `jarvis_list_profiles`. Verify the returned receipt before continuing.
6. Stop at the receipt and surface unresolved choices or implementation requirements. Do not bind approval. The researcher signs the staged hash with assert-presence. Further research and execution follow the researcher's direction through the applicable Jarvis guides.
