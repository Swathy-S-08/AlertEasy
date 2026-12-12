from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from src.alerteasy.language_config import target_languages

ROOT = Path(__file__).resolve().parent
LANGS = target_languages()


def collect() -> list[dict]:
    rows = []
    for path in sorted((ROOT / "outputs").glob("alert_*.json")):
        item = json.loads(path.read_text(encoding="utf-8"))
        checks = item.get("check_results", {})
        factchecks = checks.get("facts", {})
        row = {"alert": path.stem}
        for lang in LANGS:
            row[f"fact_match_{lang}"] = factchecks.get(lang, {}).get("passed")
            row[f"readability_{lang}"] = item.get("scores", {}).get(lang, {})
        row.update({"verifier_retries": checks.get("retries"), "review_decision": item.get("review_status"), "flags": item.get("flags", [])})
        rows.append(row)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Export AlertEasy evaluation results as JSON or CSV.")
    parser.add_argument("--format", choices=("json", "csv"), default="json")
    parser.add_argument("--output", default="evaluation_export")
    args = parser.parse_args()
    rows = collect()
    target = ROOT / f"{args.output}.{args.format}"
    if args.format == "json":
        target.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        fields = ["alert", *[field for lang in LANGS for field in (f"fact_match_{lang}", f"readability_{lang}")], "verifier_retries", "review_decision", "flags"]
        with target.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for row in rows:
                writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value for key, value in row.items()})
    print(target)


if __name__ == "__main__":
    main()
