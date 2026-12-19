# Contributing to Jarvis

Jarvis is a local research plugin for Claude, ChatGPT/Codex and Cursor. This repository holds the framework only: the server, the research engine, the workflow guides, synthetic examples and the benchmark. Your own research belongs outside it.

## Keep private work out of the repository

- Research journals live in `JARVIS_STATE_DIR`, or `~/.jarvis-plugin` when that variable is unset. Never commit a journal.
- Register real datasets through `JARVIS_DATASETS_FILE`, pointing at files outside this checkout.
- Examples, fixtures and benchmark packs must be synthetic. Do not add licensed or proprietary data.
- Do not commit absolute paths to your own machine, credentials, or notes from a working session. Pass local paths as arguments or environment variables.

## Set up

Install Python 3.11 or later, Git and [uv](https://docs.astral.sh/uv/). Clone the repository and run the commands below from its root. [Develop Jarvis](docs/development.md) describes the engine, profiles, recipes and datasets.

## Run the checks

These are the same checks the pull-request workflow runs.

```shell
uv run --no-project --python python --with mcp==2.3.0 --with python-dotenv==1.2.4 python -B -m unittest discover -s tests -v
python -B -m unittest discover -s behavior_tests -v
python -B -m unittest discover -s benchmark/tests -v
```

The Claude Desktop extension is built from an exact allowlist and is committed. If you change a file it packages, rebuild it and commit the result. The workflow fails when the committed bundle is stale.

```shell
python clients/claude/build_bundle.py
```

The ten-morning replay (`python -B -m benchmark.week`) materializes the tagged `jarvis-0.4.2-baseline` snapshot, so clone with tags.

## Change the research behaviour

- A new calculation is a module under `recipes/` with an `evaluate(order, rows)` function and a recipe JSON beside it. `recipes/software_ab.py` is a working example. Add a synthetic example and tests with it.
- Approval, holdout and evidence checks are the product. A change that weakens one needs a test showing the attack it used to stop is still stopped.
- Tool descriptions and the guides in `skills/` are read by the host model. Keep them short and check the tool contracts with `tests/check_mcp.py`.

## Send a pull request

Open an issue first for anything larger than a fix. Keep a pull request to one change, describe what a researcher would notice, and say which checks you ran. Report results as they are, including failures and anything you could not verify.
