"""The clever project manifest (`clever.json`).

This is clever's analogue of a CMakeLists: a single JSON file that fully
describes how to comprehend, compile and link the project -- compiler, language
standard, include directories, preprocessor defines, per-target source sets,
and link recipes. Once generated, clever reads *this* and nothing else; a CMake
build tree is only needed to (re)generate it when dependencies change.

`generate()` harvests an initial manifest from an existing CMake/Ninja build
tree (compile_commands.json for per-target compile flags, build.ninja for link
recipes). The result is meant to be committed and hand-editable.
"""

from __future__ import annotations

import fnmatch
import glob
import json
from pathlib import Path

from . import config as config_mod


def _classify_flags(flags: list[str]) -> tuple[list[str], list[str], list[str], str | None]:
    """Split a compile flag list into (includes, defines, other, std)."""
    includes: list[str] = []
    defines: list[str] = []
    other: list[str] = []
    std: str | None = None
    i = 0
    while i < len(flags):
        f = flags[i]
        if f.startswith("-I"):
            includes.append(f[2:] if len(f) > 2 else flags[(i := i + 1)])
        elif f.startswith("-D"):
            defines.append(f[2:] if len(f) > 2 else flags[(i := i + 1)])
        elif f.startswith("-std="):
            std = f[5:]
        elif f == "-x":
            i += 1  # drop "-x c++-module"; clever re-adds per unit
        else:
            other.append(f)
        i += 1
    return includes, defines, other, std


def _abs_lib(lib: str, cmake_build: Path) -> str:
    """Resolve a harvested link library to an absolute path (or leave `-l`
    system libs untouched), so the manifest carries no CMake-relative paths."""
    s = lib.replace("\\", "/")
    if s.startswith("-l") or Path(s).is_absolute() or (len(s) > 1 and s[1] == ":"):
        return s
    return str((cmake_build / s).resolve()).replace("\\", "/")


def _rel(p: str, repo: Path) -> str:
    try:
        return str(Path(p.replace("\\", "/")).resolve().relative_to(repo.resolve())).replace("\\", "/")
    except (ValueError, OSError):
        return p.replace("\\", "/")


def generate(cmake_build: Path, base: Path | None = None) -> dict:
    # All stored paths are relative to `base` (the manifest's own directory),
    # so a clever.json can live in any subdirectory and `.clever` lands beside
    # it. Paths outside `base` are stored absolute (they still resolve fine).
    repo = base if base is not None else cmake_build.parent
    project = config_mod.load(cmake_build)

    # Representative compile flags per target (every file in a CMake target
    # shares the same base flags; only module wiring differs per file).
    per_target_units: dict[str, list] = {}
    for u in project.units:
        per_target_units.setdefault(u.target, []).append(u)

    std_global: str | None = None
    compiler = project.compiler

    targets_out = []
    for tname, units in per_target_units.items():
        rep = next((u for u in units if u.is_module), units[0])
        includes, defines, other, std = _classify_flags(rep.flags)
        std_global = std_global or std

        tgt = project.targets.get(tname)
        sources = sorted({_rel(str(u.source), repo) for u in units})

        entry: dict = {
            "name": tname,
            "kind": tgt.kind if tgt else ("static" if tname.endswith("Rev") else "exe"),
            "include_dirs": [_rel(p, repo) for p in includes],
            "defines": defines,
            "compile_flags": other,
            "sources": sources,
        }
        if tgt:
            entry["output"] = tgt.target_file.replace("\\", "/")
            depends = []
            link_libs = []
            for lib in tgt.link_libraries:
                stem = Path(lib.replace("\\", "/")).stem
                if stem in project.targets and stem != tname:
                    depends.append(stem)
                else:
                    # Make the manifest self-contained: resolve relative
                    # (vcpkg) lib paths to absolute against the CMake build dir
                    # at init time, so the build never needs CMake again.
                    link_libs.append(_abs_lib(lib, cmake_build))
            if depends:
                entry["depends"] = depends
            if tgt.kind == "exe":
                entry["link_libraries"] = link_libs
                entry["link_flags"] = tgt.link_flags
                if tgt.implib:
                    entry["implib"] = tgt.implib.replace("\\", "/")
                if tgt.pdb:
                    entry["pdb"] = tgt.pdb.replace("\\", "/")
                if tgt.post_build and "applocal" in (tgt.post_build or ""):
                    entry["post_build"] = tgt.post_build
        targets_out.append(entry)

    manifest = {
        "project": "RevRoot",
        "compiler": {
            "cxx": compiler.replace("\\", "/"),
            "ar": project.ar.replace("\\", "/"),
            "ranlib": project.ranlib.replace("\\", "/"),
            "std": std_global or "c++23",
        },
        "comprehend": {
            # Extra args used only when libclang parses for AST comprehension.
            # libclang (18) is older than the build compiler (20); the MSVC STL
            # version guard must be bypassed since we only parse, never codegen.
            "extra_args": ["-D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH"],
        },
        "targets": targets_out,
    }
    return manifest


