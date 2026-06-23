#!/usr/bin/env python3
"""clever_install.py -- wire Clever into a project's VSCode setup.

Run it from wherever Clever lives inside (or beside) your project, e.g.

    python tools/clever/clever_install.py

What it does:
  1. Finds the project root by walking UP from this script for a `.vscode`
     folder (the marker of an opened VSCode project).
  2. Links the Clever VSCode extension into ~/.vscode/extensions/clever-vscode.
     This is the ONLY place VSCode discovers extensions -- a project's own
     `.vscode/` can hold settings/launch/tasks but cannot host an extension.
  3. Writes `clever.script` into the project's `.vscode/settings.json`, pointing
     the extension at *this* clever.py (path relative to the project root).

Afterwards, reload the VSCode window (Developer: Reload Window).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent      # the Clever repo root (next to clever.py)
CLEVER_PY = HERE / "clever.py"
EXT_SRC = HERE / "vscode-ext"
EXT_NAME = "clever-vscode"


def find_project_root(start: Path) -> Path | None:
    """Nearest ancestor ABOVE this script that contains a `.vscode` folder."""
    for d in start.parents:                 # parents only -> ignore Clever's own .vscode
        if (d / ".vscode").is_dir():
            return d
    return None


def link_extension() -> tuple[Path, str]:
    """Junction (or copy, as a fallback) vscode-ext into the user extensions dir."""
    dst = Path.home() / ".vscode" / "extensions" / EXT_NAME
    dst.parent.mkdir(parents=True, exist_ok=True)

    # Clear any prior install (symlink, junction, or copied folder).
    if dst.is_symlink():
        dst.unlink()
    elif dst.exists():
        try:
            os.rmdir(dst)                   # works for a junction or an empty dir
        except OSError:
            shutil.rmtree(dst, ignore_errors=True)

    linked = False
    if os.name == "nt":
        # Directory junction -- no admin/developer mode required.
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(EXT_SRC)],
                           capture_output=True, text=True)
        linked = r.returncode == 0
    else:
        try:
            os.symlink(EXT_SRC, dst, target_is_directory=True)
            linked = True
        except OSError:
            pass
    if not linked:
        shutil.copytree(EXT_SRC, dst)       # last resort: a plain copy
    return dst, ("junction/symlink" if linked else "copy")


def update_settings(project: Path) -> None:
    """Merge `clever.script` into the project's .vscode/settings.json."""
    vs = project / ".vscode"
    vs.mkdir(exist_ok=True)
    sp = vs / "settings.json"
    data: dict = {}
    if sp.exists():
        try:
            data = json.loads(sp.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print(f"  ! {sp} is not plain JSON (comments?); "
                  f'add "clever.script" manually')
            return
    rel = os.path.relpath(CLEVER_PY, project).replace("\\", "/")
    data["clever.script"] = rel
    sp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"  clever.script = {rel}   (in {sp})")


def main() -> int:
    if not EXT_SRC.is_dir() or not CLEVER_PY.is_file():
        print(f"error: run me from the Clever repo (expected {EXT_SRC} and {CLEVER_PY})")
        return 2
    project = find_project_root(HERE)
    if project is None:
        print(f"No .vscode folder found above {HERE}.")
        print("Open the project in VSCode once (so a .vscode folder exists), then re-run.")
        return 1

    print(f"Project root: {project}")
    dst, how = link_extension()
    print(f"  extension  -> {dst}  ({how})")
    update_settings(project)
    print("\nDone. Reload the VSCode window (Developer: Reload Window) to activate.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
