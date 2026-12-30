# CSV Cleaner

CSV Cleaner tidies a CSV file so it is ready for a report or an import. You give it one
file and it writes a clean copy. Your original file is never changed.

## What it can do

- Remove duplicate rows from a CSV file.
- Trim extra spaces in every column.
- Remove empty rows.
- Rename column headers to lower case with underscores.

## How to run it

    python clean.py input.csv output.csv

Add `--rename-headers` to rename the column headers as well.

## Files

- `clean.py` is the whole tool.
- `README.md` explains the options.

## Limitations

- It cannot read Excel workbooks.
- It does not merge several files into one.
- It does not sort rows or change the date format.
