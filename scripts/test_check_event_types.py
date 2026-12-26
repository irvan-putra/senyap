"""Offline tests for scripts/check-event-types.py."""

import importlib.util
import pathlib
import tempfile
import unittest
from unittest import mock

SCRIPT = pathlib.Path(__file__).resolve().parent / "check-event-types.py"
spec = importlib.util.spec_from_file_location("check_event_types", SCRIPT)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

RUST_OK = """
pub enum EventType {
    Info,
    /// a comment
    #[serde(rename = "SmtpConnected")]
    SmtpConnected,
    IncomingMsg {
        chat_id: u32,
        msg_id: u32,
    },
    MsgsChanged,
}
"""

PYTHON_EVENTS = '''
class EventType(str, Enum):
    INFO = "Info"
    SMTP_CONNECTED = "SmtpConnected"
    INCOMING_MSG = "IncomingMsg"
    MSGS_CHANGED = "MsgsChanged"
'''

PYTHON_OK = PYTHON_EVENTS + '''

class SomethingElse(str, Enum):
    X = "x"
'''


class RustVariants(unittest.TestCase):
    def test_parses_variants(self):
        self.assertEqual(
            checker.rust_variants(RUST_OK),
            ["Info", "SmtpConnected", "IncomingMsg", "MsgsChanged"],
        )

    def test_unbalanced_braces_exit(self):
        with self.assertRaises(SystemExit):
            checker.rust_variants("pub enum EventType {\n Info,\n")

    def test_no_variants_exit(self):
        with self.assertRaises(SystemExit):
            checker.rust_variants("pub enum EventType {\n}\n")


class PythonValues(unittest.TestCase):
    def test_parses_values(self):
        self.assertEqual(
            checker.python_values(PYTHON_OK),
            [
                ("INFO", "Info"),
                ("SMTP_CONNECTED", "SmtpConnected"),
                ("INCOMING_MSG", "IncomingMsg"),
                ("MSGS_CHANGED", "MsgsChanged"),
            ],
        )

    def test_missing_enum_exit(self):
        with self.assertRaises(SystemExit):
            checker.python_values("class Other(str, Enum):\n    X = 'x'\n")


class Main(unittest.TestCase):
    def run_with(self, rust, python):
        with tempfile.TemporaryDirectory() as tmp:
            rust_path = pathlib.Path(tmp) / "events.rs"
            python_path = pathlib.Path(tmp) / "const.py"
            rust_path.write_text(rust)
            python_path.write_text(python)
            checker.REPO = pathlib.Path(tmp)
            checker.RUST_EVENTS = rust_path
            checker.PYTHON_CONST = python_path
            return checker.main()

    def test_matching_enums_pass(self):
        self.assertEqual(self.run_with(RUST_OK, PYTHON_OK), 0)

    def test_missing_client_event_fails(self):
        python = PYTHON_OK.replace('    MSGS_CHANGED = "MsgsChanged"\n', "")
        self.assertEqual(self.run_with(RUST_OK, python), 1)

    def test_stale_client_event_fails(self):
        python = PYTHON_EVENTS + '    OLD = "OldEvent"\n'
        self.assertEqual(self.run_with(RUST_OK, python), 1)

    def test_duplicate_client_event_fails(self):
        python = PYTHON_EVENTS + '    DUP = "Info"\n'
        self.assertEqual(self.run_with(RUST_OK, python), 1)

    def test_real_tree_matches(self):
        # The checked-in trees must agree, otherwise the gate is red.
        spec.loader.exec_module(checker)
        self.assertEqual(checker.main(), 0)


if __name__ == "__main__":
    unittest.main()


class EntryPointTest(unittest.TestCase):
    def test_the_script_exits_zero_on_the_repository(self):
        import importlib.util
        import pathlib

        path = pathlib.Path(__file__).resolve().parent / "check-event-types.py"
        spec = importlib.util.spec_from_file_location("__main__", path)
        module = importlib.util.module_from_spec(spec)
        with mock.patch("builtins.print"):
            with self.assertRaises(SystemExit) as caught:
                spec.loader.exec_module(module)
        self.assertEqual(caught.exception.code, 0)
