from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path


class CollisionMemberTests(unittest.TestCase):
    """A bare call to a class's own member is never qualified to an imported
    namespace's free function of the same name (agent_bug_reports/
    collision-qualify-overrides-class-member.md)."""

    def test_class_member_is_not_qualified_to_imported_namespace(self) -> None:
        result = subprocess.run(
            [sys.executable, "-c", r"""
import tempfile
from pathlib import Path
from types import SimpleNamespace
from source import transpile as tx
from source.xbuilder import XBuilder

with tempfile.TemporaryDirectory() as directory:
    repo = Path(directory)
    xpp = repo / 'out'
    (repo / 'Legacy.xpp').write_text(
        'export module Legacy;\n'
        'export struct Legacy {\n'
        '    static bool enableModule(int a, int b) { return a < b; }\n'
        '    static bool run() { return enableModule(1, 2); }\n'
        '};\n'
        'export namespace Free { inline bool enableModule(int a) { return a > 0; } }\n'
        'export inline bool use() { return enableModule(3, 4); }\n')
    mhpp = {'Legacy': tx.hpp_path(xpp, 'Legacy', 'Legacy')}
    hpp, cpp, _, decls = tx.transpile(str(repo / 'Legacy.xpp'), repo, xpp, mhpp, ['-x', 'c++', '-std=c++20'])
    assert 'enableModule' in decls['members'], decls
    assert ['Free', 'enableModule'] in decls['symbols'], decls

    # An imported module defines enableModule in two namespaces (a collision);
    # Legacy imports it. Only the member name protects Legacy's bare calls.
    before = {p: p.read_text() for p in (hpp, cpp)}
    fake = SimpleNamespace(
        cur={'files': {
            'Legacy.xpp': {'symbols': [], 'members': decls['members']},
            'Ddr3.xpp': {'symbols': [['BeagleBone::Ddr3Detail', 'enableModule']]},
            'Other.xpp': {'symbols': [['Other', 'enableModule']]},
        }},
        provides={'Legacy.xpp': 'Legacy', 'Ddr3.xpp': 'Ddr3', 'Other.xpp': 'Other'},
        requires={'Legacy.xpp': ['Ddr3']},
        cpp_of={'Legacy.xpp': cpp}, module_exts=('.xpp',),
        _sha=lambda p: '', _sha_cache={}, reporter=object())
    XBuilder._qualify_collisions(fake, ['Legacy.xpp'])
    for p, text in before.items():
        assert p.read_text() == text, p.read_text()
        assert 'Ddr3Detail' not in p.read_text()

    # Control: without the member, the same setup does qualify (the
    # collision rewrite itself still works).
    fake.cur['files']['Legacy.xpp']['members'] = []
    XBuilder._qualify_collisions(fake, ['Legacy.xpp'])
    assert 'BeagleBone::Ddr3Detail::enableModule' in (hpp.read_text() + cpp.read_text())
"""],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
