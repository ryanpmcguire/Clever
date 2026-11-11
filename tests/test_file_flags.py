from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from source.builder import Builder
from source.manifest import load


class FileFlagsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        for rel in ("Signal/Hot.xpp", "Signal/Deep/Hotter.xpp", "Gui/Cold.xpp"):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text("")

    def tearDown(self) -> None:
        self.dir.cleanup()

    def manifest(self, flags: list[str]) -> dict:
        path = self.root / "clever.json"
        path.write_text(json.dumps({"targets": [{
            "name": "App", "kind": "exe", "compile_flags": ["-O0"],
            "sources": ["**/*.xpp"],
            "file_flags": [{"sources": ["Signal/**/*.xpp"], "compile_flags": flags}],
        }]}))
        return load(path)

    def flags_of(self, manifest: dict, rel: str) -> list[str]:
        b = Builder.__new__(Builder)
        b.repo, b.std = self.root, "c++23"
        return b._base_flags(manifest["targets"][0], rel)

    def test_matching_files_get_the_flags_after_the_target_flags(self) -> None:
        m = self.manifest(["-O2"])
        self.assertEqual(self.flags_of(m, "Signal/Hot.xpp")[-3:-1], ["-O0", "-O2"])
        self.assertIn("-O2", self.flags_of(m, "Signal/Deep/Hotter.xpp"))
        self.assertNotIn("-O2", self.flags_of(m, "Gui/Cold.xpp"))

    def test_only_optimisation_flags_are_allowed(self) -> None:
        for bad in ("-D_ITERATOR_DEBUG_LEVEL=0", "-Xclang", "--target=x86_64"):
            with self.assertRaises(RuntimeError):
                self.manifest([bad])


if __name__ == "__main__":
    unittest.main()
