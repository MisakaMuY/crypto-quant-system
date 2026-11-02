"""Read-only evidence aggregation. Outputs always use a new directory."""

import argparse
import json
from pathlib import Path

from research.evidence import write_snapshot


def main():
    parser = argparse.ArgumentParser(prog="python -m research")
    parser.add_argument(
        "--sources", type=Path, required=True, help="Local JSON array of BATCH/CASE paths"
    )
    parser.add_argument("--paper-feedback", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sources = json.loads(args.sources.read_bytes())
    paper = json.loads(args.paper_feedback.read_bytes()) if args.paper_feedback else None
    payload = write_snapshot(sources, args.output, paper_feedback=paper)
    print(
        json.dumps(
            {
                "baseline_id": payload["baseline_id"],
                "observed_windows": len(payload["evidence"]["observed_windows"]),
                "sources": len(payload["evidence"]["sources"]),
                "formal_admission": False,
            }
        )
    )


if __name__ == "__main__":
    main()
