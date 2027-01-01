import json
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

from release.view_evidence import PAYLOADS, WIDTHS, required_rows, view
from tests import check_view_host
from kit import views
from recipes import paired_event_change


def valid_view():
    rows = [{"name": name, "ok": True, "payload": payload, "width": width, "group": group}
            for group, width, payload, name in required_rows(200)]
    return {"ok": True, "failed_count": 0, "browser": "chromium", "widths": list(WIDTHS),
            "payloads": sorted(PAYLOADS), "payload_count": len(PAYLOADS), "fuzz_cases": 200,
            "check_count": len(rows), "checks": rows,
            "server_runtime": {"expected": list(sys.version_info[:3]), "actual": {
                "version": list(sys.version_info[:3]), "executable": "python", "pid": 1}}}


class LabelTests(unittest.TestCase):
    def test_every_partition_has_a_label_of_its_own_on_the_page(self):
        """A token without one is drawn as the provenance AUTHORIZED REAL, whatever it says."""
        root = Path(__file__).resolve().parents[1]
        page = (root / "ui_assets/research_view.html").read_text(encoding="utf-8")
        labels = dict(re.findall(r'if \(token === "(\w+)"\) return \'<span class="badge \w+" title="Partition">(\w+)</span>\'', page))
        self.assertEqual(labels, {name: name.upper() for name in ("training", "holdout", "confirmation")})
        self.assertEqual({name: check_view_host.BADGE_TEXT[name] for name in labels}, labels)


class EvidenceTests(unittest.TestCase):
    def test_complete_report_passes(self):
        report = valid_view()
        self.assertEqual(report["check_count"], 3151)
        view(report)

    def test_missing_coverage_fails_despite_metadata(self):
        for selector in (lambda r: r['payload'] == 'comparison' and r['width'] == 375,
                         lambda r: r['payload'] == 'fuzz-0000' and r['width'] == 1280,
                         lambda r: r['payload'] == 'fuzz-0001' and r['name'] == 'probe_unset',
                         lambda r: r['group'] == 'protocol',
                         lambda r: r['payload'] in ('standalone', 'source', 'network'),
                         lambda r: r['name'] in ('focus_visible', 'citation_record', 'keyboard_roving'),
                         lambda r: r['payload'] == 'mcp'):
            report = valid_view()
            report['checks'] = [row for row in report['checks'] if not selector(row)]
            report['check_count'] = len(report['checks'])
            with self.subTest(selector=selector), self.assertRaises(ValueError):
                view(report)

    def test_duplicate_fuzz_identity_does_not_count(self):
        report = valid_view()
        for row in report['checks']:
            if row['payload'] == 'fuzz-0000':
                row['payload'] = 'fuzz-0001'
        with self.assertRaises(ValueError):
            view(report)

    def test_runtime_missing_or_mismatched_fails(self):
        for runtime in (None, {'expected': list(sys.version_info[:3]), 'actual': {'version': [3, 13, 0], 'executable': 'python', 'pid': 1}},
                        {'expected': [3, 9, 0], 'actual': {'version': [3, 9, 0], 'executable': 'python', 'pid': 1}}):
            report = valid_view()
            report['server_runtime'] = runtime
            with self.subTest(runtime=runtime), self.assertRaises(ValueError):
                view(report)

    def test_runtime_probe_rejects_missing_and_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'runtime.json'
            with self.assertRaises(RuntimeError):
                check_view_host.verify_server_runtime(path, [3, 14, 0])
            path.write_text(json.dumps({'version': [3, 13, 0], 'executable': 'python', 'pid': 123}), encoding='utf-8')
            with self.assertRaises(RuntimeError):
                check_view_host.verify_server_runtime(path, [3, 14, 0])
            self.assertEqual(check_view_host.verify_server_runtime(path, [3, 13, 0])['pid'], 123)

    def test_nested_uv_selects_running_interpreter(self):
        with tempfile.TemporaryDirectory(prefix='jarvis-fix-') as tmp:
            with patch.object(check_view_host.subprocess, 'Popen', side_effect=RuntimeError('stop')) as popen:
                with self.assertRaises(RuntimeError):
                    check_view_host.read_served_html(tmp)
            self.assertEqual(popen.call_args.kwargs['env']['UV_PYTHON'], sys.executable)
            command = popen.call_args.args[0]
            self.assertEqual(command[command.index("--python") + 1], sys.executable)
            self.assertEqual(command[-5:], ["--with-requirements", "server.py", "python", "-B", "server.py"])


