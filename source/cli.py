"""Command-line interface for clever (report-only phase).

Commands:
  init    (re)generate clever.json from the CMake/Ninja build tree
  check   run the dirtiness ladder and report which files clever believes
          must be rebuilt -- WITHOUT building anything
  show    print one file's comprehension (debugging)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from . import manifest as manifest_mod


def _manifest_path(args) -> Path:
    # A positional path (e.g. `clever transpile ./LayoutDiagnose/clever.json`)
    # takes precedence over the global --manifest default.
    return Path(getattr(args, "manifest_file", None) or args.manifest)


def _load_manifest(args) -> tuple[dict, Path]:
    mpath = _manifest_path(args).resolve()
    if not mpath.exists():
        raise FileNotFoundError(
            f"{mpath} not found. Run `clever init` first to generate it.")
    manifest = manifest_mod.load(mpath)
    repo = mpath.parent   # manifest's directory is the project root
    return manifest, repo


def _store_for(args, manifest: dict, repo: Path):
    """Build the Store, honouring an optional named config: its flag overrides
    are applied to the manifest and its artifacts isolated under
    `.clever/<config>` so configs never share objects or caches."""
    from .store import Store
    build_dir = args.build_dir
    cfg = getattr(args, "config", None)
    if cfg:
        manifest_mod.apply_config(manifest, cfg)
        build_dir = str(Path(args.build_dir) / cfg)
    return Store(repo / build_dir)


def cmd_init(args) -> int:
    cmake_build = Path(args.cmake_build).resolve()
    out = _manifest_path(args).resolve()
    manifest_mod.write(cmake_build, out)
    m = manifest_mod.load(out)
    nfiles = sum(len(t["sources"]) for t in m["targets"])
    print(f"Wrote {out}")
    print(f"  project: {m['project']}  std: {m['compiler']['std']}")
    print(f"  targets: " + ", ".join(f"{t['name']}({t['kind']}, {len(t['sources'])} files)"
                                     for t in m["targets"]))
    print(f"  {nfiles} source files described.")
    return 0


def cmd_check(args) -> int:
    from . import ladder  # imports libclang; defer so `init` works without it
    from .store import Store
    from .timing import TimingHistory
    from time import perf_counter

    manifest, repo = _load_manifest(args)
    store = Store(repo / args.build_dir)

    # `check` is a read-only query: it never advances the baseline.
    timings = TimingHistory(store.root)
    started = perf_counter()
    report = ladder.run(manifest, repo, store, update=False, timing_history=timings)
    timings.record("check", "<project>", perf_counter() - started)
    timings.save()

    if args.json:
        print(json.dumps({
            "baseline": report.baseline,
            "changed": report.changed,
            "rebuild": report.rebuild,
            "verdicts": [vars(v) for v in report.verdicts],
        }, indent=2))
        return 0

    if report.baseline:
        print(f"Baseline established: staged {len(report.changed)} files into "
              f"{(repo / args.build_dir)}.")
        print("Artifacts per file: <name>.digest.json / .ast.json / .graph.json")
        print("Edit a file and run `clever check` again to see impact analysis.")
        return 0

    # Build-itinerary buckets.
    touched = [v for v in report.verdicts if v.level in ("L1", "L2")]
    changed = [v for v in report.verdicts if v.self_dirty]
    changed_rels = {v.rel for v in changed}

    print("clever build itinerary")
    print("=" * 60)

    print(f"\nTouched ({len(touched)})  -- timestamp moved, no real change:")
    if not touched:
        print("  (none)")
    for v in sorted(touched, key=lambda x: x.rel):
        why = "identical bytes" if v.level == "L1" else "comments/whitespace only"
        print(f"  {v.rel}")
        print(f"      {why}")

    print(f"\nChanged ({len(changed)})  -- content actually changed:")
    if not changed:
        print("  (none)")
    for v in sorted(changed, key=lambda x: x.rel):
        print(f"  {v.rel}")
        print(f"      {v.summary}")

    # Consumers pulled in purely by impact (not themselves edited).
    impacted = {rel: why for rel, why in report.rebuild.items() if rel not in changed_rels}
    print(f"\nNeed rebuilding ({len(report.rebuild)}):")
    if not report.rebuild:
        print("  (nothing -- every change was cosmetic)")
    for v in sorted(changed, key=lambda x: x.rel):
        print(f"  {v.rel}")
        print(f"      changed source")
    for rel, why in sorted(impacted.items()):
        print(f"  {rel}")
        print(f"      consumer: {why}")
    return 0


def cmd_build(args) -> int:
    from . import ladder
    from .builder import Builder
    from .reporter import BuildReporter

    manifest, repo = _load_manifest(args)
    store = _store_for(args, manifest, repo)
    reporter = BuildReporter(store.root, "build")
    reporter.heading("Clever build")
    reporter.complete("Project", manifest.get("project", repo.name))

    if not args.no_embed:
        _embed_resources(repo, args.verbose)

    reporter.phase("Analysing dirtiness")
    # Read-only analysis -- the baseline is advanced ONLY after a successful
    # build, and only for files actually compiled (see commit_baseline).
    report = ladder.run(manifest, repo, store, update=False, reporter=reporter)
    rebuild_set = set(report.rebuild.keys())
    if args.force:
        rebuild_set = set(report.digests.keys())
        reporter.complete("Dirtiness", "forced full rebuild")
    elif report.baseline:
        reporter.complete("Dirtiness", "first build; all sources considered")
    else:
        reporter.complete("Dirtiness", f"{len(rebuild_set)} source change(s) require rebuilding")

    builder = Builder(manifest, repo, store, rebuild_set,
                      digests=report.digests, verbose=args.verbose, reporter=reporter)

    if args.check:
        plan = builder.plan()
        comp = plan["compile"]
        print(f"\nWould compile {len(comp)} translation unit(s) "
              f"(in dependency order):")
        if not comp:
            print("  (nothing -- all objects present and up to date)")
        for rel, missing in comp:
            tag = "missing object" if missing else "dirty"
            print(f"  {rel}   [{tag}]")
        print(f"\nWould link: {', '.join(plan['link']) or 'nothing'}")
        return 0

    ok = builder.build()

    # An incremental compile failure is most often a stale/inconsistent BMI set
    # (a module was rebuilt but its importers' BMIs still reference the old one,
    # which clang rejects). The guaranteed-correct recovery is a full rebuild,
    # so offer one rather than leaving the tree half-built.
    if not ok and not args.force:
        if _prompt_force():
            print("Forcing full rebuild for a consistent BMI set...")
            builder = Builder(manifest, repo, store, set(report.digests.keys()),
                              digests=report.digests, verbose=args.verbose, reporter=reporter)
            ok = builder.build()

    if not ok:
        reporter.finish(False, compiled=len(builder.compiled),
                        linked=builder.__dict__.get("_relinked", set()))
        return 1

    # Now that the compile succeeded, advance the baseline for exactly the files
    # we rebuilt -- so a subsequent `check` correctly sees them as clean and an
    # interrupted/failed build never marks unbuilt files as up to date.
    ladder.commit_baseline(store, report, builder.compiled)

    reporter.finish(True, compiled=len(builder.compiled),
                    linked=builder.__dict__.get("_relinked", set()))

    if args.run:
        return builder.run(args.target)
    return 0


def cmd_transpile(args) -> int:
    from . import ladder, digest as dg
    from .reporter import BuildReporter
    from .xbuilder import XBuilder

    manifest, repo = _load_manifest(args)
    store = _store_for(args, manifest, repo)
    reporter = BuildReporter(store.root, "transpile", args.jobs)
    reporter.heading("Clever transpile")
    reporter.plan(["Transpiling", "Compiling", "Linking"])
    reporter.complete("Project", manifest.get("project", repo.name))

    if not args.no_embed:
        _embed_resources(repo, args.verbose)

    # We only need provides/requires here, computed cheaply (no libclang).
    tindex = ladder._target_index(manifest)
    rels = [r for r in tindex if (repo / r).exists()]
    digests = {}
    for r in rels:
        prov, reqs = dg.light_scan((repo / r).read_text(encoding="utf-8", errors="replace"))
        digests[r] = {"provides": prov, "requires": reqs}

    xb = XBuilder(manifest, repo, store, digests, verbose=args.verbose, jobs=args.jobs,
                  reporter=reporter)
    try:
        ok = xb.build()
    except Exception as error:
        reporter.failure("transpile", "Clever pipeline", str(error))
        reporter.finish(False, compiled=len(xb.compiled),
                        linked=xb.__dict__.get("_relinked", set()))
        return 1
    if not ok:
        reporter.finish(False, compiled=len(xb.compiled),
                        linked=xb.__dict__.get("_relinked", set()))
        return 1
    reporter.finish(True, compiled=len(xb.compiled),
                    linked=xb.__dict__.get("_relinked", set()))
    if args.run:
        return xb.run(args.target)
    return 0


def _prompt_force() -> bool:
    print("\nBuild failed -- the incremental BMI set looks too stale/inconsistent")
    print("(a module was rebuilt but its importers were not, so clang rejects the mix).")
    if not sys.stdin.isatty():
        print("Re-run with --force to rebuild everything.")
        return False
    try:
        ans = input("Too stale -- force a full rebuild? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return ans in ("y", "yes")


def _embed_resources(repo: Path, verbose: bool) -> None:
    import subprocess
    script = repo / "Rev" / "scripts" / "Create_Resource_Modules.py"
    if not script.exists():
        return
    print("  GEN  embedded resources")
    p = subprocess.run([sys.executable, str(script), "--project-root", str(repo)],
                       capture_output=True, text=True, cwd=str(repo))
    if p.returncode != 0:
        print(f"  (resource embed failed, continuing)\n{p.stderr}")


def cmd_show(args) -> int:
    from . import comprehension as comp_mod
    from . import ladder

    manifest, repo = _load_manifest(args)
    rel = args.file.replace("\\", "/")
    tindex = ladder._target_index(manifest)
    target = tindex.get(rel)
    if not target:
        # try to match by suffix
        for s, t in tindex.items():
            if s.endswith(rel):
                rel, target = s, t
                break
    if not target:
        print(f"error: {rel} not found in any target", file=sys.stderr)
        return 2
    flags = ladder._parse_flags(manifest, repo, target)
    c = comp_mod.comprehend(repo / rel, flags, manifest["compiler"]["std"],
                            manifest.get("comprehend", {}).get("extra_args", []))
    print(json.dumps(c.to_json(), indent=2))
    return 0


def cmd_inspect(args) -> int:
    from .reporter import inspect_report

    manifest, repo = _load_manifest(args)
    store = _store_for(args, manifest, repo)
    return inspect_report(store.root, file_filter=args.file, show_all=args.all)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="clever",
        description="Content-aware dirtiness analyser for C++23 modules (report-only).",
    )
    p.add_argument("--version", action="version", version=f"clever {__version__}")
    p.add_argument("--manifest", default="clever.json", help="project manifest (default: clever.json)")
    p.add_argument("--build-dir", default=".clever", help="clever artifact dir (default: .clever)")
    sub = p.add_subparsers(dest="cmd", required=True)

    mf_help = "path to clever.json (default: ./clever.json); .clever lands beside it"

    i = sub.add_parser("init", help="generate clever.json from the CMake build tree")
    i.add_argument("manifest_file", nargs="?", help="where to write the manifest (default: ./clever.json)")
    i.add_argument("--cmake-build", default="build", help="CMake/Ninja build dir (default: build)")
    i.set_defaults(func=cmd_init)

    c = sub.add_parser("check", help="report which files need rebuilding (read-only, no build)")
    c.add_argument("manifest_file", nargs="?", help=mf_help)
    c.add_argument("--json", action="store_true", help="machine-readable output")
    c.set_defaults(func=cmd_check)

    b = sub.add_parser("build", help="compile the dirty set, link, and optionally run")
    b.add_argument("manifest_file", nargs="?", help=mf_help)
    b.add_argument("--check", action="store_true",
                   help="dry run: print the compile/link plan without building")
    b.add_argument("--force", action="store_true",
                   help="recompile every translation unit (ignore the baseline)")
    b.add_argument("--run", action="store_true", help="run the executable after a successful build")
    b.add_argument("--target", help="which executable to run (default: first exe)")
    b.add_argument("--config", help="named build config: artifacts -> .clever/<config>, its overrides applied")
    b.add_argument("--no-embed", action="store_true", help="skip the resource-embed pre-step")
    b.add_argument("-v", "--verbose", action="store_true")
    b.set_defaults(func=cmd_build)

    x = sub.add_parser("transpile", help="lower modules to .hpp/.cpp, then classic compile+link")
    x.add_argument("manifest_file", nargs="?", help=mf_help)
    x.add_argument("-j", "--jobs", type=int, default=0,
                   help="parallel transpile/compile jobs (default: CPU count)")
    x.add_argument("--run", action="store_true", help="run the executable after a successful build")
    x.add_argument("--target", help="which executable to run (default: first exe)")
    x.add_argument("--config", help="named build config: artifacts -> .clever/<config>, its overrides applied")
    x.add_argument("--no-embed", action="store_true", help="skip the resource-embed pre-step")
    x.add_argument("-v", "--verbose", action="store_true")
    x.set_defaults(func=cmd_transpile)

    inspect = sub.add_parser("inspect", help="show diagnostics from the most recent build")
    inspect.add_argument("manifest_file", nargs="?", help=mf_help)
    inspect.add_argument("--config", help="named build config whose report to inspect")
    inspect.add_argument("--file", help="only diagnostics associated with this file path fragment")
    inspect.add_argument("--all", action="store_true", help="show every parsed diagnostic")
    inspect.set_defaults(func=cmd_inspect)

    s = sub.add_parser("show", help="print one file's comprehension (debug)")
    s.add_argument("file")
    s.set_defaults(func=cmd_show)
    return p


_SUBCOMMANDS = {"init", "check", "build", "transpile", "inspect", "show"}
# The stored default flags only apply to the build-ish commands.
_DEFAULT_FLAG_CMDS = {"transpile", "build"}


def _defaults_command_and_flags(manifest_path: Path) -> tuple[str, list[str]]:
    """Read the manifest's optional top-level `defaults` policy -- which command
    the bare `clever <manifest>` shorthand runs, and which flags to apply:

        "defaults": {
          "command": "transpile",   // default: transpile
          "jobs": 8, "config": "debug", "target": "App",
          "no_embed": true, "run": false, "verbose": false
        }
    """
    d: dict = {}
    try:
        d = (json.loads(manifest_path.read_text(encoding="utf-8")).get("defaults") or {})
    except (OSError, json.JSONDecodeError):
        pass
    cmd = d.get("command", "transpile")
    flags: list[str] = []
    if cmd in _DEFAULT_FLAG_CMDS:
        if d.get("jobs") is not None:
            flags += ["-j", str(d["jobs"])]
        if d.get("config"):
            flags += ["--config", str(d["config"])]
        if d.get("target"):
            flags += ["--target", str(d["target"])]
        if d.get("no_embed"):
            flags.append("--no-embed")
        if d.get("run"):
            flags.append("--run")
        if d.get("verbose"):
            flags.append("-v")
    return cmd, flags


def _expand_shorthand(argv: list[str]) -> list[str]:
    """Let `clever [<manifest>]` stand in for the manifest's default command:
      * `clever`                       -> ./clever.json in the current directory
      * `clever path/to/clever.json`   -> that manifest (or a dir containing one)
    The stored `defaults` supply the command + flags; any trailing args override
    them. A real subcommand or a leading option is passed through untouched."""
    if argv and (argv[0] in _SUBCOMMANDS or argv[0].startswith("-")):
        return argv
    if not argv:
        cand = Path("clever.json")
        if not cand.exists():
            return argv                     # let argparse show usage
        manifest, rest = cand, []
    else:
        p = Path(argv[0])
        if p.is_dir():
            p = p / "clever.json"
        if not (p.name.endswith(".json") or p.exists()):
            return argv                     # not a manifest -> normal parsing/error
        manifest, rest = p, argv[1:]
    cmd, flags = _defaults_command_and_flags(manifest)
    return [cmd, str(manifest), *flags, *rest]


def main(argv=None) -> int:
    # Line-buffer stdout so progress is visible immediately when piped/tee'd
    # (Python block-buffers non-tty output by default).
    try:
        sys.stdout.reconfigure(line_buffering=True)
        sys.stderr.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--inspect"]:
        argv[0] = "inspect"
    argv = _expand_shorthand(argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (FileNotFoundError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
