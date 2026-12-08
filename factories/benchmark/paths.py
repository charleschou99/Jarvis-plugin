"""Filesystem locations for the benchmark package."""
from pathlib import Path


PACK = Path(__file__).resolve().parent
FACTORIES = PACK.parent
REPO = FACTORIES.parent
CASES = PACK / "cases"
PACKETS = CASES / "packets"
KEYS = CASES / "keys"
EVIDENCE = CASES / "evidence"
UNSEEN = PACK / "unseen"
BASELINE = PACK / "baseline" / "comparison.json"
