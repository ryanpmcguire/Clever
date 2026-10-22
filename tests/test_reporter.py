from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from source.reporter import BuildReporter, inspect_report


class ReporterTests(unittest.TestCase):
    def test_parses_windows_compiler_diagnostics(self) -> None:
        diagnostics = BuildReporter.diagnostics(
            "C:/work/Projector/main.cpp:17:4: error: expected expression\n"
            "C:/work/Projector/main.cpp:18:2: warning: unused value\n")
        self.assertEqual([item["severity"] for item in diagnostics], ["error", "warning"])
        self.assertEqual(diagnostics[0]["line"], 17)
        self.assertEqual(diagnostics[1]["message"], "unused value")

    def test_inspect_groups_saved_failure_without_replaying_raw_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reporter = BuildReporter(root, "transpile", stream=io.StringIO())
            reporter.failure("compile", "Src/Main.xpp",
                             "Src/Main.xpp:7:9: error: unknown name\nclang command details")
            reporter.finish(False)
            output = io.StringIO()
            with redirect_stdout(output):
                inspect_report(root, file_filter="Main.xpp")
            rendered = output.getvalue()
            self.assertIn("COMPILE  Src/Main.xpp", rendered)
            self.assertIn("Src/Main.xpp:7:9  error: unknown name", rendered)
            self.assertNotIn("clang command details", rendered)


if __name__ == "__main__":
    unittest.main()
