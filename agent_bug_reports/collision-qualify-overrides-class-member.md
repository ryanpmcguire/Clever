# Bug: collision qualification rewrites a bare call to a class's own member into an imported namespace's free function

**Component:** builder (`source/xbuilder.py`, `_qualify_collisions`) + `source/transpile.py` (`_collect_symbols`, `qualify_text`)
**Severity:** high — changes which function is called; surfaces as a compile error only when the signatures differ, otherwise silently calls the wrong function.
**Status:** Fixed (2026-11-07): `_collect_symbols` now also records every name the file declares as a class member (`"members"`), and `_qualify_collisions` adds them to the file's never-qualify `own` set, beside its namespace-scope names. Regression: `tests/test_collision_members.py`. Limit: members inherited from a base declared in *another* file are not known. Found while porting RBAHAL's BeagleBone `Ddr3` from `.h/.cpp` to `.xpp` (2026-11-07).

---

## One-line summary

If an imported module defines a namespace-scope free function `f` and the name `f` is defined in more than one namespace somewhere in the build, Clever rewrites every unqualified `f(...)` in an importer to `Imported::Namespace::f(...)`, **even inside a member function of a class that has its own member `f`**. In C++ unqualified lookup inside a member function finds the class member first; the rewrite overrides that.

## Reproduction (real case)

- `External/RBAHAL/Board/Arm/BeagleBoneBlack/Ddr3.xpp` (module `BeagleBone.Ddr3`) contains, in its interface, `namespace BeagleBone::Ddr3Detail { bool enableModule(uintptr_t); bool waitMask(uintptr_t, uint32_t, uint32_t); ... }`.
- `Firmware/Projector/Src/Projector/LightCrafter/LightCrafter.Old.xpp` does `import BeagleBone.Ddr3;` and defines `struct LegacyLightCrafter` with its own static members `enableModule(address, limit)` and `waitMask(..., limit)`, called unqualified from other members.
- Generated `.clever/beaglebone-black/xpp/Projector.LightCrafter.Old/LightCrafter.Old.cpp:37,154,1013,1241`: the bare calls become `BeagleBone::Ddr3Detail::enableModule(...)` / `waitMask(...)`.
- Result: 12 errors "too many arguments to function 'bool BeagleBone::Ddr3Detail::enableModule(uintptr_t)'" (and `waitMask`).

## Cause

1. `_collect_symbols` (`transpile.py:163-178`) records only namespace-scope `FUNCTION_DECL`/types. Class members (`CXX_METHOD`) are never recorded.
2. `_qualify_collisions` (`xbuilder.py`) builds `own` from those symbols, so the importer's `LegacyLightCrafter::enableModule` is not in `own`, and the imported `Ddr3Detail::enableModule` is chosen as the target.
3. `qualify_text` rewrites textually, with no knowledge of the enclosing class scope.

## Expected

An unqualified name used inside a class (member function body, default argument, initializer) must not be qualified when the class, or a base, declares a member of that name. More generally, qualification should only apply where ordinary lookup would actually find the imported namespace's entity.

## Suggested fix

- Include the importer's member names (at least per enclosing record) in the "never qualify" set, or skip rewriting inside record scopes that declare the name; ideally decide per use site with libclang (`cursor.referenced`) instead of a textual pass.

## Related observation

Clever has no working form of module-private code. `module :private;` is blanked by `_demodularize` (`comprehension.py:417-423`), and everything after it stays in the generated `.hpp`. A separate implementation unit `module X;` is recorded as *providing* `X` (`digest.py:31-34`), and `build_module_hpp_map` (`transpile.py:137-144`) maps each module to one `.hpp`, keyed by module name, so it collides with the interface unit. No file in the repo uses either form (search of `External`, `App`, `Firmware`, `Sim` for `module :private` and for `^module X;`). So a module's helpers cannot be kept out of its interface, and every helper name becomes a candidate for this bug.
