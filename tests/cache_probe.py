"""Read the synthetic journal in a fresh process for cache equivalence tests."""
import os
import uuid

from tests.cache_journal_fixture import read_all
from kit.store import encode

if __name__ == "__main__":
    print(encode(read_all(os.environ["JARVIS_STATE_DIR"], uuid.uuid4().hex)))
