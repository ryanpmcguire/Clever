# Clever — `About/`

This folder is the canonical, exhaustive explanation of **Clever**: what it is, how it
works, every gotcha we know about, and a defensive **Guide for Agents** so that an AI agent
operating with fresh context does not make predictable mistakes.

If you are an agent and you read only one file, read **[Agent-Guide.md](Agent-Guide.md)** —
top to bottom — *before* you touch anything.

## The 60-second mental model

- **Clever is a build orchestrator for C++23-modules projects.** It is an *alternative* to
  CMake + Ninja, not a wrapper around them.
- **It does not build modules as modules.** It *transpiles* each `.ixx` module into plain
  `.hpp` + `.cpp`, then compiles and links the classic header/source way. There are **no
  BMIs / `.pcm` files** at compile time.
- **One `clever.json` manifest = one project.** The manifest's directory is the project
  root. All build output goes into a `.clever/` folder **next to that manifest**.
- **It is incremental and "suspicious of dirtiness":** it rebuilds only what genuinely
  changed, validated by content hashes plus a make-style mtime safety net.
- **You edit `.ixx` source. You never edit anything under `.clever/`** — that is generated
  and will be overwritten.

## The documents

| File | What it covers |
|------|----------------|
| **[Agent-Guide.md](Agent-Guide.md)** | **Read this first.** Cardinal rules, exact commands, safe workflows, the complete list of dumb-mistakes-to-avoid, and an FAQ. |
| [How-It-Works.md](How-It-Works.md) | The pipeline and internals: transpilation, the incremental engine, Windows header handling, `#line`/debug mapping, the latin-1 trick. For understanding *why*, and for anyone modifying Clever itself. |
| [Manifest-Reference.md](Manifest-Reference.md) | Exhaustive `clever.json` schema: every field, `configs`, `defaults`, glob `sources`, and what each does. |
| [Troubleshooting.md](Troubleshooting.md) | Failure modes and exact diagnosis recipes. Start here when a build fails. |

## Status / scope (be honest about this)

- Clever is exercised on **clang targeting the MSVC ABI on Windows** (CodeView/PDB, vcpkg).
  The architecture is not Windows-specific, but that is what is battle-tested.
- It uses **libclang only to *comprehend* source** for transpilation — never to generate
  code — so its pinned libclang version vs the build compiler is irrelevant.
