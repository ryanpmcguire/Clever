"""Transpiler: lower a C++23 module unit to classic .hpp/.cpp.

Two things happen:

  1. Module syntax is lowered to includes: `module;` / `export module X;` are
     dropped, `import Y;` becomes `#include "<xpp>/Y/<stem>.hpp"`, and the
     leading `export` keyword is stripped.

  2. Stage 2 -- definition relocation. An in-class member function that is
     *defined* in the struct (the ergonomic module style) is split:

         // App.hpp                         // App.cpp
         struct AppState {                  namespace Cam::App {
             bool saveSession();    <--->       bool AppState::saveSession() { ... }
         };                                 }

     so a body edit changes only the .cpp and never the header. Definitions
     that the language requires to stay visible -- templates, members of class
     templates, `constexpr`/`consteval`, deduced (`auto`) return types -- are
     left in place in the header. When in doubt we leave it inline (always
     correct, just less rebuild-optimal).

Output layout (keyed on the unique MODULE NAME):

  .clever/xpp/<Module.Name>/<filestem>.hpp
  .clever/xpp/<Module.Name>/<filestem>.cpp
"""

from __future__ import annotations

import gc
import re
from pathlib import Path

import clang.cindex as cx

from .comprehension import (  # offset-preserving helpers
    _mask, _match_brace, _demodularize, parse_imports, is_dialect_source,
)


_MEMBER_KINDS = {
    cx.CursorKind.CXX_METHOD,
    cx.CursorKind.CONSTRUCTOR,
    cx.CursorKind.DESTRUCTOR,
    cx.CursorKind.CONVERSION_FUNCTION,
}
_FUNC_KINDS = _MEMBER_KINDS | {cx.CursorKind.FUNCTION_DECL}
_NS_SCOPES = {cx.CursorKind.NAMESPACE, cx.CursorKind.TRANSLATION_UNIT}
_RECORD_KINDS = {cx.CursorKind.STRUCT_DECL, cx.CursorKind.CLASS_DECL}
_LEADING_SPECIFIER = re.compile(r"^\s*(?:static|virtual|explicit|friend|inline)\s+")
_STAY_INLINE = re.compile(r"\b(template|constexpr|consteval|inline|auto|decltype)\b")


def hpp_path(xpp_root: Path, module: str, stem: str) -> Path:
    return xpp_root / module / f"{stem}.hpp"


def cpp_path(xpp_root: Path, module: str, stem: str) -> Path:
    return xpp_root / module / f"{stem}.cpp"


def impl_path(xpp_root: Path, rel: str) -> Path:
    # Flatten drive/leading separators so an absolute `rel` can't escape the
    # output dir and land next to the source.
    import os
    _, tail = os.path.splitdrive(rel.replace("\\", "/"))
    return xpp_root / "_impl" / tail.lstrip("/")


def _include_for(dep: str, module_hpp: dict[str, Path]) -> str:
    hpp = module_hpp.get(dep)
    return (f'#include "{str(hpp).replace(chr(92), "/")}"' if hpp
            else f"// [clever] unresolved import {dep}")


def _dialect_import_edits(masked: str, raw: str, src: Path,
                          module_hpp: dict[str, Path]) -> list[tuple[int, int, str]]:
    """Edits turning grouped/classic `.xpp` imports into `#include`s.

    A grouped statement may span several physical lines and expand to a
    different number of `#include`s, so a `#line` directive is appended to
    resync the compiler (keeping diagnostics/PDB pointing at the `.xpp`).
    """
    edits: list[tuple[int, int, str]] = []
    abs_src = str(src).replace(chr(92), "/")
    for start, end, mods in parse_imports(masked):
        includes = [_include_for(d, module_hpp) for d in mods] or \
            ["// [clever] empty import group"]
        repl = "\n".join(includes)
        span_nl = masked.count("\n", start, end)
        if span_nl or len(includes) != 1:
            # The span's closing `}`/`;` sits on line (count+1); the next real
            # source line is the one after it, which the directive must label.
            next_line = raw.count("\n", 0, end) + 2
            repl += f'\n#line {next_line} "{abs_src}"'
        edits.append((start, end, repl))
    return edits


