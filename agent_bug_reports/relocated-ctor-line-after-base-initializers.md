# Bug: relocated constructor emits its `#line` *after* the base-initializer list

**Component:** transpiler (`source/transpile.py`) — definition relocation + `#line` emission
**Severity:** high — silently corrupts `__FILE__` for any code in a constructor's
member/base-initializer list, producing wrong runtime behavior (not a compile error).
**Status:** worked around at the call site in the consuming project; needs a real fix in Clever.

---

## One-line summary

When Clever relocates a constructor to the generated `.cpp`, it writes the
`#line <orig> "<source>"` directive **after** the constructor's base/member-initializer list
(just before the body `{`). Anything that reads `__FILE__` (or `__LINE__`) *inside an
initializer* therefore sees the **generated `.cpp` path**, not the original source path.

## Why this matters (the real-world symptom)

The framework's resource macro lowers a `File("./x")` marker to:

```cpp
#define File(path) ::Rev::Core::Resource::FromFile(__FILE__, (path))
```

`Resource::FromFile` resolves a `./`-relative path **next to `__FILE__`** at runtime. So when
`File("./icon.svg")` is used in a constructor's base-initializer:

```cpp
struct MyItem : public Item {
    MyItem(Element* parent) : Item(parent, { .icon = File("./icon.svg") }) {}
};
```

…`__FILE__` resolves to the generated build path and the program throws at runtime:

```
Rev::Core::Resource: file not found: ".../.clever/debug/xpp/<Module>/icon.svg"
```

i.e. it looks for the asset next to the generated `.cpp` instead of next to the real source.

## Evidence (actual generated output)

A constructor with the icon in its base-initializer and an empty body. Note the `#line`
appears **after** the `Item(...)` initializer, so the `FromFile(__FILE__, ...)` above it has no
source `#line` in effect:

```cpp
// .clever/debug/xpp/Cam.Gui.Stage.Operation/Gui.Stage.Operation.cpp
namespace Cam::Gui::Tree::Stage {
Operation::Operation(Element* parent) : Item(parent, {
            .label = "Operation",
            .collapsible = true,
            .open = true,
            .icon = ::Rev::Core::Resource::FromFile(__FILE__, ("./Operation.svg")),   // __FILE__ = the .cpp here
            .iconStyles = { &OperationStyle::Icon }
        })
#line 54 "C:/.../source/.../Operation/Gui.Stage.Operation.xpp"                          // <-- too late
{}
```

At the `FromFile(__FILE__, ...)` line the only active `#line` is the implicit one for the
generated `.cpp` itself (`#include "...Gui.Stage.Operation.hpp"` at the top), so `__FILE__`
is `.../.clever/debug/xpp/Cam.Gui.Stage.Operation/Gui.Stage.Operation.cpp`.

## Why it's intermittent (and looks confusing)

The bug only bites when **no `#line "<source>"` happens to already be in effect** when the
relocated constructor is emitted. If any **namespace-scope definition from the same source**
is emitted into the `.cpp` *before* the constructor, Clever gives it a correct
`#line "<source>"`, and that directive stays active through the following constructor — masking
the bug. Concretely, two ctors in the same project, same pattern:

- **Broken:** the struct had only a `static inline Style Icon` *member* (kept in the `.hpp`,
  emits no `.cpp` `#line`), and nothing else at namespace scope before it → no source `#line`
  precedes the ctor → `__FILE__` wrong.
- **Works by accident:** a sibling struct had a namespace-scope `Style`/array defined *above*
  it. That definition's `#line "<source>"` is emitted just before the ctor and stays active,
  so the ctor's `File()` resolves correctly.

This is what makes the symptom baffling: identical macro usage, one crashes and one doesn't,
depending only on whether unrelated namespace-scope code precedes the struct in the file.

## Current workaround (in the consuming project — should become unnecessary)

Add a namespace-scope definition before the struct so a source `#line` precedes the ctor:

```cpp
namespace OperationStyle { Style Icon = { ... }; }   // namespace scope, NOT a static-inline member
struct Operation : public Item {
    Operation(Element* parent) : Item(parent, { .icon = File("./Operation.svg"),
                                                .iconStyles = { &OperationStyle::Icon } }) {}
};
```

This is fragile (relies on emission order and unrelated decls) and should not be required.

## Root cause

In the constructor-relocation path, the `#line` directive is written between the
initializer-list and the function body. It must instead be written **before** the relocated
constructor's signature/initializer-list, so the entire definition — including every
member/base initializer — is attributed to the original source line.

## Proposed fix

In `source/transpile.py`, where a relocated constructor definition is emitted into the `.cpp`:

1. Emit `#line <orig_line> "<abs source path>"` **immediately before** the constructor's
   `Class::Class(...)` signature, not after the initializer list.
2. Verify the chosen `<orig_line>` corresponds to the constructor declaration line (so the
   initializer list maps to roughly the right source lines too).
3. Apply the same ordering to any definition whose **initializer list / default arguments /
   in-class member initializers** can contain expressions — they have the same hazard (e.g. a
   member initializer `: foo(File("./x"))`, or NSDMIs that get lowered). Confirm whether NSDMI
   relocation has the same off-by-placement.

## Acceptance / test

Minimal repro: a struct whose constructor uses `__FILE__` (or the `File(...)` macro) in its
base/member-initializer list, with **nothing at namespace scope before it** in the source
file. Expected after the fix: the generated `.cpp` has `#line "<source>"` immediately before
the relocated constructor, and `__FILE__` inside the initializer equals the original source
path. A good regression test asserts the emitted `#line` precedes the `Class::Class(`
signature for a constructor that has an initializer list.

## Notes for the investigating agent

- Do **not** "fix" this by editing files under `.clever/` — they are generated. Fix the
  emission in `source/transpile.py`, then force a clean re-transpile (`rm -rf .clever/<config>`)
  since content hashes won't notice a transpiler-logic change.
- Keep line-count fidelity in mind (`How-It-Works.md` §6): adding/moving a `#line` must not
  desync subsequent directives. Prefer emitting the directive and letting the existing
  line-preservation machinery continue from there.
- Related, already-known cosmetic issue in the same area: the `.hpp` can accrue large blank
  runs from line preservation (a proposed `#line`-resync fix). This base-initializer bug is
  the `.cpp` side and is a *correctness* problem, not cosmetic.
