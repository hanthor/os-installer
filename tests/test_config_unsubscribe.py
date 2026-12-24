"""Regression tests: Config.unsubscribe must drop every method of an object.

unsubscribe() used to remove entries from the list it was iterating over, so
a second bound method of the same object stayed subscribed.

Run from the repository root:

    python3 -m unittest discover -s tests -v
"""

import importlib.util
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "core"
MOD_NAME = "osi_config_unsubscribe_under_test"


def load_module():
    """Load config.py as written; it needs only yaml plus the stdlib."""
    spec = importlib.util.spec_from_file_location(
        MOD_NAME, SRC / "config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Listener:
    def __init__(self):
        self.calls = []

    def first(self, value):
        self.calls.append(("first", value))

    def second(self, value):
        self.calls.append(("second", value))


class ConfigUnsubscribeTest(unittest.TestCase):
    def test_removes_every_method_of_the_object_only(self):
        config = load_module().Config()
        gone, kept = Listener(), Listener()
        config.subscribe("x", gone.first, delayed=True)
        config.subscribe("x", gone.second, delayed=True)
        config.subscribe("x", kept.first, delayed=True)

        config.unsubscribe(gone)
        config._update_subscribers("x", 1)

        self.assertEqual(config.subscriptions["x"], [kept.first])
        self.assertEqual(gone.calls, [])
        self.assertEqual(kept.calls, [("first", 1)])


if __name__ == "__main__":
    unittest.main()
