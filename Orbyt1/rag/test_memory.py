"""
proj8/rag/test_memory.py
Episodic memory — tracks test results and state ledger.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any
from datetime import datetime
import json


@dataclass
class TestResult:
    test_id:     str
    description: str       # what this test does e.g. "Create a new phone record"
    status:      str       # PASS | FAIL | SKIP
    reason:      str       # one-line outcome summary
    request:     dict
    response:    dict
    api_name:    str = ""  # e.g. "POST /api/phones"
    test_data:   str = ""  # key test data used e.g. serial_number, make, model
    test_case:   str = ""  # clear test case description e.g. "Verify that POST /api/phones creates a phone"
    actual:      str = ""  # what actually happened e.g. "HTTP 201, seq_no=7 returned"
    timestamp:   str = field(default_factory=lambda: datetime.now().isoformat())


class TestMemory:
    def __init__(self):
        self.results: list[TestResult] = []
        self.state:   dict[str, Any]   = {}

    def record(self, result: TestResult):
        self.results.append(result)
        icon = "✅" if result.status == "PASS" else ("⚠️" if result.status == "SKIP" else "❌")
        print(f"{icon} [{result.test_id}] {result.description}: {result.status} — {result.reason}")

    def set(self, key: str, value: Any):
        self.state[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self.state.get(key, default)

    def append_list(self, key: str, value: Any):
        if key not in self.state:
            self.state[key] = []
        self.state[key].append(value)

    def recent_context(self, n: int = 5) -> str:
        recent = self.results[-n:]
        if not recent:
            return "No tests executed yet."
        lines = ["Recent test results:"]
        for r in recent:
            lines.append(
                f"  [{r.test_id}] {r.description}: {r.status}"
                + (f" ({r.reason})" if r.status != "PASS" else "")
            )
        return "\n".join(lines)

    def state_context(self) -> str:
        if not self.state:
            return "State ledger: empty"
        lines = ["State ledger (resources created so far):"]
        for k, v in self.state.items():
            lines.append(f"  {k} = {json.dumps(v)}")
        return "\n".join(lines)

    def summary(self) -> dict:
        passed  = sum(1 for r in self.results if r.status == "PASS")
        failed  = sum(1 for r in self.results if r.status == "FAIL")
        skipped = sum(1 for r in self.results if r.status == "SKIP")
        return {
            "total": len(self.results), "passed": passed,
            "failed": failed, "skipped": skipped,
            "results": [
                {"test_id": r.test_id, "description": r.description,
                 "status": r.status, "reason": r.reason,
                 "api_name": r.api_name, "test_data": r.test_data,
                 "test_case": r.test_case, "actual": r.actual}
                for r in self.results
            ]
        }

    def print_summary(self):
        s = self.summary()
        print(f"\n{'═'*64}")
        print(f"  FINAL TEST REPORT")
        print(f"{'═'*64}")
        print(f"  {'ID':<8} {'DESCRIPTION':<40} STATUS")
        print(f"  {'-'*62}")
        for r in s["results"]:
            icon = "✅" if r["status"]=="PASS" else ("⚠️" if r["status"]=="SKIP" else "❌")
            print(f"  {icon} {r['test_id']:<6} {r['description']:<40} {r['status']}")
        print(f"  {'-'*62}")
        print(f"  Total: {s['total']}  Passed: {s['passed']}  Failed: {s['failed']}  Skipped: {s['skipped']}")
        outcome = "ALL PASSED ✅" if s["failed"] == 0 else f"{s['failed']} FAILED ❌"
        print(f"  Result: {outcome}")
        print(f"{'═'*64}\n")
