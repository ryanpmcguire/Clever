from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path


class TemplateMembersStayInlineTests(unittest.TestCase):
    """A class template's member bodies are never relocated out of line, in
    any language mode (RBAHAL KeyValueStore relocated under c++23, 2026-11-07)."""

    def test_class_template_members_are_not_relocated(self) -> None:
        for std in ("gnu++17", "c++20", "c++23"):
            with self.subTest(std=std):
                result = subprocess.run(
                    [sys.executable, "-c", r"""
import sys, tempfile
from pathlib import Path
from source import transpile as tx

with tempfile.TemporaryDirectory() as directory:
    repo = Path(directory)
    xpp = repo / 'out'
    (repo / 'Store.xpp').write_text(
        'export module Store;\n'
        'export namespace Lib {\n'
        '    template<typename Backend>\n'
        '    struct Store {\n'
        '        enum class Result { Okay, Missing };\n'
        '        Result read(int key) { return key ? Result::Okay : Result::Missing; }\n'
        '        static Result write(int key) { return Result::Okay; }\n'
        '    };\n'
        '    struct Plain { int get() { return 1; } };\n'
        '}\n')
    mhpp = {'Store': tx.hpp_path(xpp, 'Store', 'Store')}
    hpp, cpp, _, decls = tx.transpile(str(repo / 'Store.xpp'), repo, xpp, mhpp,
                                      ['-x', 'c++', '-std=' + sys.argv[1]])
    text = cpp.read_text()
    assert 'Store::' not in text, text
    assert 'Plain::get' in text, text  # plain classes still relocate
    assert 'read' in decls['members'], decls
""", std],
                    cwd=Path(__file__).resolve().parents[1],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


class CacheKeyedOnCleverTests(unittest.TestCase):
    """A transpile cache written by a different Clever is not reused."""

    def test_cache_from_other_clever_drops_files(self) -> None:
        import json
        import tempfile
        from types import SimpleNamespace
        from source.xbuilder import XBuilder, clever_sha

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "xbuild-cache.json"
            fake = SimpleNamespace(_cache_path=path, cur={"files": {"a.xpp": {}}, "objs": {"a": {}}})
            XBuilder._save_cache(fake)
            self.assertEqual(XBuilder._load_cache(fake)["files"], {"a.xpp": {}})

            stale = json.loads(path.read_text())
            stale["clever"] = "0" * 16
            path.write_text(json.dumps(stale))
            loaded = XBuilder._load_cache(fake)
            self.assertEqual(loaded["files"], {})
            self.assertEqual(loaded["objs"], {"a": {}})

            del stale["clever"]  # caches from before the key existed
            path.write_text(json.dumps(stale))
            self.assertEqual(XBuilder._load_cache(fake)["files"], {})
            self.assertEqual(len(clever_sha()), 16)
