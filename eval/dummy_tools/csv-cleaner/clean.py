"""CSV Cleaner, a dummy tool: removes duplicate and empty rows and trims spaces."""

from __future__ import annotations

import argparse
import csv


def clean(rows: list[list[str]]) -> list[list[str]]:
    """Return *rows* trimmed, without empty rows and without repeats."""
    seen: set[tuple[str, ...]] = set()
    result = []
    for row in rows:
        trimmed = [" ".join(cell.split()) for cell in row]
        if any(trimmed) and tuple(trimmed) not in seen:
            seen.add(tuple(trimmed))
            result.append(trimmed)
    return result


def main() -> None:
    """Read the input file and write the clean copy."""
    parser = argparse.ArgumentParser(description="Clean a CSV file.")
    parser.add_argument("input")
    parser.add_argument("output")
    parser.add_argument("--rename-headers", action="store_true")
    args = parser.parse_args()

    with open(args.input, newline="", encoding="utf-8") as source:
        rows = list(csv.reader(source))
    cleaned = clean(rows)
    if args.rename_headers and cleaned:
        cleaned[0] = [cell.lower().replace(" ", "_") for cell in cleaned[0]]
    with open(args.output, "w", newline="", encoding="utf-8") as target:
        csv.writer(target).writerows(cleaned)
    print(f"Read {len(rows)} rows, removed {len(rows) - len(cleaned)}, wrote {len(cleaned)}.")


if __name__ == "__main__":
    main()
