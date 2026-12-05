"""Tests for src/core/translator.py.

Translator picks the gettext catalog for the language the user chose and
falls back to the English default when a catalog is missing. The module
imports the config singleton, so it is replaced with a recording stand-in; the
file under test is loaded as written, as part of a throwaway package that
provides `.config`. Catalogs are real .mo files written into a temporary
directory, so the gettext lookups themselves are not mocked.

Run from the repository root:

    python3 -m unittest discover -s tests -v
"""

import builtins
import gettext
import importlib.util
import struct
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "core"
PKG = "osi_translator_under_test"
CONFIG_LOCALEDIR = "/etc/os-installer/po/"


def write_mo(path, domain_messages):
    """Write a minimal GNU .mo catalog holding `domain_messages`."""
    ids = sorted(domain_messages)
    id_blob = b"\0".join(i.encode() for i in ids) + b"\0"
    str_blob = b"\0".join(domain_messages[i].encode() for i in ids) + b"\0"
    count = len(ids)
    id_table = 7 * 4
    str_table = id_table + count * 8
    id_data = str_table + count * 8
    str_data = id_data + len(id_blob)
    id_entries, str_entries = [], []
    offset = 0
    for i in ids:
        length = len(i.encode())
        id_entries.append((length, id_data + offset))
        offset += length + 1
    offset = 0
    for i in ids:
        length = len(domain_messages[i].encode())
        str_entries.append((length, str_data + offset))
        offset += length + 1
    header = struct.pack("<7I", 0x950412DE, 0, count, id_table, str_table, 0, 0)
    tables = b"".join(struct.pack("<II", *e) for e in id_entries + str_entries)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + tables + id_blob + str_blob)


class FakeConfig:
    """Records subscriptions so the test can fire them by hand."""

    def __init__(self):
        self.subscriptions = []

    def subscribe(self, var, callback, delayed=False):
        self.subscriptions.append((var, callback, delayed))


class Language:
    def __init__(self, code):
        self.code = code


