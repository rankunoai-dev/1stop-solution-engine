# 1Stop: Fixes by Branch

| | |
| --- | --- |
| **Prepared by** | Aadish Sonawane |
| **Date** | 24 December 2026 |
| **Combined branch** | `aadish/all-fixes-combined` |
| **Starting point** | `main` at `6be2989` |

This document explains every fix: what the problem was, how it was fixed, and what else the fix affects. What is not finished is in a second document, [REMAINING_WORK.md](REMAINING_WORK.md).

## 1. Summary

The work is on 14 branches, one per area. The combined branch contains all 14, with the merge conflicts already resolved, plus four fixes found while running the finished app.

On `main`, four problems stopped the product from working on a real database:

1. No document could be indexed.
2. Chat search failed on every question.
3. Login emails were never sent.
4. The background worker never started.

All four are fixed. The most important security gaps are closed too, for example login codes that could be guessed without limit.

| Check on the combined branch | Result |
| --- | --- |
| Python tests without a database | 890 pass |
| Python integration tests (real Postgres and embedding model) | 166 pass |
| Web app tests | 60 pass |
| Type checks, lint, layer rules and web build | Pass |

There are no new database migrations. Only the downgrade step of migration `0001` changed.

## 2. The 14 branches

They are listed in merge order. The latest commit on each branch summarises everything on that branch.

| # | Branch (`aadish/…`) | What it does | Latest commit | Earlier commits |
| --- | --- | --- | --- | --- |
| 1 | `fix-login-reload-loop` | Stops the login page from reloading for ever | `3277c95` | none |
| 2 | `fix-backend-api-contracts` | Makes the API return what the web app expects | `1193a33` | `95b10c4`, `097c541` |
| 3 | `fix-frontend-admin-auth` | Repairs the admin pages | `1034126` | `269435b` |
| 4 | `fix-backend-security-auth` | Makes login limits hold and closes access gaps | `f282513` | `b1b9d82`, `1133c40`, `e87ca57` |
| 5 | `fix-backend-ingestion-jobs` | Makes document sync and indexing work | `3720c90` | `6a38640`, `3f69f15` |
| 6 | `feat-gitleaks-secret-scanner` | Scans documents for secrets | `402749c` | `fc327c1` |
| 7 | `fix-backend-chat-rag` | Repairs search, answers and database use in chat | `179ebb6` | `0bc66ad`, `d7c8141`, `87718b9`, `c31ae84` |
| 8 | `feat-worker-job-handlers` | Runs background jobs and sends login emails | `7423946` | `535442d`, `f65e50f`, `5105d0b` |
| 9 | `feat-paid-llm-adapters` | Adds Anthropic and Google Gemini | `2fc714b` | `6004b35` |
| 10 | `feat-drive-registry-sync` | Imports the tool list from CSV content | `735e9a0` | `8190b93` |
| 11 | `feat-ranking-caps-feedback` | Uses ratings in search, makes spending caps editable | `b9c72d3` | `decc91c` |
| 12 | `fix-frontend-chat-ui` | Repairs the chat page and adds history | `9151234` | `1c11407` |
| 13 | `test-redteam-suite` | Adds security tests | `5d6de0d` | none |
| 14 | `fix-build-ci-docker` | Repairs the web build, CI, Docker and database tests | `230908a` | `e42ccdd`, `ceb5f2c`, `f1f4324` |

## 3. Each branch in detail

### 3.1 `fix-login-reload-loop`

**Problem.** A visitor who was not logged in saw the login page reload for ever. The page asked the server "who am I?", got "not logged in", reloaded, and asked again.

**How it was fixed**
1. The "who am I?" check no longer reloads the page when the answer is "not logged in".
2. Nothing redirects to the login page while the user is already on it.
3. An expired session on any other page still sends the user to the login page, once.

**What it affects**
- Every page of the web app, because they all share this request code (`web/src/api/client.ts`).

### 3.2 `fix-backend-api-contracts`

**Problem.** Several API endpoints returned something different from what the web app expected, so pages broke or failed silently.

