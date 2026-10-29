from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from source.reporter import BuildReporter, inspect_report
from source.timing import TimingHistory


class ReporterTests(unittest.TestCase):
    def test_timing_history_learns_per_phase_and_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            history = TimingHistory(root)
            history.record("build", "Src/Fast.cpp", 1.0)
            history.record("build", "Src/Slow.cpp", 9.0)
            history.record("build", "Src/Fast.cpp", 3.0)
            history.save()

            loaded = TimingHistory(root)
            self.assertAlmostEqual(loaded.estimate("build", "Src/Fast.cpp"), 1.6)
            self.assertAlmostEqual(loaded.estimate("build", "Src/Slow.cpp"), 9.0)
            self.assertEqual(loaded.data["entries"]["build:Src/Fast.cpp"]["samples"], 2)

    def test_progress_is_weighted_by_historical_seconds(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seed = TimingHistory(root)
            seed.record("build", "quick.cpp", 1.0)
            seed.record("build", "slow.cpp", 9.0)
            seed.save()
            output = io.StringIO()
            reporter = BuildReporter(root, "build", stream=output)
            reporter.start_work("build", ["quick.cpp", "slow.cpp"])
            reporter.work_done("build", "quick.cpp", 1.1)
            self.assertIn("10%  Build 1/2", output.getvalue())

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