def load_module():
    """Load translator.py into a fresh package with a stubbed `.config`."""
    for name in [n for n in sys.modules if n == PKG or n.startswith(PKG + ".")]:
        del sys.modules[name]

    pkg = types.ModuleType(PKG)
    pkg.__path__ = [str(SRC)]
    sys.modules[PKG] = pkg

    config_mod = types.ModuleType(f"{PKG}.config")
    config_mod.config = FakeConfig()
    sys.modules[f"{PKG}.config"] = config_mod

    spec = importlib.util.spec_from_file_location(
        f"{PKG}.translator", SRC / "translator.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod, config_mod.config


class TranslatorTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.localedir = self.root / "po"
        self.config_localedir = self.root / "config-po"

        # Translator.install() and bindtextdomain() change process-wide state.
        self._had_underscore = hasattr(builtins, "_")
        self._underscore = getattr(builtins, "_", None)
        self._domain = gettext._current_domain
        self._localedirs = dict(gettext._localedirs)
        self.addCleanup(self._restore_gettext)

        # The config catalog directory is hard coded to /etc; send it to a
        # temporary directory so a catalog can be present or absent.
        real_translation = gettext.translation

        def redirect(domain, localedir=None, *args, **kwargs):
            if localedir == CONFIG_LOCALEDIR:
                localedir = str(self.config_localedir)
            return real_translation(domain, localedir, *args, **kwargs)

        patcher = unittest.mock.patch.object(gettext, "translation", redirect)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.mod, self.config = load_module()
        self.addCleanup(self._unload)

    def _restore_gettext(self):
        gettext._current_domain = self._domain
        gettext._localedirs.clear()
        gettext._localedirs.update(self._localedirs)
        if self._had_underscore:
            builtins._ = self._underscore
        elif hasattr(builtins, "_"):
            del builtins._

    def _unload(self):
        for name in [n for n in sys.modules
                     if n == PKG or n.startswith(PKG + ".")]:
            del sys.modules[name]

    def add_catalog(self, code, messages, domain="os-installer", root=None):
        root = root or self.localedir
        write_mo(root / code / "LC_MESSAGES" / f"{domain}.mo", messages)

    def make(self):
        return self.mod.Translator(str(self.localedir))


class TestTranslatorSetup(TranslatorTestCase):
    def setUp(self):
        super().setUp()
        self.add_catalog("en_US", {"Hello": "Hello"})
        self.add_catalog("de", {"Hello": "Hallo", "Bye": "Tschuess"})

    def test_starts_in_english(self):
        t = self.make()
        self.assertEqual(t.default.gettext("Hello"), "Hello")

    def test_installs_default_translation_as_builtin_underscore(self):
        self.make()
        self.assertEqual(builtins._("Hello"), "Hello")

    def test_binds_both_text_domains_to_their_directories(self):
        self.make()
        self.assertEqual(gettext.bindtextdomain("os-installer"),
                         str(self.localedir))
        self.assertEqual(gettext.bindtextdomain("os-installer-config"),
                         CONFIG_LOCALEDIR)

    def test_subscribes_to_language_chosen_delayed(self):
        self.make()
        self.assertEqual(len(self.config.subscriptions), 1)
        var, _callback, delayed = self.config.subscriptions[0]
        self.assertEqual(var, "language_chosen")
        self.assertTrue(delayed)

    def test_language_chosen_switches_default_and_builtin(self):
        t = self.make()
        _var, callback, _delayed = self.config.subscriptions[0]
        callback(Language("de"))
        self.assertEqual(t.default.gettext("Hello"), "Hallo")
        self.assertEqual(builtins._("Hello"), "Hallo")

    def test_language_chosen_without_catalog_falls_back_to_current_default(self):
        t = self.make()
        _var, callback, _delayed = self.config.subscriptions[0]
        callback(Language("de"))
        callback(Language("xx"))
        # xx has no catalog, so the previous language stays in effect.
        self.assertEqual(t.default.gettext("Hello"), "Hallo")


class TestGetLanguage(TranslatorTestCase):
    def setUp(self):
        super().setUp()
        self.add_catalog("en_US", {"Hello": "Hello"})
        self.add_catalog("de", {"Hello": "Hallo"})
        self.t = self.make()

    def test_returns_catalog_for_known_code(self):
        self.assertEqual(self.t.get_language("de").gettext("Hello"), "Hallo")

    def test_known_code_is_cached_and_reused(self):
        first = self.t.get_language("de")
        self.assertIs(self.t.get_language("de"), first)
        self.assertIn("de", self.t.translation_cache)

    def test_cached_entry_survives_catalog_removal(self):
        first = self.t.get_language("de")
        (self.localedir / "de" / "LC_MESSAGES" / "os-installer.mo").unlink()
        self.assertIs(self.t.get_language("de"), first)

    def test_unknown_code_returns_default_and_is_not_cached(self):
        self.assertIs(self.t.get_language("xx"), self.t.default)
        self.assertNotIn("xx", self.t.translation_cache)

    def test_unknown_code_is_picked_up_once_catalog_appears(self):
        self.assertIs(self.t.get_language("fr"), self.t.default)
        self.add_catalog("fr", {"Hello": "Bonjour"})
        self.assertEqual(self.t.get_language("fr").gettext("Hello"), "Bonjour")

    def test_untranslated_message_returns_msgid(self):
        self.assertEqual(self.t.get_language("de").gettext("Missing"), "Missing")


class TestConfigCatalog(TranslatorTestCase):
    def setUp(self):
        super().setUp()
        self.add_catalog("en_US", {"Hello": "Hello"})
        self.add_catalog("de", {"Hello": "Hallo"})

    def test_missing_config_catalog_falls_back_to_default_language(self):
        t = self.make()
        self.assertIs(t.config, t.default)

    def test_config_catalog_used_when_present(self):
        self.add_catalog("en_US", {"Welcome": "Welcome!"},
                         domain="os-installer-config", root=self.config_localedir)
        t = self.make()
        self.assertIsNot(t.config, t.default)
        self.assertEqual(t.config.gettext("Welcome"), "Welcome!")

    def test_config_catalog_follows_language_change(self):
        self.add_catalog("en_US", {"Welcome": "Welcome!"},
                         domain="os-installer-config", root=self.config_localedir)
        self.add_catalog("de", {"Welcome": "Willkommen!"},
                         domain="os-installer-config", root=self.config_localedir)
        t = self.make()
        _var, callback, _delayed = self.config.subscriptions[0]
        callback(Language("de"))
        self.assertEqual(t.config.gettext("Welcome"), "Willkommen!")

    def test_config_catalog_reverts_to_default_when_language_has_none(self):
        self.add_catalog("en_US", {"Welcome": "Welcome!"},
                         domain="os-installer-config", root=self.config_localedir)
        t = self.make()
        _var, callback, _delayed = self.config.subscriptions[0]
        callback(Language("de"))
        self.assertIs(t.config, t.default)
        self.assertEqual(t.config.gettext("Welcome"), "Welcome")


class TestModuleHelpers(TranslatorTestCase):
    def setUp(self):
        super().setUp()
        self.add_catalog("en_US", {"Hello": "Hello"})
        self.add_catalog("de", {"Hello": "Hallo"})
        self.add_catalog("en_US", {"Welcome": "Welcome!"},
                         domain="os-installer-config", root=self.config_localedir)

    def test_translator_is_unset_until_initialized(self):
        self.assertIsNone(self.mod.translator)

    def test_initialize_translator_sets_module_singleton(self):
        self.mod.initialize_translator(str(self.localedir))
        self.assertIsInstance(self.mod.translator, self.mod.Translator)
        self.assertEqual(self.mod.translator.localedir, str(self.localedir))

    def test_config_gettext_uses_config_catalog(self):
        self.mod.initialize_translator(str(self.localedir))
        self.assertEqual(self.mod.config_gettext("Welcome"), "Welcome!")
        self.assertEqual(self.mod.config_gettext("Unlisted"), "Unlisted")

    def test_language_gettext_translates_for_given_language(self):
        self.mod.initialize_translator(str(self.localedir))
        self.assertEqual(self.mod.language_gettext("de", "Hello"), "Hallo")

    def test_language_gettext_unknown_language_uses_default(self):
        self.mod.initialize_translator(str(self.localedir))
        self.assertEqual(self.mod.language_gettext("xx", "Hello"), "Hello")


if __name__ == "__main__":
    unittest.main()
