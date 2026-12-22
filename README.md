# Business Research Agent

FastAPI application that researches any business from **public data only**
(Google Maps, official website, social profiles, reviews and competitors) and
writes an AI report with a PDF export. The dashboard uses a clean light theme,
live progress steps, structured result cards and a saved-business list.

Data policy: public pages only — no login bypass, CAPTCHA bypass or restricted content.

## Features

- Google Maps details, hours, photos, ratings, review topics and competitors
- Official website analysis: About page text, images, contacts, products and auth pages
- Public social profile, reputation and review sentiment research
- Parallel background research job with live progress in the dashboard
- AI-written report (Groq) with deterministic fallback when AI is unavailable
- Secure login (PBKDF2-salted passwords, DB sessions, HttpOnly cookie)
- Saved businesses per user: searching the same place again **updates** its report
- PDF export and protected image proxy for official-page images

## Setup

```bash
cd /home/alx/Documents/vscode/google_business_agent
source .venv/bin/activate
pip install -r requirements.txt
```

Create `.env`:

```env
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-20b
```

Optional (for JavaScript-rendered pages):

```bash
playwright install chromium
```

## Run

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. API docs are at <http://127.0.0.1:8000/docs>.

## How research works

1. `research_planner.py` builds the search plan (Groq AI or heuristic fallback).
2. `research_pipeline.py` runs the plan in parallel using the tools under `app/tools/`.
3. Official website crawl, social profiles, reputation and competitors run concurrently.
4. Evidence is merged; conflicts, gaps, completeness and recommendations are calculated.
5. `report_builder.py` writes the final report (AI or deterministic fallback).
6. `database.py` saves the report, updating the existing entry for the same business.

## Login and saved businesses

Open <http://127.0.0.1:8000> to see the sign-in page. Click **Create account** to
register. The first account created automatically owns existing saved reports.
Each user sees only their own saved businesses, and sessions last 7 days.

Searching the same business again updates the existing report in place (same
report ID) and keeps one professional entry in the saved-business list.

| Auth endpoint | Purpose |
|---|---|
| `POST /api/auth/register` | Create account and sign in |
| `POST /api/auth/login` | Sign in |
| `POST /api/auth/logout` | Sign out |
| `GET /api/auth/me` | Current user and saved-business count |

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/research/start` | Start background research, body `{"business":"Name, City"}` |
| `GET /api/research/jobs/{job_id}` | Poll status and live progress |
| `POST /api/research` | Synchronous research (kept for compatibility) |
| `GET /api/reports` | Saved businesses list |
| `GET /api/reports/{id}` | Full report and structured evidence |
| `GET /api/reports/{id}/pdf` | Download PDF report |
| `DELETE /api/reports/{id}` / `DELETE /api/reports` | Remove one / clear all saved businesses |
| `GET /api/proxy/image?url=...` | Protected proxy for public official-page images |
| `GET /api/health` | App status and AI configuration |

## Project layout

```text
app/
├── main.py                         FastAPI entry point and page serving
├── agent/
│   ├── research_pipeline.py        Main orchestrator: plans, runs tools, saves report
│   ├── research_planner.py         AI / heuristic research plan builder
│   ├── job_manager.py              Background jobs and live progress tracker
│   └── report_builder.py           Evidence, gaps, completeness and report writer
├── api/
│   ├── routes.py                   HTTP API endpoints
│   └── schemas.py                  Pydantic request / response models
├── database/
│   ├── database.py                 SQLite users, sessions and saved-business storage
│   └── business.db                 Local SQLite database (not committed)
├── services/
│   ├── auth.py                     Passwords and session cookies
│   ├── cache.py                    Small thread-safe TTL cache
│   ├── groq_service.py             Groq AI client with retries and JSON mode
│   ├── pdf_service.py              PDF report generation
│   ├── sentiment.py                Review sentiment analysis
│   └── web_fetcher.py              Safe HTML and image fetching
├── static/
│   ├── dashboard.html              Main dashboard page
│   ├── dashboard.css               Dashboard styles (light theme)
│   ├── dashboard.js                Dashboard logic and result cards
│   ├── login.html                  Sign-in / sign-up page
│   ├── login.css                   Login page styles
│   └── login.js                    Login / registration flow
└── tools/
    ├── google_maps.py              Google Maps public lookup and parsing
    ├── google_maps_payload.py      Static Google Maps request template
    ├── web_search.py               Public web search (ddgs + HTML fallback)
    ├── website_analyzer.py         Official website crawl and page analysis
    ├── business_details.py         HTML / schema.org business details extractor
    ├── social_research.py          Public social profile research
    ├── reputation.py               Reviews and directory reputation research
    └── competitors.py              Nearby competitor discovery and comparison

docs/personal_notes.md              Project notes
samples/sample_report.json          Sample saved-report data
```