class PairedViewTests(unittest.TestCase):
    method = {"id": "paired-event-change", "before": "before", "after": "after",
              "benchmark": {"kind": "matched_control", "column": "market"}}

    def model(self, amounts, cost="0.01", **columns):
        rows = [dict(event_id=name, before="0", after=value, market="0", cohort="sample")
                for name, value in zip("ADBCE", amounts)]
        for row in rows:
            row.update(columns)
        order = dict(analysis_method=self.method, unit="points", question="Synthetic pairs", risk="", data_decisions=[])
        result = paired_event_change.evaluate(order, rows)
        record = dict(run_id="sample", rows=rows, unit="points", method=self.method, round_trip_cost=cost)
        model = views._model_from_record(record, 0, None, None, None, None, [])
        model["audit_input"] = dict(rows=rows, method=self.method, stored_result=result)
        return model

    def assembled(self, model):
        return views._assemble([model], view="auto", profile=None, status=None, priority=None, warnings=[], stored_rows=True)

    def check_costs(self, model):
        payload = self.assembled(model)
        json.dumps(payload, allow_nan=False)
        self.assertTrue(payload["reconciliation"]["independent"])
        self.assertTrue(payload["reconciliation"]["consistent_with_stored_result"])
        run = payload["runs"][0]
        source = model["audit_input"]
        self.assertEqual(run["mean_excess_change"], source["stored_result"]["mean_excess_change"])
        cost = Fraction(run["round_trip_cost"])
        gross = {r["event_id"]: Fraction(r["after"]) - Fraction(r["before"]) - Fraction(r["market"])
                 for r in source["rows"]}

        def side(values):
            mean = sum(values) / len(values)
            return (mean > cost) - (mean < cost)

        full = side(list(gross.values()))
        self.assertIs(run["clears_cost"], full > 0)
        sensitivity = payload["view_spec"]["sensitivity"]["runs"][0]
        for removal in sensitivity["leave_one_out"]:
            remaining = side([v for k, v in gross.items() if k != removal["event_id"]])
            self.assertIs(removal["clears_cost"], remaining > 0)
            self.assertIs(removal["crosses_cost"], remaining != full)
        return payload

    def test_cancellation_and_raw_components_at_cost(self):
        for tick in ("0", "-1e-6", "1e-6", "-1e-28", "1e-28", "-1e-31", "1e-31"):
            with localcontext(prec=60):
                shifted = str(Decimal("0.01") + Decimal(tick))
            for amounts, columns in [(["2", tick, "-2", "0.04", "0.01"], {}),
                                     (["2", "-2", tick, "0.04", "0.01"], {}),
                                     ([shifted] * 5, {}), (["0.01"] * 5, {"before": tick}),
                                     (["0.01"] * 5, {"market": tick})]:
                with self.subTest(amounts=amounts, columns=columns):
                    self.check_costs(self.model(amounts, **columns))

    def test_comparison_digits_survive_both_recipe_and_display_rounding(self):
        for tick, expected in (("1e-6", "0.0100002"), ("1e-31", "0.01" + "0" * 29 + "2")):
            payload = self.check_costs(self.model(["2", tick, "-2", "0.04", "0.01"]))
            self.assertEqual(payload["runs"][0]["comparison_mean"], expected)
            self.assertIn(f"| {expected} | points | 0.01 | yes |", payload["text_fallback"])
            self.assertIn(f"full mean {expected} points", payload["text_fallback"])
        self.check_costs(self.model(["1", "0", "0"], cost="0." + "3" * 30))

    def test_independent_reconciliation_rejects_false_decisions_and_omissions(self):
        for field in ("clears_cost", "crosses_cost", "comparison_mean", "any_removal_crosses_cost", "missing"):
            model = self.model(["2", "1e-31", "-2", "0.04", "0.01"])
            run = model["sensitivity"]
            if field == "missing":
                run["leave_one_out"].pop()
            elif field == "comparison_mean":
                model["summary"][field] = "0.01"
            else:
                item = run if field == "any_removal_crosses_cost" else run["leave_one_out"][-1]
                item[field] = not item[field]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "reconciliation failed"):
                self.assembled(model)

    def test_no_cost_and_incomplete_pairs(self):
        model = self.model(["1", "-1"], cost=None)
        view = self.assembled(model)
        self.assertIsNone(view["runs"][0]["clears_cost"])
        self.assertIsNone(view["view_spec"]["sensitivity"]["runs"][0]["leave_one_out"][0]["crosses_cost"])
        self.assertIsNone(view["view_spec"]["sensitivity"]["runs"][0]["any_removal_crosses_cost"])
        for values, expected in [(["1", "2"], False), (["1", "-1"], True)]:
            zero = self.assembled(self.model(values, cost="0"))
            self.assertIs(zero["view_spec"]["sensitivity"]["runs"][0]["any_removal_crosses_cost"], expected)
        rows = [dict(event_id="x", before="-1e-31", after="0.01"), dict(event_id="y", before="", after="1")]
        view = views.build_custom_spec(dict(rows=rows, benchmark_kind="zero", round_trip_cost="0.01"))
        self.assertTrue(view["runs"][0]["clears_cost"])
        self.assertIsNone(view["view_spec"]["sensitivity"])
