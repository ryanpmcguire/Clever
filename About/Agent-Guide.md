# Guide for Agents

You are an AI agent. You probably have **no prior context** on this project, and you are
capable of confidently doing something destructive or wrong. This document exists to stop
that. Read it completely before you run or change anything.

The tone here is blunt on purpose. None of the rules below are stylistic preferences — each
one corresponds to a real mistake that is easy to make and annoying to undo.

---

## 1. Cardinal rules (violating these causes real damage)

1. **NEVER edit files under `.clever/`.** Everything there (`xpp/`, `obj/`, `out/`,
   `xbuild-cache.json`) is **generated** from your `.ixx`/`.cpp` sources and will be
   silently overwritten on the next build. Editing `.clever/.../Foo.cpp` to "fix" an error
   is always wrong — fix the original `.ixx`, then rebuild.

2. **NEVER run `clever init` on a hand-tuned `clever.json` without backing it up first.**
   `init` *regenerates* the manifest from a CMake build tree and **discards anything a human
   added by hand**: `configs`, `defaults`, glob `sources` (it rewrites them as flat explicit
   lists), and manually-added defines like `UNICODE`. If you run `init`, you can destroy
   hours of tuning. If you think you need `init`, stop and ask, or `cp clever.json clever.json.bak` first.

3. **Identify *which* `clever.json` you are building.** A repo can contain several
   (`CAM/clever.json`, `MachineController/clever.json`, a root one, …). They are independent
   projects. Building the wrong one wastes time and produces confusing errors. The manifest
   you pass on the command line is the one that is built; `.clever/` lands next to *it*.

4. **Do not "fix" generated code, macro expansions, or `#line` directives you see in
   `.clever/`.** They are correct by construction. If something looks wrong there, the bug is
   in the *transpiler* or the *manifest*, not in the generated file.

5. **Do not run the built application yourself if it is a GUI/OpenGL app**, and in general do
   not assume the user wants it launched. Your job is usually to make it **compile and link**.
   Verify with a build; let the user run it. (See §4.)

---

## 2. How to invoke Clever (the only commands you need)

Clever is a Python program. The entry point is `clever.py`; the package is `source/`.

```sh
# Primary build command (transpile modules -> .hpp/.cpp -> compile -> link):
python <path-to>/clever.py transpile ./<Project>/clever.json --config debug -j8 --no-embed

# Shorthand (applies the manifest's "defaults" policy, incl. its config -- see Manifest-Reference.md):
python <path-to>/clever.py ./<Project>/clever.json
python <path-to>/clever.py            # uses ./clever.json in the current directory
```

- `transpile` is the **normal build command**. It is CMake-free and module-free. Use it.
- `build` is an **older, module-based path** (real `.pcm` BMIs). Unless you were explicitly
  told to, **do not use `build`** — use `transpile`.
- **ALWAYS pass `--config debug`** (or use the shorthand, which applies it via `defaults`).
  The CRT selection (`--dependent-lib=msvcrtd` or `msvcrt`) lives in the debug/release
  **configs**. Configs may also carry a `targets` map: supported target list fields replace
  their base value, while a field ending in `_add` appends. Use this for mutually exclusive
  debug/release dependency libraries. The CRT selection does not live in the
  base target. Building with **no** `--config` produces a binary with no C runtime → the link
  fails with `undefined symbol: mainCRTStartup` and a wall of `__imp_` UCRT symbols. That looks
  like a real error but is **purely this mistake**. (Output goes to `.clever/<config>/`.)
- `-j8` (or `-jN`) sets parallelism. Always pass it; cold builds are much faster.
- `--no-embed` skips a now-legacy resource pre-step (a no-op today; resources load from disk at
  runtime — see §7). Pass it unless told otherwise.
- `--run [--target T]` runs the exe afterward. **Do not add `--run`** unless you intend to
  launch the app (and re-read rule §1.5).

