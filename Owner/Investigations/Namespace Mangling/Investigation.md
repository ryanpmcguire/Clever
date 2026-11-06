# Namespace Mangling (exhaustive prefixing): investigation

clever-owner, 2026-11-06. Investigation only; no Clever source changed. Clever at `265e846` (branch `avr-toolchain`).

## 0. Verdict on the Axis clash: a Clever transpile artifact

It is neither a clang modules defect nor correct C++. **C3DL does not compile as C++20 modules at all**: Clever lowers every `.xpp` to a classic `.hpp/.cpp` pair and `import` to `#include` (`source/transpile.py:1-27`, `:729-734`). After lowering, a textual **collision-qualify pass** rewrites names:

- `transpile.py:163-178` `_collect_symbols`: records every *namespace-scope* struct/class/enum/alias/function per file as `[namespace, name]`.
- `xbuilder.py:273-328` `_qualify_collisions`: a name defined at namespace scope in more than one namespace is a "collision". `Axis` qualifies: `C3DL::Machine::Axis` (`App/Machine/Axis/Axis.xpp:29`) and `Rev::Appearance::Axis` (`External/Rev/source/Element/Style/Style.ixx:470`). For each file, if exactly one direct import provides the name, `n2t[name] = that namespace` (`:300-309`). GratingProbe imports `C3DL.Machine.Axis`, so `Axis -> C3DL::Machine`.
- `transpile.py:181-230` `qualify_text`: a regex over the generated `.hpp` and `.cpp` that rewrites **every unqualified token `Axis`** to `C3DL::Machine::Axis`, except after `::`/`.`/`->`, after `struct/class/enum/union/namespace/using`, inside enum bodies, and in declarator position.

So `using Axis = ::C3DL::Signal::Image::Axis;` survived (preceded by `using`; the final `Axis` is preceded by `::`), but every *use* of the alias, `Axis axis = Axis::X;`, became `C3DL::Machine::Axis axis = C3DL::Machine::Axis::X;`. That explains every symptom: the "no member named 'X' in 'C3DL::Machine::Axis'" error, why full qualification of the alias target didn't help (the target was never the problem; the uses were), why renaming the alias worked (`Stripes` is not a collision name), and why it surfaced while compiling the GUI importer (the rewritten `GratingProbe.hpp` is textually included there). The pass ignores member scope: `_collect_symbols` doesn't see the member alias, so `own` (`xbuilder.py:295`) cannot protect it.

**Reproduced** with Clever's own `qualify_text` and the same clang (`Evidence/axis-clash/`, `results.txt`): `plain.cpp` compiles; Clever's rewrite of it, `plain.qualified.cpp`, fails with the identical message.

Clang: `@LLVM@` is not expanded by Clever; each project's `build.py` substitutes it (`App/build.py:18-32`: `C3DL_CLANG`, else `clang++` on PATH, else vswhere `VC/Tools/Llvm/bin/clang++.exe`). On this machine: `C:\Program Files\Microsoft Visual Studio\18\Community\VC\Tools\Llvm\x64\bin\clang++.exe`, clang 20.1.8.

## 1. How Clever transpiles `.xpp` today

`transpile.transpile` (`transpile.py:697-822`), per module unit:
1. `_demodularize` masks module syntax offset-preservingly; libclang parses the buffer (`:709-720`, `PARSE_INCOMPLETE`).
2. Drop `module;` and `export module X;` (`:724-728`). **The module name survives only as the output directory** `xpp/<Module.Name>/<stem>.hpp` (`:55-60`, `:784-785`) and as the include map (`build_module_hpp_map`, `:137-143`).
3. `import Y;` becomes `#include ".../Y/<stem>.hpp"`, or `// [clever] unresolved import` (`:71-74`, `:77-98`, `:729-734`), with `#line` resync.
4. Strip every bare `export` (`:735-738`). **Namespaces pass through verbatim**; `export namespace A::B {` becomes `namespace A::B {`.
5. Absolute-ise quoted includes and handle the managed `File()` macro (`:739-747`).
6. Relocate in-class member bodies to the `.cpp`, re-wrapped in `namespace <ns> {` (`_relocations` `:523-674`, `:748-753`, `:802-807`); templates, constexpr and auto stay inline (`:52`).
7. Write `.hpp` with `#line 1 "<xpp>"` and `.cpp`; collect symbols (`:792-815`).
8. Afterwards, across the project: `_qualify_collisions` (`xbuilder.py:271`, `:273-328`), described in section 0. Its docstring gives the motive: to neutralise `using namespace` directives that leak through headers (but not through modules).

