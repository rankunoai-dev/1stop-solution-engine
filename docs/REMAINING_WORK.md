# 1Stop: Remaining Work

| | |
| --- | --- |
| **Prepared by** | Aadish Sonawane |
| **Date** | 29 December 2026 |
| **Applies to** | `aadish/r1-integration` |

This document lists what is not built, not connected, not good enough yet, or not tested. The finished work is in [FIXES_BY_BRANCH.md](FIXES_BY_BRANCH.md).

## 1. Most important first

| # | Item | Why it matters | Section |
| --- | --- | --- | --- |
| 1 | The Google Drive import of the tool list has never run against the real sheet | The tool list cannot be trusted to update itself yet | 2.1 |
| 2 | The Railway and Supabase deployment is untested | It has only run in Docker on a laptop | 5 |

## 2. Google Drive and GitHub

### 2.1 Google Drive

**What works.** The app downloads an Excel file or a Google Sheet from a Drive folder, creates and updates tools and their GitHub sources, and starts a sync for new repositories. It runs once a week or from the Sources page, and skips a file that has not changed. A CSV file can also be uploaded on the Sources page. Folders and files in Drive can be synced into the search as well: Markdown, text, Word, PowerPoint, Excel, PDF, and Google Docs, Sheets and Slides.

**What is missing**
- **A test with a real Google Doc, Google Sheet, PDF and text file.** Real Word, PowerPoint, Excel and Markdown files were synced and searched. The other types were only tested with stand-ins.
- **A test with the real sheet.** It was only tested with a stand-in for Google Drive. It needs a Google service account with the sheet shared to it, and the settings `GDRIVE_SERVICE_ACCOUNT_JSON_B64`, `GDRIVE_REGISTRY_FOLDER_ID` and `GDRIVE_REGISTRY_FILE_NAME`.
- **Column names.** Common names are understood. The names in the real sheet still have to be checked.
- **Tools removed from the sheet.** They stay in the app.
- **Scanned PDFs.** They hold pictures instead of text, so nothing can be read from them.
- **Part of a folder.** The list shows what is directly inside a shared folder, and a folder is added with all its subfolders. To use a deeper folder alone, or a whole shared folder, paste its address.

### 2.2 GitHub

**What works.** A public repository was synced for real without a token, and a private one with a token. If the token cannot see a repository, the sync fails with "not found" and the stored documents stay. New, changed and deleted files are recognised, and only the new and changed ones are downloaded.

**What is missing**
- **Changing or removing a source.** The Sources page can add and sync repositories, but not edit or remove them.
- **Updates.** Syncs run once a week or on request. A push to GitHub does not start one. A job that checks every few hours can be added.
- **Request limit.** Without a token, GitHub allows 60 requests an hour. A sync needs about one per changed file.
- **Large files.** Word, PowerPoint, Excel and PDF files over 15 MB and text files over 1 MB are skipped, and the Sources page says so.
- **Renamed files.** They count as a deleted file plus a new one.

## 3. Other parts that are not built or not connected

| Item | State today |
| --- | --- |
| Automatic drafting of tool cards by AI | The code exists, but nothing calls it. Cards are filled in by hand. |
| Reading a tool's details from its repository (manifest) | The code exists, but nothing calls it. |
| Review links for card owners | Links can be created and checked in code. No page or email uses them. |
| Weekly email to everyone after the weekly sync | Not built. The weekly sync runs, but it sends no email. |
| Email when a file is put in quarantine | Not built. Admins must open the Quarantine page. |
| Accepting a false alarm in quarantine | "Resolve" only closes the entry. The file stays out, and is flagged again at the next sync, until the text itself changes. |
| Form to change spending caps | API only |
| Error reports to Sentry | `SENTRY_DSN` can be set, but no code uses it. |
| Weekly database backup | Planned in `ARCHITECTURE.md`, but not built. |
| Permanent deletion of documents | Deleted documents are hidden from search, but their text stays in the database. |
| Last steps of the R1 plan | The security review document (`STEP5_R1.md`), the update of `ARCHITECTURE.md`, and the check of the R1 exit criteria are not done. |
| R2 features, such as the widget inside other tools | Not started. They were not part of this work. |

### 3.1 Prompt cards