**How it was fixed**
1. `GET /me` now also returns the CSRF token, the security token that every change needs.
2. Creating or updating a user returns the same usage figures as the user list.
3. The sync status endpoint formats its date correctly. It used to fail with error 500 after the first sync.
4. Unknown `/api/...` addresses return a proper 404 instead of the home page.
5. Changing or submitting a card that is not a draft returns an error instead of doing nothing.
6. A new "revise" endpoint moves a card in review or published back to draft. Before, it could never be edited again.

**What it affects**
- Admin pages for users and cards, and the session check in the web app.
- API clients that relied on a silent success when changing a non-draft card now get a 404 or 422.

### 3.3 `fix-frontend-admin-auth`

**Problem.** The admin pages used different field names from the API. The CSRF token was also lost on every page reload, so buttons stopped working.

**How it was fixed**
1. The token is loaded again after a reload and cleared on logout.
2. The Spend page and the kill switch use the API's real field names.
3. The Jobs filter uses the real job statuses.
4. "Submit for review" saves the form first, so unsaved edits are not lost.
5. An "Edit again" button reopens a card in review or published.

**What it affects**
- The Spend, Jobs and Card Review pages.
- It needs `fix-backend-api-contracts`, which provides the token and the "revise" endpoint.

### 3.4 `fix-backend-security-auth`

**Problem.** Login codes could be guessed without limit. The app counted wrong tries, but the error it raised cancelled the saved count. Several other access checks were missing.

**How it was fixed**
1. The error is now returned after the count is saved, so the limits on wrong tries hold. Each code works only once.
2. Login limits use the visitor's own address, not the hosting proxy's.
3. Chat and feedback require the CSRF token.
4. Session cookies are HTTPS-only in production, and other websites can no longer call the API.
5. `ALLOWED_EMAILS` now works: listed people get a staff account on first login.
6. Admins cannot remove their own admin role, and list sizes, ids and text lengths are checked.
7. The Jobs and Audit endpoints no longer fail on Postgres.
8. Logins, logouts, user changes and the kill switch are written to the audit log.
9. The 180-day cleanup also covers feedback text and old login codes.

**What it affects**
- **Settings:** set `TRUSTED_PROXY_HOPS=1` on Railway and fill in `ALLOWED_EMAILS`.
- **API clients:** chat and feedback calls without a CSRF token are refused.
- **Database:** more rows in the audit log. Old feedback text is cleared.
- It needs branches 2 and 3. Without them, chat stops working after a page reload.

### 3.5 `fix-backend-ingestion-jobs`

**Problem.** No document could be indexed. The embeddings (the lists of numbers that search compares) were sent to Postgres as plain text, but the column has the type `vector`, so Postgres rejected them. A source could also be synced only once, and deleted documents stayed searchable.

**How it was fixed**
1. A proper `vector` column type was added in the code, so embeddings are stored in the `chunks.embedding` vector column.
2. A source can be synced any number of times. Two requests for the same source share one waiting job.
3. Files are downloaded from GitHub before the database transaction opens, and embedding runs in a separate thread.
4. When a file disappears from the repository, its document is marked as deleted and its text sections (chunks) are switched off. All three search queries skip them, and saved answers based on them are cleared.
5. An incomplete file list from GitHub stops the sync, so missing files are not mistaken for deleted ones.
6. A change to `1stop.yaml` alone updates which documents are restricted. An invalid `1stop.yaml` stops the sync.
7. Published tool cards and completed handover answers are now searchable, and a repository sync no longer removes them.
8. A job that keeps failing or whose worker died is closed instead of staying "running", and missed schedules do not all run at once.
9. Code blocks stay whole when a document is split into sections.

**What it affects**
- **Database:** `documents`, `chunks`, `jobs`, `answer_cache` and `quarantine_items`. The structure is unchanged.
- **Search and chat:** they had nothing to search before this fix.
- **Tool cards and handover pages:** approving a card now adds it to search.
- **Access:** restricted flags follow `1stop.yaml` at every sync that finds a new commit.
- Deleted documents are hidden, not erased. Their text stays in the database.

### 3.6 `feat-gitleaks-secret-scanner`

**Problem.** The sync was meant to check documents for passwords and keys, but the scanner was a placeholder that never found anything.

