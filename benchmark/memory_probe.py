"""Print every cached read path's answer for JARVIS_STATE_DIR as canonical JSON.

The verification-cache tests run it in a fresh process, where nothing is cached.
"""
import os
import uuid

from benchmark.memory_journal import read_all
from kit.store import encode

if __name__ == "__main__":
    print(encode(read_all(os.environ["JARVIS_STATE_DIR"], uuid.uuid4().hex)))
