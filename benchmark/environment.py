"""The environment for the copies of Jarvis the benchmark runs."""
import os


def without_api_keys():
    """This process's environment without any ``*_API_KEY``, whichever provider it belongs to."""
    return {name: value for name, value in os.environ.items() if not name.upper().endswith("_API_KEY")}
