"""Tests for the examples and configuration files the gate counts.

None of these is run by any other test: the examples are meant for a person with
a terminal, `conf.py` is read by Sphinx, and `setup.py` by pip. They are still
code in the repository, so they are executed here with their hooks, their
command line and their packaging call replaced by stand-ins.
"""

import importlib.util
import io
import pathlib
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

from cffi_stub import install as _install_capi_stub

# This module reads conf.py, which imports the package, which imports the
# compiled bindings. The stand-in is installed here rather than relied on from
# whichever module the runner happened to import first: the suite passed only
# in the order discovery chose, and would fail the day it was run differently.
_install_capi_stub()

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent


def load(name, relative, module_name=None):
    """Load one file by path, the way its own program would be started."""
    path = REPO / relative
    spec = importlib.util.spec_from_file_location(module_name or name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Setup(unittest.TestCase):
    def test_the_packaging_call_names_the_cffi_builder(self):
        path = REPO / "python" / "setup.py"
        source = path.read_text()
        with mock.patch.dict(sys.modules, {"setuptools": mock.Mock()}) as modules:
            setup = modules["setuptools"].setup
            exec(compile(source, str(path), "exec"), {"__name__": "__main__"})
            setup.assert_called_once_with(cffi_modules=["src/deltachat/_build.py:ffibuilder"])

    def test_an_import_does_not_package_anything(self):
        path = REPO / "python" / "setup.py"
        source = path.read_text()
        with mock.patch.dict(sys.modules, {"setuptools": mock.Mock()}) as modules:
            setup = modules["setuptools"].setup
            exec(compile(source, str(path), "exec"), {"__name__": "python_setup"})
            setup.assert_not_called()


class Documentation(unittest.TestCase):
    def test_the_documentation_config_reads_the_package_version(self):
        module = load("doc_conf", "python/doc/conf.py")
        self.assertTrue(module.release)
        self.assertEqual(module.version, ".".join(module.release.split(".")[:2]))
        self.assertEqual(module.project, "Delta Chat")


    def test_the_sphinx_callbacks_are_wired(self):
        module = load("doc_conf", "python/doc/conf.py")
        app = mock.Mock()
        module.setup(app)
        app.connect.assert_called_once_with("autodoc-skip-member", module.skip)
        self.assertTrue(module.skip(app, "class", "name", object, True, mock.Mock()))


    def test_the_guard_runs_main(self):
        path = REPO / "python" / "examples" / "echo_and_quit.py"
        source = path.read_text()
        start = source.index('if __name__ == "__main__":')
        guard = "\n" * source[:start].count("\n") + source[start:]
        main = mock.Mock()
        exec(compile(guard, str(path), "exec"), {"__name__": "__main__", "main": main})
        main.assert_called_once_with()


class BenchSetup(unittest.TestCase):
    """The setup bench is a pytest module, so its cases are called directly."""

    def test_the_bench_asks_the_factory_for_accounts(self):
        module = load("bench_test_setup", "python/tests/bench_test_setup.py")
        factory = mock.Mock()
        module.TestEmpty().test_prepare_setup_measurings(factory)
        factory.get_online_accounts.assert_called_once_with(module.BENCH_NUM)
        factory.reset_mock()
        module.TestEmpty().test_setup_online_accounts(factory, 2)
        factory.get_online_accounts.assert_called_once_with(2)


class EchoAndQuit(unittest.TestCase):
    def setUp(self):
        self.module = load("echo_and_quit", "python/examples/echo_and_quit.py")
        self.plugin = self.module.EchoPlugin()

    def message(self, text, system=False):
        message = mock.Mock()
        message.text = text
        message.is_system_message.return_value = system
        message.get_sender_contact.return_value.addr = "someone@example.org"
        return message

    def test_quit_shuts_the_account_down(self):
        message = self.message("/quit")
        with redirect_stdout(io.StringIO()):
            self.plugin.ac_incoming_message(message)
        message.account.shutdown.assert_called_once_with()
        message.chat.send_text.assert_not_called()

    def test_a_plain_message_is_echoed_to_its_chat(self):
        message = self.message("hello")
        with redirect_stdout(io.StringIO()):
            self.plugin.ac_incoming_message(message)
        message.create_chat.assert_called_once_with()
        message.chat.send_text.assert_called_once_with("echoing from someone@example.org:\nhello")

    def test_a_system_message_says_so(self):
        message = self.message("member added", system=True)
        with redirect_stdout(io.StringIO()):
            self.plugin.ac_incoming_message(message)
        self.assertIn("echoing system message", message.chat.send_text.call_args[0][0])

    def test_a_delivered_message_is_reported(self):
        message = self.message("hello")
        out = io.StringIO()
        with redirect_stdout(out):
            self.plugin.ac_message_delivered(message)
        self.assertIn("ac_message_delivered", out.getvalue())

    def test_the_command_line_runs_the_plugin(self):
        with mock.patch.object(self.module, "run_cmdline") as run:
            self.module.main(["--help"])
        self.assertEqual(len(run.call_args.kwargs["account_plugins"]), 1)


if __name__ == "__main__":
    unittest.main()