def write(cmake_build: Path, out_path: Path) -> Path:
    manifest = generate(cmake_build, base=out_path.resolve().parent)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return out_path


def _excluded(abs_path: str, rel_path: str, patterns: list[str]) -> bool:
    """A glob result is excluded if any pattern matches its absolute path, its
    path relative to the manifest dir, or its bare filename (so `*.mac.ixx`,
    `**/Vulkan/*`, and a full path all work as one would expect)."""
    name = Path(abs_path).name
    return any(fnmatch.fnmatch(abs_path, p) or fnmatch.fnmatch(rel_path, p)
               or fnmatch.fnmatch(name, p) for p in patterns)


def _expand_sources(entries: list, target_exclude: list[str], root: Path) -> list[str]:
    """Expand a target's `sources` list. Each entry is either:
      * a plain path (relative to the manifest dir, or absolute) -- kept verbatim
        so existing manifests and their build caches are unaffected; or
      * a glob string with magic (`*?[`), e.g. "Rev/src/**/*.ixx"; or
      * an object {"glob": "...", "exclude": ["...", ...]} for per-pattern excludes.
    Glob results are filtered by the per-entry excludes plus the target-level
    `exclude` list, stored relative to the manifest dir when inside it (matching
    how `generate` stores them), de-duplicated, and sorted for determinism.
    Literal entries always survive (they are explicit intent)."""
    out: list[str] = []
    seen: set[str] = set()

    def key(p: str) -> str:
        try:
            return str(Path(p if Path(p).is_absolute() else root / p).resolve()).lower()
        except OSError:
            return p.replace("\\", "/").lower()

    def add(stored: str) -> None:
        k = key(stored)
        if k not in seen:
            seen.add(k)
            out.append(stored)

    globbed: list[str] = []
    for e in entries:
        if isinstance(e, dict):
            pattern, excl = e.get("glob", ""), list(target_exclude) + list(e.get("exclude", []))
        elif isinstance(e, str) and glob.has_magic(e):
            pattern, excl = e, list(target_exclude)
        else:                                   # literal path -- keep as authored
            add(e.replace("\\", "/"))
            continue
        if not pattern:
            continue
        full = pattern if Path(pattern).is_absolute() else str(root / pattern)
        for hit in glob.glob(full, recursive=True):
            ab = str(Path(hit).resolve()).replace("\\", "/")
            rel = _rel(ab, root)
            if not _excluded(ab, rel, excl):
                globbed.append(rel)
    for g in sorted(set(globbed), key=str.lower):
        add(g)
    return out


def load(path: Path) -> dict:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    root = path.resolve().parent
    for t in manifest.get("targets", []):
        if "sources" in t:
            t["sources"] = _expand_sources(t["sources"], t.get("exclude", []), root)
        for rule in t.get("file_flags", []):
            _check_file_flags(rule.get("compile_flags", []))
            rule["sources"] = _expand_sources(rule.get("sources", []), [], root)
    return manifest


def _check_file_flags(flags: list[str]) -> None:
    """Per-file flags may change only the optimisation level (`-O<n>`). Every
    translation unit of a target links into one image, so anything that could
    change the ABI (defines such as _ITERATOR_DEBUG_LEVEL, the runtime library,
    the target triple) must stay target-wide; a mismatch there is silent."""
    for f in flags:
        if not f.startswith("-O"):
            raise RuntimeError(
                f"file_flags may only set the optimisation level (-O...); got '{f}'")


