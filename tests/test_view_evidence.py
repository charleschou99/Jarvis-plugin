import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

from release.view_evidence import PAYLOADS, WIDTHS, required_rows, view
from tests import check_view_host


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
