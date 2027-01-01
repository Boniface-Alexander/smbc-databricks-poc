from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "src"))

from migration_factory.packager.lvdash_builder import compile_lvdash_from_pbit  # noqa: E402


def main(argv: list[str]) -> int:
    if not argv:
        print("Usage: python scripts/measure_coverage.py <path1.pbit> [<path2.pbit> ...]")
        return 1

    total_datasets = 0
    total_null_datasets = 0
    combined_reasons: Counter[str] = Counter()

    for raw_path in argv:
        pbit_path = Path(raw_path)
        if not pbit_path.exists():
            print(f"ERROR: file not found: {pbit_path}")
            continue

        serialized, drop_ledger = compile_lvdash_from_pbit(
            pbit_path=pbit_path,
            display_name=pbit_path.stem,
            target_catalog="catalog_placeholder",
            target_schema="schema_placeholder",
        )
        doc = json.loads(serialized)
        datasets = doc.get("datasets") or []
        null_datasets = sum(
            1
            for ds in datasets
            if "CAST(NULL AS DOUBLE)" in "\n".join(str(line) for line in (ds.get("queryLines") or []))
        )
        file_reasons: Counter[str] = Counter(str(d.get("reason") or "") for d in drop_ledger if d.get("reason"))

        total_datasets += len(datasets)
        total_null_datasets += null_datasets
        combined_reasons.update(file_reasons)

        print(f"=== {pbit_path} ===")
        print(f"total_datasets: {len(datasets)}")
        print(f"null_datasets: {null_datasets}")
        print("reason_counts:")
        if file_reasons:
            for reason, count in sorted(file_reasons.items(), key=lambda kv: (-kv[1], kv[0])):
                print(f"  {reason}: {count}")
        else:
            print("  (none)")

    print("=== COMBINED TOTAL ===")
    print(f"files: {len(argv)}")
    print(f"total_datasets: {total_datasets}")
    print(f"null_datasets: {total_null_datasets}")
    print("reason_counts:")
    if combined_reasons:
        for reason, count in sorted(combined_reasons.items(), key=lambda kv: (-kv[1], kv[0])):
            print(f"  {reason}: {count}")
    else:
        print("  (none)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