**How it was fixed**
1. Every file is scanned with gitleaks before it is stored.
2. A file with a secret is put in quarantine and not indexed.
3. In production, the sync stops if gitleaks is missing. A scan without a report counts as a failure, not as "clean".
4. The scan runs in a separate thread, so the app stays responsive.

**What it affects**
- **Sync:** it takes longer, because each file is scanned.
- **Quarantine page:** it now shows real entries.
- **Deployment:** the server needs the gitleaks program. The Docker image from branch 14 includes it.

### 3.7 `fix-backend-chat-rag`

**Problem.** The search SQL failed on a real database, so chat could not answer anything. Saved answers could also show staff the content of restricted documents. And each chat kept a database connection for the whole answer. The app has 15 connections, so 15 slow answers made every other page wait.

**How it was fixed**
1. The SQL for search and for the feedback summary was rewritten so that it runs on Postgres.
2. Answers that used a restricted document are never saved for reuse. A saved answer is ignored once one of its sources is restricted, replaced or deleted.
3. **Database connections:**
   - A chat uses one connection to find the documents and reserve the cost.
   - It gives that connection back before the AI model starts writing.
   - It takes a new one for a moment at the end, to save the answer.
4. The estimated cost is recorded before the answer and corrected afterwards, so parallel questions cannot pass the spending cap unnoticed.
5. Text inside documents and questions cannot break out of its place in the prompt.
6. Feedback is stored on the answer that was rated. Two negative ratings remove a saved answer.
7. Weak search results are ignored, each user can ask 200 questions a day, and admins can search restricted documents.
8. Ollama problems with model names, timeouts and open connections are fixed.

**Measured effect of step 3.** Both versions ran in Docker on a laptop, with a stand-in AI model that takes 4 seconds per answer. Every question was answered in both versions.

| Users asking at the same moment | | Before | After |
| --- | --- | --- | --- |
| 40 | Slowest first word | 9.7 s | 2.7 s |
| 40 | All answers finished | 13.6 s | 6.9 s |
| 40 | Slowest load of another page | 8.2 s | 0.5 s |
| 100 | Slowest first word | 26.8 s | 5.4 s |
| 100 | All answers finished | 30.8 s | 9.6 s |
| 100 | Slowest load of another page | 9.1 s | 1.4 s |

The pool size is unchanged: 5 connections, growing to 15 when busy. What changed is that a chat no longer occupies one while it waits for the AI model.

**What it affects**
- **All pages:** they share the connection pool with chat.
- **Database:** `answer_cache`, `llm_calls`, `messages`, `citations` and `feedback`.
- **Spend page:** a running answer shows its estimated cost until it finishes.
- Restricted answers cost a model call every time, because they are not saved.

### 3.8 `feat-worker-job-handlers`

**Problem.** The code for background jobs existed, but nothing started it, and nothing handled the login email job. So nobody could receive a login code. In addition, a job stayed locked in one long database transaction while it ran. During a sync the Jobs page showed "queued", and pressing "Sync now" again waited until the sync had finished.

**How it was fixed**
1. The worker and the scheduler start together with the API.
2. Handlers were added for login emails, spend alerts and the weekly sync.
3. Emails have their own worker loop, so a long sync cannot delay a login code.
4. Taking a job is saved first, then the job runs, then the result is saved. The Jobs page shows "running", and "Sync now" answers at once (3.0 seconds before, 0.0 after, during a 4-second test job).
5. The worker renews its lock during a long job, so no other worker takes it. If the worker dies, another one takes the job after the lock expires.
6. A normal shutdown puts the interrupted job back in the queue.
7. The worker survives database errors and tries again with a growing delay.
8. Sending email cannot block the app, and the login code is removed from the job once it is sent.

**What it affects**
- **Login:** it depends on the worker and on working SMTP settings.
- **Deployment:** the API process now also runs the jobs. `ONESTOP_RUN_WORKER=0` turns that off if a separate worker is used.
- **Database:** the `jobs` table is updated twice per job, and more often for long jobs.
- **Job code:** a job that is interrupted runs again from the start, so handlers must be safe to repeat.

### 3.9 `feat-paid-llm-adapters`

**Problem.** Anthropic and Google Gemini could be chosen in the settings, but there was no code behind them.