def transpile_impl(rel: str, repo: Path, xpp_root: Path,
                   module_hpp: dict[str, Path],
                   project_root: Path | None = None,
                   embed: bool = False) -> tuple[Path, list[str]]:
    """Lower a NON-module source (e.g. main.cpp): rewrite `import` -> `#include`
    and drop module-fragment lines. No header, no relocation -- it defines no
    interface and is included by nobody."""
    src = repo / rel
    res_paths: list[str] = []
    raw = src.read_bytes().decode("latin-1")
    masked = _mask(raw)
    edits: list[tuple[int, int, str]] = _include_edits(raw, masked, src.parent)
    for m in re.finditer(r"(?m)^[ \t]*module[ \t]*;[ \t]*\r?$", masked):
        edits.append((m.start(), m.end(), ""))
    for m in re.finditer(r"(?m)^[ \t]*(?:export[ \t]+)?module\b[^;]*;", masked):
        edits.append((m.start(), m.end(), ""))
    if is_dialect_source(rel):
        edits += _dialect_import_edits(masked, raw, src, module_hpp)
    else:
        for m in re.finditer(r"(?m)^[ \t]*(?:export[ \t]+)?import[ \t]+([A-Za-z0-9_.:]+)[ \t]*;", masked):
            edits.append((m.start(), m.end(), _include_for(m.group(1), module_hpp)))
    has_managed = bool(_MANAGED_RE.search(masked))
    if has_managed:
        for m in _MANAGED_INC_RE.finditer(masked):
            edits.append((m.start(), m.end(), ""))
    out = impl_path(xpp_root, rel)
    out.parent.mkdir(parents=True, exist_ok=True)
    body = _apply_edits(raw, edits)
    if has_managed:
        body, res_paths = _expand_file_macro(body, src.parent, project_root, embed)
    text = (res_decls(res_paths) +
            f"// clever-transpiled implementation source from {rel}\n"
            f'#line 1 "{str(src).replace(chr(92), "/")}"\n{body}\n')
    text = _inject_unleak(text)
    out.write_bytes(text.encode("latin-1"))
    return out, sorted(set(res_paths)), {}


def build_module_hpp_map(digests: dict[str, dict], xpp_root: Path) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for rel, d in digests.items():
        mod = d.get("provides")
        if mod:
            out[mod] = hpp_path(xpp_root, mod, Path(rel).stem)
    return out


_SYMBOL_KINDS = {
    cx.CursorKind.STRUCT_DECL, cx.CursorKind.CLASS_DECL, cx.CursorKind.ENUM_DECL,
    cx.CursorKind.CLASS_TEMPLATE, cx.CursorKind.FUNCTION_DECL,
    cx.CursorKind.TYPE_ALIAS_DECL, cx.CursorKind.TYPEDEF_DECL,
}


def _ns_qual(c) -> str:
    """Fully-qualified name of a NAMESPACE cursor, e.g. 'Rev::Element'."""
    parts = []
    while c is not None and c.kind == cx.CursorKind.NAMESPACE:
        if c.spelling:
            parts.append(c.spelling)
        c = c.semantic_parent
    return "::".join(reversed(parts))


# Every kind of class scope a member can be declared in (for member-name
# collection). Distinct from _RECORD_KINDS, the plain classes whose members
# may be relocated out of line: a template's members never are.
_CLASS_SCOPE_KINDS = {
    cx.CursorKind.STRUCT_DECL, cx.CursorKind.CLASS_DECL, cx.CursorKind.UNION_DECL,
    cx.CursorKind.CLASS_TEMPLATE, cx.CursorKind.CLASS_TEMPLATE_PARTIAL_SPECIALIZATION,
}


def _collect_symbols(tu, rel: str) -> dict[str, list]:
    """What this file declares, for collision qualification:
    - "symbols": namespace-scope [namespace, name] pairs it exports -- the
      cross-file collision map (names defined in >1 namespace);
    - "members": names it declares as class members. Inside a member function
      C++ lookup finds these before any namespace, so they are never qualified."""
    out, seen, members = [], set(), set()
    main = str(rel)
    for c in tu.cursor.walk_preorder():
        f = c.location.file
        if f is None or str(f) != main or not c.spelling:
            continue
        sp = c.semantic_parent
        if sp is None:
            continue
        if sp.kind in _CLASS_SCOPE_KINDS:
            members.add(c.spelling)
        elif sp.kind == cx.CursorKind.NAMESPACE and c.kind in _SYMBOL_KINDS:
            key = (_ns_qual(sp), c.spelling)
            if key not in seen:
                seen.add(key)
                out.append([key[0], key[1]])
    return {"symbols": out, "members": sorted(members)}


