# The index document of a tool (`1stop.md`)

Every tool has one main document that tells the chatbot what the tool is and where to look. The owner of the repository or folder writes it and keeps it up to date.

- **GitHub:** save it as `1stop.md` in the root of the repository.
- **Google Drive:** make a document called `1stop` in the folder of the tool. A Google Doc, a Word file or a Markdown file all work.

When a user picks a tool in the chat, the start of this document goes to the AI with every question. So keep it short, about one page, and put the most important things first. Without it, the README is used. The Sources page shows which tools still need one.

Never write passwords or keys in it.

## Template

Copy the text below and fill it in.

```markdown
# <Name of the tool>

## What it is
<Two or three sentences: what the tool does and who uses it.>

## Other names
<Short names and abbreviations that people use, such as "PP" for Prompt Pulse.>

## Owner
<Name and work email of the person to ask.>

## Status
<In development, live or retired. Current version. Link to the tool.>

## Documents
| Document | What it answers |
| --- | --- |
| README.md | How to install and start it |
| docs/api.md | All API endpoints |
| <file> | <one line> |

## Outdated or draft documents
<Documents that should not be trusted, and what to read instead.>
```
