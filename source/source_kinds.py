"""Source-kind classification from the manifest.

Clever treats module-interface-like sources differently from ordinary
implementation sources: module sources are lowered to a generated `.hpp` and
`.cpp`, while implementation sources only become a generated `.cpp`.

Historically that distinction was hard-coded as `.ixx`. Keep that as the
default, but let a manifest opt into project-specific extensions such as `.xpp`.
"""

from __future__ import annotations

from pathlib import Path


DEFAULT_MODULE_EXTENSIONS = (".ixx",)


def _normalize_extension(ext: str) -> str:
    ext = str(ext).strip().lower()
    if not ext:
        return ext
    return ext if ext.startswith(".") else "." + ext


def module_extensions(manifest: dict | None = None) -> tuple[str, ...]:
    kinds = (manifest or {}).get("source_kinds", {})
    configured = kinds.get("module") if isinstance(kinds, dict) else None

    if configured is None:
        return DEFAULT_MODULE_EXTENSIONS

    if isinstance(configured, str):
        configured = [configured]

    exts = tuple(
        ext for ext in (_normalize_extension(e) for e in configured)
        if ext
    )

    return exts or DEFAULT_MODULE_EXTENSIONS


def is_module_source(rel: str, extensions: tuple[str, ...]) -> bool:
    return Path(rel).suffix.lower() in extensions
