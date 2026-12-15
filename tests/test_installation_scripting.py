"""Tests for src/core/installation_scripting.py.

InstallationScripting drives the prepare / install / configure scripts: it
starts a script only once the UI says that step may run, never overlaps two
scripts, skips steps with no script configured, and sends the user to the
failed page when a script is missing, cannot be spawned or exits non-zero.
The module imports GLib, Gio, Vte, the config singleton and the terminal
provider, so those are replaced with small stand-ins. The file under test is
loaded as written, as part of a throwaway package.

Run from the repository root:

    python3 -m unittest discover -s tests -v
"""

import builtins
import contextlib
import importlib.util
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "src"
PKG = "osi_scripting_under_test"


class FakeConfig:
    def __init__(self, base_path, scripts):
        self.base_path = Path(base_path)
        self.scripts = scripts
        self.sets = []
        self.next_page_calls = []

    def get(self, var):
        if var == "scripts":
            return self.scripts
        raise KeyError(var)

    def set(self, var, value):
        self.sets.append((var, value))

    def set_next_page(self, arg):
        self.next_page_calls.append(arg)

    def values_for(self, var):
        return [v for k, v in self.sets if k == var]


class FakePty:
    def __init__(self, spawn_ok=True, pid=4242):
        self.spawn_ok = spawn_ok
        self.pid = pid
        self.spawned = []

    def spawn_async(self, cwd, argv, envs, flags, setup, data, timeout,
                    cancel, callback, user_data):
        self.spawned.append((cwd, argv, envs))
        self.callback = callback
        self.user_data = user_data

    def spawn_finish(self, task):
        return self.spawn_ok, self.pid


class FakeTerminalProvider:
    def __init__(self):
        self.ptys = []

    def set_pty(self, pty):
        self.ptys.append(pty)


class FakeGLib:
    class SpawnFlags:
        DEFAULT = 0

    def __init__(self):
        self.idle = []
        self.watches = []

    def idle_add(self, func, *args):
        self.idle.append((func, args))

    def child_watch_add(self, pid, func, data):
        self.watches.append((pid, func, data))


