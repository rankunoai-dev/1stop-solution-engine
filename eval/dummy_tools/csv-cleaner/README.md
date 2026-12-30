# CSV Cleaner

    python clean.py input.csv output.csv [--rename-headers]

| Option | Meaning |
| :-- | :-- |
| `input.csv` | The file to clean. It is only read. |
| `output.csv` | Where the clean copy is written. |
| `--rename-headers` | Rename headers to lower case with underscores. |

The tool uses only what comes with Python, so there is nothing to install.
At the end it prints how many rows it read, removed and wrote.