There is **no `--force` on `transpile`.** To force a clean rebuild, delete the build dir
(see §5).

### Where to run it from

You can run Clever from anywhere; what matters is the **manifest path** you pass. The
manifest's *directory* is treated as the project root, and `.clever/` is created beside it.
(If a project has its own house style — e.g. "always run from repo root" — follow it.)

---

## 3. The safe build-and-fix loop

This is the workflow to use when asked to "make it build" or "fix the errors":

1. **Build, capturing output:**
   ```sh
   python <clever>/clever.py transpile ./Proj/clever.json --config debug -j8 --no-embed > build.log 2>&1
   ```
2. **Check the result:** the last line is `Transpiled build OK. …` or `Transpiled build failed.`
3. **If it failed, find the failing files and the error classes** (do not eyeball a 5000-line log):
   ```sh
   grep -a "^FAILED:" build.log
   grep -aoE "error: .*" build.log | sed -E "s/'[^']*'/'X'/g; s/[0-9]+/N/g" | sort | uniq -c | sort -rn | head
   ```
4. **Get the ordered first error of one failing TU** (errors cascade; the *first* matters):
   compile its generated `.cpp` standalone with `-ferror-limit=1`. (See Troubleshooting.md
   for the exact recipe.)
5. **Fix the real cause** — usually in the `.ixx` source or the manifest, occasionally in the
   transpiler. Then rebuild. Repeat.

**Errors point at `.ixx` files, not the generated `.cpp`.** Clever emits `#line` directives,
so clang reports `…/Foo.ixx:line:col: error: …` even though it compiled a generated `.cpp`.
This is correct and intended — go fix `Foo.ixx` at that line.

---

## 4. "Verify it compiles" — the most common task

If you changed C++ source and need to confirm it still builds, the canonical check is a
transpile with no run:

```sh
python <clever>/clever.py transpile ./Proj/clever.json --config debug --no-embed -j20
```

- A link-step **"permission denied" on the `.exe`** does **not** mean your code is broken —
  it means the app is open and holding the file lock. That is not a compile error. Retry
  after the app is closed.
- Do **not** add `--run`. Do **not** launch a GUI app to "make sure." Compiling + linking is
  the verification.

---

## 5. Incrementality — trust it, don't fight it

Clever is incremental on two independent layers:

- **Content hashes:** a source re-transpiles only if its bytes or parse flags changed; an object
  recompiles only if its `.cpp` hash, its flags, or a header in its depfile changed. (Resources
  are read from disk at runtime now, so editing a resource is *not* a build input — see §7.)
- **A make-style mtime guard:** if a source is *newer on disk* than the artifact it should
  have produced, it rebuilds regardless of hashes. This exists so an edit made *during* a
  build can never be silently skipped.

Consequences for you:

- **Do not delete `.clever/` "to be safe" before every build.** Incremental builds are fast
  and correct; nuking the cache just wastes minutes.
- **To force a genuine clean rebuild** (rare — only if you suspect corruption), delete the
  specific build dir:
  ```sh
  rm -rf ./Proj/.clever/debug      # clean rebuild of just the 'debug' config
  rm -rf ./Proj/.clever            # clean rebuild of everything (all configs)
  ```
- A no-op build (nothing changed) should report `0 compiled`. If it keeps rebuilding things
  with no edits, that's a bug worth reporting — not something to paper over by deleting the
  cache.

---

## 6. Configs (debug/release/…) — the #1 conceptual trap

Named configs are stored under the manifest's top-level `configs` map and selected with
`--config <name>`. **Config flags are APPENDED to the target's flags — they do not override
or remove them.** This is the single most misunderstood thing about Clever.

- **Union of defines.** `release` can *add* `NDEBUG`, but it **cannot remove** a `DEBUG` the
  target defines. If the target defines `DEBUG` and `release` adds `NDEBUG`, you get **both**
  — a clash.
