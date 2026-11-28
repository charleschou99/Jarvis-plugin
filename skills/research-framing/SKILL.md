---
name: research-framing
description: Turn a desk question or selected discovery candidate into a research brief for explicit human approval.
---

Use the supplied desk scope and the trader's words. Preserve the instruments, observation window, measure, benchmark, requested deliverable and distinguishing test. Include selected source references and candidate lineage. Record each material missing choice in open_questions and leave unresolved fields empty. A research brief describes what to test. Show the exact brief and wait for the researcher's explicit approval. Only then call jarvis_approve_brief with the displayed draft ID and brief_sha256. Never treat a request to draft or revise as approval. The researcher can also approve on the local review page or CLI. Record requested changes with jarvis_request_changes and link the revised draft to the prior draft ID. Check review status and hand the recorded approval run ID to Study. Every revised brief needs its own approval.

Copy the researcher's structured benchmark only if it agrees with their question and clarifications. Ask about missing or conflicting choices, including conflicts between a fixed zero and a matched control. The desk recipe and the selected idea provide context only. Preserve a separately supplied window verbatim. If it is absent, use the question and researcher clarifications for the window. Ask for dates when needed. A source publication date or packet cutoff does not set the observation window. Phrase an unverified premise as a hypothesis to test.
