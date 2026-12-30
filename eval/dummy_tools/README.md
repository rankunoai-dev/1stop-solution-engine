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
result we expect.

## Questions for a demo

Load the tools with `python scripts/load_dummy_tools.py`, then ask these on **Solve a problem**.

| Question | Result |
| :-- | :-- |
| Remove duplicate rows from a CSV file. Trim extra spaces in every column. | Ready to use |
| Find broken links on a website and save the list as a CSV file. | Ready to use |
| Tidy up a CSV export. Get rid of repeated lines and blank ones. | Ready to use |
| Hi, I am from the marketing team and we have a big launch next week. Can you remove the duplicate rows from my CSV file? | Ready to use, the story is ignored |
| Find the broken links on my website and save them as CSV. Then remove duplicate rows from that CSV. | Ready to use, two tools together |
| Remove duplicate rows from a CSV file. Then sort the rows by date. | Prompt card, a small code change |
| Write page titles and meta descriptions for a list of web pages. Write them in German. | Prompt card, a change to the instructions |
| Email the weekly PDF report to a list of people. Send it on Friday instead of Monday. | Prompt card, a changed setting |
| Find broken links on a website. Skip all links that point to PDF files. | Prompt card, a small code change |
| Email the weekly PDF report to a client. Post the same report to our Slack channel. | Too big, ask the maintainer |
| Find broken links on a website. Repair them automatically in WordPress. | Too big, ask the maintainer |
| Turn podcast recordings into Hindi subtitles. | No tool fits |
| report | 1Stop asks what you mean |
| Book meeting rooms and order lunch for visitors. | No tool fits |
