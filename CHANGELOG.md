# Changelog

## 0.7.1

A small release: one fix and less code. Tools, saved journals and saved profiles are unchanged. Versions 0.6.4 and 0.7.0 were prepared but never released.

- A study recorded as failed no longer stops repeated lookups from reusing verified results. In 0.6.3 one failed study in a journal made every journal-wide recall, search and daily briefing verify all studies again.
- **Removed:** the DeepSeek fallback, which live discovery and the developer command `run.py framing --live` could use. A `DEEPSEEK_API_KEY` alone no longer selects a model provider. For both, set `JARVIS_API_KEY` and `JARVIS_MODEL`, and `JARVIS_API_BASE_URL` for any OpenAI-compatible endpoint. Everything else works without a provider, as before.
- Removed a live brief-drafting path that no tool or command could reach, with its checks. Briefs are framed as before.
- Removed the upgrade notes for reviewers coming from versions before 0.3.
- The benchmark hides every `*_API_KEY` variable from the copies of Jarvis it runs, whichever provider the key belongs to.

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
