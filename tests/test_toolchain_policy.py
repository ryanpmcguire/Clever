from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from source.builder import Builder
from source.xbuilder import XBuilder


def manifest(compiler_overrides: dict | None = None) -> dict:
    compiler = {
        "cxx": "c++",
        "ar": "ar",
        "ranlib": "ranlib",
        "std": "c++17",
    }
    compiler.update(compiler_overrides or {})
    return {"compiler": compiler, "targets": []}


class ToolchainPolicyTests(unittest.TestCase):
    def test_existing_manifests_keep_windows_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = SimpleNamespace(root=root / ".clever", read=lambda *_: None)
            builder = Builder(manifest(), root, store, set())
            xbuilder = XBuilder(manifest(), root, store, {})

            self.assertEqual(builder.link_prelude, ["-nostartfiles", "-nostdlib"])
            self.assertIn("/MANIFEST:EMBED", builder.link_postlude)
            self.assertEqual(xbuilder.transpile_flags, ["-DNOMINMAX"])
            self.assertEqual(
                xbuilder.force_includes,
                ["winsock2.h", "windows.h", "commctrl.h"],
            )

    def test_cross_compiler_can_disable_windows_policy(self) -> None:
        overrides = {
            "transpile_flags": [],
            "force_includes": [],
            "link_prelude": [],
            "link_postlude": [],
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = SimpleNamespace(root=root / ".clever", read=lambda *_: None)
            builder = Builder(manifest(overrides), root, store, set())
            xbuilder = XBuilder(manifest(overrides), root, store, {})

            self.assertEqual(builder.link_prelude, [])
            self.assertEqual(builder.link_postlude, [])
            self.assertEqual(xbuilder.transpile_flags, [])
            self.assertEqual(xbuilder.force_includes, [])


if __name__ == "__main__":
    unittest.main()
