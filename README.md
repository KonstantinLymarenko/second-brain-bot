# Second Brain Bot

AI-powered Telegram bot for job hunting and personal knowledge management.

## Features

- **/jobs** — AI job search (20 vacancies from diverse sources, matched to your CV)
- **/cv** — Upload your CV (PDF/DOCX/TXT), bot adapts it per vacancy
- **/apply** — One-tap apply: adapted CV file or email with cover letter
- **/tracker** — Application tracker (Applied / Interview / Offer / Rejected)
- **ATS Score** — Keyword match score for each adapted CV
- **Fill guide** — Structured answers for manual form filling
- **Auto form fill** — Playwright detects and fills job application forms
- **/ask** — RAG-based Q&A over your personal vault
- **/research** — Web research via GPT-4o search
- **Morning digest** — Daily job digest at 9:00 AM

## Stack

| Component | Technology |
|-----------|-----------|
| Vault API | Python + Flask |
| Workflows | n8n |
| Vector DB | Qdrant |
| AI | OpenAI GPT-4o / GPT-4o-mini |
| Browser automation | Playwright + Chromium |
| Tunnel | Cloudflare Tunnel (trycloudflare.com) |
| Containers | Docker Compose |

## Structure

```
vault/
  server.py       # Flask API (1000+ lines) — all endpoints
  indexer.py      # File indexer → Qdrant embeddings
  Dockerfile      # Python 3.11 + Playwright + Chromium

n8n/
  second_brain_bot_workflow.json   # Main Telegram bot workflow
  digest_workflow.json             # Morning digest cron workflow
  ai_business_bot.json             # Secondary bot workflow
  docker-compose.yml               # n8n container config

deploy/
  flowise-docker-compose.yml       # vault-api + qdrant containers
  start-cloudflared.sh             # Auto-start tunnel + update n8n URL
  cloudflared-n8n.service          # systemd unit
  setup.sh                         # One-time setup script

.env.example                       # All required env vars
```

## Quick Start

1. Clone repo to your VPS
2. Copy `.env.example` → `.env`, fill in secrets
3. Run `bash deploy/setup.sh`
4. Import `n8n/*.json` workflows via n8n UI
5. Create Telegram bot via @BotFather, add token to n8n credentials
6. Upload your CV via the bot: send any PDF/DOCX file

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/jobs` | POST | Search jobs matched to CV |
| `/jobs/digest` | POST | Send morning digest to all users |
| `/cv/upload` | POST | Save uploaded CV |
| `/cv/adapt` | POST | Adapt CV to job + ATS score |
| `/cv/send_adapted` | POST | Send adapted CV file |
| `/apply/email` | POST | Send email application + cover letter |
| `/apply/fill` | POST | Generate form fill answers |
| `/apply/form` | POST | Playwright form detection + fill |
| `/applied` | POST | Save application to tracker |
| `/tracker` | POST | Get applications list |
| `/ask` | POST | RAG Q&A |
| `/save` | POST | Save note to vault |
| `/index` | POST | Re-index vault files |

## n8n Workflow Logic

```
Telegram Trigger
  → Route (Code node — state machine)
  → IF Message / IF Access
  → Build Request (Code node — maps cmd → endpoint)
  → Call Vault API
  → Build Reply (Code node — formats response + inline keyboards)
  → Send Reply
```

## Per-user Data

Each user gets `/opt/vault/users/{user_id}/`:
- `cv.txt` / `cv.pdf` / `cv.docx` — uploaded CV
- `prefs.json` — settings (lang, email, work_format, seen_companies, last_jobs)
- `applications.json` — application tracker
- `cv_adapted_jobN.txt` — adapted CV per vacancy
