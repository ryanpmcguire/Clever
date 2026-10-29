"""Compact build reporting and persistent diagnostics for Clever."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

from .timing import TimingHistory


_DIAGNOSTIC = re.compile(
    r"^(?P<file>.*?):(?P<line>\d+):(?P<column>\d+):\s*"
    r"(?:(?P<fatal>fatal)\s+)?(?P<severity>error|warning|note):\s*(?P<message>.*)$",
    re.IGNORECASE,
)


class BuildReporter:
    """Print a small build overview and retain detailed diagnostics on disk."""
    def __init__(self, root: Path, command: str, jobs: int = 0, stream=None):
        self.root = root
        self.command = command
        self.jobs = jobs
        self.stream = stream or sys.stdout
        self.records: list[dict] = []
        self.warnings = 0
        self.errors = 0
        self._unicode = self._supports_unicode()
        self.timings = TimingHistory(root)
        self._progress_lock = threading.Lock()
        self._progress = {}
        self._line_count = 0
        self._task_rows = {}
        self._task_details = {}
        self._planned_names = []
        self._plan_completed = set()
        self._plan_weights = {}
        self._plan_progress_row = None
        self._styled = (bool(getattr(self.stream, "isatty", lambda: False)()) or
                        os.environ.get("IMAGER_FORCE_TERMINAL_STYLE") == "1")
        self._line_redraw_enabled = bool(
            getattr(self.stream, "isatty", lambda: False)())
        # IDE build panes may report isatty() while logging cursor rewrites as
        # new rows. Only opt-in terminals may mutate previously printed rows.
        self._cursor_enabled = os.environ.get("IMAGER_CURSOR_REWRITE") == "1"
        self._last_plan_percent = None

    def _supports_unicode(self) -> bool:
        encoding = getattr(self.stream, "encoding", None)
        try:
            "✓─".encode(encoding or "utf-8")
            return True
        except UnicodeEncodeError:
            return False

    def _write(self, text="") -> None:
        print(text, file=self.stream, flush=True)
        self._line_count += text.count("\n") + 1

    def _columns(self) -> int:
        return max(24, shutil.get_terminal_size(fallback=(80, 24)).columns)

    def _rows(self) -> int:
        return max(8, shutil.get_terminal_size(fallback=(80, 24)).lines)

    def _can_rewrite(self, row: int) -> bool:
        return 0 <= self._line_count - row < self._rows() - 1

    def plan(self, names) -> None:
        self._planned_names = list(names)
        defaults = {"Transpiling": 0.5, "Compiling": 1.0, "Linking": 2.0}
        self._plan_weights = {name: defaults.get(name, 1.0) for name in self._planned_names}
        self._plan_progress_row = self._line_count
        self._write(self._plan_progress_text())
        self._last_plan_percent = 0
        for name in names:
            self._task_rows[name] = self._line_count
            if self._cursor_enabled:
                self._write(f"  {'☐' if self._unicode else '[ ]'}  {name}")
        if self._cursor_enabled:
            self._write()

    def _plan_progress_text(self) -> str:
        total = sum(self._plan_weights.values()) or 1.0
        completed = sum(self._plan_weights[name] for name in self._plan_completed)
        percent = min(100, int(completed * 100 / total))
        remaining = max(0.0, total - completed)
        label_width = min(18, max(8, self._columns() // 4))
        detail = f"~{self._duration(remaining)} left"
        bar = self._bar(percent, reserved=2 + label_width + 3 + 5 + len(detail) + 2)
        return (f"  {'Clever':<{label_width}} [{bar}] {percent:3d}%  {detail}")

    def _update_plan_progress(self) -> None:
        if self._plan_progress_row is None:
            return
        rendered = self._plan_progress_text()
        total = sum(self._plan_weights.values()) or 1.0
        completed = sum(self._plan_weights[name] for name in self._plan_completed)
        percent = min(100, int(completed * 100 / total))
        if not self._line_redraw_enabled and percent == self._last_plan_percent:
            return
        if not self._line_redraw_enabled and percent < 100:
            self._last_plan_percent = percent
            return
        self._last_plan_percent = percent
        if self._styled and self._cursor_enabled and self._can_rewrite(self._plan_progress_row):
            distance = self._line_count - self._plan_progress_row
            self.stream.write("\x1b[s")
            if distance:
                self.stream.write(f"\x1b[{distance}A")
            self.stream.write(f"\r{rendered}\x1b[K\x1b[u")
            if not getattr(self.stream, "isatty", lambda: False)():
                self.stream.write("\n")
                self._line_count += 1
            self.stream.flush()
        elif self._styled and self._line_redraw_enabled:
            end = "\n" if percent == 100 else ""
            self.stream.write(f"\r{rendered}\x1b[K{end}")
            self.stream.flush()
            if percent == 100:
                self._line_count += 1
        else:
            self._write(rendered)

    def _task(self, name: str, detail: str, complete: bool) -> None:
        mark = (("☑" if complete else "☐") if self._unicode else
                ("[x]" if complete else "[ ]"))
        suffix = f"  {detail}" if detail else ""
        rendered = f"  {mark}  {name}{suffix}"
        if not self._cursor_enabled and not complete:
            return
        if self._styled and self._cursor_enabled and self._can_rewrite(self._task_rows[name]):
            distance = self._line_count - self._task_rows[name]
            self.stream.write("\x1b[s")
            if distance:
                self.stream.write(f"\x1b[{distance}A")
            self.stream.write(f"\r{rendered}\x1b[K\x1b[u")
            if not getattr(self.stream, "isatty", lambda: False)():
                self.stream.write("\n")
                self._line_count += 1
            self.stream.flush()
        elif self._styled and self._line_redraw_enabled:
            self.stream.write(f"\r{rendered}\x1b[K\n")
            self.stream.flush()
            self._line_count += 1
        else:
            self._write(rendered)

    def heading(self, title: str) -> None:
        rule = "─" if self._unicode else "-"
        width = max(len(title) + 5, min(76, self._columns()))
        self._write(f"\n{rule * 3} {title.upper()} {rule * max(0, width - len(title) - 5)}")

    def phase(self, name: str, detail: str = "") -> None:
        if name in self._task_rows:
            self._task_details[name] = detail
            self._task(name, detail, False)
        else:
            suffix = f"  {detail}" if detail else ""
            self._write(f"       {name}{suffix}")

    def complete(self, name: str, detail: str = "") -> None:
        if name in self._task_rows:
            self._task(name, detail or self._task_details.get(name, "complete"), True)
            self._plan_completed.add(name)
            self._update_plan_progress()
            return
        mark = "☑" if self._unicode else "[x]"
        suffix = f"  {detail}" if detail else ""
        self._write(f"  {mark}  {name}{suffix}")

    @staticmethod
    def _duration(seconds: float) -> str:
        if seconds < 10:
            return f"{seconds:.1f}s"
        minutes, secs = divmod(int(round(seconds)), 60)
        return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"

    def _bar(self, percent: int, *, reserved: int = 58) -> str:
        width = max(4, min(24, self._columns() - reserved))
        filled = width * percent // 100
        complete, remainder = ("█", "░") if self._unicode else ("#", "-")
        return complete * filled + remainder * (width - filled)

    def start_work(self, phase: str, subjects) -> None:
        estimates = {s: self.timings.estimate(phase, s) for s in subjects}
        workers = min(self.jobs, len(estimates)) if self.jobs > 0 and phase in {"transpile", "build"} else 1
        with self._progress_lock:
            self._progress[phase] = {"estimates": estimates, "done": set(), "workers": workers}
        planned = {"transpile": "Transpiling", "build": "Compiling", "link": "Linking"}.get(phase)
        if planned in self._plan_weights:
            self._plan_weights[planned] = max(0.001, sum(estimates.values()) / workers) if estimates else 0.001
            self._update_plan_progress()
        if estimates:
            self.phase(f"{phase.title()} estimate",
                       self._duration(sum(estimates.values()) / workers))

    def work_done(self, phase: str, subject: str, seconds: float) -> None:
        self.timings.record(phase, subject, seconds)
        with self._progress_lock:
            state = self._progress.get(phase)
            if not state or subject in state["done"]:
                return
            state["done"].add(subject)
            estimates = state["estimates"]
            total = sum(estimates.values())
            completed = sum(v for key, v in estimates.items() if key in state["done"])
            count, size = len(state["done"]), len(estimates)
            workers = state["workers"]
        percent = 100 if not total else min(100, int(completed * 100 / total))
        remaining = max(0.0, total - completed) / workers
        prefix = f"  [{self._bar(percent)}] {percent:>3}%  {phase.title()} {count}/{size}"
        detail = (f"{Path(subject).name} {self._duration(seconds)}  "
                  f"~{self._duration(remaining)} left")
        budget = self._columns() - len(prefix) - 2
        suffix = f"  {detail[:budget]}" if budget >= 4 else ""
        rendered = prefix + suffix
        if self._styled and self._line_redraw_enabled:
            end = "\n" if percent == 100 else ""
            self.stream.write(f"\r{rendered}\x1b[K{end}")
            self.stream.flush()
            if percent == 100:
                self._line_count += 1
        else:
            self._write(rendered)

    @staticmethod
    def diagnostics(output: str) -> list[dict]:
        parsed = []
        for text in output.splitlines():
            match = _DIAGNOSTIC.match(text.strip())
            if not match:
                continue
            item = match.groupdict()
            item["severity"] = "error" if item.pop("fatal") else item["severity"].lower()
            item["line"] = int(item["line"])
            item["column"] = int(item["column"])
            parsed.append(item)
        return parsed

    def record(self, phase: str, subject: str, output: str, *, success: bool) -> None:
        diagnostics = self.diagnostics(output)
        warnings = sum(item["severity"] == "warning" for item in diagnostics)
        errors = sum(item["severity"] == "error" for item in diagnostics)
        self.warnings += warnings
        self.errors += errors
        if output.strip() or diagnostics or not success:
            self.records.append({
                "phase": phase,
                "subject": subject,
                "success": success,
                "warnings": warnings,
                "errors": errors,
                "diagnostics": diagnostics,
                "output": output.strip(),
            })

    def failure(self, phase: str, subject: str, output: str) -> None:
        self.record(phase, subject, output, success=False)
        record = self.records[-1]
        detail = f"{record['errors']} error(s)"
        if record["warnings"]:
            detail += f", {record['warnings']} warning(s)"
        self._write(f"  XX  {phase} failed  {subject}  ({detail})")

    def finish(self, success: bool, *, compiled: int = 0, linked=()) -> None:
        self.timings.save()
        path = self.root / "last-build.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "schema": 1,
            "command": self.command,
            "success": success,
            "created_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "compiled": compiled,
            "linked": sorted(linked),
            "warnings": self.warnings,
            "errors": self.errors,
            "records": self.records,
        }, indent=2) + "\n", encoding="utf-8")
        if success:
            separator = " · " if self._unicode else " | "
            detail = f"{compiled} compiled"
            if linked:
                detail += f"{separator}linked {', '.join(sorted(linked))}"
            if self.warnings:
                detail += f"{separator}{self.warnings} warning(s); clever --inspect for details"
            self.complete("Build complete", detail)
        else:
            self._write(f"\n  XX  Build stopped. Run `clever --inspect` for diagnostics.")


def inspect_report(root: Path, *, file_filter: str | None = None, show_all: bool = False) -> int:
    path = root / "last-build.json"
    if not path.is_file():
        raise RuntimeError(f"No Clever build report at {path}. Run a build first.")
    report = json.loads(path.read_text(encoding="utf-8"))
    status = "succeeded" if report.get("success") else "failed"
    print(f"Clever build report: {status} | {report.get('command', 'build')}")
    print(f"  {report.get('compiled', 0)} compiled | {report.get('warnings', 0)} warning(s) | {report.get('errors', 0)} error(s)")
    records = report.get("records", [])
    if file_filter:
        needle = file_filter.replace("\\", "/").lower()
        records = [record for record in records if needle in record.get("subject", "").replace("\\", "/").lower()
                   or any(needle in item.get("file", "").replace("\\", "/").lower()
                          for item in record.get("diagnostics", []))]
    failures = [record for record in records if not record.get("success")]
    shown = failures or records
    if not shown:
        print("No matching diagnostics.")
        return 0
    for record in shown:
        print(f"\n{record['phase'].upper()}  {record['subject']}  "
              f"({record['errors']} error(s), {record['warnings']} warning(s))")
        diagnostics = record.get("diagnostics", [])
        limit = len(diagnostics) if show_all else 8
        for item in diagnostics[:limit]:
            print(f"  {item['file']}:{item['line']}:{item['column']}  {item['severity']}: {item['message']}")
        if len(diagnostics) > limit:
            print(f"  … {len(diagnostics) - limit} more; rerun with --all")
        if not diagnostics and record.get("output"):
            lines = record["output"].splitlines()
            for line in lines[-min(8, len(lines)):]:
                print(f"  {line}")
    return 0
