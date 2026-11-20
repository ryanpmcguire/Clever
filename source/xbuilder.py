"""Transpiled build driver: modules -> .hpp/.cpp -> classic compile -> link -> run.

This is the payoff of the transpiler: there are NO C++ modules at compile time
at all. Every source is lowered to ordinary header/source text, every `.cpp` is
compiled independently with plain `-c` (no `-fmodule-output`, no `.pcm`, no
ordering or BMI-consistency constraints), then archived/linked exactly like the
module builder (we reuse its link recipes).

Layout under the clever dir:
  xpp/   transpiled .hpp/.cpp (and _impl/ for non-module sources)
  xobj/  object files
  xout/  Rev.lib / CAMDemo.exe + copied DLLs
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import concurrent.futures
import os
import threading
from time import perf_counter

from . import transpile as tx
from .builder import Builder
from .source_kinds import is_module_source, module_extensions


def clever_sha() -> str:
    """Hash of Clever's own source (every source/*.py): the transpiler version
    a transpile cache is keyed on."""
    import hashlib
    h = hashlib.sha256()
    for p in sorted(Path(__file__).resolve().parent.glob("*.py")):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


def _transpile_worker(task):
    """Top-level (picklable) worker for process-based transpile parallelism.
    Transpiling is GIL-bound (libclang AST walk + tokenize in Python), so
    threads don't help; separate processes do."""
    from pathlib import Path
    from . import transpile as _tx
    rel, repo, xpp, mhpp, parse_args, project_root, module_exts, embed = task
    repo = Path(repo); xpp = Path(xpp)
    mhpp = {k: Path(v) for k, v in mhpp.items()}
    pr = Path(project_root) if project_root else None
    started = perf_counter()
    if is_module_source(rel, tuple(module_exts)):
        _, cpp, res, syms = _tx.transpile(rel, repo, xpp, mhpp, parse_args, embed)
    else:
        cpp, res, syms = _tx.transpile_impl(rel, repo, xpp, mhpp, pr, embed)
    return rel, (str(cpp) if cpp else None), res, syms, perf_counter() - started


