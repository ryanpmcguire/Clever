# Clever Notebook (clever-owner)

## Transpile (verified 2026-11-06, Clever 265e846)
- `.xpp`/`.ixx` are lowered to classic `.hpp/.cpp` under `.clever/<cfg>/xpp/<Module.Name>/`; `import` becomes `#include`; no C++20 modules are compiled. `source/transpile.py:697-822`.
- Namespaces pass through verbatim; the bare `export` is stripped (`transpile.py:735-738`). Member bodies are relocated to the `.cpp` (`:523-674`).
- **Collision-qualify pass:** `xbuilder.py:273-328` plus `transpile.py:163-230` (a regex) rewrites unqualified uses of names defined at namespace scope in more than one namespace. It ignores member scope. It caused the 2026-11-06 GratingProbe `Axis` error. See `Investigations/Namespace Mangling/`.
- `@LLVM@` in `clever.json` is substituted by each project's `build.py` (`App/build.py:18-32`), not by Clever. The local clang is VS 18 `VC/Tools/Llvm/x64/bin/clang++.exe`, clang 20.1.8.
