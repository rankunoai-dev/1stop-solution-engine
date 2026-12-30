# Dummy tools

Made-up tools for trying the prompt card pipeline. They are not RankUno products.

| Folder | What it does | How it runs |
| :-- | :-- | :-- |
| `csv-cleaner` | Tidies CSV files | Python command, and it really works |
| `meta-writer` | Writes page titles and meta descriptions in English | A Claude skill (`SKILL.md`) |
| `link-checker` | Finds broken links on a website | Node command (documents only) |
| `report-mailer` | Emails a weekly PDF report | Docker (documents only) |

`tool_card.json` holds what an admin would have approved in the tool card.
The problems to try them with are in `eval/sets/prompt_card.jsonl`. Each one names the
tool and the result we expect: a full match, a partial match or no match.