class XBuilder(Builder):
    def __init__(self, manifest, repo, store, digests, verbose=False, jobs=0, reporter=None):
        super().__init__(manifest, repo, store, set(), digests=digests, verbose=verbose,
                         reporter=reporter)
        self.xpp = store.root / "xpp"    # transpiled .hpp/.cpp
        self.xobj = store.root / "obj"   # object files
        self.out = store.root / "out"    # Rev.lib / exe + DLLs (base link uses self.out)
        self.cpp_of: dict[str, Path] = {}
        self.jobs = jobs if jobs and jobs > 0 else (os.cpu_count() or 4)
        self.module_exts = module_extensions(manifest)
        compiler = manifest["compiler"]
        # These defaults preserve the Windows/clang behavior existing
        # manifests rely on. Cross-toolchain manifests can explicitly provide
        # empty lists or their own flags/includes.
        self.transpile_flags = list(compiler.get(
            "transpile_flags", ["-DNOMINMAX"]
        ))
        self.force_includes = list(compiler.get(
            "force_includes", ["winsock2.h", "windows.h", "commctrl.h"]
        ))
        self._lock = threading.Lock()
        self._n = 0
        # Incremental state: previous run's hashes/deps vs this run's.
        self._cache_path = store.root / "xbuild-cache.json"
        self.prev = self._load_cache()
        self.cur = {"files": {}, "objs": {}}
        self._sha_cache: dict[str, str] = {}
        # File("...") lowering, chosen by the config: "disk" or "embed".
        self.embed = manifest.get("resources", "disk") == "embed"

    def _load_cache(self) -> dict:
        """The previous run's state. Transpiled files are reused only if the
        same Clever produced them: a Clever change re-transpiles everything
        (objects stay keyed on their .cpp content, so unchanged output still
        reuses its object)."""
        import json
        cache = {"files": {}, "objs": {}}
        if self._cache_path.exists():
            try:
                cache = json.loads(self._cache_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        if cache.get("clever") != clever_sha():
            cache["files"] = {}
        return cache

    def _save_cache(self) -> None:
        import json
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._cache_path.write_text(json.dumps({"clever": clever_sha(), **self.cur}),
                                    encoding="utf-8")

    def _sha(self, path) -> str:
        import hashlib
        key = str(path)
        if key in self._sha_cache:
            return self._sha_cache[key]
        try:
            h = hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]
        except OSError:
            h = ""
        self._sha_cache[key] = h
        return h

    def _flags_sig(self, t: dict, rel: str) -> str:
        import hashlib
        values = [self._compiler_for(rel), *self._base_flags(t, rel)]
        return hashlib.sha256(("\0".join(values)).encode()).hexdigest()[:16]

    @staticmethod
    def _is_passthrough_source(rel: str) -> bool:
        """C and assembly inputs must retain their native language and suffix."""
        return Path(rel).suffix.lower() in {".c", ".s", ".asm"}

    def _cpp_path_for(self, rel: str) -> Path:
        if is_module_source(rel, self.module_exts):
            return tx.cpp_path(self.xpp, self.provides.get(rel), Path(rel).stem)
        return tx.impl_path(self.xpp, rel)

    @staticmethod
    def _parse_depfile(path: Path) -> list[str]:
        """Return the header paths a .d (makefile-style) depfile lists."""
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        text = text.replace("\\\n", " ").replace("\\\r\n", " ")
        if ":" in text:
            text = text.split(":", 1)[1]
        return [tok for tok in text.split() if tok not in ("\\",)]

    def _tick(self, total: int, msg: str) -> None:
        with self._lock:
            self._n += 1
            print(f"  [{self._n:>3}/{total}] {msg}")

    # objects live under xobj/<target>/<safe rel>.obj (safe = drive-less, no '..')
    def _obj(self, rel: str) -> Path:
        return self.xobj / self.target_of[rel]["name"] / (self._safe_key(rel) + ".obj")

    # C++ modules don't leak macros across `import`, but our header `#include`s
    # do. Suppress windows.h's `max`/`min` macros (they clobber std::max/min)
    # to restore the module-world behaviour. Applied to both the parse and the
    # classic compile.
    # NOMINMAX: drop windows.h's max/min macros (clobber std::max/min).
    # (WIN32_LEAN_AND_MEAN is deliberately NOT set globally: it strips the OLE /
    # shell pieces of windows.h that CAM's GUI needs -- LPMSG, DLGPROC, etc.
    # The winsock1-vs-winsock2 clash it guarded against is confined to Rev's
    # socket TUs, which include <winsock2.h> before any windows.h themselves.)
    def _base_flags(self, t: dict, rel: str | None = None) -> list[str]:
        return super()._base_flags(t, rel) + self.transpile_flags

    def _parse_args(self, t: dict) -> list[str]:
        fl = []
        for d in t.get("include_dirs", []):
            fl.append("-I" + str(self.repo / d))
        for d in t.get("defines", []):
            fl.append("-D" + d)
        cf = t.get("compile_flags", [])
        i = 0
        while i < len(cf):
            if cf[i] == "-isystem" and i + 1 < len(cf):
                fl += ["-isystem", cf[i + 1]]; i += 2; continue
            i += 1
        return fl + self.transpile_flags + ["-x", "c++", "-std=" + self.std]

    # -- stage: transpile everything --------------------------------------

    def _run_pool(self, items, fn):
        """Run fn over items across self.jobs threads; return list of results."""
        if self.jobs == 1:
            return [fn(x) for x in items]
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.jobs) as ex:
            return list(ex.map(fn, items))

    def transpile_all(self) -> None:
        digests = {rel: {"provides": self.provides.get(rel)} for rel in self.rels}
        mhpp = tx.build_module_hpp_map(digests, self.xpp)
        for logical, concrete in self.module_aliases.items():
            concrete = self.resolve_module(concrete)
            if concrete in mhpp:
                mhpp[logical] = mhpp[concrete]
        mhpp_str = {k: str(v) for k, v in mhpp.items()}
        total = len(self.rels)
        extra = self.manifest.get("comprehend", {}).get("extra_args", [])

        # PROJECT_ROOT (for resolving non-"./" resource paths) from defines.
        project_root = ""
        for t in self.manifest["targets"]:
            for d in t.get("defines", []):
                if d.startswith("PROJECT_ROOT="):
                    project_root = d.split("=", 1)[1].strip('"')

        # Decide per source: re-transpile only if its content changed (L1), the
        # parse flags changed, or an EMBEDDED RESOURCE it references changed --
        # otherwise reuse the existing .hpp/.cpp.
        import hashlib
        tasks = []
        meta: dict[str, tuple[str, str]] = {}  # rel -> (src_sha, pa_sig)
        reused = 0
        for rel in self.rels:
            is_module = is_module_source(rel, self.module_exts)
            passthrough = self._is_passthrough_source(rel)
            self.cpp_of[rel] = self.repo / rel if passthrough else self._cpp_path_for(rel)
            src_sha = self._sha(self.repo / rel)
            pa = (self._parse_args(self.target_of[rel]) + extra) if is_module else []
            pa_sig = hashlib.sha256("\0".join(pa + (["<embed>"] if self.embed else [])).encode()).hexdigest()[:16]
            meta[rel] = (src_sha, pa_sig)
            prev = self.prev["files"].get(rel)
            cpp = self.cpp_of[rel]
            hpp = cpp.with_suffix(".hpp")
            res_ok = prev and all(self._sha(p) == s
                                  for p, s in prev.get("res_deps", {}).items())
            # STRUCTURAL mtime guard (orthogonal to the content hash): if the
            # source is newer on disk than the artifacts it should have produced,
            # ALWAYS re-transpile -- even if src_sha "matches". This closes the
            # race where a file edited *during* a build leaves the cache recording
            # a sha for artifacts that were actually generated from older bytes.
            if passthrough:
                self.cur["files"][rel] = {
                    "src_sha": src_sha, "pa": pa_sig, "symbols": [],
                    "hpp_sha": "", "cpp_sha": src_sha, "res_deps": {},
                }
                continue
            arts = [cpp] + ([hpp] if is_module else [])
            src_mtime = self._mtime(self.repo / rel)
            mtime_ok = all(a.exists() and src_mtime <= self._mtime(a) for a in arts)
            if (prev and prev.get("src_sha") == src_sha and prev.get("pa") == pa_sig
                    and res_ok and cpp.exists()
                    and (not is_module or hpp.exists())
                    and mtime_ok):
                self.cur["files"][rel] = prev  # unchanged: reuse artifacts + hashes
                reused += 1
                continue
            tasks.append((rel, str(self.repo), str(self.xpp), mhpp_str, pa, project_root, self.module_exts, self.embed))

        if self.reporter is None:
            print(f"[1/3] Transpiling: {len(tasks)} changed, {reused} reused (-j{self.jobs})...")
        else:
            self.reporter.phase("Transpiling", f"{len(tasks)} changed, {reused} reused, {self.jobs} jobs")
            self.reporter.start_work("transpile", [task[0] for task in tasks])

        def consume(quads):
            for i, (rel, cpp, res, syms, elapsed) in enumerate(quads, 1):
                if self.reporter is None:
                    print(f"  [{i:>3}/{len(tasks)}] XPP {rel}")
                # The files were just rewritten -> drop any cached hashes.
                self._sha_cache.pop(str(self.cpp_of[rel]), None)
                hpp = self.cpp_of[rel].with_suffix(".hpp") if is_module_source(rel, self.module_exts) else None
                if hpp:
                    self._sha_cache.pop(str(hpp), None)
                src_sha, pa_sig = meta[rel]
                self.cur["files"][rel] = {
                    "src_sha": src_sha, "pa": pa_sig,
                    "symbols": (syms or {}).get("symbols", []),
                    "members": (syms or {}).get("members", []),
                    "hpp_sha": self._sha(hpp) if hpp else "",
                    "cpp_sha": self._sha(self.cpp_of[rel]),
                    # Disk mode returns no paths. Embed mode returns the embedded
                    # files; their bytes live in the per-exe unit, not in this
                    # file's output, so they are not re-transpile deps.
                    "res_deps": {} if self.embed else {p: self._sha(p) for p in (res or [])},
                    "embeds": list(res or []) if self.embed else [],
                }
                if self.reporter is not None:
                    self.reporter.work_done("transpile", rel, elapsed)

        # Transpiling is GIL-bound (Python AST walk) -> PROCESSES for parallelism.
        if not tasks:
            pass
        elif self.jobs == 1:
            consume(_transpile_worker(t) for t in tasks)
        else:
            with concurrent.futures.ProcessPoolExecutor(max_workers=self.jobs) as ex:
                consume(ex.map(_transpile_worker, tasks))
        if self.reporter is None:
            print(f"      transpiled into {self.xpp}")
        else:
            self.reporter.complete("Transpiling", f"{len(tasks)} generated")
        self._qualify_collisions([t[0] for t in tasks])

    def _qualify_collisions(self, retranspiled: list[str]) -> None:
        """Pre-disambiguate names defined in >1 namespace: in each (re)transpiled
        file, rewrite unqualified collision-name uses to the namespace that file's
        own module / imports actually provide. This neutralises the leaked
        `using namespace` directives that headers (unlike modules) propagate."""
        # Collision map (name -> {namespaces}) and module -> [[ns,name]] from ALL files.
        name_ns: dict[str, set] = {}
        mod_syms: dict[str, list] = {}
        for rel, fc in self.cur["files"].items():
            mod = self.provides.get(rel)
            syms = fc.get("symbols", [])
            if mod:
                mod_syms[mod] = syms
            for ns, name in syms:
                name_ns.setdefault(name, set()).add(ns)
        collisions = {n for n, nss in name_ns.items() if len(nss) > 1}
        if not collisions or not retranspiled:
            return
        n_qual = 0
        for rel in retranspiled:
            # NEVER qualify a name this file itself declares -- at namespace
            # scope (unambiguous there; qualifying would break ctor/dtor/
            # out-of-line syntax) or as a class member (C++ lookup inside the
            # class finds the member before any namespace).
            own = {name for _, name in mod_syms.get(self.provides.get(rel), [])}
            own |= set(self.cur["files"][rel].get("members", []))
            # Qualify imported collision names: target = the namespace of the
            # single import that provides it (skip if two imports conflict).
            n2t: dict[str, str] = {}
            conflict: set = set()
            for M in self.requires.get(rel, []):
                for ns, name in mod_syms.get(M, []):
                    if name not in collisions or name in own:
                        continue
                    if name in n2t and n2t[name] != ns:
                        conflict.add(name)
                    else:
                        n2t.setdefault(name, ns)
            for name in conflict:
                n2t.pop(name, None)
            if not n2t:
                continue
            for path in ({self.cpp_of[rel], self.cpp_of[rel].with_suffix(".hpp")}
                         if is_module_source(rel, self.module_exts) else {self.cpp_of[rel]}):
                if not path.exists():
                    continue
                text = path.read_bytes().decode("latin-1")
                new = tx.qualify_text(text, n2t)
                if new != text:
                    path.write_bytes(new.encode("latin-1"))
                    self._sha_cache.pop(str(path), None)
                    n_qual += 1
            # refresh recorded hashes (qualify rewrote the files)
            fc = self.cur["files"][rel]
            hpp = self.cpp_of[rel].with_suffix(".hpp") if is_module_source(rel, self.module_exts) else None
            fc["hpp_sha"] = self._sha(hpp) if hpp else ""
            fc["cpp_sha"] = self._sha(self.cpp_of[rel])
        if n_qual and self.reporter is None:
            print(f"      qualified {len(collisions)} colliding name(s) in {n_qual} file(s)")

    # -- stage: classic compile -------------------------------------------

    def _obj_dirty(self, rel: str, flags_sig: str) -> bool:
        """A .obj must be rebuilt if it's missing, its own .cpp changed, the
        flags changed, any header in its recorded depfile changed, OR (structural
        guard) any input is newer on disk than the .obj -- the latter catches an
        input edited *during* a build that the content hash might otherwise have
        recorded as already-built."""
        obj = self._obj(rel)
        if not obj.exists():
            return True
        prev = self.prev["objs"].get(rel)
        if not prev or prev.get("flags") != flags_sig:
            return True
        if prev.get("cpp_sha") != self.cur["files"].get(rel, {}).get("cpp_sha"):
            return True
        obj_mtime = self._mtime(obj)
        cpp = self.cpp_of.get(rel)
        if cpp is not None and self._mtime(cpp) > obj_mtime:   # .cpp newer than .obj
            return True
        for dep, sha in prev.get("deps", {}).items():
            if self._sha(dep) != sha:           # a #included header changed
                return True
            if self._mtime(dep) > obj_mtime:    # .hpp/header newer than .obj
                return True
        return False

    @staticmethod
    def _mtime(p) -> float:
        """Modification time, or -inf if the path is missing (so a missing input
        never reads as 'newer' and a missing artifact always reads as 'older')."""
        try:
            return Path(p).stat().st_mtime
        except OSError:
            return float("-inf")

    # Module imports are opaque BMIs, so in module-world no single TU ever saw
    # both <winsock2.h> (Rev's sockets) and the OLE/shell half of <windows.h>
    # (OpenCASCADE pulls shlobj/ole2 transitively). Transpiling flattens every
    # imported module's global-fragment includes into one TU, resurfacing the
    # classic winsock ordering clash. Force <winsock2.h> in first, before any
    # header in the TU: that establishes winsock2 (no winsock1 redefinitions)
    # AND pulls the full windows.h (so LPMSG/DLGPROC exist for later ole2.h).
    # commctrl.h likewise: windows.h does not include it, but shlobj/shobjidl
    # (propagated into consumers via File.win.hpp) need HIMAGELIST/TBBUTTON from
    # it. In module-world each module's global fragment arranged this ordering;
    # flattening loses it, so we restore a small curated prelude here.
    def _compile_classic(self, rel: str, flags_sig: str, total: int = 0) -> bool:
        started = perf_counter()
        t = self.target_of[rel]
        cpp = self.cpp_of.get(rel)
        if cpp is None:
            return True
        obj = self._obj(rel)
        obj.parent.mkdir(parents=True, exist_ok=True)
        dep = Path(str(obj) + ".d")
        forced = [arg for header in self.force_includes
                  for arg in ("-include", header)]
        passthrough = self._is_passthrough_source(rel)
        compiler = self._compiler_for(rel)
        language_args = [] if passthrough else ["-x", "c++"]
        cmd = [compiler, *self._base_flags(t, rel), *forced,
               *language_args, "-MMD", "-MF", str(dep),
               "-c", str(cpp), "-o", str(obj)]
        label = self._source_language(rel).upper()
        if self.reporter is None:
            self._tick(total, f"{label} {t['name']}/{Path(rel).name}")
        if self.verbose:
            print("       " + " ".join(cmd))
        p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(self.repo))
        if self.reporter is not None:
            self.reporter.work_done("build", rel, perf_counter() - started)
        if p.returncode != 0:
            with self._lock:
                output = (p.stdout + "\n" + p.stderr).strip()
                if self.reporter is None:
                    print(f"FAILED: {rel}\n{output}")
                else:
                    self.reporter.failure("compile", rel, output)
            return False
        if p.stderr.strip():
            with self._lock:
                if self.reporter is None:
                    print(p.stderr)
                else:
                    self.reporter.record("compile", rel, p.stderr, success=True)
        deps = {d: self._sha(d) for d in self._parse_depfile(dep)}
        with self._lock:
            self.compiled.add(rel)
            self.cur["objs"][rel] = {
                "cpp_sha": self.cur["files"].get(rel, {}).get("cpp_sha"),
                "flags": flags_sig, "deps": deps,
            }
        return True

    # -- stage: embedded resources (embed mode) ----------------------------

    def _resource_units(self) -> bool:
        """Embed mode: give each exe ONE generated unit defining every resource
        its sources (and its `depends`' sources) embed, each once, keyed by
        res_key(path). Written only when its text changes; compiled when its
        object is missing or older. Its object joins the exe's link through
        `_generated_objects`."""
        if not self.embed:
            return True
        by_name = {t["name"]: t for t in self.manifest["targets"]}
        for t in self.manifest["targets"]:
            if t["kind"] != "exe":
                continue
            names, stack = set(), [t["name"]]
            while stack:
                n = stack.pop()
                if n in names or n not in by_name:
                    continue
                names.add(n)
                stack += by_name[n].get("depends", [])
            paths = {p for rel in self.rels if self.target_of[rel]["name"] in names
                     for p in self.cur["files"].get(rel, {}).get("embeds", [])}
            t["_generated_objects"] = []
            if not paths:
                continue
            _, text = tx.generate_resource_units({tx.res_key(p): p for p in paths})
            cpp = self.xpp / "_clever_res" / (t["name"] + ".res.cpp")
            obj = self.xobj / t["name"] / "_clever_res.obj"
            cpp.parent.mkdir(parents=True, exist_ok=True)
            obj.parent.mkdir(parents=True, exist_ok=True)
            data = text.encode("latin-1")
            if not cpp.exists() or cpp.read_bytes() != data:
                cpp.write_bytes(data)
            t["_generated_objects"] = [str(obj)]
            if obj.exists() and self._mtime(cpp) <= self._mtime(obj):
                continue
            cmd = [self.cxx, *super()._base_flags(t), "-x", "c++",
                   "-c", str(cpp), "-o", str(obj)]
            if self.reporter is None:
                print(f"  RES  {t['name']}: {len(paths)} embedded resource(s)")
            p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(self.repo))
            if p.returncode != 0:
                output = (p.stdout + "\n" + p.stderr).strip()
                if self.reporter is None:
                    print(f"FAILED: {cpp}\n{output}")
                else:
                    self.reporter.failure("compile", str(cpp), output)
                return False
        return True

    # -- orchestration -----------------------------------------------------

    def build(self) -> bool:
        self.transpile_all()
        total = len(self.rels)
        self._n = 0
        # Decide which objects are actually dirty (content + header propagation).
        def fsig(r: str) -> str:
            return (self._flags_sig(self.target_of[r], r) + "|"
                    + "\0".join(self.force_includes))
        todo = [r for r in self.rels if self._obj_dirty(r, fsig(r))]
        # Carry forward cache for objects we are NOT rebuilding.
        for r in self.rels:
            if r not in todo and r in self.prev["objs"]:
                self.cur["objs"][r] = self.prev["objs"][r]
        if self.reporter is None:
            print(f"[2/3] Compiling: {len(todo)} dirty, {len(self.rels) - len(todo)} cached (-j{self.jobs})...")
        else:
            self.reporter.phase("Compiling", f"{len(todo)} dirty, {len(self.rels) - len(todo)} cached, {self.jobs} jobs")
            self.reporter.start_work("build", todo)
        results = self._run_pool(
            todo, lambda r: self._compile_classic(r, fsig(r), len(todo)))
        if not all(results) or not self._resource_units():
            self._save_cache()
            return False
        if self.reporter is not None:
            self.reporter.complete(
                "Compiling", f"{len(todo)} compiled, {len(self.rels) - len(todo)} cached")

        # Link a target if any of its objects was (re)built, its output is
        # missing, a static dependency relinked, or a previously compiled
        # object is newer than the output. The freshness check is essential
        # after a failed link: object compilation is valid and cached, but the
        # older output must still be replaced on the next build.
        if self.reporter is None:
            print("[3/3] Linking...")
        else:
            self.reporter.phase("Linking")
        recompiled = set(self.compiled)
        relinked = set()
        targets_by_name = {target["name"]: target for target in self.manifest["targets"]}
        planned = set()
        for t in sorted(self.manifest["targets"], key=lambda x: 0 if x["kind"] == "static" else 1):
            out = self._target_output(t)
            output_mtime = self._mtime(out)
            if (any(r in recompiled for r in t["sources"])
                    or any(d in planned for d in t.get("depends", []))
                    or any(self._mtime(self._obj(r)) > output_mtime for r in t["sources"])
                    or any(self._mtime(o) > output_mtime for o in t.get("_generated_objects", []))
                    or any(dependency in targets_by_name and
                           self._mtime(self._target_output(targets_by_name[dependency])) > output_mtime
                           for dependency in t.get("depends", []))
                    or not out.exists()):
                planned.add(t["name"])
        if self.reporter is not None:
            self.reporter.start_work("link", sorted(planned))
        for t in sorted(self.manifest["targets"], key=lambda x: 0 if x["kind"] == "static" else 1):
            out = self._target_output(t)
            touched = any(r in recompiled for r in t["sources"])
            dep_relinked = any(d in relinked for d in t.get("depends", []))
            output_mtime = self._mtime(out)
            object_newer = any(
                self._mtime(self._obj(r)) > output_mtime for r in t["sources"]
            ) or any(self._mtime(o) > output_mtime for o in t.get("_generated_objects", []))
            dependency_newer = any(
                dependency in targets_by_name and
                self._mtime(self._target_output(targets_by_name[dependency])) > output_mtime
                for dependency in t.get("depends", [])
            )
            if not (
                touched or dep_relinked or object_newer or dependency_newer or not out.exists()
            ):
                continue
            ok = self._link_static(t) if t["kind"] == "static" else self._link_exe(t)
            if not ok:
                self._save_cache()
                return False
            relinked.add(t["name"])
        self.__dict__["_relinked"] = relinked
        self._save_cache()
        if self.reporter is not None:
            self.reporter.complete("Linking", ", ".join(sorted(self.__dict__.get("_relinked", set()))) or "nothing to link")
        return True
