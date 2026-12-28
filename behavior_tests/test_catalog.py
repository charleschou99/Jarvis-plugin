"""The catalog of methods: strict, read again when it changes, closed when it is damaged, and the source of what a method can reach."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kit import calculations, panel_spec, profiles, research, retrieval, scope
from panel_support import settings
from spec_support import ROOT, request_for

SHIPPED = (ROOT / "recipes/catalog.json").read_text(encoding="utf-8")


class Catalog(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "catalog.json"
        self.write(SHIPPED)
        self.enterContext(patch.object(scope, "CATALOG", self.path))
        self.enterContext(patch.object(scope, "METHODS", scope._Catalog()))

    def write(self, text):
        self.path.write_text(text, encoding="utf-8")

    def edit(self, change):
        value = json.loads(SHIPPED)
        change(value["methods"])
        self.write(json.dumps(value))

    def test_the_shipped_catalog_lists_the_shipped_code(self):
        self.assertEqual({module for module, entry in scope.METHODS.items() if entry["status"] == "approved"}, {"paired_event_change", "daily_range_gap", "portfolio_rebalance", "prediction_rank"})
        for module, entry in scope.METHODS.items():
            path = ROOT / "recipes" / f"{module}.py"
            if path.is_file():  # The challenge method is not in the public bundle.
                self.assertIn(sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest(), entry["implementations"], module)
        for module, kind in panel_spec.METHODS.items():
            self.assertEqual((scope.METHODS[module]["study_type"], scope.METHODS[module]["units"], scope.METHODS[module]["asset_classes"]), (kind, (panel_spec.UNITS[kind],), tuple(scope.ASSET_CLASSES)))

    def test_a_change_on_disk_is_seen_at_once(self):
        new = dict(json.loads(SHIPPED)["methods"]["paired_event_change"], id="another-method")
        self.assertNotIn("another_method", scope.METHODS)
        self.edit(lambda methods: methods.update(another_method=new))
        self.assertEqual(scope.METHODS["another_method"]["id"], "another-method")
        with self.assertRaisesRegex(scope.ScopeError, "not in the catalog"):
            self.edit(lambda methods: methods.pop("paired_event_change"))
            scope.cataloged({"module": "paired_event_change"})
        self.edit(lambda methods: methods["paired_event_change"].update(implementations=["1" * 64]))
        self.assertIsNotNone(scope.cataloged({"module": "paired_event_change", "implementation_sha256": "1" * 64}))
        with self.assertRaisesRegex(scope.ScopeError, "add its hash to recipes/catalog.json"):
            scope.cataloged({"module": "paired_event_change", "implementation_sha256": "2" * 64})

    def test_a_broken_catalog_refuses_new_work_and_says_why(self):
        entry = lambda **fields: json.dumps({**json.loads(SHIPPED), "methods": {"paired_event_change": {**json.loads(SHIPPED)["methods"]["paired_event_change"], **fields}}})
        lacking = json.loads(entry())
        del lacking["methods"]["paired_event_change"]["evidence"]
        for why, text in (("missing or empty", None), ("missing or empty", ""), ("no readable JSON", SHIPPED[:-5]), ("no readable JSON", "[" * 100_000), ("needs exactly", "[]"), ("needs exactly", '{"methods": {}}'),
                          ("needs exactly", SHIPPED.replace("catalog/1", "catalog/2")), ("one name twice", SHIPPED.replace('"version": "1"', '"version": "1", "version": "2"', 1)),
                          ("does not take ready", entry(ready=True)), ("lacks or does not take evidence", json.dumps(lacking)), ("invalid status", entry(status="Approved")),
                          ("invalid implementations", entry(implementations=[])), ("invalid implementations", entry(implementations=["abc"])), ("invalid implementations", entry(implementations="a" * 64)),
                          ("invalid asset_classes", entry(asset_classes=["bees"])), ("invalid families", entry(families=[])), ("invalid evidence", entry(evidence=["hearsay"])), ("invalid split", entry(split="user_hash")),
                          ("same id", SHIPPED.replace('"id": "daily-range-gap"', '"id": "paired-event-change"'))):
            with self.subTest(why):
                self.write(SHIPPED)
                self.assertTrue(scope.METHODS)
                self.path.unlink() if text is None else self.write(text)
                for new_work in (lambda: scope.cataloged({"module": "paired_event_change"}), lambda: scope.check_split("chronological"), lambda: scope.METHODS["paired_event_change"],
                                 lambda: scope.check(request_for(), ["listed-options"], executing=True)):
                    with self.assertRaisesRegex(scope.ScopeError, why) as caught:
                        new_work()
                self.assertEqual(caught.exception.code, "catalog")
                self.assertIn("No server restart is needed", str(caught.exception))
                self.assertIsNone(scope.METHODS.get("paired_event_change"), "reading an old record asks this way and must not fail")
                self.assertEqual(scope.capabilities("paired_event_change")["grades"], [])
                self.write(SHIPPED)
                self.assertIsNotNone(scope.cataloged({"module": "paired_event_change"}))

    def test_it_works_as_a_dict(self):
        first = scope.METHODS["paired_event_change"]
        self.assertIs(scope.METHODS["paired_event_change"], first)
        with patch.dict(first, implementations=("0" * 64,)):
            self.assertEqual(scope.METHODS["paired_event_change"]["implementations"], ("0" * 64,))
        with patch.dict(scope.METHODS, {"temporary": first}):
            self.assertIn("temporary", scope.METHODS)
        self.assertEqual(set(scope.METHODS), set(json.loads(SHIPPED)["methods"]))
        with self.assertRaises(KeyError):
            scope.METHODS["nothing"]

    def test_what_each_method_can_reach(self):
        every = ["exploratory", "historical_holdout", "confirmed"]
        for module, kind, grades, why in (("paired_event_change", "event", every, "calculated a second time"), ("portfolio_rebalance", "portfolio", every, "calculated a second time"),
                                          ("prediction_rank", "prediction", every, "calculated a second time"), ("daily_range_gap", "event", every[:1], "no typed specification"),
                                          ("held_windows", "event", every[:1], "synthetic data only"), ("unknown", None, [], "not in the catalog"), (None, None, [], "not in the catalog"), (["x"], None, [], "not in the catalog")):
            if isinstance(module, str) and module in scope.METHODS and not (ROOT / f"recipes/{module}.py").is_file():
                grades, why = [], "not installed here"
            found = scope.capabilities(module)
            self.assertEqual((found["study_type"], found["grades"]), (kind, grades), module)
            self.assertIn(why, found["why"])
        self.edit(lambda methods: methods["portfolio_rebalance"].update(implementations=["1" * 64]))
        self.assertEqual(scope.capabilities("portfolio_rebalance")["grades"], [])
        self.assertIn("not a reviewed version", scope.capabilities("portfolio_rebalance")["why"])


class NewMethodsInScope(unittest.TestCase):
    def check(self, method, kind, **changes):
        words = {"question": "Do currencies with a high carry return more?", "universe": "Ten currencies against the dollar", "metric": method["measure"], "unit": panel_spec.UNITS[kind],
                 "benchmark": method["benchmark"], "analysis_method": method, **changes}
        return scope.check(words, ["fx"], executing=True)

    def test_they_run_on_every_market(self):
        for kind in ("portfolio", "prediction"):
            self.assertEqual(self.check(settings(kind), kind)["study_type"], kind)

    def test_a_wrong_unit_benchmark_or_input_is_refused(self):
        method = settings()
        for code, fields in (("unit", {"unit": "percent"}), ("benchmark", {"benchmark": {"kind": "matched_control", "name": "n", "column": "c"}}),
                             ("inputs", {"analysis_method": {**method, "required_inputs": ["score"]}}), ("measure", {"metric": "implied volatility", "analysis_method": {**method, "measure": "implied volatility"}})):
            with self.subTest(code), self.assertRaises(scope.ScopeError) as caught:
                self.check(method, "portfolio", **fields)
            self.assertEqual(caught.exception.code, code)

    def test_the_benchmark_of_a_period(self):
        rule = {"kind": "column", "column": "index_return"}
        method = settings(benchmark=rule)
        brief = {"benchmark": rule, "metric": method["measure"]}
        research.require_compatible_recipe(brief, method)
        self.assertIn("index_return", calculations.benchmark_text(rule))
        for bad in ({"kind": "column"}, {"kind": "column", "column": " "}, {"kind": "column", "column": 3}, {**rule, "name": "x"}):
            self.assertFalse(research.valid_benchmark(bad))
        with self.assertRaisesRegex(ValueError, "must require the approved benchmark column"):
            research.require_compatible_recipe(brief, {**method, "required_inputs": ["score"]})
        for module in ("paired_event_change", "daily_range_gap"):
            with self.assertRaisesRegex(ValueError, "compares events"):
                research.require_compatible_recipe(brief, {**method, "module": module})

    def test_the_recipes_describe_themselves(self):
        for kind in ("portfolio", "prediction"):
            found = profiles.implementation(settings(kind))
            self.assertIn(found["implementation_sha256"], scope.METHODS[settings(kind)["module"]]["implementations"])


class Futures(unittest.TestCase):
    def test_futures_on_something_else_are_no_commodities(self):
        for text in ("Index futures", "Ten stock index futures", "E-mini S&P 500 futures", "VIX futures", "Bond futures", "Treasury futures", "Currency futures", "Single-stock futures", "Listed futures"):
            with self.subTest(text):
                self.assertNotIn("commodities", scope.named(text))
                self.assertNotIn("commodity", retrieval._concepts_of_text(text)["market"])

    def test_commodities_stay_commodities(self):
        for text in ("Crude oil futures", "Gold futures", "Ten commodity futures"):
            with self.subTest(text):
                self.assertIn("commodities", scope.named(text))
                self.assertIn("commodity", retrieval._concepts_of_text(text)["market"])

    def test_futures_still_differ_from_shares(self):
        self.assertEqual(retrieval._concepts_of_text("US equity futures")["market"], {"futures"})


if __name__ == "__main__":
    unittest.main()