**How it was fixed**
1. Both providers now stream answers and report tokens and cost.
2. The Gemini key is sent in a header. In the address it could have reached the logs.
3. `LLM_MODEL` must be set for these providers, because old default models get shut down.
4. The price list was corrected.

**What it affects**
- **Settings:** `LLM_PROVIDER`, `LLM_MODEL` and the provider's API key.
- **Spending caps:** they depend on the price list. A new model needs a price in `src/integrations/llm/pricing.py`.

### 3.10 `feat-drive-registry-sync`

**Problem.** There was no way to import the shared list of tools.

**How it was fixed**
1. A reader turns the CSV content into tools and checks every row.
2. A background job creates or updates the tools and their GitHub sources, and keeps a copy of each import.
3. Rows with an unknown status or repository are reported without stopping the import. Empty cells keep the stored value.

**What it affects**
- **Database:** `tools`, `sources` and the import snapshots.
- **Tools page and tool filter in chat:** imported tools appear there.
- The download from Google Drive was added later. See section 7.

### 3.11 `feat-ranking-caps-feedback`

**Problem.** Ratings were stored but never used. Spending caps could be changed only in the server settings.

**How it was fixed**
1. Ratings raise or lower a section's search score, limited to between 0.5 and 1.5 times.
2. A new endpoint saves the daily and monthly caps, and the spending check uses them.
3. Admins get an email at 50, 80 and 95 percent of a cap.
4. A new endpoint lists feedback for admins.

**What it affects**
- **Search order:** answers can change as ratings come in.
- **Settings:** caps saved through the API replace the ones in the server settings.
- **Email:** alerts need the worker and the SMTP settings.

### 3.12 `fix-frontend-chat-ui`

**Problem.** Replies appeared twice in development, every spending limit showed the same message, and old conversations could not be opened.

**How it was fixed**
1. Each reply is added once.
2. The daily cap, monthly cap and kill switch have their own messages.
3. A "New chat" button, a History panel and source badges were added.
4. A rating goes to the answer it is shown under, with an optional reason.
5. Links are clickable only for RankUno sites and the `rankunoai-dev` GitHub organisation.

**What it affects**
- The chat page only.
- It needs `fix-backend-chat-rag`. The older API rejects ratings that name an answer.

### 3.13 `test-redteam-suite`

**Problem.** There were no automated security checks.

**What was added.** Tests that secret files are never indexed, that every search query applies its access filters, that invented sources are removed from answers, and that one session's CSRF token does not work in another.

**What it affects**
- Only the tests. The app itself is unchanged.

### 3.14 `fix-build-ci-docker`

**Problem.** The web app did not compile, and CI did not notice. The Docker image could not be built, because the install step ran before the README and the code were copied. Running the database tests could empty the real database.

**How it was fixed**
1. The type errors and broken web tests were fixed.
2. CI now checks the web app and runs the database tests on a real Postgres.
3. The Docker image contains the prompt files and a verified copy of gitleaks.
4. Tests use only the test database, even if `DATABASE_URL` points somewhere else.

**What it affects**
- **CI:** pull requests that break the web app or the database code now fail.
- **Docker image:** it includes gitleaks.
- **Developers:** database tests need `TEST_DATABASE_URL`.

## 4. Four fixes that exist only on the combined branch

These problems showed up when the finished app was run in Docker with a real GitHub repository and a real AI model.

| Commit | Problem | Fix | What it affects |
| --- | --- | --- | --- |
| `7cc9231` | Without a GitHub token, a sync did nothing but was marked as successful. | Public repositories sync without a token. A private one, or a wrong token, now fails with a clear reason. | Sync and the Jobs page |
| `43e9200` | In Docker, every web page returned 404 and the log file could not be written. | The container runs the code from the folder that holds the web files. | The Docker image |
| `cbff030` | A failed AI call was recorded only as "400 Bad Request". | The provider's own reason is recorded, for example that the credit has run out. | The records of AI calls |
| `8f38ec1` | Changes were saved just after the response was sent. A request sent straight after login failed in 10 of 25 tries. | Changes are saved before the response is sent (0 of 25 afterwards). | All API endpoints. Needs FastAPI 0.121 or newer. |

