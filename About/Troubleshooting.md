# Troubleshooting

Start here when a build fails. The golden rule: **find the *first ordered* error of a
*single* failing translation unit.** Errors cascade — the 200th "unknown type name" is
usually a consequence of the 1st error in some header. Do not try to read a 5000-line log
linearly.

---

## Step 1 — capture and triage

```sh
python <clever>/clever.py transpile ./Proj/clever.json --config debug -j8 --no-embed > build.log 2>&1

grep -a "^FAILED:" build.log                       # which TUs failed
grep -aoE "error: .*" build.log \
  | sed -E "s/'[^']*'/'X'/g; s/[0-9]+/N/g" \
  | sort | uniq -c | sort -rn | head               # distinct error *classes*
```

The normalized `uniq -c` view tells you whether you have one root cause repeated 300 times or
several distinct problems.

## Step 2 — get the ordered first error of one failing TU

Compile that TU's generated `.cpp` standalone with the target's flags and stop at the first
error. The flags come from the manifest; the simplest reliable way is a tiny Python helper:

```python
import json, subprocess
from pathlib import Path
m = json.load(open("Proj/clever.json"))
t = next(t for t in m["targets"] if t["name"] == "Rev")   # the failing target
flags  = ["-D"+d for d in t["defines"]] + ["-I"+i for i in t["include_dirs"]]
flags += ["-DNOMINMAX", "-include","winsock2.h", "-include","windows.h",
          "-include","commctrl.h", "-std="+m["compiler"]["std"]]
cpp = next(Path("Proj/.clever/xpp").rglob("Foo.cpp"))     # the failing TU
p = subprocess.run([m["compiler"]["cxx"], *flags, "-x","c++",
                    "-fsyntax-only", "-ferror-limit=1", str(cpp)],
                   capture_output=True, text=True)
print(p.stderr[-2500:])   # shows the include stack + the single first error
```

The `-ferror-limit=1` output includes the `In file included from …` stack, which usually
points straight at the real cause.

---

## Common failures and their real causes

### `undefined symbol: mainCRTStartup` + a wall of `__imp_` UCRT symbols (fopen, nan, `__stdio_common_vsscanf`, …)

**Cause:** you built with **no `--config`**. The CRT selection (`--dependent-lib=msvcrtd`) lives
in the debug/release configs, not the base target, so a config-less build links no C runtime.
The TUs compile fine (0 `FAILED:`) — it's purely a link explosion.
**Fix:** build with **`--config debug`** (or the shorthand). This is *not* a real CRT/dependency
problem — don't start adding `--dependent-lib`/`nodefaultlib` flags chasing it. (Confirmed red
herring: with all source changes stashed, a config-less baseline fails identically.)

### `cannot initialize a variable of type 'LPCWSTR' … from 'LPSTR'` (and similar `IDC_*`)

**Cause:** `UNICODE` is not defined for the target, so `IDC_ARROW` etc. resolve to the ANSI
(`LPSTR`) variants. The source may self-`#define UNICODE`, but Clever's force-included
`windows.h` runs first and defeats it.
**Fix:** add `UNICODE` and `_UNICODE` to the **target's** `defines` in `clever.json`. **Not**
the generated file. **Not** a config (every config needs it).

### `unknown type name 'LPMSG' / 'HIMAGELIST' / 'DLGPROC'` (in Windows SDK headers)

**Cause:** windows-header ordering/lean issues — `windows.h` wasn't fully present, or
`commctrl.h` wasn't included, when an OLE/shell header needed those types.
**Fix:** this is what the force-include prelude (`winsock2.h`→`windows.h`→`commctrl.h`) is
for; it's automatic. If you see it, you are probably compiling **without** the prelude (e.g.
a hand-rolled standalone compile that forgot it). For a real Clever build it shouldn't occur.

### `redefinition of 'sockaddr' / 'fd_set' / …` or `expected identifier` in `ws2def.h`

**Cause:** `winsock1` (via `windows.h`) clashing with `winsock2`.
**Fix:** automatic via the prelude (winsock2 first). If reproducing standalone, include
`winsock2.h` before `windows.h`.

### `expected expression` where a variable named `near`/`far` is used

**Cause:** `windows.h`'s empty `near`/`far` macros ate the identifier.
**Fix:** automatic per-file `#undef` — but it's suppressed in TUs that also use `FAR`/`NEAR`/
`FD_*`. If a single TU genuinely needs both, that's a real conflict to resolve in source.

### `reference to 'Color' / 'Text' / 'Svg' is ambiguous`

**Cause:** the name is defined in two namespaces and both became visible via leaked
`using namespace` directives (modules hid this).
**Fix:** handled by qualify-on-transpile, which needs the manifest's per-file `requires` to be
known. If it persists, it's a transpiler/manifest issue, not something to fix in generated code.

### `name defined in alias declaration must be an identifier` / `expected '}' or end of enumerator`

**Cause:** the qualify pass over-qualified a name used as an identifier (an enum value or a
`using X =` alias LHS) rather than a type reference. This is a **transpiler bug** if you see
it — report it; don't patch generated files.

### `duplicate symbol` at link

**Cause:** a non-inline definition ended up in more than one TU — often a single-header
library's `#define …_IMPLEMENTATION` block leaking through a header.
**Fix:** transpiler-level (the impl block must live in exactly one `.cpp`). Not a manifest fix.

### Link: `permission denied` / `cannot open output file …exe`

**Cause:** the executable is running and holding a file lock. **This is not a code error.**
**Fix:** close the app and retry. Don't change code.

### `release` fails but `debug`/base builds

**Cause:** usually the config/target **append** trap — the target carries debug-only flags or
`DEBUG` that `release` can't remove, so you get `DEBUG`+`NDEBUG` or mismatched CRT — or a stale
`.clever/release` tree. Also check `UNICODE` is on the **target** (inherited by all configs).
**Fix:** make the target config-neutral (Agent-Guide §6), then `rm -rf .clever/release` and rebuild.

### Nothing rebuilds after I changed the transpiler / a generated-output rule

**Cause:** content hashes track *sources*, not the *generator*. Unchanged sources ⇒ reuse.
**Fix:** `rm -rf .clever/<config>` to force a clean re-transpile.

### A change I "made" doesn't appear in the binary

**Cause:** you edited a generated `.clever/…` file (it gets overwritten), or you built the
**wrong manifest**, or you didn't rebuild.
**Fix:** edit the `.ixx`; confirm the manifest path; rebuild. (The mtime guard prevents the
edited-during-build variant of this.)

---

## When the cause is genuinely in Clever

If you've isolated the first error and it is the transpiler emitting malformed C++ (not a
source or manifest problem), the fix belongs in `source/transpile.py` (or the relevant
module) — see [How-It-Works.md](How-It-Works.md) §8 for the invariants (latin-1 offsets,
line preservation, no `mangled_name`). After changing transpiler logic, **force a clean
re-transpile** so content hashes don't reuse stale generated files.