So the real root cause is one layer down: **lowering modules to headers loses module isolation**. That made `using namespace` leakage possible, and Clever patched it with a regex rewrite that does its own name lookup badly. That is precisely the kind of special-cased, fragile machine the BAR forbids.

## 2. The concept made precise

"Mangling" means replacing C++ namespaces by spelling: `C3DL::Signal::FftFrame` becomes `C3DL_Signal_FftFrame`.

**Which entities.** Only **namespace-scope** entities can be meaningfully prefixed: classes/structs/unions, enums (scoped enumerators are already qualified by the enum; unscoped enumerators at namespace scope would need prefixing too), aliases/typedefs, free functions, function templates, class/variable templates, namespace-scope variables and concepts. **Members must not be flattened.** In the user's example `FftFrame_Dirac`, if `Dirac` is a member function, turning it into a free function destroys `this`, access control, virtual dispatch, overloading on `const`, and `obj.Dirac()` call syntax; it would be a different language. If `FftFrame` is a namespace and `Dirac` a free function in it, `C3DL_Signal_FftFrame_Dirac` is the consistent spelling. Member names are already scoped by their class; they're not what clashed.

**Resolving references.** Each name the user writes must be mapped to *the entity C++ lookup would choose*, then respelled. That is full C++ name lookup:
- unqualified lookup through block, class (including bases, *dependent* bases in templates), enclosing namespaces;
- `using namespace`, using-declarations, namespace aliases;
- ADL (`operator<<`, `swap`, `begin`; the call site names no namespace at all, so the rewrite must know argument types);
- overload resolution across namespaces, templates (two-phase lookup, names dependent on `T` are resolved only at instantiation, so the spelling cannot be decided at transpile time for the definition), friend declarations (a friend first declared in a class is in the enclosing namespace but only ADL-visible), macros (names produced by expansion), and `#line`-mapped text.
- **std and third-party names** (`std::`, Windows SDK, vcpkg libraries) cannot be renamed; they must stay namespaced, so the system would always be mixed.
- **Rev's `.ixx`** is also lowered by Clever; mangling it changes Rev's public spelling for every Rev consumer, which is rev-owner's domain.

**What the user writes versus what the compiler sees.** The user would keep writing ordinary namespaced C++; the compiler would see flat global names. Every diagnostic, symbol, debugger watch and stack frame would show `C3DL_Signal_Image_profile`, never the written name.

## 3. Feasibility and cost