def load_module(config, envs_by_step):
    for name in [n for n in sys.modules if n == PKG or n.startswith(PKG + ".")]:
        del sys.modules[name]

    pkg = types.ModuleType(PKG)
    pkg.__path__ = [str(ROOT / "core")]
    sys.modules[PKG] = pkg

    config_mod = types.ModuleType(f"{PKG}.config")
    config_mod.config = config
    sys.modules[config_mod.__name__] = config_mod

    env_mod = types.ModuleType(f"{PKG}.envvar_creator")
    env_mod.create_envs = lambda step: envs_by_step(step)
    sys.modules[env_mod.__name__] = env_mod

    terminal = FakeTerminalProvider()
    term_mod = types.ModuleType(f"{PKG}.terminal_provider")
    term_mod.terminal_provider = terminal
    sys.modules[term_mod.__name__] = term_mod

    step_spec = importlib.util.spec_from_file_location(
        f"{PKG}.installation_step", ROOT / "util" / "installation_step.py")
    step_mod = importlib.util.module_from_spec(step_spec)
    sys.modules[step_spec.name] = step_mod
    step_spec.loader.exec_module(step_mod)

    glib = FakeGLib()
    pty_factory = {"override": None}

    def new_pty(flags, cancel):
        return pty_factory["override"] or FakePty()

    vte = types.SimpleNamespace(
        Pty=types.SimpleNamespace(new_sync=new_pty),
        PtyFlags=types.SimpleNamespace(NO_CTTY=0))
    gio = types.SimpleNamespace(Cancellable=lambda: object())

    gi_mod = types.ModuleType("gi")
    repo_mod = types.ModuleType("gi.repository")
    repo_mod.GLib, repo_mod.Gio, repo_mod.Vte = glib, gio, vte
    gi_mod.repository = repo_mod

    saved = {k: sys.modules.get(k) for k in ("gi", "gi.repository")}
    sys.modules["gi"] = gi_mod
    sys.modules["gi.repository"] = repo_mod
    try:
        spec = importlib.util.spec_from_file_location(
            f"{PKG}.installation_scripting", ROOT / "core" / "installation_scripting.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    finally:
        for key, old in saved.items():
            if old is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = old
    return mod, step_mod.InstallationStep, glib, terminal, pty_factory


class Base(unittest.TestCase):
    SCRIPTS = {"prepare": "prepare.sh", "install": "install.sh", "configure": "configure.sh"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self._unload)
        # gettext's _() is installed as a builtin by the application.
        had = hasattr(builtins, "_")
        old = getattr(builtins, "_", None)
        builtins._ = lambda s: s

        def restore():
            if had:
                builtins._ = old
            else:
                del builtins._
        self.addCleanup(restore)

    def _unload(self):
        for name in [n for n in sys.modules if n == PKG or n.startswith(PKG + ".")]:
            del sys.modules[name]

    def make(self, scripts=None, create=("prepare.sh", "install.sh", "configure.sh")):
        for name in create:
            (Path(self.tmp.name) / name).write_text("#!/bin/sh\n")
        self.config = FakeConfig(self.tmp.name, dict(self.SCRIPTS if scripts is None else scripts))
        (self.mod, self.Step, self.glib, self.terminal,
         self.pty_factory) = load_module(self.config, lambda step: [f"STEP={step.name}"])
        self.scripting = self.mod.installation_scripting
        return self.scripting

    def run_quiet(self, func, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            return func(*args)

    def finish_running(self, status=0):
        """Simulate the running script exiting with `status`."""
        pty = self.terminal.ptys[-1]
        self.run_quiet(self.scripting._on_child_exited, pty.pid, status, None)


class StartingSteps(Base):
    def test_nothing_runs_until_a_step_is_allowed(self):
        s = self.make()
        self.assertEqual(s.ready_step, self.Step.none)
        self.assertEqual(self.terminal.ptys, [])

    def test_allowing_prepare_starts_only_the_prepare_script(self):
        s = self.make()
        self.run_quiet(s.can_run_prepare)
        self.assertEqual(s.running_step, self.Step.prepare)
        pty = self.terminal.ptys[-1]
        cwd, argv, envs = pty.spawned[0]
        self.assertEqual(cwd, "/")
        self.assertEqual(argv, [f"./{Path(self.tmp.name) / 'prepare.sh'}"])
        self.assertEqual(envs, ["STEP=prepare"])

    def test_prepare_does_not_flag_installation_as_running(self):
        s = self.make()
        self.run_quiet(s.can_run_prepare)
        self.assertEqual(self.config.values_for("installation_running"), [])

    def test_install_step_flags_installation_as_running(self):
        s = self.make()
        self.run_quiet(s.can_run_prepare)
        self.run_quiet(s.can_run_install)
        self.finish_running()
        self.assertEqual(s.running_step, self.Step.install)
        self.assertEqual(self.config.values_for("installation_running"), [True])

    def test_ready_step_never_moves_backwards(self):
        s = self.make()
        self.run_quiet(s.can_run_install)
        self.run_quiet(s.can_run_prepare)
        self.assertEqual(s.ready_step, self.Step.install)

    def test_step_is_not_started_before_the_previous_one_is_allowed(self):
        s = self.make()
        self.run_quiet(s.can_run_prepare)
        self.finish_running()
        self.assertEqual(s.finished_step, self.Step.prepare)
        self.assertEqual(s.running_step, self.Step.none)
        self.assertEqual(len(self.terminal.ptys), 1)

    def test_no_second_script_starts_while_one_is_running(self):
        s = self.make()
        self.run_quiet(s.can_run_prepare)
        self.run_quiet(s.can_run_install)
        self.assertEqual(s.running_step, self.Step.prepare)
        self.assertEqual(len(self.terminal.ptys), 1)

    def test_installing_continues_after_prepare_exits_cleanly(self):
        s = self.make()
        self.run_quiet(s.can_run_install)
        self.finish_running()
        self.assertEqual(s.finished_step, self.Step.prepare)
        self.assertEqual(s.running_step, self.Step.install)
        self.assertEqual(len(self.terminal.ptys), 2)


class SkippedSteps(Base):
    def test_step_without_script_is_skipped(self):
        s = self.make(scripts={"prepare": "", "install": "install.sh", "configure": ""})
        self.run_quiet(s.can_run_install)
        self.assertEqual(s.finished_step, self.Step.prepare)
        self.assertEqual(s.running_step, self.Step.install)

    def test_all_steps_skipped_finishes_installation(self):
        s = self.make(scripts={"prepare": "", "install": "", "configure": ""})
        self.run_quiet(s.can_run_configure)
        self.assertEqual(s.finished_step, self.Step.configure)
        self.assertEqual(self.terminal.ptys, [])
        self.assertEqual(self.config.values_for("installation_running"), [True, True, False])
        self.assertEqual(self.config.values_for("send_notification"), ["Finished Installation"])
        func, args = self.glib.idle[-1]
        self.assertEqual(func, self.config.set_next_page)
        self.assertEqual(args, (None,))


class Failures(Base):
    def test_missing_script_fails_installation(self):
        s = self.make(create=())
        self.run_quiet(s.can_run_prepare)
        self.assertEqual(s.running_step, self.Step.none)
        errors = self.config.values_for("logged-error")
        self.assertIn(f'Could not find configured script "{Path(self.tmp.name) / "prepare.sh"}"',
                      errors)
        self.assertEqual(errors[-1], "Stopping installation")
        self.assertEqual(self.glib.idle[-1][0], s._fail_installation)

    def test_fail_installation_shows_failed_page(self):
        s = self.make()
        s._fail_installation(None)
        self.assertEqual(self.config.values_for("installation_running"), [False])
        self.assertEqual(self.config.values_for("displayed-page"), ["failed"])
        self.assertEqual(self.config.values_for("send_notification"), ["Installation Failed"])

    def test_spawn_failure_fails_installation(self):
        s = self.make()
        self.pty_factory["override"] = FakePty(spawn_ok=False)
        self.run_quiet(s.can_run_prepare)
        pty = self.terminal.ptys[-1]
        s._on_child_spawned(pty, object(), None)
        self.assertEqual(self.glib.watches, [])
        self.assertEqual(self.config.values_for("logged-error"),
                         [f"Error starting {self.Step.prepare}"])
        self.assertEqual(self.glib.idle[-1][0], s._fail_installation)

    def test_successful_spawn_watches_the_child(self):
        s = self.make()
        self.run_quiet(s.can_run_prepare)
        pty = self.terminal.ptys[-1]
        s._on_child_spawned(pty, object(), None)
        self.assertEqual(self.glib.watches, [(pty.pid, s._on_child_exited, None)])

    def test_non_zero_exit_fails_and_does_not_start_next_step(self):
        s = self.make()
        self.run_quiet(s.can_run_install)
        self.finish_running(status=1)
        self.assertEqual(s.finished_step, self.Step.prepare)
        self.assertEqual(s.running_step, self.Step.none)
        self.assertEqual(len(self.terminal.ptys), 1)
        self.assertIn('Failure during step "prepare"', self.config.values_for("logged-error"))
        self.assertEqual(self.glib.idle[-1][0], s._fail_installation)

    def test_failure_does_not_leave_the_lock_held(self):
        s = self.make()
        self.run_quiet(s.can_run_prepare)
        self.finish_running(status=3)
        self.assertFalse(s.lock.locked())


class FullRun(Base):
    def test_all_three_steps_run_in_order_then_advance_the_ui(self):
        s = self.make()
        self.run_quiet(s.can_run_configure)
        order = []
        for _ in range(3):
            order.append(s.running_step)
            self.finish_running()
        self.assertEqual(order, [self.Step.prepare, self.Step.install, self.Step.configure])
        self.assertEqual(s.finished_step, self.Step.configure)
        self.assertEqual(self.config.values_for("installation_running"), [True, True, False])
        self.assertEqual(self.config.values_for("send_notification"), ["Finished Installation"])
        self.assertEqual([p.spawned[0][2] for p in self.terminal.ptys],
                         [["STEP=prepare"], ["STEP=install"], ["STEP=configure"]])
        self.assertEqual(self.glib.idle[-1][0], self.config.set_next_page)

    def test_each_run_gets_a_fresh_pty(self):
        s = self.make()
        self.run_quiet(s.can_run_configure)
        for _ in range(3):
            self.finish_running()
        self.assertEqual(len({id(p) for p in self.terminal.ptys}), len(self.terminal.ptys))


if __name__ == "__main__":
    unittest.main()