def qualify_text(text: str, name_to_target: dict[str, str]) -> str:
    """Rewrite each *unqualified* USE of a collision name to `Target::name`.

    Skips contexts where the name is being defined/used as a plain identifier
    rather than referenced as a type:
      * qualified/member uses: `a::name`, `x.name`, `p->name`
      * its own definition: `struct/class/enum/union/namespace name`
      * alias / using-declaration: `using name = ...`
      * enum bodies: `enum class K { name, ... }` (enumerators)
    """
    if not name_to_target:
        return text
    masked = _mask(text)
    # Char ranges inside an enum body -- never qualify enumerators there.
    enum_ranges = []
    for em in re.finditer(r"\benum\b(?:\s+(?:class|struct))?(?:\s+\w+)?(?:\s*:[^{;]+)?\s*\{", masked):
        enum_ranges.append((em.start(), _match_brace(masked, em.end() - 1)))
    edits = []
    for name, target in name_to_target.items():
        for m in re.finditer(r"\b" + re.escape(name) + r"\b", masked):
            s = m.start()
            if any(a <= s <= b for a, b in enum_ranges):
                continue
            j = s - 1
            while j >= 0 and text[j] in " \t":
                j -= 1
            if j >= 0 and text[j] in ":.>":          # ::name / .name / ->name
                continue
            k = j
            while k >= 0 and (text[k].isalnum() or text[k] == "_"):
                k -= 1
            if text[k + 1:j + 1] in ("struct", "class", "enum", "union", "namespace", "using"):
                continue
            # Function DECLARATOR position: `Type name(...)` / `Type* name(...)`.
            # Qualifying a declarator corrupts the member ("bool Ns::load(...)" inside a
            # class body is ill-formed). Detected by: the name is followed by '(', and
            # preceded by a type-ish token — an identifier that is not an expression
            # keyword, or a '*'/'&' declarator. Call positions (preceded by operators or
            # expression keywords) still qualify, which is the pass's job.
            e = m.end()
            while e < len(masked) and masked[e] in " \t":
                e += 1
            if e < len(masked) and masked[e] == "(":
                prev_word = text[k + 1:j + 1]
                expr_kw = ("return", "case", "goto", "throw", "new", "delete",
                           "co_return", "co_yield", "co_await", "and", "or", "not", "xor")
                if (prev_word and prev_word not in expr_kw) or (j >= 0 and text[j] in "*&"):
                    continue
            edits.append((s, m.end(), f"{target}::{name}"))
    return _apply_edits(text, edits)


def _enclosing(c):
    """Return (namespace_chain, class_chain) of qualified-name parts, or None
    if the method is not a simple namespace>...>class>method (e.g. inside a
    template, which we leave inline)."""
    ns, cls = [], []
    p = c.semantic_parent
    while p is not None and p.kind != cx.CursorKind.TRANSLATION_UNIT:
        if p.kind == cx.CursorKind.NAMESPACE:
            ns.append(p.spelling)
        elif p.kind in _RECORD_KINDS:
            cls.append(p.spelling)
        else:
            return None  # class template, function-local, etc. -> keep inline
        p = p.semantic_parent
    ns.reverse(); cls.reverse()
    return ns, cls


def _method_spans(masked: str, name_off: int):
    """From the name token, locate (params_end, init_list_start|None,
    body_open, body_close). Returns None if there is no `{...}` body (e.g.
    `= default;`) or anything we don't want to touch."""
    n = len(masked)
    i = name_off
    while i < n and masked[i] != "(":
        if masked[i] == ";":
            return None
        i += 1
    if i >= n:
        return None
    depth = 0
    while i < n:
        if masked[i] == "(":
            depth += 1
        elif masked[i] == ")":
            depth -= 1
            if depth == 0:
                break
        i += 1
    params_end = i + 1
    j = params_end
    depth = 0
    init = None
    while j < n:
        ch = masked[j]
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif depth == 0 and ch == ";":
            return None  # declaration / =default / =delete
        elif depth == 0 and ch == ":" and masked[j - 1:j] != ":" and masked[j + 1:j + 2] != ":":
            if init is None:
                init = j
        elif depth == 0 and ch == "{":
            return params_end, init, j, _match_brace(masked, j)
        j += 1
    return None


def _include_edits(raw: str, masked: str, src_dir: Path) -> list[tuple[int, int, str]]:
    """Rewrite file-relative quoted includes (`#include "../x.hpp"`) to absolute
    paths, since the transpiled file no longer sits next to the original. Quoted
    includes that resolve via -I (not relative to the source) are left as-is."""
    edits = []
    for m in re.finditer(r'(?m)^[ \t]*#[ \t]*include[ \t]+"([^"\n]+)"', raw):
        if "include" not in masked[m.start():m.end()]:
            continue  # the match sits inside a comment
        path = m.group(1)
        if Path(path).is_absolute():
            continue
        cand = src_dir / path
        try:
            ok = cand.exists()
        except OSError:
            ok = False
        if ok:
            edits.append((m.start(1), m.end(1), str(cand.resolve()).replace("\\", "/")))
    return edits