- **Parsing:** sound mangling needs a real semantic front end: libclang cursors with `referenced` / USRs for every reference, which Clever already loads (`comprehension.py:35`) but with `PARSE_INCOMPLETE` and a partial view. In practice it means a Clang LibTooling rewriter (C++, not Python bindings), because cindex doesn't expose dependent-name or ADL resolution reliably. A "lighter" regex/token approach is exactly what `qualify_text` is, and section 0 shows how it fails.
- **Even a perfect rewriter cannot rewrite what lookup only decides at instantiation** (dependent ADL calls inside templates, e.g. `using std::swap; swap(a, b);`, or `operator==` found through `T`'s namespace). Mangling removes namespaces, so **ADL stops working for our own types' operators**: an `operator==` for `C3DL_Machine_Axis` must then be a hidden friend or global. Operators can't be renamed.
- **Breakage:** PDB/debugger names, diagnostics (all mangled names), clangd/IntelliSense (it reads the `.xpp`, so it would disagree with what is built), `import std` (Clever doesn't use it today, since everything is `#include`), templates (above), every external API that takes our names by spelling (reflection-like strings, `Name` constants, logging).
- **Speculation:** estimate weeks for a LibTooling-based rewriter, plus a permanent second semantics to keep correct. Every wrong guess fails as a confusing type error, like today's.

**Assessment: not feasible to do *correctly* at reasonable cost, and not needed.** It replaces the compiler's well-specified lookup with our own reimplementation, which is the error-producing machine the user warned about, scaled up.

## 4. Alternatives, compared honestly

| Option | What it does | Fixes today's bug | Cost / risk |
|---|---|---|---|
| A. **Exhaustive mangling** | Clever does all name lookup | Yes, if perfect | Very high; breaks ADL, debugging, clangd |
| B. **Delete `_qualify_collisions`** (`xbuilder.py:271-328`, `transpile.py:163-230`) and **ban `using namespace` at namespace scope in `.xpp`/`.ixx`** (a Clever lint at transpile, or a Graveyard rule) | Lets the compiler do lookup, as C++ intends; removes the leak the pass was written for | Yes (the experiment's `plain.cpp` compiles without the pass) | Low. Need to fix the existing `using namespace` sites first; to find them, Grep `^\s*using namespace` in `App/**/*.xpp` and `External/Rev/source/**/*.ixx` (not done here). Function-local `using namespace` doesn't leak and stays fine |
| C. Compile real C++20 modules (`.pcm`) instead of headers | Restores module isolation | Yes | High: the reason Clever lowers modules is presumably build speed and clang/MSVC-STL module maturity (not verified here) |
| D. Patch `qualify_text` to respect member scope | Narrows the regex | This case only | Patching an error machine; the next shape (local variable, template parameter, lambda capture named `Axis`) breaks it again. Fails the BAR |
| E. Naming convention (no duplicate type names) | Avoids collisions | Indirectly | Constrains good names (`Axis` is the right name in both places) for a tool defect |
| F. Mangle only module-exported names | A subset of A | Same difficulty for every reference to those names | High |

## 5. Experiment (`Evidence/axis-clash/`)

- `plain.cpp`: a minimal C3DL-free reproduction (two namespace-scope `Axis`, a member alias `Axis` to a nested enum, an importer). Compiles with clang 20.1.8.
- `qualify_repro.py`: runs Clever's actual `qualify_text` with the map Clever builds for GratingProbe; writes `plain.qualified.cpp`.
- `plain.qualified.cpp`: fails with `no member named 'X' in 'C3DL::Machine::Axis'`, the live error.
- `mangled.cpp`: the hand-mangled form (namespace-scope names prefixed, members untouched). Compiles.
- `results.txt`: the recorded output of all four steps.

What it proves: plain C++ lookup handles this case correctly; Clever's rewrite is what breaks it. Mangling also compiles, but it fixes nothing that removing the rewrite doesn't.

## 6. Recommendation and open questions

**Recommendation:** don't build namespace mangling. Retire the collision-qualify pass (B): it's an ad hoc reimplementation of name lookup, and it is the cause of today's bug. Replace its job with the simple principle "a module unit never leaks `using namespace`", stated as a rule and, if wanted, enforced by one trivial transpile-time check. Until then, renaming (`Stripes`) is a valid workaround and needs no revert. GratingProbe's comment ("clashes with Machine::Axis in importers") should be corrected to name the Clever pass as the cause, not C++.

Open questions for the user:
1. Approve retiring `_qualify_collisions` and the rule against namespace-scope `using namespace` (affects C3DL, Signal, Sim and Rev; each owner signs off on its sites)?
2. Should the rule be enforced by Clever (a lint) or by convention only?
3. Is mangling wanted for some other reason than collisions (e.g. shorter symbols or ABI flattening)? If so, which, since this investigation found no collision problem that needs it.
4. Is returning to real C++20 modules (C) a long-term goal? It is the only option that restores isolation structurally.
