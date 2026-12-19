# Changelog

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
