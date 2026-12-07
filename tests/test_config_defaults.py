"""Tests for the Config default-isolation contract in src/core/config.py.

Each Config instance must own its state: mutating one instance (or running
init() twice) must not change the module-level default_config and must not
leak values into later instances or compound preprocessed values.

Run from the repository root:

    python3 -m unittest discover -s tests -v
"""

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "core"
MOD_NAME = "osi_config_defaults_under_test"

GIGABYTE_FACTOR = 1000 * 1000 * 1000


def load_module():
    """Load config.py as written; it needs only yaml plus the stdlib."""
    for name in [n for n in sys.modules if n == MOD_NAME]:
        del sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        MOD_NAME, SRC / "config.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[MOD_NAME] = module
    spec.loader.exec_module(module)
    return module


def write_config_file(directory, text):
    path = Path(directory) / "config.yaml"
    path.write_text(text)
    return str(path)


VALID_CONFIG = """\
distribution_name: TestDistro
scripts:
  install: install.sh
"""


class ConfigDefaultsTest(unittest.TestCase):
    def test_instances_do_not_share_module_defaults(self):
        config_mod = load_module()
        first = config_mod.Config()
        first.set("distribution_name", "ChangedByFirst")

        self.assertEqual(config_mod.default_config["distribution_name"],
                         "Untitled")
        second = config_mod.Config()
        self.assertEqual(second.get("distribution_name"), "Untitled")

    def test_repeated_init_does_not_compound_min_size(self):
        config_mod = load_module()
        config = config_mod.Config()
        with tempfile.TemporaryDirectory() as tmp:
            config_path = write_config_file(tmp, VALID_CONFIG)
            config.init(config_path, False, True)
            first_size = config.get("disk")["min_size"]
            config.init(config_path, False, True)
            second_size = config.get("disk")["min_size"]

        self.assertEqual(first_size, 5 * GIGABYTE_FACTOR)
        self.assertEqual(second_size, 5 * GIGABYTE_FACTOR)

    def test_failed_load_restores_pristine_defaults(self):
        config_mod = load_module()
        config = config_mod.Config()
        config.set("distribution_name", "ChangedBeforeFailure")
        config.init("/nonexistent/config.yaml", False, True)

        self.assertEqual(config.get("distribution_name"), "Untitled")
        self.assertEqual(config_mod.default_config["distribution_name"],
                         "Untitled")


if __name__ == "__main__":
    unittest.main()
