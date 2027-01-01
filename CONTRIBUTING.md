# Contributing to Jarvis

Jarvis is a local research plugin for Claude, ChatGPT/Codex and Cursor. This repository holds the framework only: the server, the research engine, the workflow guides, synthetic examples and plugin tests. The independent evaluation suite lives in the separate Jarvis-benchmark repository. Your own research belongs outside it.

## Keep private work out of the repository

- Research journals live in `JARVIS_STATE_DIR`, or `~/.jarvis-plugin` when that variable is unset. Never commit a journal.
- Register real datasets through `JARVIS_DATASETS_FILE`, pointing at files outside this checkout.
- Plugin examples and test fixtures must be synthetic. Do not add licensed or proprietary data.
- Do not commit absolute paths to your own machine, credentials, or notes from a working session. Pass local paths as arguments or environment variables.

## Set up

Install Python 3.11 or later, Git and [uv](https://docs.astral.sh/uv/). Clone the repository and run the commands below from its root. [Develop Jarvis](docs/development.md) describes the engine, profiles, recipes and datasets.

## Run the checks

Start with the plugin checks. These run before CI downloads the independent benchmark.

```shell
uv run --no-project --python python --with mcp==2.3.0 --with python-dotenv==1.2.4 python -B -m unittest discover -s tests -v
python -B -m unittest discover -s behavior_tests -v
```

The Claude Desktop extension is built from an exact allowlist and is committed. If you change a file it packages, rebuild it and commit the result. The workflow fails when the committed bundle is stale.

```shell
python clients/claude/build_bundle.py
```

Run the [release checks](docs/release.md) before releasing. The release workflow also exercises the MCP launchers, browser and external evaluation suite. Keep test fixtures under `tests/` independent of the evaluator's keys and graders.

## Change the research behaviour

- A new calculation is a module under `recipes/` with an `evaluate(order, rows)` function and a recipe JSON beside it. `recipes/paired_event_change.py` is a working example. Add a synthetic example and tests with it, and add the reviewed version to the catalog `recipes/catalog.json`. A changed module needs its new hash there too, or Jarvis refuses it. A private method does not belong here: see [your own calculation methods](docs/private-methods.md).
- Approval, holdout and evidence checks are the product. A change that weakens one needs a test showing the attack it used to stop is still stopped.
- Tool descriptions and the guides in `skills/` are read by the host model. Keep them short and check the tool contracts with `tests/check_mcp.py`. `tests/test_guides.py` compares the tools, fields and clauses in the guides with the code. The guides speak of study types and never of a market.

## Send a pull request

Open an issue first for anything larger than a fix. Keep a pull request to one change, describe what a researcher would notice, and say which checks you ran. Report results as they are, including failures and anything you could not verify.