## 5. How the branches fit together

Merge them in the order of section 2. Some depend on others:

| Branch | Needs | Why |
| --- | --- | --- |
| `fix-frontend-admin-auth` | `fix-backend-api-contracts` | "Edit again" and the token after a reload |
| `fix-backend-security-auth` | The two branches above | Chat now needs the CSRF token |
| `fix-frontend-chat-ui` | `fix-backend-chat-rag` | Ratings name the rated answer |
| `feat-gitleaks-secret-scanner` | `fix-build-ci-docker`, in production | The Docker image must contain gitleaks |
| `fix-build-ci-docker` | The backend branches | Its database tests fail without them, so it is last |

Five files conflict when the branches are merged separately. The combined branch already contains these solutions:

| File | Branches | Solution |
| --- | --- | --- |
| `src/modules/api/routes_admin_users.py` | 2 and 4 | Keep both: write the audit entry, then return the full usage figures. |
| `src/modules/ingestion/sync.py` | 5 and 6 | Keep both: download the files first, then open the transaction and pass in the scanner. |
| `src/modules/api/routes_chat.py` | 4 and 7 | Take the version from branch 7. It already contains the security checks of branch 4. |
| `web/src/components/FeedbackBar.test.tsx` | 12 and 14 | Take the version from branch 12. |
| `web/src/pages/admin/AdminCardReviewPage.tsx` | 3 and 14 | Keep the `ApiError` import and remove the unused `HandoverState`. |

**To accept everything,** merge the combined branch into `main` with a merge commit, not a squash. Each of the 14 branches then stays visible as its own merge and can be undone on its own.

**To accept only some branches,** merge them in order and add the fixes of section 4 separately.

## 6. Settings to check before deploying

| Setting | What to do |
| --- | --- |
| `GITHUB_TOKEN` | Needed for private repositories |
| `TRUSTED_PROXY_HOPS` | Set to `1` on Railway. Otherwise all visitors share one login limit. |
| `ALLOWED_EMAILS` | List the staff addresses. If empty, only the first admin and users added by an admin can log in. |
| `LLM_PROVIDER`, `LLM_MODEL` and the API key | Required for Anthropic and Gemini |
| SMTP settings | Required, because login codes are sent by email |
| `ONESTOP_RUN_WORKER` | Leave unset, unless a separate worker runs |

## 7. Later additions: `aadish/r1-integration`

This branch starts from the combined branch and adds the best parts of the versions by Aditi, Khushi and Anaya, plus corrections found while comparing them (28 December 2026).

| Problem | Fix | Also affects |
| --- | --- | --- |
| Files were read and indexed one after another. | Eight files are read at a time, and the embedding model runs once for all changed files. | Syncs of all sources |
| Outside production, files were let through when the secret scanner was missing. | A missing scanner now blocks. In development, a simple built-in scanner is used instead. | Local setups without gitleaks |
| With one tool chosen, the chat could still answer from other tools. | Only the chosen tool is searched. If nothing is found, the page says which tool was searched. | Saved answers from before are not reused |
| Source numbers that do not exist were shown while the answer was typed. | They are removed before the text is shown. | Chat page |
| An answer was lost when the user closed the page. | The answer is finished and saved in the background. | Chat history, spending records |
| The login cookie was not marked secure on HTTPS in development. | It is, whenever the visitor uses HTTPS. | Login |
| Nothing downloaded the tool list from Google Drive. | A service account reads an Excel file or Google Sheet every week. | Tools, sources, weekly job |
| Documents in Google Drive could not be searched. | A Drive folder can be linked to a tool on the Sources page. Its Google Docs and Markdown files are synced every week, like a repository. | Sources page, weekly job, secret scan |
| Source numbers in an answer could not be clicked. | The address of every document is stored at each sync. The numbers and the source titles open it on GitHub or in Google Drive. | Migration `0005`, chat page, chat history |
| There was no page to add tools and repositories. | The Sources page adds them, imports a CSV file and starts syncs. | Audit log |
| Only five of the nine fields of a tool card could be edited. | All nine can be edited. | Tool cards in search |
| With a tool chosen, at most two passages of its README were used. | A chosen tool with few documents can now fill the whole search result. | Answers with a tool filter |
| Groq could not be used. | A Groq adapter was added. | `LLM_PROVIDER`, `GROQ_API_KEY` |
| Groq's larger model sometimes writes a source as 【4】, so it was not linked. | The adapter turns it into `[4]`. | Sources under Groq answers |
| Groq sometimes writes `the brand[4].` without a space, and the number was not counted as a source. | A number directly behind a word counts when the sentence or line ends there. Code such as `arr[1]` is still left alone. | Sources, chat history |
| When a provider's rate limit was used up, the chat only said "LLM streaming failed". | It says that the AI model is busy and how long to wait. | Groq, Anthropic and Gemini |

