"""Run Clever's own collision-qualify rewrite (transpile.qualify_text) on
plain.cpp with the map xbuilder._qualify_collisions builds for GratingProbe:
`Axis` is a collision (C3DL::Machine and Rev::Appearance both define it at
namespace scope), and GratingProbe imports C3DL.Machine.Axis, so
n2t = {"Axis": "C3DL::Machine"}. Writes plain.qualified.cpp for compiling.

Usage: python -I qualify_repro.py <Tools/Clever dir> <evidence dir>
"""
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from source.transpile import qualify_text  # noqa: E402

ev = Path(sys.argv[2])
text = (ev / "plain.cpp").read_text()
out = qualify_text(text, {"Axis": "C3DL::Machine"})
(ev / "plain.qualified.cpp").write_text(out)
for a, b in zip(text.splitlines(), out.splitlines()):
    if a != b:
        print(f"- {a.strip()}\n+ {b.strip()}")
