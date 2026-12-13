"""Regression tests: the config loader must not build Python objects from YAML.

yaml.Loader constructs arbitrary objects from !!python/ tags, so a config
file could run code during Config.init(). The loader must refuse such tags
and keep plain configs working.

Run from the repository root:

    python3 -m unittest discover -s tests -v
"""

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "core"
MOD_NAME = "osi_config_safe_loader_under_test"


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


class ConfigSafeLoaderTest(unittest.TestCase):
    def test_python_tag_in_config_is_not_executed(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "marker"
            config = Path(directory) / "config.yaml"
            config.write_text(
                "distribution_name: !!python/object/apply:os.system "
                f"['touch {marker}']\n")
            module.Config().init(str(config), False, True)
            self.assertFalse(marker.exists(),
                             "config load executed a !!python/ tag")

    def test_plain_config_still_loads(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yaml"
            config.write_text("distribution_name: TestDistro\n"
                              "scripts:\n  install: install.sh\n")
            (Path(directory) / "install.sh").write_text("#!/bin/sh\n")
            cfg = module.Config()
            cfg.init(str(config), False, True)
            self.assertEqual(cfg.variables["distribution_name"], "TestDistro")


if __name__ == "__main__":
    unittest.main()
