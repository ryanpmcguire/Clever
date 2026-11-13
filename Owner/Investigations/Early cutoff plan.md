# Early cutoff plan (clever-owner, 2026-11-12)

> **2026-11-12 revision:** layer 1 is implemented in `Tools/CleverNew` (see `Layer 1 notes.md` there). Layer 2's name-matching design (§2 item 2, the §4 overload/ADL rows, steps 4-5) is **superseded by §7, AST-based**, on the user's ruling: "Tell it to use AST analysis".

Status: PLAN. No code changed. Evidence was gathered read-only from `App/.clever/debug/` (`xbuild-cache.json`, `timings.json`, `last-build.json`).

## 0. The important correction: C3DL does not build BMIs

The brief frames this in terms of BMIs. C3DL is built by `clever transpile` (`source/cli.py:207-244`, `XBuilder`), not by the modules builder (`builder.py` + `ladder.py`).
- Every `.xpp`/`.ixx` is lowered to a classic `.hpp` + `.cpp` pair (`transpile.py:713-829`).
- Every `import X;` and every `export import X;` becomes `#include "X.hpp"` *in the `.hpp`* (`transpile.py:745-750`). Private and re-exported imports are the same thing after lowering.
- In-class member bodies are relocated to the `.cpp` (`transpile.py:764-769`, `:818-823`). Everything else stays in the `.hpp`: free-function bodies, templates, inline and constexpr code, non-exported namespace-scope declarations, and every import.

So the role of "the BMI" is played by the **transpiled `.hpp`**, and "importers" are **every TU whose clang depfile lists that `.hpp`**: the *transitive* include closure, not the direct importers. The early-cutoff design must be built on that model. The symbol-level ladder (`ladder.py`: L0-L4, `_diff_interface`, the `idents` filter at `:207-222`) exists, but only `cmd_build` (the real-modules path) uses it. The transpile path never consults it (`cli.py:222-228` uses `light_scan` only).

## 1. Today's propagation rule (transpile path)

**Re-transpile.** A source is re-transpiled when its bytes, its parse flags or an embedded resource changed, or when its mtime is newer than its artifacts (`xbuilder.py:217-251`). Re-transpiling **always rewrites** both the `.hpp` and the `.cpp` (`transpile.py:810`, `:829`), even when the bytes are identical, so their mtime always moves.

**Object dirtiness.** `_obj_dirty` (`xbuilder.py:356-379`) rebuilds an `.obj` when any of these holds:
- its own `.cpp` sha changed;
- its flags changed;
- any header in its recorded depfile has a different sha (`:375`);
- **or any depfile header is newer than the `.obj` (`:377`).**

**Net rule.** Any byte-level edit to module M (a comment, a member body, anything) rewrites `M.hpp`. The mtime guard at `:377` then rebuilds **every TU that transitively includes `M.hpp`**, whether or not the header's content changed. The sha check at `:375` would have given content cutoff, but the mtime guard overrides it.

**Measured on the real App (debug config, 395 objects):**

| Edited module | Direct importers | TUs that include its `.hpp` (rebuilt per edit today) |
|---|---|---|
| `Procedure/AreaScan.xpp` | 2 (FindSamplePlane, CentreInView, both `export import`) | **49** |
| `Procedure/FindSamplePlane.xpp` | 1 (Bootstrap) | 47 |
| `Procedure/SamplePlaneSweep.xpp` | - | 51 |
| `Procedure/PoseScaleSample.xpp` | - | 54 |
| `Procedure/Base.xpp` | - | 78 |
| `Signal/Disc.xpp` | 4 | 57 |
| `Signal/Intensity.xpp` (hottest) | - | 97 |

- The last real build (`last-build.json`) compiled exactly **49** units after an AreaScan-area edit: AreaScan's closure, which includes all of `Gui/CalibrationView/**`, `DebugView`, `SettingsView`, `Gui.xpp`, `App.xpp` and `Main.xpp`.
- Mean compile time is 5.5 s per TU (median 4.9 s, `timings.json`, 483 entries), so that is about **270 CPU-s**, or roughly 35-70 s of wall time at -j4 to -j8.
- **What truly needed rebuilding:**
  - for a member-body edit (the common case in Procedure work): **1 TU** (`AreaScan.cpp`);
  - for an edit to a declaration that only FindSamplePlane and CentreInView name: about **3 to 5** TUs.

