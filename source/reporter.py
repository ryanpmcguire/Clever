"""Compact build reporting and persistent diagnostics for Clever."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path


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

    def _supports_unicode(self) -> bool:
        encoding = getattr(self.stream, "encoding", None)
        try:
            "✓─".encode(encoding or "utf-8")
            return True
        except UnicodeEncodeError:
            return False

    def _write(self, text="") -> None:
        print(text, file=self.stream, flush=True)

    def heading(self, title: str) -> None:
        rule = "─" if self._unicode else "-"
        width = min(76, max(42, shutil.get_terminal_size().columns))
        self._write(f"\n{rule * 3} {title.upper()} {rule * max(0, width - len(title) - 5)}")

    def phase(self, name: str, detail: str = "") -> None:
        suffix = f"  {detail}" if detail else ""
        self._write(f"  ..  {name}{suffix}")

    def complete(self, name: str, detail: str = "") -> None:
        mark = "✓" if self._unicode else "OK"
        suffix = f"  {detail}" if detail else ""
        self._write(f"  {mark}  {name}{suffix}")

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
