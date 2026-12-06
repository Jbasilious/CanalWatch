"""Stream retained analysis records to JSONL or MariaDB-loadable TSV.

Run inside the container: python -m canalwatch.analysis export --output /data/exports
No live database connection or credentials are needed. Source SQLite is opened read-only.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3

TABLES = {
    "ais_observations": (
        "SELECT id,mmsi,at,received_at,accepted,disposition,data FROM observations ORDER BY id",
        ["observation_id", "mmsi", "observed_at", "received_at", "accepted", "disposition", "payload"],
    ),
    "prediction_revisions": (
        "SELECT id,prediction_id,at,data FROM prediction_revisions ORDER BY id",
        ["revision_id", "prediction_id", "recorded_at", "payload"],
    ),
    "ais_passages": (
        "SELECT event_id,at,data FROM completed_passages ORDER BY event_id",
        ["event_id", "observed_at", "payload"],
    ),
    "hopa_snapshots": (
        "SELECT id,at,data FROM port_snapshots ORDER BY id",
        ["snapshot_id", "recorded_at", "payload"],
    ),
}


def tsv(value):
    if value is None:
        return r"\N"
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("\t", r"\t")
        .replace("\n", r"\n")
        .replace("\r", r"\r")
        .replace("\0", r"\0")
    )


def export(database, output):
    output.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    source = json.loads(db.execute("SELECT value FROM meta WHERE key='history_source_id'").fetchone()[0])
    counts = {}
    for name, (query, columns) in TABLES.items():
        count = 0
        with (output / (name + ".tsv")).open("w") as text, (output / (name + ".jsonl")).open("w") as lines:
            text.write("\t".join(["source_id"] + columns) + "\n")
            for row in db.execute(query):
                text.write("\t".join(tsv(x) for x in [source, *row]) + "\n")
                record = dict(zip(columns, row))
                record["source_id"] = source
                record["payload"] = json.loads(record["payload"])
                lines.write(json.dumps(record, ensure_ascii=True) + "\n")
                count += 1
        counts[name] = count
    db.close()
    (output / "manifest.json").write_text(
        json.dumps(
            {
                "source_id": source,
                "counts": counts,
                "bridge_ground_truth": False,
                "timestamps": "UTC ISO-8601",
                "database_credentials_included": False,
            },
            indent=2,
        )
    )
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["export"])
    parser.add_argument(
        "--database", type=Path, default=Path(os.environ.get("DATA_DIR", "/data")) / "canalwatch.sqlite3"
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(export(args.database, args.output)))
