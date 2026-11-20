# `clever.json` Reference

The manifest is Clever's project definition — the analogue of `CMakeLists.txt`. Its
**directory is the project root**, and `.clever/` is created beside it. Paths inside it are
resolved relative to that directory, or may be absolute.

This is the exhaustive field reference. For the *philosophy* of how `configs` combine, read
[Agent-Guide.md](Agent-Guide.md) §6 — it is the most common source of mistakes.

---

## Top-level shape

```jsonc
{
  "project": "MyApp",
  "compiler": { … },
  "comprehend": { "extra_args": [ … ] },
  "configs":  { "<name>": { … }, … },   // optional: named build variants
  "defaults": { … },                     // optional: shorthand-invocation policy
  "targets":  [ { … }, … ]
}
```

---

## `compiler`

```jsonc
"compiler": {
  "cxx":    "…/clang.exe",
  "ar":     "…/llvm-ar.exe",
  "ranlib": "…/llvm-ranlib.exe",
  "std":    "c++23",

  // Optional driver policy. Omitting these preserves Clever's historical
  // Windows/clang behavior. Set them explicitly for another GNU-style driver.
  "transpile_flags": ["-DNOMINMAX"],
  "force_includes": ["winsock2.h", "windows.h", "commctrl.h"],
  "link_prelude": ["-nostartfiles", "-nostdlib"],
  "link_postlude": ["-Xlinker", "/MANIFEST:EMBED",
                     "-Xlinker", "/version:0.0"]
}
```

The toolchain. `cxx` drives both compile and link. `ar`/`ranlib` archive static libraries.
A `config` may override individual `compiler` fields (e.g. a cross-compiler).

`transpile_flags` are appended when Clever parses and classically compiles transpiled
sources. `force_includes` names headers passed as repeated `-include <header>` pairs during
classic compilation. `link_prelude` is placed immediately after the compiler command;
`link_postlude` is placed after the output/PDB/import-library arguments. Supplying empty
lists disables the Windows defaults, which is appropriate for GNU-style cross-compilers
such as `avr-g++`.

## `comprehend`

```jsonc
"comprehend": { "extra_args": ["-D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH"] }
```

Extra args used **only** when libclang parses for transpilation (never for codegen). The
mismatch define is needed because the pinned libclang is older than the build compiler and
the MSVC STL otherwise hard-errors — harmless since Clever only parses.

---

## `targets[]`

Each target is one library or executable.

```jsonc
{
  "name": "Rev",
  "kind": "static",                 // "static" | "exe"
  "include_dirs": [ "…/src", "…" ],
  "defines": [ "GLEW_STATIC", "UNICODE", "_UNICODE", "_DLL", "_MT" ],
  "compile_flags": [ ],             // KEEP config-neutral (see Agent-Guide §6)
  "sources": [ … ],                 // see "Sources & globs" below
  "output": "Rev/Rev.lib",

  // exe-only fields:
  "depends": [ "Rev" ],             // intra-manifest target deps (build order + link)
  "link_libraries": [ "…/x.lib", "-lopengl32.lib", "-luser32", … ],
  "link_flags": [ "-Xlinker", "/subsystem:console", "-fuse-ld=lld-link" ],
  "implib": "App/App.lib",
  "pdb":    "App/App.pdb",
  "post_build": "…applocal.ps1 …"   // e.g. vcpkg DLL copy
}
```

Key points:

- **`defines` / `compile_flags` should hold only what is common to every build.** Anything
  variant-specific belongs in a `config`. Putting `DEBUG`/`-O0`/`-g` here and then adding a
  `release` config produces clashes, because configs **append** (they do not replace).
- **`UNICODE`/`_UNICODE` go on the target** for Win32 GUI code — not in a config — because
  every config compiles the same code, and the source's own `#define UNICODE` is defeated by
  Clever's force-include prelude.
- **`depends` is intra-manifest only.** It expresses "this exe links that static lib in this
  same manifest." There is **no** cross-manifest dependency mechanism — if project A needs
  project B's output, make them two `targets` in **one** manifest.
- `output`/`implib`/`pdb` are relative to the build dir (`.clever[/<config>]/out/…`).

### Sources & globs

`sources[]` entries may be mixed freely:

```jsonc
"sources": [
  "main.cpp",                                    // literal path (relative or absolute)
  "C:/abs/path/Window.ixx",                      // absolute literal
  "source/**/*.ixx",                             // glob string (auto-detected)
  { "glob": "Rev/src/**/*.ixx",                  // glob object with excludes
    "exclude": ["*.mac.ixx", "*.metal.ixx",
                "*.vulkan.ixx", "*.lnx.ixx", "*.linux.ixx"] }
]
```

- A glob is detected by glob magic (`* ? [`). Plain paths are kept literally.
- **`exclude`** patterns (per-glob, plus an optional target-level `exclude`) match against the
  absolute path, the manifest-relative path, **or** the bare filename — so `*.mac.ixx` (by
  suffix), `**/Vulkan/*` (by folder), and full paths all work.
