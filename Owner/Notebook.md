# Clever Notebook (clever-owner)

## Transpile (verified 2026-11-06, Clever 265e846)
- `.xpp`/`.ixx` are lowered to classic `.hpp/.cpp` under `.clever/<cfg>/xpp/<Module.Name>/`; `import` becomes `#include`; no C++20 modules are compiled. `source/transpile.py:697-822`.
- Namespaces pass through verbatim; the bare `export` is stripped (`transpile.py:735-738`). Member bodies are relocated to the `.cpp` (`:523-674`).
- **Collision-qualify pass:** `xbuilder.py:273-328` plus `transpile.py:163-230` (a regex) rewrites unqualified uses of names defined at namespace scope in more than one namespace. It ignores member scope. It caused the 2026-11-06 GratingProbe `Axis` error. See `Investigations/Namespace Mangling/`.
  - **2026-11-07:** it now respects member scope for names the file itself declares in a class: `_collect_symbols` returns `{"symbols", "members"}`, stored per file in the manifest, and members join the never-qualify `own` set (fixes LightCrafter.Old `enableModule`/`waitMask`). Inherited members from bases in other files are still unknown. Test: `tests/test_collision_members.py`.
  - **2026-11-07 (regression, same day):** that change first redefined `_RECORD_KINDS` (the plain classes whose members may be relocated, `transpile.py:50`) to include class templates, so template members were relocated out of line under c++20/23 (not gnu++17, so Sim broke and Imager didn't). Now a separate `_CLASS_SCOPE_KINDS` serves member collection only. Test: `tests/test_template_members_stay_inline.py`.
- **Transpile cache keyed on Clever (2026-11-07):** `xbuild-cache.json` carries `"clever"` = hash of `source/*.py` (`xbuilder.clever_sha`); on mismatch the `files` entries are dropped (everything re-transpiles), `objs` kept (keyed on .cpp content).
- `@LLVM@` in `clever.json` is substituted by each project's `build.py` (`App/build.py:18-32`), not by Clever. The local clang is VS 18 `VC/Tools/Llvm/x64/bin/clang++.exe`, clang 20.1.8.