- **Concatenated flags, target-first.** For "last-wins" flags like `-O`, the config wins
  (`-O0` target + `-O3` config ⇒ `-O3`). But a config **cannot remove** a target's `-g` or
  `--dependent-lib=…`.

**Therefore: keep the target config-neutral.** Put only what *every* build shares on the
target (include dirs, `UNICODE`/`_UNICODE`, `_DLL`/`_MT`, common defines). Put everything
variant-specific (`DEBUG`/`NDEBUG`, `-O0`/`-O3`, `-g`, CRT selection) in the `configs`. If
you are asked to "add a release config" and the target carries `DEBUG`/`-O0`, **move those
into a `debug` config first**, don't just bolt `release` on top.

See Manifest-Reference.md for a correct config-neutral example.

---

## 7. Windows specifics you must not forget

Clever flattens module isolation into headers, which resurrects classic Windows-header
problems. Clever already handles most, but **two require manifest cooperation**:

1. **`UNICODE`/`_UNICODE` must be in the manifest** for any target compiling Win32 GUI code.
   Source files often self-define `UNICODE` in their global module fragment, **but Clever
   force-includes `<windows.h>` before the source is read, which defeats that self-define.**
   So the API resolves to the ANSI variants and you get errors like:
   ```
   cannot initialize a variable of type 'LPCWSTR' with an rvalue of type 'LPSTR'
   ```
   The fix is **never** to edit the generated file — it is to ensure `UNICODE` and `_UNICODE`
   are in the **target's** `defines` in `clever.json`.

2. **Globs over a cross-platform tree pull in the wrong OS/backend variants.** A glob like
   `Rev/src/**/*.ixx` will sweep `*.mac.ixx`, `*.metal.ixx`, `*.vulkan.ixx`, `*.lnx.ixx`,
   `*.linux.ixx`, etc. You must add `exclude` patterns for the inactive platforms/backends.
   The exact markers vary per project — check the source tree, don't assume.

Other Windows leakage (the `near`/`far`/`interface` macros, `min`/`max`, the
winsock2-vs-windows.h ordering) is handled automatically by Clever's compile prelude. You do
not need to do anything for those, and you should not try to.

### Resources are read from disk (debug mode)

`File("path")` in source is the resource marker. Clever lowers it to a **runtime disk read**
(`Resource::FromFile`), which resolves `./`-relative paths next to the source file and others
against `PROJECT_ROOT`, reads via the Win32 API, and caches the bytes for the program's life
(`Resource` is a non-owning view). Consequences:

- **Editing a resource (shader, font, svg) needs NO rebuild** — it's re-read at runtime (the
  file even hot-reloads on its next use, since the cache re-reads on mtime change). Do not
  rebuild to "pick up" a changed asset.
- For resources to load at runtime, the manifest's **`PROJECT_ROOT` define must point at the
  tree that actually contains them** (and `./`-relative ones must sit beside their `.ixx`).
- There is **no atlas** anymore. Don't look for or regenerate a `Files.ixx` — it's gone.
  A config may set `"resources": "embed"` (typically `release`): `File("literal")` bytes are then
  compiled into the exe (How-It-Works §7). Editing a resource then needs a rebuild of that config.
  App assets must go through `File("...")` with a literal path to be embedded.
- `Resource::FromFile` must NOT use `<fstream>` — that drags the whole C stdio/locale UCRT
  surface into the link. It uses Win32 (`CreateFileW`/`ReadFile`) on purpose; leave it that way.

---

## 8. The complete list of dumb things — do NOT do these