_MANAGED_RE = re.compile(r'[<"]managed\.hpp[>"]')
# `\r?$` so CRLF files match (a trailing \r is not [ \t]).
_MANAGED_INC_RE = re.compile(r'(?m)^[ \t]*#[ \t]*include[ \t]*[<"]managed\.hpp[>"][ \t]*\r?$')


_STR_LIT_RE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*$')


def _resolve_resource(path: str, src_dir: Path, project_root: Path | None) -> Path | None:
    """Resolve a File("...") path the way Resource::FromFile does: a `./` prefix
    is relative to the source file's directory; otherwise it's project-root
    relative."""
    clean = path.replace("\\", "/")
    if clean.startswith("./"):
        cand = (src_dir / clean[2:])
    elif project_root is not None:
        cand = (project_root / clean)
    else:
        return None
    try:
        cand = cand.resolve()
        return cand if cand.is_file() else None
    except OSError:
        return None


def _embed_literal(data: str) -> str:
    """A C++ string literal holding `data` (latin-1 chars == raw bytes).

    Text resources (valid UTF-8) use a raw string literal (compact, fast to
    compile). Binary resources (e.g. fonts) would be invalid UTF-8 inside the
    .cpp, so they are emitted as octal escapes in an ordinary literal -- always
    valid source, unambiguous (3-digit octal), handles any byte."""
    raw_bytes = data.encode("latin-1")
    try:
        raw_bytes.decode("utf-8")
        # A raw literal must reproduce the bytes exactly: phase 1 folds CRLF
        # to LF (and a NUL in source is dropped), so such files go octal.
        is_text = b"\r" not in raw_bytes and b"\0" not in raw_bytes
    except UnicodeDecodeError:
        is_text = False
    if is_text:
        delim = "CLEVERRES"
        while (")" + delim + '"') in data:
            delim += "X"
        return f'R"{delim}({data}){delim}"'
    return '"' + "".join(f"\\{b:03o}" for b in raw_bytes) + '"'


def res_key(abs_path: str) -> str:
    """A stable, collision-free C identifier for a resource, derived purely from
    its resolved path. Pure so the per-file rewrite (parallel transpile) and the
    aggregated unit generation (xbuilder) independently agree on the symbol.
    (Embed mode: `"resources": "embed"` in a config.)"""
    import hashlib
    p = abs_path.replace("\\", "/")
    stem = re.sub(r"[^A-Za-z0-9]", "_", Path(p).name) or "res"
    key = f"{stem}_{hashlib.sha1(p.encode('utf-8')).hexdigest()[:8]}"
    return key if (key[0].isalpha() or key[0] == "_") else "r_" + key


def res_decls(paths: list[str]) -> str:
    """One line declaring the embedded resources a generated file references
    (embed mode). Emitted per file, so no shared header exists whose change
    would ripple through every consumer."""
    if not paths:
        return ""
    keys = sorted({res_key(p) for p in paths})
    body = " ".join(f"extern const unsigned char {k}[]; extern const unsigned long long {k}_size;"
                    for k in keys)
    return f"namespace clever_res {{ {body} }}\n"


def generate_resource_units(resources: dict[str, str]) -> tuple[str, str]:
    """Given {key: abs_path}, return (hpp_text, cpp_text) for the single shared
    resource unit. The .cpp defines each resource's bytes ONCE with external
    linkage (`extern const ... = ...` so const doesn't make it internal); the
    .hpp only declares the externs -- no `Resource` reference, so it's order-
    independent and trivially cheap to include everywhere.
    (Embed mode: `"resources": "embed"` in a config.)"""
    hpp = ["#pragma once",
           "// clever-generated resource declarations (do not edit)",
           "namespace clever_res {"]
    cpp = ["// clever-generated resource definitions (do not edit)",
           "namespace clever_res {"]
    for key in sorted(resources):
        data = Path(resources[key]).read_bytes().decode("latin-1")
        hpp.append(f"    extern const unsigned char {key}[];")
        hpp.append(f"    extern const unsigned long long {key}_size;")
        cpp.append(f"    extern const unsigned char {key}[] = {_embed_literal(data)};")
        cpp.append(f"    extern const unsigned long long {key}_size = {len(data)}ULL;")
    hpp.append("}")
    cpp.append("}")
    return "\n".join(hpp) + "\n", "\n".join(cpp) + "\n"