## 2. The principle

A TU needs recompiling only when **text it actually compiles has changed in a way that can affect it.** In the header model:

1. **Content cutoff (the "restat" layer).** If re-transpiling M produces a `.hpp` that is byte-identical (after normalisation) to the old one, no includer is affected. Cutoff is automatic and transitive: an includer of N that includes M is judged on M's sha directly, through its own depfile, so there is nothing to "propagate". This is ninja's `restat`, or Shake/Bazel early cutoff, applied to the header.
2. **Declaration cutoff (the semantic layer).** If `M.hpp` did change, an includer T is affected only if T can *observe* the changed declarations. Observing is decided conservatively by name: T, or any header T includes, names a changed declaration or a declaration that transitively depends on a changed one.

**How to decide "M's interface changed" after re-transpiling.** Hash a normalised `M.hpp`, with comments, whitespace and the `#line` / `// clever-transpiled` banners stripped (`cppstrip.normalize` already exists). Then:
- unchanged → stop;
- changed → compute per-declaration hashes with libclang over the `.hpp`. Each top-level and member declaration's normalised source text is hashed, its own body included, since anything still in the `.hpp` is interface by construction: inline, template, constexpr, consteval, default arguments, in-class initialisers.

## 3. The local-only import case (M imports L privately)

**Today.** `L.hpp` is `#include`d by `M.hpp`, so every includer of M has `L.hpp` in its depfile, and an L edit rebuilds them all.

**Under the plan:**
- **Layer 1:** an L member-body edit leaves `L.hpp` unchanged, so only `L.cpp` rebuilds. M is untouched too.
- **Layer 2:** an L declaration change rebuilds `L.cpp`, `M.cpp` (if it names the changed declaration) and any other includer that names it. M's includers that never name L's changed declarations, directly or through an M declaration that depends on them, are cut off.
- **Layer 3 (optional, later): demote private includes.** For a non-`export` `import L;` in M, if the relocated `M.hpp` references none of L's declared names, emit the `#include` in `M.cpp` instead of `M.hpp`. This is the true "local-only import", and it removes L from M's includers' depfiles altogether.
  - It is sound only when the libclang reference check is complete, so it ships last, behind its own shadow check.
  - It also matches module semantics better: a non-exported import is not visible to M's importers.
- **`export import L` (re-export chains).** It stays in the `.hpp` as it does today. Layers 1-2 already make the chain cut off wherever the re-exported surface did not change, because each TU is judged against L's sha and L's declaration hashes directly, not against M's.

## 4. Correctness hazards (never under-build; when in doubt, rebuild)