- ❌ Build with **no `--config`**. *(CRT lives in the configs → `mainCRTStartup`/`__imp_` UCRT link errors. Pass `--config debug` or use the shorthand.)*
- ❌ Edit a file under `.clever/` to fix a compile error. *(Fix the `.ixx`.)*
- ❌ Rebuild to "pick up" a changed resource/shader. *(Resources read from disk at runtime — no rebuild needed.)*
- ❌ Run `clever init` on a tuned manifest. *(It wipes `configs`/`defaults`/globs/UNICODE.)*
- ❌ Use the `build` subcommand for a normal build. *(Use `transpile`.)*
- ❌ Add `--run` / launch a GUI app to "verify." *(Compiling + linking is the verification.)*
- ❌ `rm -rf .clever` before every build. *(Incremental builds are correct; you're wasting time.)*
- ❌ Put `DEBUG`/`-O0`/`-g` on the target and then "add a release config." *(Configs append; you'll get `DEBUG`+`NDEBUG`.)*
- ❌ Create a new Windows manifest without `UNICODE`/`_UNICODE` on the target.
- ❌ Write `"glob": "**/*.ixx"` with no `exclude` on a cross-platform tree.
- ❌ Assume a parent `clever.json` builds a nested child `clever.json`. *(It does not; they're independent.)*
- ❌ Assume two manifests can depend on each other. *(Cross-project deps must be multiple
  `targets` in ONE manifest, via `depends`.)*
- ❌ Treat a link-step "permission denied" on the exe as a code error. *(The app is open.)*
- ❌ "Fix" a clang error by changing the generated `.cpp`'s `#line` numbers.
- ❌ Conclude UNICODE is missing because a source "doesn't define it" — it does, but the
  force-include defeats it; the fix is the manifest.
- ❌ Commit `.clever/` or `__pycache__/` to git. *(They're build artifacts; gitignore them.)*
- ❌ Run a second build in parallel against the same manifest/config. *(One build per
  `.clever/<config>` at a time.)*

---

## 9. If you are *modifying Clever itself* (the Python under `source/`)

Most agents will only *use* Clever. If you are changing its internals, read
[How-It-Works.md](How-It-Works.md) first, and respect these:

- **libclang offsets are UTF-8 *byte* offsets; Python indexes by character.** Clever round-
  trips through `latin-1` (`raw = bytes.decode("latin-1")`, write back with
  `text.encode("latin-1")`) so 1 char == 1 byte. If you slice source with libclang offsets
  **without** preserving this, you will garble any file containing non-ASCII (e.g. a comment).
- **Edits to source text must preserve line numbers** where `#line` accuracy depends on it,
  or emit a compensating `#line`. Adding/removing lines silently desyncs debug mapping.
- **`cursor.mangled_name` SEGFAULTS** the pinned libclang. Don't call it.
- The transpiler must keep one rule sacred: **the wire format (here, the lowered C++) appears
  in exactly one place.** Don't scatter generation logic.
- After changing transpiler logic, **force a clean re-transpile** (`rm -rf .clever/<cfg>`) —
  content hashes won't notice that the *generator* changed, only that sources didn't.

---

## 10. Quick FAQ

**Q: The build says a file in `.clever/release/xpp/…` has an error. Do I edit that file?**
No. That's generated. The error message's `#line` points at the real `.ixx` — edit that.

**Q: I changed the manifest's flags but nothing rebuilt.**
Flag changes are captured in the object cache signature and *should* trigger recompiles. If
you changed the *transpiler* (not the manifest), content hashes won't notice — delete
`.clever/<config>` to force a clean pass.

**Q: `release` fails but `debug`/base works.**
Almost always the config/target append trap (§6) or a stale tree. Check whether the target
carries debug-only flags that `release` can't remove, and that `UNICODE` is on the *target*
(so every config inherits it). Then try a clean `.clever/release`.

**Q: Where do I add UNICODE — target or config?**
Target. It is not debug/release-specific; every config compiles the same Win32 code.

**Q: Two `clever.json` files reference the same `Rev/` sources. Is that a problem?**
No correctness problem — each builds its own copy into its own `.clever/`. It's just
redundant work; Clever has no shared cross-project artifact cache.

**Q: Should I run `clever init` to "set up" a project?**
Only for the very first generation from an existing CMake build, and only if there's no
hand-tuned manifest to lose. Treat `init` as destructive.
