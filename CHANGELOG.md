# Changelog

## 0.7.0

- Claim receipts, off by default. Switch on **Proof for every number** in the Claude Desktop extension's settings or the Claude Code plugin's options (elsewhere, set `JARVIS_RECEIPTS` to `1` or `true`). A built page then never tells the reader more than Jarvis can back up. Every number on it is a recorded calculation, printed by Jarvis; every quote is exact words found in a saved source that was approved, or in the rule Jarvis recorded for dividing the data; every opinion is labelled. The researcher guide, the page format and the limits are in [Claim receipts](docs/receipts.md).
- Each claim has a standing: its grade, the facts behind it with who did each step and through which channel (Jarvis, the assistant in chat, the command line, or a person on the review page), notes for a person to look at, and problems. A calculated number is `recorded`, `regenerated` (Jarvis ran it again and got the same value), `recalculated` (a second calculation, written from the description alone, also agreed) or `signed` (a person signed it on the review page). A rerun that gives another value, or a second calculation that disagrees, makes it `disputed` for good. A changed script or input makes it `invalid`. A quote is `excerpt_matched`. A page needs every number `recalculated` by default.
- The page opens with a box Jarvis writes: whether a person checked the numbers, how many notes the claims carry, any text the assistant typed that Jarvis did not check, and that Jarvis checks numbers written as digits, not what the words say. Jarvis prints each value in bold with its unit, prints each cited quote next to its sentence, and ends the page with a Receipts section of one line per claim. The author's text is shown literally, so emphasis, links and markup in it appear as their characters and cannot change how a number reads. Every digit on the page must be a printed value, a printed quote, a number from a quote cited on the same line, or text the author declared as typed with `{{"text"}}`. Anything else refuses the build (`hand_typed_number`).
- An approval given in chat is recorded, and shown on the page, as recorded by the assistant. A decision counts as a person's only when it is made on the review page, which Jarvis serves on this computer and opens in the browser with no command to type (`JARVIS_SIGNOFF_BROWSER=0` stops it opening). The page shows exactly what is decided: for a data file, sample rows Jarvis picks; for a saved source, the whole text with anything a browser hides made visible; for a number, its description, value, both calculations and notes. A number can be signed only there (`signing_needs_review_page`), and the signature stops counting if anything that was shown changes.
- What only looks suspicious is a note on the receipt, never a refusal: a number or a filter word the description does not state, a second calculation of the same form as the first, the same value with every row removed, a scale word after a value, example data that nobody approved. A true count of zero, Q3 in a heading and a value in brackets build. Refusals are kept for what Jarvis can establish, such as a changed file, a missing approval, an excerpt that is not in its source, an exact copy of the first calculation (`primary_script_reused`), a locator that does not match the approved one exactly (`locator_not_approved`), and a sign or digit-like letters written right against a value (`value_altered`).
- Every step works from the chat window. The assistant proposes a data file from the researcher's Jarvis folder or a saved source, reads out what Jarvis found, and asks for the review page or for a yes in chat. A calculation sent from chat runs only if it passes a screen that allows arithmetic on the data and nothing else (`program_refused`); the screen is not a sandbox. Approved datasets carry `proposal_approved` evidence, which study validation still refuses. Reads are refused before a split is recorded, and the part kept aside is refused until the choices are final. Each result carries `plain_words`, and refusals lead with plain words and end with the stable reason code.
- With the setting on, the server lists 21 more tools (60). With it off, tools and results are unchanged (39). Each `jarvis_recall` finding carries `receipt_grade`. The Claude Desktop extension now includes the feature.
- Known limits: Jarvis does not check what the words on a page say, that a calculation does what its description says, or that the two calculations were thought out separately; in a chat with one assistant, both come from that assistant. An assistant that can run commands or drive a browser on the same computer can imitate the click on the review page, and "someone at the command line" may be the assistant if it has a shell. Charts, tables and hover values are not checked. Two independent tests of earlier drafts of this feature got unproven statements onto a top-grade page; what they found and what each finding turns into now is in [Claim receipts](docs/receipts.md#history).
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