def _expand_file_macro(text: str, src_dir: Path | None = None,
                       project_root: Path | None = None,
                       embed: bool = False) -> tuple[str, list[str]]:
    """Lower the managed.hpp `File(path)` marker.

    DEBUG / DISK MODE (current): every `File(args)` becomes
    `Resource::FromFile(__FILE__, (args))`, read from disk at runtime. Nothing is
    embedded, so editing a resource needs no rebuild -- the door to hot-reload.
    `__FILE__` is the original .ixx path (clever's `#line`), so `./`-relative
    paths resolve next to their source. Returns the rewritten text and an empty
    embedded-resource list (disk mode bakes nothing -> no resource build deps).

    EMBED MODE (`"resources": "embed"` in a config): a `File("literal")` whose
    path resolves to an existing file becomes a non-owning `Resource` view of
    `clever_res::<res_key>`, bytes defined once per exe in a generated unit
    (xbuilder). Returns the embedded absolute paths. Anything else (a
    non-literal argument, a missing file) keeps the disk lowering."""
    masked = _mask(text)
    edits = []
    embedded: list[str] = []
    for m in re.finditer(r"\bFile\b", masked):
        j = m.end()
        while j < len(masked) and masked[j] in " \t\r\n":
            j += 1
        if j >= len(masked) or masked[j] != "(":
            continue
        depth = 0
        k = j
        while k < len(masked):
            if masked[k] == "(":
                depth += 1
            elif masked[k] == ")":
                depth -= 1
                if depth == 0:
                    break
            k += 1
        if k >= len(masked):
            continue
        args = text[j + 1:k]
        repl = f"::Rev::Core::Resource::FromFile(__FILE__, ({args}))"
        lit = _STR_LIT_RE.match(args) if embed else None
        found = _resolve_resource(lit.group(1), src_dir, project_root) if (lit and src_dir) else None
        if found is not None:
            key = res_key(str(found))
            embedded.append(str(found).replace("\\", "/"))
            repl = (f"::Rev::Core::Resource{{ ::clever_res::{key}, "
                    f"static_cast<decltype(sizeof 0)>(::clever_res::{key}_size) }}")
        edits.append((m.start(), k + 1, repl))
    return _apply_edits(text, edits), embedded


_UNLEAK = ["interface"]  # windows.h macro that always clobbers identifiers


def _inject_unleak(text: str) -> str:
    """After the include block, #undef the windows.h macros that clobber common
    identifiers (modules isolate these; headers leak them). Placed after the
    last #include so it runs once windows.h has defined them."""
    lines = text.split("\n")
    last_inc = -1
    for idx, ln in enumerate(lines):
        if ln.lstrip().startswith("#include"):
            last_inc = idx
    if last_inc < 0:
        return text
    unleak = list(_UNLEAK)
    # `near`/`far`: empty windows.h macros that clobber those identifiers (a
    # common variable name). Only safe to undef in a TU that does not itself
    # rely on the uppercase FAR/NEAR -- e.g. winsock's FD_ZERO expands FAR->far.
    # So undef them per file: only when this TU uses near/far as identifiers and
    # never references FAR/NEAR/FD_* macros.
    if re.search(r"\b(?:FAR|NEAR|FD_ZERO|FD_SET|FD_CLR|FD_ISSET)\b", text) is None:
        for m in ("near", "far"):
            if re.search(r"\b" + m + r"\b", text):
                unleak.append(m)
    block = []
    for macro in unleak:
        block += [f"#ifdef {macro}", f"#undef {macro}", "#endif"]
    block.append("// [clever] un-leaked windows.h identifier macros")
    lines[last_inc + 1:last_inc + 1] = block
    return "\n".join(lines)


def _strip_defaults(s: str) -> str:
    """Remove `= <default>` from a parameter list `name(params)`. Defaults are
    legal only on the declaration, never the out-of-line definition."""
    i = s.find("(")
    if i < 0:
        return s
    res = list(s[:i + 1])
    depth = 1
    skipping = False
    k = i + 1
    while k < len(s):
        ch = s[k]
        if (depth == 1 and not skipping and ch == "="
                and s[k - 1] not in "=<>!" and (k + 1 >= len(s) or s[k + 1] != "=")):
            skipping = True
            k += 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                res.append(ch)
                res.append(s[k + 1:])
                return "".join(res)
        if depth == 1 and skipping and ch == ",":
            skipping = False
        if not skipping:
            res.append(ch)
        k += 1
    return "".join(res)


def _var_spans(masked: str, name_off: int):
    """From the variable name token, return (init_start, semicolon). init_start
    is where the initializer begins (`=`/`{`/`(`) or the `;` if none. Returns
    None for multi-declarator statements (`int a, b;`), which we leave alone."""
    n = len(masked)
    i = name_off
    depth = 0
    init = None
    while i < n:
        ch = masked[i]
        if depth == 0 and ch == ",":
            return None
        if depth == 0 and init is None and ch in "={(":
            init = i
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif depth == 0 and ch == ";":
            return (init if init is not None else i), i
        i += 1
    return None