- **You almost always need excludes on a cross-platform tree.** `**/*.ixx` will otherwise pull
  in every OS/backend variant. The markers differ per project — inspect the tree.
- Globs are expanded once at load time, de-duplicated, and sorted (deterministic). Everything
  downstream still sees a flat path list. Literal entries are kept verbatim (so existing build
  caches aren't disturbed).

---

## `configs` (named build variants)

```jsonc
"configs": {
  "debug":   { "defines": ["DEBUG","_DEBUG"], "compile_flags": ["-O0","-g","-Xclang","-gcodeview","-Xclang","--dependent-lib=msvcrtd"] },
  "release": {
    "defines": ["NDEBUG"],
    "compile_flags": ["-O3","-g","-Xclang","-gcodeview","-Xclang","--dependent-lib=msvcrt"],
    "targets": {
      "App": {
        "link_libraries": ["vcpkg_installed/x64-windows/lib/Dependency.lib"],
        "link_flags_add": ["-s"]
      }
    }
  }
}
```

Selected with `--config <name>`. Effects:

- **You must select a config to build.** The CRT (`--dependent-lib=msvcrtd`) lives here, not on
  the base target, so a config-less `transpile ./clever.json` links no C runtime →
  `undefined symbol: mainCRTStartup` + `__imp_` UCRT errors. Always `--config debug` (or the
  shorthand, which applies `defaults.config`).
- **Output isolation:** artifacts go to `.clever/<name>/` (own `xpp/`, `obj/`, `out/`, cache),
  so configs never collide.
- **Flag application — APPEND, not override:** a config's `defines` are unioned onto the
  target's; its `compile_flags` are concatenated **after** the target's; its `link_flags` are
  appended to exe targets; a `compiler` object is merged over the global compiler.
- **`resources`:** `"disk"` (default: `File(...)` reads from disk at runtime, hot reload) or
  `"embed"` (`File("literal")` bytes are compiled into each exe; see How-It-Works §7). Set it
  on `release` for a binary that runs without the source tree.
- **Per-target overrides:** a config's `targets` object is keyed by target name. The list
  fields `include_dirs`, `defines`, `compile_flags`, `depends`, `link_libraries`, and
  `link_flags` replace the base target field. Add `_add` to append instead, for example
  `link_libraries_add`. Unknown targets, fields, and non-list values are errors. This is how
  debug/release variants select mutually exclusive dependency libraries without passing both
  variants to the linker.
- Because it appends, **a config cannot remove a target flag.** Keep the target neutral and
  let configs own the differences, or use a per-target replacement. For "last-wins" flags
  (`-O`) the config wins; for additive ones (`-g`, `--dependent-lib`) the target's value
  persists, which is why it must not carry variant-specific ones.

**Behavioral notes (don't get surprised):**

- If `configs` exists and you pass a `--config` name that isn't in it → **error** (typo guard),
  listing the available names.
- If there is **no** `configs` map, `--config foo` just isolates the folder `.clever/foo/`
  with the base flags (no flag changes, no error).
- A `release` that keeps `_DEBUG` + a debug CRT (`msvcrtd`) is intentional when the project's
  linked deps (vcpkg/freetype/glew) are debug builds — it's "RelWithDebInfo on the debug CRT."
  A *true* release needs the release CRT (`msvcrt`, drop `_DEBUG`) **and** release deps.

---

## `defaults` (shorthand-invocation policy)

```jsonc
"defaults": {
  "command": "transpile",   // what `clever <manifest>` runs (default: "transpile")
  "jobs": 8,
  "config": "debug",
  "target": "App",
  "no_embed": true,
  "run": false,
  "verbose": false
}
```

Lets you invoke `clever clever.json` (or bare `clever` using `./clever.json`) instead of
typing the full command. The stored command + flags are applied; **any trailing CLI args
override them** (`clever clever.json --config release` beats the stored `debug`). The default
flags are only emitted for `transpile`/`build` commands.

---

## Minimal correct examples

**A config-neutral target + debug/release (the pattern to copy):**

```jsonc
{
  "targets": [{
    "name": "App", "kind": "exe",
    "defines": ["GLEW_STATIC","PLATFORM_OPENGL","UNICODE","_UNICODE","_DLL","_MT"],
    "compile_flags": [],
    "sources": [ { "glob": "source/**/*.ixx" }, "main.cpp" ],
    "output": "App/App.exe", "depends": ["Rev"]
  }],
  "configs": {
    "debug":   { "defines": ["DEBUG","_DEBUG"], "compile_flags": ["-O0","-g"] },
    "release": { "defines": ["NDEBUG","_DEBUG"], "compile_flags": ["-O3","-g"] }
  },
  "defaults": { "command": "transpile", "jobs": 8, "no_embed": true, "config": "debug" }
}
```
