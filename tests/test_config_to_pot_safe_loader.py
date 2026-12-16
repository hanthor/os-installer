"""Regression test: the .pot helper must not build Python objects from YAML.

example_config/po/config_to_pot.py parses a config file to extract
translatable strings. It used yaml.Loader, which runs !!python/ tags, so a
crafted config could execute code while translations were being generated.
The helper only needs plain data and must use the safe loader.

Run from the repository root:

    python3 -m unittest discover -s tests -v
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = (Path(__file__).resolve().parent.parent
          / "example_config" / "po" / "config_to_pot.py")


class ConfigToPotSafeLoaderTest(unittest.TestCase):
    def test_python_tag_in_config_is_not_executed(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "marker"
            config = Path(directory) / "config.yaml"
            config.write_text(
                "welcome_page: !!python/object/apply:os.system "
                f"['touch {marker}']\n")
            subprocess.run([sys.executable, str(SCRIPT), str(config)],
                           capture_output=True, check=False)
            self.assertFalse(marker.exists(),
                             "config_to_pot.py executed a !!python/ tag")

    def test_plain_config_still_produces_pot(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yaml"
            config.write_text(
                "welcome_page:\n  text: Hello there\n")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(config)],
                capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            pot = (Path(directory) / "po" / "config.pot").read_text()
            self.assertIn('msgid "Hello there"', pot)


if __name__ == "__main__":
    unittest.main()
