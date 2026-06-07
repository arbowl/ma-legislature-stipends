"""Convert full_session.json to CSV."""

import csv
import json
import sys
from pathlib import Path


def convert(session_id: str) -> Path:
    json_path = Path(f"docs/{session_id}/reports/full_session.json")
    csv_path = json_path.with_suffix(".csv")

    data = json.loads(json_path.read_text())
    members = data["members"]

    if not members:
        raise ValueError("No members found in JSON.")

    fields = list(members[0].keys())
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(members)

    print(f"Wrote {len(members)} rows to {csv_path}")
    return csv_path


if __name__ == "__main__":
    session_id = sys.argv[1] if len(sys.argv) > 1 else "2025-2026"
    convert(session_id)
