---
name: jarvis-create-topic
description: Create a Jarvis topic file to group research ideas and hold general rules and optional defaults. Use when asked to add or set up a research topic.
---

Read `jarvis_list_topics` to check for an existing match. Establish the topic's name, scope and market from the researcher's request. Jarvis takes financial topics only. Ask about material ambiguities. Choose a short lowercase ID with hyphens between words.

Call `jarvis_create_topic` with `topic_id`, `name`, `scope`, `market`, and any researcher-supplied `rules` and `defaults`. `market` lists asset classes, such as `equities` or `credit`. Without it, Jarvis reads the market from `base_topic` or a scope that names its instruments, and refuses the topic when neither does. To use an older topic that has no market, send its same ID, name and scope with `market`. General rules are shared context, and defaults can be overridden for each idea. Each research idea receives its own profile with its own hypothesis and analysis method.

Verify the topic with `jarvis_list_topics` and report its ID and scope. For a request that also introduces an idea, continue through `jarvis-create-profile`, or through `jarvis-start` when the researcher asks to start a study.

Standalone CLI users can save the same topic definition as JSON and, from the repository root, run `python run.py --state DIR create-topic FILE`. All clients should use the same state directory to share topic files and research profiles.
