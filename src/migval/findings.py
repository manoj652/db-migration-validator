"""Findings produced by the comparators and consumed by the reporters."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Severity(str, Enum):
    ERROR = "error"  # data loss / migration blocker
    WARNING = "warning"  # needs a human decision
    INFO = "info"  # expected, benign difference (documented)

    @property
    def rank(self) -> int:
        return {"error": 3, "warning": 2, "info": 1}[self.value]


class Category(str, Enum):
    TABLE = "table"
    COLUMN = "column"
    DATA_TYPE = "data_type"
    NULLABILITY = "nullability"
    DEFAULT = "default"
    IDENTITY = "identity"
    PRIMARY_KEY = "primary_key"
    FOREIGN_KEY = "foreign_key"
    INDEX = "index"
    CHECK = "check_constraint"
    CODE_OBJECT = "code_object"
    ROW_COUNT = "row_count"
    COLUMN_PROFILE = "column_profile"
    ROW_SAMPLE = "row_sample"
    RECONCILIATION = "reconciliation"
    SENSITIVE_DATA = "sensitive_data"
    COMPLIANCE = "compliance"
    CONNECTION = "connection"


@dataclass
class Finding:
    severity: Severity
    category: Category
    object: str  # e.g. "sales.orders.order_date"
    message: str
    source: Any = None
    target: Any = None
    recommendation: str | None = None
    rule: str | None = None  # stable rule id, e.g. MV-TYPE-NARROW

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.value
        d["category"] = self.category.value
        return d


@dataclass
class TableStat:
    """Per-table result row for the report's table matrix."""

    source: str
    target: str | None
    status: str  # matched | missing_in_target | extra_in_target
    columns_source: int = 0
    columns_target: int = 0
    rows_source: int | None = None
    rows_target: int | None = None
    errors: int = 0
    warnings: int = 0


@dataclass
class Result:
    source_label: str
    target_label: str
    findings: list[Finding] = field(default_factory=list)
    tables: list[TableStat] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def add(self, finding: Finding) -> None:
        self.findings.append(finding)

    def extend(self, findings: list[Finding]) -> None:
        self.findings.extend(findings)

    def counts(self) -> dict[str, int]:
        c = Counter(f.severity.value for f in self.findings)
        return {s.value: c.get(s.value, 0) for s in Severity}

    def by_category(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for f in self.findings:
            bucket = out.setdefault(f.category.value, {s.value: 0 for s in Severity})
            bucket[f.severity.value] += 1
        return dict(sorted(out.items()))

    def passed(self, fail_on: Severity = Severity.ERROR) -> bool:
        return not any(f.severity.rank >= fail_on.rank for f in self.findings)

    def score(self) -> int:
        """0-100 readiness score: errors cost 10, warnings 2, capped at 0."""
        c = self.counts()
        return max(0, 100 - c["error"] * 10 - c["warning"] * 2)

    def sorted_findings(self) -> list[Finding]:
        first = {Category.COMPLIANCE: 0, Category.SENSITIVE_DATA: 1, Category.RECONCILIATION: 2}
        return sorted(
            self.findings,
            key=lambda f: (-f.severity.rank, first.get(f.category, 9), f.category.value, f.object),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source_label,
            "target": self.target_label,
            "metadata": self.metadata,
            "summary": {
                "counts": self.counts(),
                "by_category": self.by_category(),
                "score": self.score(),
                "passed": self.passed(),
            },
            "tables": [asdict(t) for t in self.tables],
            "findings": [f.to_dict() for f in self.sorted_findings()],
        }
