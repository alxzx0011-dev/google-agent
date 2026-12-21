<<<<<<< HEAD
# Business Intelligence Research Agent

An existing FastAPI application upgraded for evidence-based public business research. It plans research with Groq when configured, gathers public Google Maps and web information, inspects official website pages, finds public social profiles and competitors, checks gaps and conflicts, and saves structured findings and reports in SQLite. The dashboard shows job progress and report source links; reports can also be downloaded as PDFs.

The application uses public pages and search results only. It does not sign in, submit forms, bypass CAPTCHA, or attempt to access restricted content. Google Maps page parsing is unofficial and may stop working when Google changes its page format or applies rate limits. Individual Google review text may not be available; the agent reports that limitation rather than inventing review content.

## Setup

```bash
cd /home/alx/Documents/vscode/google_business_agent
source .venv/bin/activate
pip install -r requirements.txt
```

Create `.env` with a Groq API key for AI planning, sentiment analysis, gap review, and report writing:

```env
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=llama-3.3-70b-versatile
```

Research still produces a deterministic evidence-based report without Groq. Playwright is only used when a public page appears to require JavaScript rendering. To enable that optional path, install Chromium once:

```bash
playwright install chromium
```

## Run

```bash
cd /home/alx/Documents/vscode/google_business_agent
source .venv/bin/activate
uvicorn app.main:app --reload --host 127.0.0.1 --port 8001
```

Open <http://127.0.0.1:8001>. API documentation is at <http://127.0.0.1:8001/docs>.

## Research flow

1. Groq plans a minimum set of targeted searches; a validated heuristic plan is used if AI is unavailable.
2. Public Google Maps listings and search results are collected with caching and rate limits.
3. The selected official website is checked with HTTPX and BeautifulSoup first. Relevant About, Contact, Shop, product, account, and other public pages are inspected within crawl limits. Playwright is budgeted for pages that need client-side rendering.
4. Public social profiles, directories, reputation evidence, and nearby competitors are researched. Login-walled pages are not bypassed.
5. The agent detects duplicate facts, conflicting claims, missing information, and completeness gaps, then runs up to two targeted follow-up searches where appropriate.
6. Findings, evidence, source URLs, timestamps, verification labels, and the report are stored in the existing SQLite database.
7. The report includes recommendations and is available in Markdown in the dashboard and as a generated PDF.

## API

- `POST /api/research/start` — queue a research job; body `{"business":"Business name, City"}`.
- `GET /api/research/jobs/{job_id}` — poll status and progress.
- `POST /api/research` — synchronous compatibility endpoint.
- `GET /api/reports` — recent saved reports.
- `GET /api/reports/{report_id}` — report and structured evidence.
- `GET /api/reports/{report_id}/pdf` — download a PDF report.
- `DELETE /api/reports/{report_id}` — delete one saved report.
- `DELETE /api/reports` — clear saved reports.
- `GET /api/health` — application and AI configuration status.

Example synchronous request:

```bash
curl -X POST http://127.0.0.1:8001/api/research \
  -H 'Content-Type: application/json' \
  -d '{"business":"KC Export Shoes Jaipur"}'
```

## Project layout

```text
app/
├── agent/       planning, orchestration, progress and evidence synthesis
├── api/         FastAPI routes and request/response validation
├── database/    SQLite report storage and in-place schema migration
├── services/    Groq, fetching, sentiment, cache and PDF generation
├── static/      HTML, CSS and JavaScript dashboard
└── tools/       Maps, public search, website, social, reputation and competitors
reports/         Existing sample research report
```
=======
# AGENT
>>>>>>> 8492bf8bb48db8dfc468c6c6a85c1d5d2def63f3
