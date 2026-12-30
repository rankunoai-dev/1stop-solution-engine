# Dummy tools

Made-up tools for trying the chat agent. They are not RankUno products.

| Folder | What it does | How it runs |
| :-- | :-- | :-- |
| `csv-cleaner` | Tidies CSV files | Python command, and it really works |
| `meta-writer` | Writes page titles and meta descriptions in English | A Claude skill (`SKILL.md`) |
| `link-checker` | Finds broken links on a website | Node command (documents only) |
| `report-mailer` | Emails a weekly PDF report | Docker (documents only) |

`tool_card.json` holds what an admin would have approved in the tool card.
The problems to try them with are in `eval/sets/agent_plans.jsonl`. Each one names the
result we expect.

## Questions for a demo

Load the tools with `python scripts/load_dummy_tools.py`, then ask these in the chat. The links
of the dummy tools go to `example.com`, so they open no real tool. The right column is what we
expect. The AI decides, so it can choose differently.

| Question | Expected plan |
| :-- | :-- |
| Remove duplicate rows from a CSV file. Trim extra spaces in every column. | One tool |
| Find the broken links on my website and save them as CSV. Then remove duplicate rows from that CSV. | Two tools |
| Find broken links on a website. Skip all links that point to PDF files. | Tool, then prompt |
| I have an Excel file with repeated rows. Give me a CSV without them. | Prompt, then tool |
| Write page titles and meta descriptions for a list of web pages. Write them in German. | Prompt with the skill attached |
| Sort my CSV file by year. | Prompt only |
| Email the weekly PDF report to a list of people. Send it on Friday instead of Monday. | Open, with a request to the maintainer |
| Email the weekly PDF report to a client. Post the same report to our Slack channel. | Tool, then by hand |
| Book meeting rooms and order lunch for visitors. | Nothing can do it |
| report | One question back |
| What can Link Checker not do? | A normal answer with its source |