def _relocations(tu, rel: str, raw: str, masked: str, src_disp: str):
    """Yield dicts describing each movable namespace/member definition.

    Each relocated definition carries a `#line` directive mapping its body back
    to the original .ixx, and (see the end of this function) each replacement
    declaration is padded with newlines to preserve the source's line count.
    Together these let the debugger bind breakpoints and step directly in the
    .ixx rather than the generated .cpp/.hpp."""
    main = str(rel)
    out = []

    def _linedir(off: int) -> str:
        # Leading newline so the directive begins its own line; trailing newline
        # so the text that follows is reported at the original line of `off`.
        return f'\n#line {raw.count(chr(10), 0, off) + 1} "{src_disp}"\n'
    for c in tu.cursor.walk_preorder():
        f = c.location.file
        if f is None or str(f) != main:
            continue
        if not c.is_definition():
            continue

        # --- namespace-scope variables: `T v = ...;` -> extern decl + def ----
        if c.kind == cx.CursorKind.VAR_DECL:
            sp = c.semantic_parent
            if sp is None or sp.kind not in _NS_SCOPES:
                continue  # locals / static members handled elsewhere
            encl = _enclosing(c)
            if encl is None:
                continue
            ns_chain, _ = encl
            decl_start = c.extent.start.offset
            name_off = c.location.offset
            lead = raw[decl_start:name_off]
            # Internal-linkage / can't-extern cases stay in the header.
            try:
                top_const = c.type.is_const_qualified()
            except Exception:
                top_const = True
            if top_const or re.search(r"\b(inline|static|template|auto|decltype)\b", lead):
                continue
            spans = _var_spans(masked, name_off)
            if spans is None:
                continue
            init_start, semi = spans
            declaration = "extern " + raw[decl_start:init_start].rstrip() + ";"
            definition = _linedir(decl_start) + raw[decl_start:semi + 1]
            out.append({"start": decl_start, "end": semi + 1,
                        "declaration": declaration, "definition": definition,
                        "ns": "::".join(ns_chain)})
            continue

        if c.kind not in _FUNC_KINDS:
            continue
        sp = c.semantic_parent
        is_free = c.kind == cx.CursorKind.FUNCTION_DECL
        if is_free:
            if sp is None or sp.kind not in _NS_SCOPES:
                continue
        else:
            if sp is None or sp.kind not in _RECORD_KINDS:
                continue
        encl = _enclosing(c)
        if encl is None:
            continue
        ns_chain, cls_chain = encl
        decl_start = c.extent.start.offset
        name_off = c.location.offset
        lead = raw[decl_start:name_off]
        # Leave templates / constexpr / deduced-return / tricky operators inline.
        if _STAY_INLINE.search(lead):
            continue
        if c.spelling in ("operator()", "operator[]") or "requires" in lead:
            continue
        # A `static` or `friend` free function has internal / special linkage;
        # leaving it inline in the header is safe and avoids changing meaning.
        if is_free and re.search(r"\b(static|friend)\b", lead):
            continue
        spans = _method_spans(masked, name_off)
        if spans is None:
            continue
        params_end, init, body_open, body_close = spans

        # A member DEFINED out-of-line (`void Arc2::foo(){...}` at namespace
        # scope -- lexical parent is a namespace, not the record) is already a
        # qualified definition AND the class already declares it. Move the whole
        # thing to the .cpp and leave nothing in the header (emitting a qualified
        # *declaration* there would be illegal: "out-of-line declaration of a
        # member must be a definition").
        if (not is_free and c.lexical_parent is not None
                and c.lexical_parent.kind in _NS_SCOPES):
            out.append({
                "start": decl_start, "end": body_close + 1,
                "declaration": "",
                "definition": _linedir(decl_start) + raw[decl_start:body_close + 1],
                "ns": "::".join(ns_chain),
            })
            continue

        # Declaration kept in the class: signature, no init list, no body.
        # Strip the `inline` keyword: we are externalising the definition into
        # the .cpp, so the function must NOT stay inline (an inline function
        # whose body lives only in one .cpp emits no usable external symbol ->
        # undefined at link). `static`/`virtual`/`explicit` are preserved.
        decl_end = init if init is not None else body_open
        declaration = re.sub(r"\binline\b\s*", "", raw[decl_start:decl_end]).rstrip() + ";"

        # Out-of-line definition for the .cpp.
        lead_clean = _LEADING_SPECIFIER.sub("", lead)
        while _LEADING_SPECIFIER.match(lead_clean):
            lead_clean = _LEADING_SPECIFIER.sub("", lead_clean)
        ret = lead_clean.strip()
        name_to_params = _strip_defaults(raw[name_off:params_end])  # defaults only on decl
        post = re.sub(r"\b(override|final)\b", "", raw[params_end:body_open]).strip()
        sep = (" " + post) if post else ""
        body = raw[body_open:body_close + 1]
        qual = ("::".join(cls_chain) + "::") if cls_chain else ""
        # For member functions with a return type, use a trailing return type so
        # a nested return type (e.g. `State` == `Animator::State`) resolves in
        # the class scope. Constructors/destructors/conversions have no return
        # type; free functions resolve their return type at namespace scope.
        # Anchor BOTH the signature and the body to their original .ixx lines.
        # The signature `#line` (`sl`) is essential for constructors: a
        # member/base-initializer list lives between the params and the body, so
        # any `__FILE__`/`__LINE__` in an initializer (e.g. the `File(...)`
        # resource macro) must already see the source path -- not the generated
        # .cpp -- before the body anchor (`bl`) takes over.
        sl = _linedir(decl_start)  # anchor the signature + initializer list
        bl = _linedir(body_open)   # anchor the body to its original .ixx line
        if ret and cls_chain and c.kind == cx.CursorKind.CXX_METHOD:
            definition = f"{sl}auto {qual}{name_to_params}{sep} -> {ret}{bl}{body}"
        else:
            head = (ret + " ") if ret else ""
            definition = f"{sl}{head}{qual}{name_to_params}{sep}{bl}{body}"

        out.append({
            "start": decl_start, "end": body_close + 1,
            "declaration": declaration,
            "definition": definition,
            "ns": "::".join(ns_chain),
        })

    # Preserve the .hpp's line count: a declaration that replaces a multi-line
    # definition is padded with the same number of newlines the original span
    # had, so the .hpp's single top-of-file `#line 1` stays accurate all the way
    # down (inline/template bodies kept in the header map to correct .ixx lines).
    for r in out:
        pad = raw.count("\n", r["start"], r["end"]) - r["declaration"].count("\n")
        if pad > 0:
            r["declaration"] += "\n" * pad
    return out