_TARGET_LIST_FIELDS = {
    "include_dirs",
    "defines",
    "compile_flags",
    "depends",
    "link_libraries",
    "link_flags",
}


def _apply_target_config(manifest: dict, overrides: dict) -> None:
    """Apply validated, named per-target list overrides.

    A plain field replaces the target's base list; ``<field>_add`` appends to
    it. Replacement is essential for variant-specific link recipes: appending
    release libraries to a target that already names debug libraries would
    give the linker both variants.
    """
    if not isinstance(overrides, dict):
        raise RuntimeError("config 'targets' must be an object keyed by target name")

    targets = {t.get("name"): t for t in manifest.get("targets", [])}
    for target_name, values in overrides.items():
        target = targets.get(target_name)
        if target is None:
            raise RuntimeError(f"config overrides unknown target '{target_name}'")
        if not isinstance(values, dict):
            raise RuntimeError(f"config target '{target_name}' must be an object")

        for key, value in values.items():
            append = key.endswith("_add")
            field = key[:-4] if append else key
            if field not in _TARGET_LIST_FIELDS:
                allowed = ", ".join(sorted(_TARGET_LIST_FIELDS))
                raise RuntimeError(
                    f"config cannot override target field '{key}'; "
                    f"replace or append (_add) one of: {allowed}")
            if not isinstance(value, list):
                raise RuntimeError(
                    f"config target '{target_name}.{key}' must be a list")
            if append:
                target[field] = list(target.get(field, [])) + list(value)
            else:
                target[field] = list(value)


def apply_config(manifest: dict, name: str) -> None:
    """Apply a named build configuration in place. A config lives under the
    manifest's top-level `configs` map and may carry `defines` / `compile_flags`
    (appended to every target), `link_flags` (appended to exe targets), a
    `compiler` object (merged over the global one, e.g. a cross-compiler for an
    'apple' config), and a `targets` map of per-target list overrides. A target
    field replaces its base value; the `_add` form appends instead. Artifacts
    are isolated per config by the caller, which points the build dir at
    `.clever/<name>` -- so each config keeps its own objects and cache and never
    disturbs another.

    With no `configs` map, the name selects only the output folder (no flag
    changes). With a `configs` map, an unknown name is an error (typo guard)."""
    configs = manifest.get("configs", {})
    if not configs:
        return
    cfg = configs.get(name)
    if cfg is None:
        raise RuntimeError(
            f"config '{name}' not found; available: {', '.join(sorted(configs)) or '(none)'}")
    if cfg.get("compiler"):
        manifest.setdefault("compiler", {}).update(cfg["compiler"])
    if "module_aliases" in cfg:
        aliases = cfg["module_aliases"]
        if not isinstance(aliases, dict):
            raise RuntimeError("config 'module_aliases' must be an object")
        for logical, concrete in aliases.items():
            if not isinstance(logical, str) or not isinstance(concrete, str):
                raise RuntimeError("module aliases must map strings to strings")
        manifest.setdefault("module_aliases", {}).update(aliases)
    if "resources" in cfg:
        # How File("...") is lowered: "disk" (default; runtime read, hot
        # reload) or "embed" (bytes compiled into each exe; see xbuilder).
        if cfg["resources"] not in ("disk", "embed"):
            raise RuntimeError("config 'resources' must be \"disk\" or \"embed\"")
        manifest["resources"] = cfg["resources"]
    if "targets" in cfg:
        _apply_target_config(manifest, cfg["targets"])
    add_def = cfg.get("defines", [])
    add_cf = cfg.get("compile_flags", [])
    add_lf = cfg.get("link_flags", [])
    for t in manifest.get("targets", []):
        if add_def:
            t["defines"] = list(t.get("defines", [])) + list(add_def)
        if add_cf:
            t["compile_flags"] = list(t.get("compile_flags", [])) + list(add_cf)
        if add_lf and t.get("kind") == "exe":
            t["link_flags"] = list(t.get("link_flags", [])) + list(add_lf)
