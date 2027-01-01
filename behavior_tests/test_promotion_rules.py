"""A result is newly validated only on a holdout that all record folders were asked about, and on data that says what trades in it."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from holdout_fixtures import Desk, JournalCase, Panel, freshness, known  # noqa: E402
from kit import datasets, engine, interpretations  # noqa: E402
import run  # noqa: E402


class Case(JournalCase):
    def setUp(self):
        super().setUp()
        self.real("panel", known())

    def label(self, name="panel", **changes):
        """Change the entry of a dataset in the registry. None takes a field away."""
        entry = {key: value for key, value in {**self.entries[name], **changes}.items() if value is not None}
        self.write_registry({**self.entries, name: entry})

    def conclusion(self, desk, run):
        return interpretations.recall(desk.state, run_id=run["run_id"])["findings"][0]["conclusion"]


class SharedRegister(Case):
    def test_a_second_folder_cannot_validate_used_events(self):
        self.own_register()
        for name, idea in (("one", "first"), ("two", "second")):
            desk = Desk(self.root / name)
            run = desk.holdout("panel", idea)
            self.assertEqual(freshness(run), "fresh")  # Neither folder can know of the other.
            self.assertIn("this records folder only", desk.validate(run))
            self.assertNotEqual(self.conclusion(desk, run), "validated")

    def test_with_the_register_only_the_first_is_new(self):
        first, second = Desk(self.root / "one"), Desk(self.root / "two")
        self.assertEqual(first.validate(first.holdout("panel")), "validated")
        again = second.holdout("panel", "second", claim="estimate")  # A plan that claims to confirm keeps a used holdout shut.
        self.assertEqual(freshness(again), "repeated")
        self.assertIn("Previously seen events", second.validate(again))

    def test_a_register_set_after_the_holdout_was_opened_comes_too_late(self):
        self.own_register()
        order = self.desk.opened("panel")
        run = self.desk.study(order, "panel", "holdout")
        self.share_register()
        self.assertIn("before the next one is opened", self.desk.validate(run))
        self.assertEqual(freshness(self.desk.study(order, "panel", "holdout")), "repeated")

    def test_the_training_result_says_it_in_time(self):
        self.own_register()
        order = self.desk.order(typed="2025-01-31")
        self.desk.split("panel")
        training = self.desk.study(order, "panel")
        self.assertIn("JARVIS_EXPOSURE_FILE was set before its holdout was opened", training["output"]["exposure"]["note"])
        self.share_register()
        self.desk.freeze(training)
        self.assertEqual(self.desk.validate(self.desk.study(order, "panel", "holdout")), "validated")

    def test_an_earlier_validated_conclusion_stays(self):
        run = self.desk.holdout("panel")
        self.assertEqual(self.desk.validate(run), "validated")
        with patch.dict(os.environ):
            self.own_register()
            # A missing independent receipt suspends the live claim, keeping the written opinion.
            missing, = interpretations.recall(self.desk.state, run_id=run["run_id"])["findings"]
            self.assertEqual(missing["conclusion"], "inconclusive")
            self.assertIn("validated", str(missing["interpretation_history"]))
            self.assertEqual(missing["registration"]["status"], "unknown")
        self.label(asset_class=None)
        self.assertEqual(self.conclusion(self.desk, run), "validated")


    def test_a_register_inside_the_records_folder_is_not_shared(self):
        """An easy mistake: each folder would then only be compared with itself."""
        for where in ("exposure.sqlite3", "looks.sqlite3", "deeper/looks.sqlite3"):
            for name, idea in (("one", "first"), ("two", "second")):
                desk = Desk(self.root / where.replace("/", "-") / name)
                with self.subTest((where, name)), patch.dict(os.environ, {"JARVIS_EXPOSURE_FILE": str(desk.state / where)}):
                    (desk.state / where).parent.mkdir(parents=True)
                    run = desk.holdout("panel", idea)
                    self.assertEqual(run["output"]["exposure"]["checked_against"], "this journal only")
                    self.assertIn("this records folder only", desk.validate(run))

    def test_looks_from_before_the_register_can_be_added(self):
        self.own_register()
        first, second = Desk(self.root / "one"), Desk(self.root / "two")
        first.holdout("panel")
        self.assertEqual(self.add_looks(first)[0], 1)  # There is no shared register yet.
        self.share_register()
        self.assertEqual(self.add_looks(first), (0, {"added": 2, "complete": True, "note": "Every look of this folder is in the shared register now."}))
        self.assertEqual(self.add_looks(first)[1]["added"], 0)
        self.assertEqual(freshness(second.holdout("panel", "second", claim="estimate")), "repeated")

    def add_looks(self, desk):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = run.main(["--state", str(desk.state), "add-looks"])
        return code, json.loads(out.getvalue()) if code == 0 else None


class WhatTrades(Case):
    def test_data_of_another_market_is_refused_before_a_row_is_read(self):
        self.label(asset_class="crypto")
        order = self.desk.order(typed="2025-01-31")
        self.desk.split("panel")
        message = self.desk.refused("study", parent=order, dataset_id="panel")
        self.assertRegex(message, "panel is registered as crypto, and this topic covers listed-options")
        self.label(asset_class="equities")
        self.assertEqual(self.desk.study(order, "panel")["status"], "ok")

    def test_silent_data_can_be_studied_and_not_validated_until_it_says_it(self):
        self.label(asset_class=None)
        run = self.desk.holdout("panel")
        refused = self.desk.validate(run)
        self.assertRegex(refused, "does not say what trades in panel.*what really trades in it.*crypto.*leave it out")
        self.assertNotEqual(self.conclusion(self.desk, run), "validated")
        self.label(asset_class="listed-options")  # Part of no fingerprint: the split still fits.
        self.assertEqual(self.desk.validate(run), "validated")

    def test_a_market_that_does_not_fit_added_later_validates_nothing(self):
        self.label(asset_class=None)
        run = self.desk.holdout("panel")
        self.label(asset_class="crypto")
        self.assertIn("registered as crypto", self.desk.validate(run))

    def test_an_entry_that_is_gone_or_names_other_data(self):
        run = self.desk.holdout("panel")
        kept = self.entries
        for entries in ({}, {"panel": {**kept["panel"], "sha256": "0" * 64}}):
            with self.subTest(entries):
                self.write_registry(entries)
                self.assertIn("does not hold panel as this study used it", self.desk.validate(run))
        for content in ("{", None):
            (self.data / "datasets.json").write_text(content, encoding="utf-8") if content else (self.data / "datasets.json").unlink()
            refused = self.desk.validate(run)
            self.assertIn("the list of datasets cannot be used. It is missing or cannot be read.", refused)
            self.assertNotIn(self.data.name, refused.replace("data ", "").replace("datasets", ""))
        self.write_registry(kept)
        self.assertEqual(self.desk.validate(run), "validated")

    def test_a_misspelt_market_is_refused_with_the_names(self):
        for wrong in ("stocks", "", ["equities"], 7):
            with self.subTest(wrong):
                self.label(asset_class=wrong)
                with self.assertRaisesRegex(ValueError, "Invalid asset_class for dataset panel.*equities.*crypto"):
                    datasets.registry(engine.ROOT)

    def test_invented_data_is_still_never_validated(self):
        self.register(Panel("invented", known("BBB"), evidence="synthetic"))
        self.assertIn("non-synthetic", self.desk.validate(self.desk.holdout("invented", "second")))


if __name__ == "__main__":
    unittest.main()