def _apply_edits(text: str, edits: list[tuple[int, int, str]]) -> str:
    edits = sorted(edits, key=lambda e: e[0])
    out = []
    pos = 0
    for s, e, repl in edits:
        if s < pos:
            continue  # skip overlaps defensively
        out.append(text[pos:s])
        out.append(repl)
        pos = e
    out.append(text[pos:])
    return "".join(out)


def _project_root_from_args(parse_args: list[str]) -> Path | None:
    for a in parse_args:
        if a.startswith("-DPROJECT_ROOT="):
            return Path(a.split("=", 1)[1].strip('"').strip())
    return None


def transpile(rel: str, repo: Path, xpp_root: Path, module_hpp: dict[str, Path],
              parse_args: list[str], embed: bool = False) -> tuple[Path | None, Path | None, list[str]]:
    src = repo / rel
    project_root = _project_root_from_args(parse_args)
    # libclang reports offsets in UTF-8 *bytes*, but we index Python strings by
    # character. Round-tripping the UTF-8 bytes through latin-1 yields a string
    # where 1 char == 1 byte, so string indices and libclang byte offsets match
    # exactly even when the source contains non-ASCII (e.g. in comments).
    utf8 = src.read_bytes()
    raw = utf8.decode("latin-1")
    masked = _mask(raw)
    dialect = is_dialect_source(rel)
    buf, module, imports = _demodularize(raw, masked, dialect=dialect)  # offset-preserving
    if module is None:
        return None, None, [], {}
    res_paths: list[str] = []

    # Hand libclang the real UTF-8 bytes (latin-1 re-encode reconstructs them).
    # A fresh Index per call keeps transpilation thread-safe (a single shared
    # libclang Index is not safe for concurrent parses).
    index = cx.Index.create()
    tu = index.parse(str(rel), args=parse_args,
                     unsaved_files=[(str(rel), buf.encode("latin-1"))],
                     options=cx.TranslationUnit.PARSE_INCOMPLETE)

    edits: list[tuple[int, int, str]] = []

    # 1) module fragment / module decl lines -> removed
    for m in re.finditer(r"(?m)^[ \t]*module[ \t]*;[ \t]*\r?$", masked):
        edits.append((m.start(), m.end(), ""))
    for m in re.finditer(r"(?m)^[ \t]*(?:export[ \t]+)?module\b[^;]*;", masked):
        edits.append((m.start(), m.end(), ""))
    # 2) imports -> includes
    if dialect:
        edits += _dialect_import_edits(masked, raw, src, module_hpp)
    else:
        for m in re.finditer(r"(?m)^[ \t]*(?:export[ \t]+)?import[ \t]+([A-Za-z0-9_.:]+)[ \t]*;", masked):
            edits.append((m.start(), m.end(), _include_for(m.group(1), module_hpp)))
    # 3) bare `export` keyword -> removed (namespace/struct/etc.)
    for m in re.finditer(r"\bexport\b[ \t]+", masked):
        # skip those already covered by module/import line edits
        edits.append((m.start(), m.end(), ""))
    # 3b) rewrite file-relative quoted includes to absolute paths
    edits += _include_edits(raw, masked, src.parent)
    # 3c) managed.hpp leaks a `File(path)` macro that clobbers any `struct File`
    #     and constructor calls. Drop the include here; the macro is replayed
    #     textually below (only for files that actually included it).
    has_managed = bool(_MANAGED_RE.search(masked))
    if has_managed:
        for m in _MANAGED_INC_RE.finditer(masked):
            edits.append((m.start(), m.end(), ""))
    # 4) relocate in-class method definitions
    relocs = _relocations(tu, rel, raw, masked, str(src).replace(chr(92), "/"))
    defs_by_ns: dict[str, list[str]] = {}
    for r in relocs:
        edits.append((r["start"], r["end"], r["declaration"]))
        defs_by_ns.setdefault(r["ns"], []).append(r["definition"])

    # Single-header-library IMPLEMENTATION blocks (`#define X_IMPLEMENTATION` +
    # the includes right after) must be compiled in exactly ONE TU. As a header
    # they would leak into every includer -> duplicate symbols. Move the whole
    # block to the top of the .cpp (so the bodies compile once there) and strip
    # the *defines* from the .hpp (its include then brings declarations only).
    impl_block = ""
    impl_defs = list(re.finditer(
        r"(?m)^[ \t]*#[ \t]*define[ \t]+\w+_IMPLEMENTATION\b[^\n]*\r?$", masked))
    if impl_defs:
        bs = impl_defs[0].start()
        pos = bs
        while pos < len(masked):
            le = masked.find("\n", pos)
            le = len(masked) if le == -1 else le + 1
            st = masked[pos:le].strip()
            if st.startswith("#define") or st.startswith("#include"):
                pos = le
            else:
                break
        impl_block = raw[bs:pos].rstrip()
        for m in impl_defs:
            edits.append((m.start(), m.end(), ""))   # strip defines from header

    # Build .hpp
    body = _apply_edits(raw, edits)
    if has_managed:
        body, rp = _expand_file_macro(body, src.parent, project_root, embed)  # inline-body File(...)
        res_paths += rp
    stem = Path(rel).stem
    hpp = hpp_path(xpp_root, module, stem)
    cpp = cpp_path(xpp_root, module, stem)
    hpp.parent.mkdir(parents=True, exist_ok=True)
    # Re-encode latin-1 -> bytes restores the original UTF-8 byte stream.
    # NOTE: do NOT un-leak `interface` in HEADERS. A header's `#undef interface`
    # would strip the macro before a *later*-included Windows header (e.g.
    # shobjidl.h's `typedef interface IFoo`) needs it. The un-leak is applied
    # only in the .cpp (the final TU, after all system headers are included).
    hpp_text = (f"#pragma once\n{res_decls(res_paths)}// clever-transpiled from {rel}\n"
                f'#line 1 "{str(src).replace(chr(92), "/")}"\n{body}\n')
    hpp.write_bytes(hpp_text.encode("latin-1"))

    # Build .cpp. The IMPLEMENTATION block (if any) must come BEFORE the hpp
    # include so its `#define`d impl include is the first one in the TU.
    out = [f"// clever-transpiled implementation unit for module {module}"]
    if impl_block:
        out.append(impl_block)
    out += [f'#include "{str(hpp).replace(chr(92), "/")}"', ""]
    for ns, defs in defs_by_ns.items():
        if ns:
            out.append(f"namespace {ns} {{")
        out.extend(defs)
        if ns:
            out.append("}")
    cpp_text = "\n".join(out) + "\n"
    if has_managed:
        cpp_text, rp = _expand_file_macro(cpp_text, src.parent, project_root, embed)  # relocated-body File(...)
        cpp_text = res_decls(rp) + cpp_text
        res_paths += rp
    cpp_text = _inject_unleak(cpp_text)
    cpp.write_bytes(cpp_text.encode("latin-1"))

    symbols = _collect_symbols(tu, rel)
    # Dispose wrappers while cindex's module globals are still live. Worker
    # processes otherwise release libclang objects during Python shutdown,
    # after cindex has cleared its `conf` module global.
    del tu
    del index
    gc.collect()
    return hpp, cpp, sorted(set(res_paths)), symbols
