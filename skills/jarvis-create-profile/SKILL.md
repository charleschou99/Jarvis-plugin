---
name: jarvis-create-profile
description: Create or revise a hypothesis-linked Jarvis profile for one research idea within a topic. Use when a researcher wants to record an idea or change its research settings.
---

One research idea has one profile with numbered revisions. Begin with `jarvis_list_topics` and select the relevant topic. Create a topic with `jarvis-create-topic` if requested. Use `jarvis_list_profiles` to find an existing idea when the researcher asks to continue it. It returns a short summary of each idea, so read the chosen one with `jarvis_get_profile`.

Preserve the original question verbatim. Record the researcher's hypothesis, eligible population, observation window, measure, benchmark, falsification test, risks, deliverable, and analysis method. Leave missing choices unresolved in `open_questions`. Include only stated choices. A setting left out or blank inherits the topic default, and a stated setting overrides it. To clear an inherited setting, save a revision with that setting blank.

Use `jarvis_create_profile` with the topic ID, research request, and a fresh `operation_id`. Retain that ID for retries of the same creation. Verify the saved revision using `jarvis_get_profile`. Show its ID, revision, hypothesis, inherited settings, and unresolved choices. A separate research idea gets a new profile even when its question resembles an existing one.

For a revision, read the current profile and call `jarvis_revise_profile` with the changes, `expected_revision`, and a fresh operation ID. If the revision is stale, read the intervening changes before applying the requested edit. Studies use the exact profile revision shown in their approved brief.

The analysis method describes how to test the idea and calculate results. Reuse executable method definitions from topic defaults or another profile when they match the design, changing only their parameters such as the measure, columns, and benchmark. Jarvis records an installed method's name and description from the module that runs, so describe a different calculation as a separate method without a `module`. For an unavailable calculation, retain its description in `analysis_method` and list the required work in `implementation_requirements`. Report **Analysis method needs implementation.** Develop it when requested, then save a revision and obtain approval of its brief.

Selecting a discovery candidate through `jarvis_frame_brief` creates its profile with candidate lineage. Selecting both candidates requires separate calls and operation IDs. Frame a saved profile using its ID and revision, then follow `jarvis-start` to verify the receipt.

From the repository root, the CLI provides `create-profile`, `revise-profile`, `list-profiles`, and `get-profile`. Use `--topic ID` for creation and `--profile ID --revision N` for retrieval or framing. Creation and revision commands accept `--operation-id` for retries.
