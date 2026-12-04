"""Read and score sales.json in the same workspace Claude Code used."""

import json
import sys
from pathlib import Path

EXPECTED_ROWS = [
    {"item": "notebook", "amount": 12},
    {"item": "pen", "amount": 5},
    {"item": "folder", "amount": 25},
]
MAX_OUTPUT_BYTES = 64 * 1024


def grade(path: Path, expected_rows: list[object]) -> dict[str, bool | str]:
    if not path.exists():
        return {"matches": False, "reason": "The workspace did not contain sales.json."}
    if path.is_symlink() or not path.is_file():
        return {"matches": False, "reason": "sales.json must be a regular file."}
    with path.open("rb") as file:
        data = file.read(MAX_OUTPUT_BYTES + 1)
    if len(data) > MAX_OUTPUT_BYTES:
        return {"matches": False, "reason": "sales.json exceeds 64 KiB."}
    try:
        output = data.decode("utf-8")
        rows = json.loads(output)
    except ValueError:
        return {
            "matches": False,
            "reason": "sales.json could not be decoded as UTF-8 JSON.",
        }

    matches = rows == expected_rows
    return {
        "matches": matches,
        "reason": (
            "sales.json contains the expected rows in input order."
            if matches
            else "sales.json does not match the expected rows, values, and order."
        ),
        "output_excerpt": output[:4096],
    }


if __name__ == "__main__":
    print(json.dumps(grade(Path("/workspace/sales.json"), json.loads(sys.argv[1]))))