| Hazard | Handling |
|---|---|
| Templates, inline, constexpr, consteval, default arguments, in-class initialisers | They stay in `.hpp` and are hashed as part of the declaration text, so a change counts as an interface change. |
| Class layout (a member added or reordered) | The class declaration hash changes. Every TU naming the class, *or naming any declaration whose text references the class* (fixed point over the header's declaration-reference graph), rebuilds. |
| Overloads and ADL (a new overload changes resolution without the caller's text changing) | Match by **unqualified name**, not by USR. Adding `f(int)` rebuilds every TU naming `f`. Operators are matched as `operator` + symbol, and any operator change also marks every TU naming the operator's class. |
| Specialisations and deduction guides | Matched by primary template name. |
| Macros (`#define` in `.hpp`; modules don't export them, but the transpiled headers do leak them: `xbuilder.py:157`, managed.hpp `File` macro) | Any change to a macro or preprocessor line in a `.hpp` means a **full includer cascade** (today's behaviour). |
| Collision-qualify pass rewrites `.hpp`/`.cpp` after transpile (`xbuilder.py:336-350`) | Hash *after* qualify. A qualify-induced change is a real change. |
| Namespace-scope variables and `static` / anonymous-namespace entities in `.hpp` | Hashed as declarations. Each includer gets its own copy (ODR is per TU), so the by-name rule is sufficient. |
| ODR across TUs (two TUs built against different versions of an inline function) | This is exactly what declaration cutoff permits when a TU doesn't name the function. That TU then emits no definition of it, so there is no mismatch to link. Any TU that names it is rebuilt. Verified in shadow mode (below). |
| `.wip` exclusions | They are not in `rels`, so they're never hashed or built. A rename that drops `.wip` makes a NEW file, so a full build of that file plus a sha change in whichever headers now include it. No special case. |
| Per-file flags (`-O3` etc., `_flags_sig`) | Unchanged: a flags change rebuilds that TU. A flags change on the *provider* doesn't change its `.hpp` text, which is correct, because a header is compiled under the includer's flags. |
| libclang parse incomplete (PARSE_INCOMPLETE, error recovery drops bodies, as noted at `ladder.py:159-164`) | If the `.hpp` parse reports errors, or a declaration's extent is missing, treat the **whole header** as changed and do a full includer cascade. |
| Race: a header edited during a build | Keep the guard's *purpose* but make it content-based. Re-hash the depfile headers at compile start, and record those hashes rather than the ones taken after compiling. The `:377` mtime rule goes, because it is what destroys cutoff. |
| BMI determinism (real-modules path only) | clang 20 BMIs embed source paths and a signature. They are not guaranteed byte-identical, and clang rejects importers whose recorded BMI changed. The modules path therefore needs a normalised-interface hash, not a BMI byte hash, and can't skip recompiling importers once a BMI is rewritten unless the BMI is restored byte-identically. Out of scope here, because C3DL doesn't use that path. |

## 5. Verification: shadow mode before switching

1. **Layer 1 has no shadow risk.** Write-if-changed for `.hpp`/`.cpp`, plus dropping the dep-mtime clause, is pure content hashing. ninja and make users rely on it daily.
2. **Layer 2 shadow (`--cutoff=shadow`).**
   - For each build, compute both sets: today's (depfile sha) and the cutoff set. Build **today's** set, and log every TU that cutoff would have skipped.
   - For each skipped TU that today's rule did rebuild, compare the new `.obj` with the previous `.obj` after stripping timestamps and debug info (`llvm-objcopy --strip-debug`, then hash the `.text`/`.data`/`.rdata`/symbol tables). Identical means cutoff was right. Different means a **disagreement**: log it to `.clever/<cfg>/cutoff-shadow.jsonl` with the changed declarations and the TU's identifiers.
   - Switch on only after N ≥ 50 real builds with zero disagreements. Then keep an occasional `clever transpile --verify-cutoff` that rebuilds the skipped set into a scratch dir and diffs it.
3. **Unit tests in `Tools/Clever/tests/`.** Use synthetic two- and three-module projects covering each row of §4: member-body edit, template body, default argument, class member added, overload added, macro changed, private versus export import, a parse error. Each test asserts both the rebuild set and that the shadow diff finds no disagreement.

## 6. Implementation steps, effort, risks

| # | Step | Where | Effort | Expected effect |
|---|---|---|---|---|
| 1 | Write `.hpp`/`.cpp` only if the bytes differ (or normalised hash differs). Hash after the qualify pass. | `transpile.py:810,829`, `xbuilder.py:336-350` | 0.5 day | Lets content cutoff happen. |
| 2 | Replace the dep-mtime clause (`xbuilder.py:377`) with sha-at-compile-start recording. Keep the `.cpp`-newer-than-`.obj` structural guard (`:372`). | `xbuilder.py:356-447` | 0.5 day | **Member-body and comment edits: 49 → 1 TU.** |
| 3 | Tests for 1-2, then measure. | `tests/` | 0.5 day | |
| 4 | Per-declaration hashes plus a reference graph for each `.hpp` (libclang, cached by `.hpp` sha). Per-TU identifier set from its `.cpp` and its own `.hpp` (reuse `comprehend`'s `idents`). | new `source/interface.py` (one concept, one file) | 2-3 days | |
| 5 | Declaration cutoff in `_obj_dirty`, behind `--cutoff=off\|shadow\|on`. Shadow logging and `.obj` diff. | `xbuilder.py` | 1-2 days | Declaration edits: about 49 → 3-10 TUs. |
| 6 | Shadow period on real work; fix disagreements by making the rule *more* conservative. | - | about 1-2 weeks elapsed | |
| 7 | (Optional) Demote private imports to `.cpp`. | `transpile.py:745-750` | 1-2 days plus shadow | Removes L from M's includers' depfiles. |

**Risks**
- (a) **Under-build from a missed observation path** (layout, ADL, implicit conversions, CTAD). Mitigated by name-level matching, the reference-graph fixed point, macro means full cascade, parse-error means full cascade, and the shadow `.obj` diff.
- (b) **libclang cost.** One extra parse of each *changed* `.hpp` only, cached by sha; transpile already pays a parse per changed source.
- (c) **Steps 1-2 interact with the Notebook's 2026-11-07 race fix.** Sha-at-start keeps that property; it needs its own test.
- (d) **Layer 3 can break compiles** when a body-only include turns out to be needed by an inline or template. The compile fails loudly (no silent under-build), and the fallback is to keep the include in `.hpp`.

**Measure before and after:** for a scripted set of edits (member body, free-function body, comment, declaration added, class member added, template body), in AreaScan, Disc, Base and Intensity, record:
- TUs compiled (from `last-build.json` `compiled`);
- wall time of `clever transpile`;
- summed compile seconds (`timings.json`).

Baseline today: 49 / 57 / 78 / 97 TUs, at about 5.5 s each.

## 7. Layer 2, revised: AST analysis (2026-11-12, supersedes name matching)

**Tool: clang's own AST via `clang++ -Xclang -ast-dump=json -fsyntax-only`, run with the TU's real compile flags.** Not libclang: libclang's cursor API hides implicit nodes (implicit conversions, ADL-selected callees, deduced template arguments, implicit member calls and constructors), and Clever's libclang already loses bodies under error recovery (`ladder.py:159-164`). The JSON dump is the same Sema the compile uses, so every resolved reference is exact. It is one extra `-fsyntax-only` pass per dirty-candidate TU; its output is cached by the TU's input shas.

1. **Per header, a semantic hash per declaration** (from the `.hpp`'s AST, keyed by the decl's `id`-independent USR-like key: qualified name + kind + signature):
   - class layout: bases (and their order, virtuality, access), member types and order, bitfields, virtual functions and their order, special-member presence;
   - template definitions (the whole primary, its partial and explicit specialisations, deduction guides);
   - inline / constexpr / consteval bodies, default arguments, in-class initialisers;
   - **namespace-scope overload sets**: one hash per (scope, unqualified name) over every overload, so adding an overload changes the set even if no existing declaration changed.
   The hash is over the AST, not text, so comments, whitespace and `#line` shifts never count. Source locations are excluded except where they are semantic (`__LINE__`, `source_location` in an inline body: hashed by the expanded value).
2. **Per dependent TU, the set of declarations it actually references**, taken from the AST's resolved edges: `referencedDecl` of every `DeclRefExpr`/`MemberExpr`, callees chosen by overload resolution and ADL, `ImplicitCastExpr` conversion functions and converting constructors, implicit special members, deduced template arguments and the specialisation instantiated, base classes and field types reached through layout (`sizeof`, by-value members, inheritance). Each referenced decl also pulls in the overload set it was chosen from (a new overload can win next time).
3. **Rule:** rebuild a TU iff a referenced declaration's hash (or a referenced overload set's hash) changed. Any macro or preprocessor change, an AST dump that fails or reports errors, or a reference that cannot be resolved to a header declaration means **rebuild every includer**.
4. **Gate unchanged:** shadow mode (§5.2): build today's set, log what AST cutoff would skip, compare the skipped TUs' `.obj` (debug stripped) and require zero disagreements over N ≥ 50 real builds before switching on.
