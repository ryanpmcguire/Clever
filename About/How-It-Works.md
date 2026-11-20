# How Clever Works

This is the "why," for understanding the system deeply and for anyone modifying Clever
itself. If you only need to *use* Clever, [Agent-Guide.md](Agent-Guide.md) is enough.

---

## 1. Why it exists (the two problems)

**Problem 1 — module builds are brittle.** A C++23 named-module build is a graph of BMIs
(`.pcm`/`.ifc`). Each compiled interface embeds a hash of the BMIs it was built against, and
the compiler validates BMI consistency at compile time. Rebuild one module and every
importer's BMI is stale; feed clang a *mix* of fresh and stale BMIs and it doesn't warn — it
**segfaults** ("frontend command failed due to signal").

**Problem 2 — dirtiness propagates too eagerly.** Ninja keys on mtime. Touch a
widely-imported module to fix a comment and the whole dependency cone rebuilds, even though
nothing observable changed.

**Clever's thesis:** treat dirtiness as a *hypothesis to disprove*, and sidestep the BMI
fragility entirely by **not building modules as modules**.

---

## 2. The key move: lower modules to headers

Clever transpiles each `.ixx` module into classic `.hpp` + `.cpp`:

- **Interface → `.hpp`.** Exported declarations. `import X;` becomes `#include "X.hpp"`.
- **Bodies → `.cpp`.** Ordinary function/method definitions are relocated out-of-line and
  qualified (`Class::method`). **Body-is-interface** cases stay inline in the header:
  templates, `constexpr`/`consteval`, `inline`, deduced (`auto`) return types, members of
  class templates, `operator()`/`operator[]`, `requires`-clauses, and `static`/`friend` free
  functions.

This dissolves both problems:

- **No BMIs to keep consistent.** It's a header build; correctness is whatever the compiler
  already guarantees for headers.
- **Propagation becomes exact and free.** The `.hpp`/`.cpp` split is the propagation gate: a
  body edit changes only the `.cpp` (the `.hpp` is byte-identical, so no consumer is
  disturbed); an interface edit changes the `.hpp`, and the compiler's own `-MMD` depfiles
  name exactly which TUs include it.

### The unifying insight: *modules isolate; headers leak*

A module import is an opaque BMI — importing `Foo` does **not** replay `Foo`'s global module
fragment into your TU. Flattening modules into headers removes that isolation, and nearly
every "weird" problem Clever solves is a symptom of it:

- Leaked `using namespace` directives → name collisions (`Color`, `Text`, `Svg`) that modules
  masked. Fixed by **qualify-on-transpile**: names defined in more than one namespace are
  rewritten to the namespace the file's own imports provide.
- `<winsock2.h>` (one module) and `<windows.h>`/OLE (another, transitively) colliding in one
  TU — impossible under modules, ordinary under headers. Fixed by a forced-include prelude.
- `windows.h` macros (`near`, `far`, `interface`) clobbering identifiers once they're no
  longer quarantined. Fixed by targeted per-file `#undef`s.

---

## 3. The build pipeline

```
clever.json  ─►  transpile  ─►  .clever[/<config>]/xpp/<Module>/<stem>.{hpp,cpp}
(the manifest)   (libclang)        │
                                   ▼
                              classic compile (clang -c -MMD)  ─►  .clever/.../obj/…
                                   │
                                   ▼
                              link (llvm-ar / clang+lld)        ─►  .clever/.../out/…
```

- **Transpile** is CPU-bound (a libclang AST walk in Python), so it runs across **processes**.
- **Compile** shells out per `.cpp` with `-MMD`, across **threads** (subprocess releases the GIL).
- **Link** reuses the harvested link recipe; static libs via `llvm-ar`, exe via clang driving
  `lld-link`; on Windows, vcpkg DLLs are copied next to the exe.

Everything for a build lives under `store.root = <manifest dir>/.clever[/<config>]`:
`xpp/` (generated source), `obj/`, `out/`, and `xbuild-cache.json`.

---

## 4. The incremental engine

Two independent layers, both of which can only ever cause **more** rebuilding when in doubt:

1. **Content hashes.** Per source: re-transpile if `src_sha` or the parse-flags signature
   changed. Per object: recompile if `cpp_sha`, the flags signature, or any depfile header's
   hash changed. Link a target if any of its objects rebuilt, its output is missing, or a
   static dependency relinked. (Resources are not a build input — they load from disk at
   runtime; see §7.)
2. **A structural mtime guard.** If a source is newer on disk than the artifact it should
   have produced (`.ixx` newer than `.hpp`/`.cpp`, or `.cpp`/header newer than `.obj`), it
   rebuilds regardless of hashes. This closes the "edited *during* a build" hole, where the
   cache could otherwise record a hash for an artifact built from older bytes.

Validated behavior: a comment in a 20-importer header rebuilds **nothing**; a one-line body
edit rebuilds **one** object; an interface change rebuilds **exactly** its real dependents; a
no-op build reports `0 compiled`.

---

## 5. Windows header handling (automatic — don't reimplement)

Because headers leak, Clever applies a compile prelude and macro hygiene:

