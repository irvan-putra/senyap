"""Runs every test module as a script, the way its own guard allows.

Each test file ends with `if __name__ == "__main__": unittest.main()`, which
discovery never takes, so the line and its branch would count as a gap in the
gate. Rather than delete the guard from every file, this runs each module the
way a person would: as `__main__`, with `unittest.main` replaced so the tests
are not executed twice.
"""

import importlib.util
import pathlib
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent


class TestModulesAsScripts(unittest.TestCase):
    def test_every_test_module_runs_as_a_script(self):
        modules = sorted(HERE.glob("test_*.py"))
        self.assertGreater(len(modules), 20)
        for path in modules:
            with self.subTest(module=path.name):
                spec = importlib.util.spec_from_file_location("__main__", path)
                module = importlib.util.module_from_spec(spec)
                source = path.read_text()
                with mock.patch.object(unittest, "main") as main:
                    spec.loader.exec_module(module)
                if "unittest.main()" in source:
                    main.assert_called_once_with()
                else:
                    main.assert_not_called()


if __name__ == "__main__":
    unittest.main()
