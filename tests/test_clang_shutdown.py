from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path


class ClangShutdownTests(unittest.TestCase):
    def test_parse_then_exit_releases_clang_before_module_teardown(self) -> None:
        result = subprocess.run(
            [sys.executable, "-c", r"""
import tempfile
from pathlib import Path
from source.comprehension import comprehend
import source.transpile

with tempfile.TemporaryDirectory() as directory:
    source = Path(directory) / 'example.xpp'
    source.write_text('export module Example;\nexport int answer() { return 42; }\n')
    result = comprehend(source, [], 'c++20', [])
    assert result.parse_errors == 0, result.parse_errors
"""],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Exception ignored", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
