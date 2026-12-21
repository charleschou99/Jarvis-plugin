# Changelog

## 0.7.0

- Claim receipts, off by default. Switch on **Proof for every number** in the Claude Desktop extension's settings or the Claude Code plugin's options (elsewhere, set `JARVIS_RECEIPTS` to `1` or `true`). A document then builds only when every figure and factual sentence carries a receipt: a computed value whose calculation and inputs are pinned and which a second, separately written calculation must reproduce without seeing the first, a quotation from a saved source the researcher approved, or a labelled judgment. A hand-typed number, a sentence without a receipt, a changed calculation or input, or a disagreeing second check refuses the build. The researcher guide, the document format and the limits are in [Claim receipts](docs/receipts.md).
- Every step works from the chat window, with no command line. The assistant proposes a data file from the researcher's Jarvis folder and reads out what Jarvis found; the researcher answers each warning and approves in chat, as with a research brief. Proposals are checked for a declared unique key, never-filled columns and rows shared between identifiers. Approved datasets carry `proposal_approved` evidence, which validation still refuses. Reads are journaled and refused before a split is recorded, and the part kept aside is refused until the researcher makes their choices final.
- A quotation needs a source the researcher approved. The assistant proposes the saved file and says where it came from. Jarvis refuses a file it wrote itself, a registered dataset and the script behind a calculation, and warns when a file looks like code or a data export or holds a calculated value. The researcher answers each warning and approves in chat. A quotation from any other file is refused (`source_not_approved`).
- Every number a calculation uses, apart from 0, 1 and 2, must appear in its written description, so a hidden cut-off reaches the second calculation and the receipt line (`unstated_constant`). A number built from parts, such as `11 * 100`, counts as its result. A calculation that reads anything other than its approved data is refused. The same rule applies to the second calculation.
- With the setting on, the server lists nineteen more tools (58), each result carries `plain_words`, refusals lead with plain words and end with the stable reason code, and each `jarvis_recall` finding carries `receipt_grade`. A calculation sent from chat runs only if it passes a screen that allows arithmetic on the data and nothing else; the screen is not a sandbox, and scripts given to the command line are not screened. With the setting off, tools and results are unchanged. The Claude Desktop extension now includes the feature.
- Known limits: an independent test got unproven statements onto a top-grade page from the chat window without the researcher's approval, mainly because the second calculation can be a near copy of the first. Charts, tables and hover values are not checked. The list is in [Claim receipts](docs/receipts.md#what-an-independent-test-found).
- **Changed install:** the Claude Desktop extension is no longer stored in the repository. Download `jarvis.mcpb` from the latest release. [Claude setup](docs/claude.md) explains how to build it from a clone.

## 0.6.4

- A study recorded as failed no longer stops repeated lookups from reusing verified results. In 0.6.3 one failed study in a journal made every journal-wide recall, search and daily briefing verify all studies again.

## 0.6.3

- Repeated recall, search and daily briefings can reuse verified results for unchanged journals and bundled methods. Custom methods always run verification again. Set `JARVIS_VERIFY_CACHE=0` to bypass the verification cache.
- Creating a profile, or framing a new idea, is refused when the idea repeats a saved design or a saved hypothesis in the same topic, paused ideas included. The refusal lists the saved profile IDs. To save the idea anyway, pass `distinct_from` with exactly those IDs (`--distinct-from ID` on the command line, once per ID); the saved profile records them as `acknowledged_distinct_from`.
- A newly saved idea returns `related_candidates`, the nearby saved ideas to compare it with.
- **Changed default:** `jarvis_search_studies` leaves paused ideas out of its candidates and match class. It lists the ones that would have matched in `paused_matches` and counts them in `coverage.paused_left_out`. Pass `include_paused=true` to search them as before.
- **Changed default:** `jarvis_recall` reaches a paused idea by `profile_id` or `run_id`. A query alone leaves paused ideas out and reports `paused_left_out`.
- The full command-line demo now uses a temporary journal by default so repeated runs start cleanly. Pass `--state` with a fresh directory to retain the demo.

## 0.6.2

First release in this repository. Earlier development happened in a previous repository and its history is not included. The tag `jarvis-0.4.2-baseline` holds a snapshot of the 0.4.2 tree, which the benchmark replays as its fixed baseline.

- Research methods are no longer tied to finance. A method is an installed module under `recipes/` plus a recipe JSON, and `recipes/software_ab.py` is a worked software A/B example with its own synthetic dataset, profile and tests.
- A `general` profile for research outside the bundled topics.
- Methods can declare a stable per-user split (`SPLIT_KIND = "user_hash"`) instead of the default chronological split.
- Evidence views accept generic metrics (`key`, `label`, `value`, `unit`) returned by any method.

## Earlier versions

- **0.6.1** — Host-assisted recall of saved studies, the OpenUI evidence dashboard as the default view, and dashboard metrics limited to four decimal places.
- **0.6.0** — Research memory, daily research reviews with scoped lessons, and evidence views.
- **0.5.0-alpha** — Daily agenda, explicit memory notes and numbered follow-ups.
- **0.4.x** — The plugin became the research product: topics, immutable idea profiles, hashed brief approval, raw dataset splits before analysis, and the Claude Desktop bundle.
