"""Tests for src/util/envvar_creator.py.

create_envs() builds the OSI_* environment that the install and configure
scripts receive, including the user's password and disk encryption PIN. The
module imports GLib and the config singleton, so both are replaced with small
stand-ins: the file under test is loaded as written, as part of a throwaway
package that provides `.config` and `.installation_step`.

Run from the repository root:

    python3 -m unittest discover -s tests -v
"""

import contextlib
import importlib.util
import io
import sys
import types
import unittest
import unicodedata
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "util"
PKG = "osi_envvar_under_test"


class FakeConfig:
    def __init__(self, values=None, test_mode=False):
        self.values = dict(values or {})
        self.test_mode = test_mode

    def has(self, var):
        return var in self.values

    def get(self, var):
        return self.values.get(var)

    def is_test(self):
        return self.test_mode


class Disk:
    def __init__(self, device_path):
        self.device_path = device_path


class Language:
    def __init__(self, locale):
        self.locale = locale


class Choice:
    """Stand-in for a choices-page entry: `options` and `state` or `keyword`."""

    def __init__(self, keyword=None, options=None, state=None):
        self.keyword = keyword
        self.options = options
        self.state = state


class State:
    def __init__(self, keyword):
        self.keyword = keyword


def fake_str_to_ascii(text):
    """Approximate GLib.str_to_ascii: transliterate, '?' for the rest."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c if ord(c) < 128 else "?" for c in decomposed
                   if not unicodedata.combining(c))


def load_module():
    """Load envvar_creator.py into a fresh package with stubbed siblings."""
    for name in [n for n in sys.modules if n == PKG or n.startswith(PKG + ".")]:
        del sys.modules[name]

    pkg = types.ModuleType(PKG)
    pkg.__path__ = [str(SRC)]
    sys.modules[PKG] = pkg

    config_mod = types.ModuleType(f"{PKG}.config")
    config_mod.config = FakeConfig()
    sys.modules[f"{PKG}.config"] = config_mod

    step_spec = importlib.util.spec_from_file_location(
        f"{PKG}.installation_step", SRC / "installation_step.py")
    step_mod = importlib.util.module_from_spec(step_spec)
    sys.modules[step_spec.name] = step_mod
    step_spec.loader.exec_module(step_mod)

    glib = types.SimpleNamespace(str_to_ascii=fake_str_to_ascii)
    gi_mod = types.ModuleType("gi")
    repo_mod = types.ModuleType("gi.repository")
    repo_mod.GLib = glib
    gi_mod.repository = repo_mod

    saved = {k: sys.modules.get(k) for k in ("gi", "gi.repository")}
    sys.modules["gi"] = gi_mod
    sys.modules["gi.repository"] = repo_mod
    try:
        spec = importlib.util.spec_from_file_location(
            f"{PKG}.envvar_creator", SRC / "envvar_creator.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    finally:
        for key, old in saved.items():
            if old is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = old
    return mod, config_mod, step_mod


class Base(unittest.TestCase):
    def setUp(self):
        self.mod, self.config_mod, self.steps = load_module()
        self.addCleanup(self._unload)

    def _unload(self):
        for name in [n for n in sys.modules if n == PKG or n.startswith(PKG + ".")]:
            del sys.modules[name]

    def use(self, values=None, test_mode=False):
        fake = FakeConfig(values, test_mode)
        # The module bound `config` at import time, so patch it there.
        self.mod.config = fake
        return fake


class Get(Base):
    def test_returns_plain_value(self):
        self.use({"timezone": "Europe/Berlin"})
        self.assertEqual(self.mod._get("timezone"), "Europe/Berlin")

    def test_bool_becomes_one_or_zero(self):
        self.use({"a": True, "b": False})
        self.assertEqual(self.mod._get("a"), 1)
        self.assertEqual(self.mod._get("b"), 0)
        self.assertIsInstance(self.mod._get("a"), int)
        self.assertNotIsInstance(self.mod._get("a"), bool)

    def test_tuple_uses_first_element(self):
        self.use({"keyboard_layout": ("us", "English (US)")})
        self.assertEqual(self.mod._get("keyboard_layout"), "us")

    def test_missing_variable_falls_back_to_empty_string_and_warns(self):
        self.use({})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.mod._get("nope"), "")
        self.assertIn("nope", out.getvalue())

    def test_missing_variable_in_test_mode_returns_config_value(self):
        self.use({}, test_mode=True)
        self.assertIsNone(self.mod._get("nope"))

    def test_falsy_values_are_not_treated_as_missing(self):
        self.use({"encryption_pin": ""})
        self.assertEqual(self.mod._get("encryption_pin"), "")


class DevicePathAndLocale(Base):
    def test_device_path_from_chosen_device(self):
        self.use({"chosen_device": Disk("/dev/nvme0n1")})
        self.assertEqual(self.mod._get_device_path(), "/dev/nvme0n1")

    def test_device_path_empty_without_chosen_device(self):
        self.use({})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.mod._get_device_path(), "")
        self.assertIn("No chosen disk", out.getvalue())

    def test_locale_comes_from_chosen_language(self):
        self.use({"language_chosen": Language("de_DE.UTF-8")})
        self.assertEqual(self.mod._get_locale(), "de_DE.UTF-8")


class Username(Base):
    def derive(self, name):
        self.use({"user_name": name})
        return self.mod._get_username()

    def test_explicit_username_wins_over_full_name(self):
        self.use({"user_username": "jdoe", "user_name": "Someone Else"})
        self.assertEqual(self.mod._get_username(), "jdoe")

    def test_derived_from_full_name_lowercased_without_spaces(self):
        self.assertEqual(self.derive("Jane Doe"), "janedoe")

    def test_keeps_digits_dash_and_underscore(self):
        self.assertEqual(self.derive("a1_b-c"), "a1_b-c")

    def test_strips_punctuation(self):
        self.assertEqual(self.derive("O'Brien, Jr."), "obrienjr")

    def test_leading_digits_and_separators_are_dropped(self):
        self.assertEqual(self.derive("42 _-john"), "john")

    def test_accents_are_transliterated(self):
        self.assertEqual(self.derive("Zoë Müller"), "zoemuller")

    def test_falls_back_to_user_when_no_letter_survives(self):
        self.assertEqual(self.derive("12345"), "user")
        self.assertEqual(self.derive("---"), "user")
        self.assertEqual(self.derive(""), "user")

    def test_non_latin_name_falls_back_to_user(self):
        self.assertEqual(self.derive("张伟"), "user")

    def test_result_follows_linux_username_rules(self):
        for name in ("Jane Doe", "9lives", "-x", "A.B.C", "_under", "ÄÖÜ ok"):
            result = self.derive(name)
            self.assertRegex(result, r"^[a-z][a-z0-9_-]*$", name)


class ParseChoices(Base):
    def test_option_choice_uses_selected_state_keyword(self):
        self.use({"software_choices": [
            Choice(options=["a", "b"], state=State("flatpak"))]})
        self.assertEqual(self.mod._parse_choices("software_choices"), "flatpak")

    def test_toggle_choice_uses_own_keyword_when_enabled(self):
        self.use({"feature_choices": [Choice(keyword="printing", state=True)]})
        self.assertEqual(self.mod._parse_choices("feature_choices"), "printing")

    def test_disabled_toggle_is_left_out(self):
        self.use({"feature_choices": [
            Choice(keyword="printing", state=False),
            Choice(keyword="bluetooth", state=True)]})
        self.assertEqual(self.mod._parse_choices("feature_choices"), "bluetooth")

    def test_keywords_are_space_separated_in_order(self):
        self.use({"software_choices": [
            Choice(keyword="one", state=True),
            Choice(options=["x"], state=State("two")),
            Choice(keyword="three", state=True)]})
        self.assertEqual(self.mod._parse_choices("software_choices"),
                         "one two three")

    def test_empty_list_gives_empty_string(self):
        self.use({"software_choices": []})
        self.assertEqual(self.mod._parse_choices("software_choices"), "")


class CreateEnvs(Base):
    INSTALL_KEYS = [
        "OSI_DESKTOP", "OSI_LOCALE", "OSI_KEYBOARD_LAYOUT", "OSI_DEVICE_PATH",
        "OSI_DEVICE_IS_PARTITION", "OSI_DEVICE_EFI_PARTITION",
        "OSI_USE_ENCRYPTION", "OSI_ENCRYPTION_PIN",
    ]
    CONFIGURE_KEYS = [
        "OSI_USER_NAME", "OSI_USER_USERNAME", "OSI_USER_AUTOLOGIN",
        "OSI_USER_PASSWORD", "OSI_FORMATS", "OSI_TIMEZONE",
        "OSI_ADDITIONAL_SOFTWARE", "OSI_ADDITIONAL_FEATURES",
    ]

    def setUp(self):
        super().setUp()
        self.use({
            "desktop_chosen": "gnome",
            "language_chosen": Language("fr_FR.UTF-8"),
            "keyboard_layout": ("fr", "French"),
            "chosen_device": Disk("/dev/sda"),
            "disk_is_partition": False,
            "disk_efi_partition": "/dev/sda1",
            "use_encryption": True,
            "encryption_pin": "1234",
            "user_name": "Jean Dupont",
            "user_autologin": True,
            "user_password": "s3cret pass=word",
            "formats": "fr_FR.UTF-8",
            "timezone": "Europe/Paris",
            "software_choices": [Choice(keyword="steam", state=True)],
            "feature_choices": [Choice(keyword="printing", state=False)],
        })

    def envs(self, step):
        return self.mod.create_envs(getattr(self.steps.InstallationStep, step))

    @staticmethod
    def as_dict(envs):
        return dict(e.split("=", 1) for e in envs if e is not None)

    def test_list_is_terminated_with_none(self):
        for step in ("none", "prepare", "install", "configure", "done"):
            self.assertIsNone(self.envs(step)[-1], step)

    def test_prepare_none_and_done_steps_export_nothing(self):
        for step in ("none", "prepare", "done"):
            self.assertEqual(self.envs(step), [None], step)

    def test_install_step_exports_only_install_variables(self):
        keys = [e.split("=", 1)[0] for e in self.envs("install")[:-1]]
        self.assertEqual(keys, self.INSTALL_KEYS)

    def test_configure_step_exports_install_then_configure_variables(self):
        keys = [e.split("=", 1)[0] for e in self.envs("configure")[:-1]]
        self.assertEqual(keys, self.INSTALL_KEYS + self.CONFIGURE_KEYS)

    def test_install_values(self):
        env = self.as_dict(self.envs("install"))
        self.assertEqual(env["OSI_DESKTOP"], "gnome")
        self.assertEqual(env["OSI_LOCALE"], "fr_FR.UTF-8")
        self.assertEqual(env["OSI_KEYBOARD_LAYOUT"], "fr")
        self.assertEqual(env["OSI_DEVICE_PATH"], "/dev/sda")
        self.assertEqual(env["OSI_DEVICE_IS_PARTITION"], "0")
        self.assertEqual(env["OSI_DEVICE_EFI_PARTITION"], "/dev/sda1")
        self.assertEqual(env["OSI_USE_ENCRYPTION"], "1")
        self.assertEqual(env["OSI_ENCRYPTION_PIN"], "1234")

    def test_configure_values(self):
        env = self.as_dict(self.envs("configure"))
        self.assertEqual(env["OSI_USER_NAME"], "Jean Dupont")
        self.assertEqual(env["OSI_USER_USERNAME"], "jeandupont")
        self.assertEqual(env["OSI_USER_AUTOLOGIN"], "1")
        self.assertEqual(env["OSI_FORMATS"], "fr_FR.UTF-8")
        self.assertEqual(env["OSI_TIMEZONE"], "Europe/Paris")
        self.assertEqual(env["OSI_ADDITIONAL_SOFTWARE"], "steam")
        self.assertEqual(env["OSI_ADDITIONAL_FEATURES"], "")

    def test_password_with_spaces_and_equals_survives_intact(self):
        env = self.as_dict(self.envs("configure"))
        self.assertEqual(env["OSI_USER_PASSWORD"], "s3cret pass=word")

    def test_install_step_does_not_leak_the_user_password(self):
        joined = "\n".join(e for e in self.envs("install") if e)
        self.assertNotIn("s3cret", joined)
        self.assertNotIn("OSI_USER_PASSWORD", joined)

    def test_every_entry_is_a_name_equals_value_string(self):
        for entry in self.envs("configure")[:-1]:
            self.assertRegex(entry, r"^OSI_[A-Z_]+=")

    def test_explicit_username_is_exported(self):
        self.mod.config.values["user_username"] = "jdupont"
        env = self.as_dict(self.envs("configure"))
        self.assertEqual(env["OSI_USER_USERNAME"], "jdupont")

    def test_missing_variable_is_exported_empty_not_dropped(self):
        del self.mod.config.values["timezone"]
        with contextlib.redirect_stdout(io.StringIO()):
            env = self.as_dict(self.envs("configure"))
        self.assertEqual(env["OSI_TIMEZONE"], "")


if __name__ == "__main__":
    unittest.main()