| Item | Status |
| --- | --- |
| Prompt cards in the chat | Not built. They have their own page, **Solve a problem**; the chat does not use them yet. |
| Checking a changed tool that a user sends back (R2.5) | Not built. The address exists and answers "not built yet". Until then the card tells the user to send the files to the maintainer. |
| Telling the maintainer about problems that no tool solves (D-25) | Not built. |
| The borders of 40% and 80% | First guesses. All seven sample problems land in the right group with the real search model, but they were written for the dummy tools. Check the borders with real tools and real questions. An admin page for them does not exist; they are in `settings_kv` under `match_thresholds`. |
| Quality of the cards | Only tried, not measured. Google Gemini wrote four cards for the dummy tools, and all four passed the check in the last run. Nobody has given a card to an AI and used the changed tool yet. |
| Final design | Open. The steps run in a fixed order today. Whether some of them become agents is still to be decided. |

## 4. Chat quality

A test of the running app covered 42 questions and actions on two small public repositories, with Google Gemini. The result was 34 passed, 6 partly passed and 2 failed.

| Problem | Example | Suggested fix |
| --- | --- | --- |
| **Follow-up questions are tested on one conversation only.** They are now searched together with the last two questions. | "Which is better" after two questions about tools | Collect real conversations and add them to the evaluation set. |
| **Outdated documents are trusted.** | An answer said 10 results, as the old document did. | Correct the document, or give newer documents priority. |
| **No automatic retry.** | When the AI provider is busy, the user sees an error. | Retry once or twice after a short wait. |
| **Very long questions give the wrong message.** | Over 4,000 characters shows "Connection error". | Say that the question is too long. |
| **The relevance limit is probably too low (0.35).** | Unrelated questions scored up to 0.54, a relevant one 0.79. | Set it with a larger set of real questions. |
| **Bullet points are shown as `*`.** | Answers with lists | Support lists in the chat page. |
| **Cut-off or blocked answers have no notice.** | The model stops at its length limit or refuses. | Show a short message. |
| **A failed AI call is recorded as free.** | The provider may still charge for part of it. | Keep the estimated cost. |

## 5. Not tested yet

| Item | What was checked instead |
| --- | --- |
| Email from RankUno's own address | A login code and a spending alert were sent through a personal Gmail account. |
| Answers from Anthropic | The request reached the service, but the account had no credit. Anthropic gives that error for faulty requests too, so it proves only that the key and address work. The request format matches Anthropic's documentation. |
| Tool list, Google Docs and Google Sheets from the real Google Drive | A stand-in for Google Drive. Folders with Word, PowerPoint, Excel and Markdown files worked with the real one. |
| The new CI file on GitHub | The same checks, run on a laptop. The branch has not been pushed. |
| Railway, and the Supabase connection pooler | Docker on a laptop, with its own Postgres |
| Load with a real AI model or on the real server | 100 users at once on a laptop, with a stand-in AI model |
| Large repositories | The largest real sync had 16 documents (141 sections) and took 14 seconds. |
| Hiding restricted documents from staff in the running app | Automated tests only |
| Attempts to trick the AI through text in documents (prompt injection) | The text is escaped, and the security tests cover 18 small cases. None uses a real model. |
| Answer quality on RankUno's own documents | Two small public repositories |
| The search quality goal of the plan (the right document in the first 5 results for 90% of questions) | CI only requires 60%, on a small set of made-up documents |

## 6. Known limits

- **Database connections.** The app opens at most 15. A chat no longer holds one while the AI writes, so this is not a limit on the number of open chats. If all 15 are busy, a request waits up to 30 seconds and then fails.
- **One question at a time at the spending check.** Questions pass it one after another, so that the cap holds. The check is short, but it adds to the waiting time when many people ask at once.
- **Groq's free plan.** It allows 8,000 tokens a minute for `openai/gpt-oss-120b`, about three questions for the whole team. After that, the chat asks the user to wait. Regular use needs a paid Groq plan or another provider.
- **Jobs run one at a time.** Several repository syncs wait for each other. Emails have their own queue.
- **"Answer in progress" needs one server.** Only the server that writes an answer knows about it. With several servers, another one would show Try again instead until the answer is saved.
- **After a crash,** an interrupted job starts again after up to 15 minutes. After a normal restart it starts again at once.