New Python packages: `openpyxl` and `cryptography`.

New database migration: `0005` adds the column `documents.url`. The links appear after the next sync of each source. That first sync reads and re-embeds every file once (local model, no LLM cost) and drops the cached answers built from those files. Later syncs embed only changed files.

| Check | Result |
| --- | --- |
| Docker image, with a real sync and real Groq answers | Works |
| Login code and spending alert through real Gmail | Sent |
| Sync of a private repository with a token | Works |
| Python tests without a database | 965 pass |
| Python integration tests | 173 pass |
| Web app tests | 69 pass |
| Type checks, lint, layer rules and web build | Pass |

### Changes after the review of 28 December 2026

| Problem | Fix | Also affects |
| --- | --- | --- |
| After every new commit or Drive change, all files were downloaded again. | GitHub and Drive give a hash or change time for each file. Only new and changed files are downloaded. | Column `documents.source_hash` |
| Only Markdown files, and Google Docs in Drive, could be read. | Word, PowerPoint, Excel, PDF, text files, Google Sheets and Slides are turned into Markdown first. Files over 15 MB are skipped (text files: 1 MB). | New packages `python-docx`, `python-pptx`, `pypdf` |
| Sources had to be added one by one, by address. | Two lists show the content of the shared Drive folders and all repositories. Several can be ticked. A folder comes with its subfolders. The first sync starts by itself. | Sources page |
| A stored section did not say which tool or document it came from. | Every section starts with a header line. | All sections are embedded once more |
| Ratings changed the search order after very few votes. | The rating is removed. The old table stays. | Chat page, weekly summary |
| A question was lost when its answer failed or the app was closed. | The question is saved first. The chat shows the answer, "answer in progress" or a Try again button. | `GET /conversations/{id}` has `answer_state` |
| Opening a chat again and every new answer asked the database for things the browser already had. | Opened chats and the list stay in the browser until logout or until the page is closed. | Chat page |
| The AI did not know what a tool is when no section explained it. | The owner writes `1stop.md`. It goes to the AI with every question about that tool. | [Template](INDEX_DOCUMENT_TEMPLATE.md) |
| The chat offered tools without documents, which can give no answer. | Only tools with documents are offered. The Sources page names the tools that have no source. | `GET /tools` has `has_documents` |
| "Which tool can help with ..." could leave out a tool, because only a technical section of it was found. | The AI also gets the start of the index document or README of up to three tools that were found. | Answers without a tool filter use a little more of the AI limit |
| Follow-up questions such as "which is better" were searched word for word, so they found nothing useful. | They are searched together with the last two questions, and the AI also gets the sections that the last two answers used. | New prompt `answer_v2.md`; answers saved in the cache before are not used again |

New database migration: `0006` adds the column `documents.source_hash` and removes the weekly rating summary. Ten minutes after the upgrade, every source is read once more by itself. Stop any old worker before the upgrade: the ten-minute delay does not stop it from claiming these jobs. The upgrade must finish before the new app starts.

| Check | Result |
| --- | --- |
| Four real Drive folders and one real file, with Word, PowerPoint, Excel and Markdown files | Synced |
| Second sync of a Drive folder with nine files, nothing changed | No download; the first sync needed 10 requests |
| Question asked and connection closed at once | The answer was saved |
| Python tests without a database | 989 pass |
| Python integration tests | 177 pass |
| Web app tests | 78 pass |
| Type checks, lint, layer rules and web build | Pass |