- **Forced-include prelude:** every compile gets `-include winsock2.h -include windows.h
  -include commctrl.h` *before* the source. This guarantees `winsock2.h` precedes `windows.h`
  (no winsock1 redefinitions) and that the full `windows.h` (LPMSG, DLGPROC) and `commctrl.h`
  (HIMAGELIST, TBBUTTON) are present for OLE/shell headers pulled in transitively.
- **`-DNOMINMAX`** so `windows.h`'s `min`/`max` macros don't clobber `std::min`/`std::max`.
- **Per-file macro un-leak:** `#undef interface` always (combaseapi.h clobbers identifiers
  named `interface`); `#undef near`/`far` only in TUs that use them as identifiers and never
  reference `FAR`/`NEAR`/`FD_*` (so winsock's `FD_ZERO` still works). The `interface` undef is
  cpp-only — a header doing it would strip the macro before a later Windows header needs it.

**The one thing the prelude *breaks*:** a source's own `#define UNICODE` in its global module
fragment runs *after* the forced `windows.h`, so it's too late. That is why `UNICODE`/
`_UNICODE` must come from the **manifest** for Win32 GUI targets (see Agent-Guide §7).

---

## 6. Debug + error mapping via `#line`

Generated `.cpp`/`.hpp` carry `#line` directives back to the original `.ixx`:

- The `.cpp` emits `#line <orig> "<abs .ixx>"` before each relocated body.
- The `.hpp` emits a top `#line 1` and (for line-count fidelity) handling around each
  relocated declaration.

Effect: **clang diagnostics and the PDB reference the `.ixx` you edit**, not the generated
files. Breakpoints set in `.ixx` bind; error messages point at `.ixx:line`. This is why you
must fix the `.ixx`, never the generated file.

*(Known cosmetic issue: the line-preservation can leave large blank runs in `.hpp`; a
`#line`-resync fix is proposed but not implemented. Doesn't affect correctness.)*

---

## 7. Resources (debug = disk-load)

`File("path")` is the resource marker. Clever lowers it to `Resource::FromFile(__FILE__,(args))`
— a **runtime disk read** (`./`-relative resolves next to the source via `__FILE__`/`#line`,
else against `PROJECT_ROOT`), via the **Win32 API** (deliberately *not* `<fstream>`, which would
pull the whole C stdio/locale UCRT surface into the link). Bytes are cached for the program's
life and re-read when the file's mtime changes; `Resource` is a non-owning `{data,size}` view.

Nothing is embedded, so editing a resource needs no rebuild (and hot-reloads on next use). The
old atlas system (a generated `Files.ixx` module + `Create_Resource_Modules.py`) was **removed**.

**Embed mode** (a config with `"resources": "embed"`, e.g. `release`): a `File("literal")` whose
path resolves at transpile time becomes `Resource{ clever_res::<key>, <key>_size }`, where
`<key> = res_key(abs path)`. Each generated file that does this starts with a one-line `extern`
declaration of its keys (no shared header, so no ripple). Per **exe**, `xbuilder._resource_units`
writes one `xpp/_clever_res/<Target>.res.cpp` (`generate_resource_units`) defining every resource
its sources and its `depends`' sources embed, each once, and links its object
(`_generated_objects`). Text without CR/NUL is a raw string literal; anything else octal escapes.
A non-literal argument or a missing file keeps the disk lowering. The result needs no source tree.
Invariant: `Resource` is always a non-owning view: disk = the cache owns the bytes, embed = a
static array does.

---

## 7. The manifest as the single source of truth

`clever.json` is Clever's analogue of `CMakeLists.txt`: compiler/ar/ranlib, language
standard, and per-target include dirs, defines, compile flags, sources, output, link recipe.
It is **generated once** from an existing CMake build (`clever init` harvests
`compile_commands.json` for flags and the Ninja link edges), then committed and hand-edited.
After that, **no CMake is needed to build** — link libraries are resolved to absolute paths
at init time.

See [Manifest-Reference.md](Manifest-Reference.md) for the full schema.

---

## 8. Implementation gotchas (for modifying Clever)

- **libclang byte offsets vs Python char indices** — round-trip through `latin-1` so 1 char
  == 1 byte. Mandatory whenever mixing libclang offsets with Python slicing.
- **libclang-18 returns module-purview decls as one opaque `UNEXPOSED_DECL`.** Clever parses
  a *de-modularized* view (strip `module;`/`export module X;`, neutralize `import`, strip
  leading `export`, parse as `-x c++`) to see the real decls.
- **`cursor.mangled_name` segfaults** the pinned libclang — never call it; key on USR +
  signature-text hashes.
- **Definition relocation** splits an in-class definition into a declaration (kept in the
  `.hpp`) and a qualified out-of-line definition (moved to the `.cpp`); `inline` is stripped
  from the kept declaration (else the externalized symbol is undefined at link); a trailing
  return type is used for members so nested return types resolve in class scope; default
  arguments are stripped from the out-of-line definition.
- **Line-number preservation** matters for `#line` accuracy — edits should preserve newline
  counts or emit compensating directives.
- **Package layout:** entry `clever.py` → `from source.cli import main`. Internal modules use
  relative imports. If the package is renamed, only `clever.py`'s import line changes.
