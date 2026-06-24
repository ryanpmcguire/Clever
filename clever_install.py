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


def find_code() -> str | None:
    """Locate the VSCode `code` CLI (the supported way to install an extension)."""
    c = shutil.which("code") or shutil.which("code.cmd")
    if c:
        return c
    # Common Windows install location, in case it isn't on PATH.
    guess = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Microsoft VS Code" / "bin" / "code.cmd"
    return str(guess) if guess.exists() else None


def build_vsix(ext_dir: Path, out_path: Path) -> Path:
    """Package the extension as a .vsix -- which is just a zip with a VSIX
    manifest + content-types map. This is what `vsce` produces; we do the minimal
    version by hand so no npm/vsce is required."""
    import zipfile
    pkg = json.loads((ext_dir / "package.json").read_text(encoding="utf-8"))
    name, pub, ver = pkg["name"], pkg["publisher"], pkg["version"]
    disp = pkg.get("displayName", name)
    desc = pkg.get("description", "")
    vsixmanifest = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<PackageManifest Version="2.0.0" '
        'xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">\n'
        '  <Metadata>\n'
        f'    <Identity Language="en-US" Id="{name}" Version="{ver}" Publisher="{pub}"/>\n'
        f'    <DisplayName>{disp}</DisplayName>\n'
        f'    <Description xml:space="preserve">{desc}</Description>\n'
        '    <Tags/>\n'
        '    <Categories>Other</Categories>\n'
        '    <GalleryFlags>Public</GalleryFlags>\n'
        '  </Metadata>\n'
        '  <Installation>\n'
        '    <InstallationTarget Id="Microsoft.VisualStudio.Code"/>\n'
        '  </Installation>\n'
        '  <Dependencies/>\n'
        '  <Assets>\n'
        '    <Asset Type="Microsoft.VisualStudio.Code.Manifest" '
        'Path="extension/package.json" Addressable="true"/>\n'
        '  </Assets>\n'
        '</PackageManifest>\n'
    )
    content_types = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="json" ContentType="application/json"/>\n'
        '  <Default Extension="js" ContentType="application/javascript"/>\n'
        '  <Default Extension="vsixmanifest" ContentType="text/xml"/>\n'
        '  <Default Extension="md" ContentType="text/markdown"/>\n'
        '</Types>\n'
    )
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("extension.vsixmanifest", vsixmanifest)
        z.writestr("[Content_Types].xml", content_types)
        for f in sorted(ext_dir.iterdir()):
            if f.is_file():
                z.write(f, f"extension/{f.name}")
    return out_path


def install_via_code(code: str) -> bool:
    """Build a .vsix and install it with `code --install-extension --force`.
    This registers the extension in VSCode's index so it actually loads."""
    # Remove any stale folder/junction from the old (broken) install method.
    old = Path.home() / ".vscode" / "extensions" / EXT_NAME
    if old.is_symlink():
        old.unlink()
    elif old.exists():
        try:
            os.rmdir(old)
        except OSError:
            shutil.rmtree(old, ignore_errors=True)

    vsix = build_vsix(EXT_SRC, HERE / "clever-vscode.vsix")
    cmd = [code, "--install-extension", str(vsix), "--force"]
    if os.name == "nt":                         # `code` is a .cmd shim -> run via cmd
        cmd = [os.environ.get("COMSPEC", "cmd"), "/c", *cmd]
    r = subprocess.run(cmd, capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    if out:
        print("  " + out.replace("\n", "\n  "))
    return r.returncode == 0


def link_extension() -> tuple[Path, str]:
    """Junction (or copy, as a fallback) vscode-ext into the user extensions dir.
    NOTE: modern VSCode often will NOT load a folder/junction dropped here -- it
    manages extensions via an index. Prefer `install_via_code`; this is only a
    last resort when the `code` CLI is unavailable."""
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
    """Merge Clever settings into the project's .vscode/settings.json."""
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
    assoc = data.setdefault("files.associations", {})
    if isinstance(assoc, dict):
        assoc.setdefault("*.xpp", "cpp")
    sp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"  clever.script = {rel}   (in {sp})")


# The default F5 config: builds + debugs whatever clever project you're in.
_CLEVER_LAUNCH = {
    "name": "Debug current clever project",
    "type": "cppvsdbg",
    "request": "launch",
    "cleverManifest": "auto",
    "cleverJobs": 8,
    "cleverConfig": "debug",
    "args": [],
    "stopAtEntry": False,
    "console": "internalConsole",
    "internalConsoleOptions": "openOnSessionStart",
}


def ensure_launch_json(project: Path) -> None:
    """Create .vscode/launch.json with the default clever debug config if it's
    missing. If a launch.json already exists, only add the clever config when
    there isn't one already -- never clobber the user's existing configs."""
    vs = project / ".vscode"
    vs.mkdir(exist_ok=True)
    lp = vs / "launch.json"
    if not lp.exists():
        doc = {"version": "0.2.0", "configurations": [dict(_CLEVER_LAUNCH)]}
        lp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"  created {lp}  (Debug current clever project)")
        return
    try:
        doc = json.loads(lp.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        print(f"  ! {lp} exists but isn't plain JSON (comments?); left untouched")
        return
    configs = doc.setdefault("configurations", [])
    if any(isinstance(c, dict) and "cleverManifest" in c for c in configs):
        print(f"  {lp} already has a clever debug config; left as-is")
        return
    doc.setdefault("version", "0.2.0")
    configs.append(dict(_CLEVER_LAUNCH))
    lp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    print(f"  added clever debug config to {lp}")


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
    update_settings(project)
    ensure_launch_json(project)

    code = find_code()
    if code:
        print(f"  installing via: {code}")
        if install_via_code(code):
            print("  extension installed into VSCode's index (creative3d.clever-vscode).")
            print("\nDone. FULLY RESTART VSCode (quit + reopen) to load it — a window "
                  "reload is not enough for a newly installed extension.")
            return 0
        print("  ! `code --install-extension` failed; falling back to a folder link.")

    dst, how = link_extension()
    print(f"  extension  -> {dst}  ({how})")
    print("  ! Note: VSCode may ignore a folder/junction here. If it doesn't appear,")
    print("    install the VSCode `code` CLI (Command Palette: 'Shell Command: Install")
    print("    code command in PATH') and re-run this script for a proper .vsix install.")
    print("\nDone. FULLY RESTART VSCode (quit + reopen) to load it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
