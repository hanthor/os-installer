"""Tests for src/core/state_machine.py: which installer pages are offered for a
given configuration, the page-name aliases, and the page transitions that
start the prepare, install and configure scripts.

state_machine.py imports `config` and `installation_scripting`, the latter of
which needs GTK/Vte. Both are replaced by stand-ins registered under a fake
package, and the module is loaded from its file once per test: it builds a
module-level StateMachine at import time, so a fresh load gives every test a
fresh machine.

Run from the repository root:

    python3 -m unittest discover -s tests -v
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path

STATE_MACHINE_PY = (
    Path(__file__).resolve().parent.parent / "src" / "core" / "state_machine.py"
)
PACKAGE = "os_installer_core_under_test"


class FakeConfig:
    """Dict-backed stand-in for core.config.Config (get/set only)."""

    def __init__(self, values):
        self.values = dict(values)
        self.sets = []

    def get(self, name):
        return self.values[name]

    def set(self, name, value):
        self.sets.append((name, value))
        self.values[name] = value


class FakeScripting:
    """Records which installation steps the state machine released."""

    def __init__(self):
        self.calls = []

    def can_run_prepare(self):
        self.calls.append("prepare")

    def can_run_install(self):
        self.calls.append("install")

    def can_run_configure(self):
        self.calls.append("configure")


class FakeFuture:
    """Stands in for the async language-detection result with .result()."""

    def __init__(self, value):
        self._value = value

    def result(self):
        return self._value


def default_values(**overrides):
    """A configuration in which every optional page is offered."""
    values = {
        "internet": {"connection_required": True},
        "language_use_fixed": False,
        "welcome_page": {"usage": True},
        "disk_encryption": {"offered": True, "forced": False, "generated": False},
        "desktop": ["gnome"],
        "scripts": {"install": "scripts/install.sh"},
        "skip_user": False,
        "skip_region": False,
        "additional_software": ["thing"],
        "additional_features": ["thing"],
    }
    values.update(overrides)
    return values


ALL_PAGES = [
    "language", "welcome", "keyboard-overview", "internet", "disk", "encrypt",
    "desktop", "confirm", "user", "region", "software", "feature", "summary",
    "install", "done", "restart",
]


class StateMachineTestCase(unittest.TestCase):
    def load(self, **overrides):
        """Load state_machine.py against fakes; return (module, config, scripting)."""
        config = FakeConfig(default_values(**overrides))
        scripting = FakeScripting()

        package = types.ModuleType(PACKAGE)
        package.__path__ = []
        config_mod = types.ModuleType(f"{PACKAGE}.config")
        config_mod.config = config
        scripting_mod = types.ModuleType(f"{PACKAGE}.installation_scripting")
        scripting_mod.installation_scripting = scripting
        injected = {
            PACKAGE: package,
            f"{PACKAGE}.config": config_mod,
            f"{PACKAGE}.installation_scripting": scripting_mod,
        }
        sys.modules.update(injected)
        self.addCleanup(self._unload, [*injected, f"{PACKAGE}.state_machine"])

        spec = importlib.util.spec_from_file_location(
            f"{PACKAGE}.state_machine", STATE_MACHINE_PY
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module, config, scripting

    @staticmethod
    def _unload(names):
        for name in names:
            sys.modules.pop(name, None)

    def machine(self, **overrides):
        module, config, scripting = self.load(**overrides)
        return module.state_machine, config, scripting


class InitTest(StateMachineTestCase):
    def test_connection_required_does_not_release_prepare(self):
        _, _, scripting = self.machine()
        self.assertEqual(scripting.calls, [])

    def test_offline_install_releases_prepare_at_startup(self):
        _, _, scripting = self.machine(internet={"connection_required": False})
        self.assertEqual(scripting.calls, ["prepare"])


class AvailablePagesTest(StateMachineTestCase):
    def test_every_page_offered_in_fixed_order(self):
        machine, _, _ = self.machine()
        self.assertEqual(machine.get_available_pages(), ALL_PAGES)

    def test_welcome_page_dropped_when_unused(self):
        machine, _, _ = self.machine(welcome_page={"usage": False})
        self.assertNotIn("welcome", machine.get_available_pages())

    def test_internet_page_dropped_when_connection_not_required(self):
        machine, _, _ = self.machine(internet={"connection_required": False})
        self.assertNotIn("internet", machine.get_available_pages())

    def test_desktop_page_dropped_without_desktops(self):
        machine, _, _ = self.machine(desktop=[])
        self.assertNotIn("desktop", machine.get_available_pages())

    def test_confirm_page_dropped_without_install_script(self):
        machine, _, _ = self.machine(scripts={"install": ""})
        self.assertNotIn("confirm", machine.get_available_pages())

    def test_user_region_software_feature_pages_follow_their_settings(self):
        machine, _, _ = self.machine(
            skip_user=True,
            skip_region=True,
            additional_software=[],
            additional_features=[],
        )
        pages = machine.get_available_pages()
        for page in ("user", "region", "software", "feature"):
            self.assertNotIn(page, pages)

    def test_pages_without_a_condition_are_always_offered(self):
        machine, _, _ = self.machine(
            welcome_page={"usage": False}, desktop=[], skip_user=True
        )
        pages = machine.get_available_pages()
        for page in ("keyboard-overview", "disk", "summary", "install", "done", "restart"):
            self.assertIn(page, pages)

    def test_result_is_computed_once(self):
        machine, config, _ = self.machine()
        first = machine.get_available_pages()
        config.values["skip_user"] = True
        self.assertIs(machine.get_available_pages(), first)
        self.assertIn("user", machine.get_available_pages())


class LanguageSelectionTest(StateMachineTestCase):
    def test_fixed_language_hides_the_language_page(self):
        machine, _, _ = self.machine(language_use_fixed=True)
        self.assertNotIn("language", machine.get_available_pages())

    def test_pending_language_result_is_resolved_and_stored(self):
        machine, config, _ = self.machine(language_use_fixed=FakeFuture(True))
        self.assertNotIn("language", machine.get_available_pages())
        self.assertEqual(config.sets, [("language_use_fixed", True)])

    def test_pending_language_result_false_keeps_the_page(self):
        machine, config, _ = self.machine(language_use_fixed=FakeFuture(False))
        self.assertIn("language", machine.get_available_pages())
        self.assertEqual(config.sets, [("language_use_fixed", False)])


class EncryptionTest(StateMachineTestCase):
    def encryption(self, **settings):
        return {"offered": True, "forced": False, "generated": False, **settings}

    def test_not_offered_hides_page_and_leaves_setting_alone(self):
        machine, config, _ = self.machine(
            disk_encryption=self.encryption(offered=False, forced=True, generated=True)
        )
        self.assertNotIn("encrypt", machine.get_available_pages())
        self.assertEqual(config.sets, [])

    def test_forced_with_generated_key_enables_encryption_without_a_page(self):
        machine, config, _ = self.machine(
            disk_encryption=self.encryption(forced=True, generated=True)
        )
        self.assertNotIn("encrypt", machine.get_available_pages())
        self.assertEqual(config.sets, [("use_encryption", True)])

    def test_forced_without_generated_key_still_asks_for_a_passphrase(self):
        machine, config, _ = self.machine(
            disk_encryption=self.encryption(forced=True, generated=False)
        )
        self.assertIn("encrypt", machine.get_available_pages())
        self.assertEqual(config.sets, [])

    def test_optional_encryption_is_offered(self):
        machine, config, _ = self.machine()
        self.assertIn("encrypt", machine.get_available_pages())
        self.assertEqual(config.sets, [])


class IsPageAvailableTest(StateMachineTestCase):
    def test_listed_page_is_available(self):
        machine, _, _ = self.machine()
        self.assertTrue(machine.is_page_available("disk"))

    def test_unlisted_page_is_unavailable(self):
        machine, _, _ = self.machine(desktop=[])
        self.assertFalse(machine.is_page_available("desktop"))

    def test_unknown_page_is_unavailable(self):
        machine, _, _ = self.machine()
        self.assertFalse(machine.is_page_available("no-such-page"))

    def test_format_and_timezone_follow_the_region_page(self):
        machine, _, _ = self.machine()
        self.assertTrue(machine.is_page_available("format"))
        self.assertTrue(machine.is_page_available("timezone"))

    def test_format_and_timezone_vanish_with_the_region_page(self):
        machine, _, _ = self.machine(skip_region=True)
        self.assertFalse(machine.is_page_available("region"))
        self.assertFalse(machine.is_page_available("format"))
        self.assertFalse(machine.is_page_available("timezone"))


class TransitionTest(StateMachineTestCase):
    def test_leaving_the_language_page_asks_for_retranslation(self):
        machine, _, _ = self.machine()
        self.assertEqual(machine.transition("language", "welcome"), "retranslate")

    def test_retranslation_is_reported_even_without_forward_progress(self):
        machine, _, _ = self.machine()
        machine.transition("welcome", "internet")
        self.assertEqual(machine.transition("language", "welcome"), "retranslate")

    def test_ordinary_forward_move_returns_nothing(self):
        machine, _, scripting = self.machine()
        self.assertIsNone(machine.transition("welcome", "keyboard-overview"))
        self.assertEqual(scripting.calls, [])

    def test_reaching_disk_releases_prepare_once(self):
        machine, _, scripting = self.machine()
        self.assertIsNone(machine.transition("internet", "disk"))
        self.assertEqual(scripting.calls, ["prepare"])

    def test_going_back_and_forth_does_not_rerelease_steps(self):
        machine, _, scripting = self.machine()
        machine.transition("internet", "disk")
        machine.transition("disk", "internet")
        machine.transition("internet", "disk")
        self.assertEqual(scripting.calls, ["prepare"])

    def test_reaching_install_releases_configure_and_blocks_return(self):
        machine, _, scripting = self.machine()
        machine.get_available_pages()
        result = machine.transition("summary", "install")
        self.assertEqual(result, "no_return")
        self.assertIn("configure", scripting.calls)

    def test_reaching_summary_blocks_return(self):
        machine, _, scripting = self.machine()
        self.assertEqual(machine.transition("feature", "summary"), "no_return")
        self.assertNotIn("configure", scripting.calls)

    def test_reaching_done_or_restart_blocks_return(self):
        for page in ("done", "restart"):
            with self.subTest(page=page):
                machine, _, _ = self.machine()
                self.assertEqual(machine.transition("install", page), "no_return")

    def test_confirm_to_user_releases_install_and_drops_earlier_pages(self):
        machine, _, scripting = self.machine()
        machine.get_available_pages()
        machine.transition("desktop", "confirm")
        result = machine.transition("confirm", "user")
        self.assertEqual(result, "no_return")
        self.assertEqual(scripting.calls, ["prepare", "install"])
        self.assertEqual(machine.get_available_pages()[0], "confirm")
        self.assertFalse(machine.is_page_available("language"))
        self.assertFalse(machine.is_page_available("disk"))
        self.assertTrue(machine.is_page_available("user"))

    def test_user_reached_from_another_page_does_not_release_install(self):
        machine, _, scripting = self.machine()
        machine.get_available_pages()
        machine.transition("welcome", "user")
        self.assertNotIn("install", scripting.calls)
        self.assertEqual(machine.get_available_pages(), ALL_PAGES)

    def test_jump_releases_every_step_passed_on_the_way(self):
        machine, _, scripting = self.machine()
        machine.get_available_pages()
        result = machine.transition("welcome", "install")
        self.assertEqual(result, "no_return")
        self.assertEqual(scripting.calls, ["prepare", "configure"])


if __name__ == "__main__":
    unittest.main()
