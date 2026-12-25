"""Validate that the browser report records the required executed coverage."""
from pathlib import Path
import sys

WIDTHS = (375, 1280)
PAYLOADS = frozenset({"comparison", "missing-run", "training-holdout", "untested", "not-plotted",
                      "negative-zero", "generic-metrics", "historical-ab", "missing-values", "openui-audit",
                      "openui-order", "openui-mismatch", "no-layout"})
FUZZ_CHECKS = frozenset({"handshake", "probe_unset", "no_injected_element", "probe_escaped",
                         "no_horizontal_overflow", "no_csp_or_console_error"})


def required_rows(fuzz_count):
    inventory = Path(__file__).with_name("browser-checks.txt")
    for line in inventory.read_text(encoding="utf-8").splitlines():
        group, widths, payload, *names = line.split()
        for width in WIDTHS if widths == "both" else (int(widths),):
            for name in names:
                yield (None if group == "-" else group, width, payload, name)
    for width in WIDTHS:
        for index in range(fuzz_count):
            for name in FUZZ_CHECKS:
                yield ("fuzz", width, f"fuzz-{index:04d}", name)


def view(report):
    def require(condition):
        if not condition:
            raise ValueError("Incomplete browser or served MCP resource verification")

    require(isinstance(report, dict))
    rows = report.get("checks")
    require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows))
    payloads = report.get("payloads")
    fuzz_count = report.get("fuzz_cases")
    require(report.get("ok") is True and report.get("failed_count") == 0
            and isinstance(report.get("browser"), str) and bool(report["browser"].strip())
            and report.get("widths") == list(WIDTHS)
            and type(fuzz_count) is int and 200 <= fuzz_count <= len(rows) // (len(WIDTHS) * len(FUZZ_CHECKS))
            and report.get("check_count") == len(rows)
            and isinstance(payloads, list) and all(isinstance(p, str) for p in payloads)
            and len(payloads) == len(set(payloads)) == report.get("payload_count")
            and PAYLOADS == set(payloads)
            and all(row.get("ok") is True and not row.get("skipped") for row in rows))
    runtime = report.get("server_runtime")
    require(isinstance(runtime, dict))
    actual, expected = runtime.get("actual"), runtime.get("expected")
    require(expected == list(sys.version_info[:3])
            and all(type(v) is int and v >= 0 for v in expected)
            and isinstance(actual, dict) and actual.get("version") == expected
            and isinstance(actual.get("executable"), str) and bool(actual["executable"])
            and type(actual.get("pid")) is int and actual["pid"] > 0)
    indexed = set()
    for row in rows:
        payload, width, name = row.get("payload"), row.get("width"), row.get("name")
        require(isinstance(payload, str) and type(width) is int and isinstance(name, str))
        group = row.get("group")
        require(group is None or isinstance(group, str))
        indexed.add((group, width, payload, name))
    require(len(indexed) == len(rows))
    require(indexed == set(required_rows(fuzz_count)))
