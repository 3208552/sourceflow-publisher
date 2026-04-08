# SourceFlow Publisher

SourceFlow Publisher is a production-oriented workflow for collecting posts from curated X/Twitter accounts, cleaning and translating the content, reviewing it in a mobile-friendly Persian control panel, and publishing approved items to Telegram channels.

The project combines a FastAPI admin backend, a Celery worker, PostgreSQL, Redis, Telegram publishing utilities, and a source-selection layer that lets editors decide which categories and accounts are allowed to reach the channel.

## Highlights

- Curated multi-source ingestion from categorized account lists
- Translation, cleanup, editing, and classification pipeline
- Persian-first admin interface optimized for desktop and mobile
- Inline Telegram control flow for super-admin operations
- Queue-based review and publish workflow
- Source and category publish toggles for editorial control
- Photo, video, and document publishing to Telegram
- PDF export for reviewed content

## Product Workflow

1. Load categorized accounts from `app/seed/accounts_seed.txt`
2. Scrape fresh posts into PostgreSQL
3. Filter low-signal content and normalize the raw text
4. Translate and editorially rewrite the post
5. Prepare a publish-ready Telegram caption
6. Review, approve, discard, or publish from the admin panel
7. Publish to the main Telegram channel and optional extra targets

## Stack

- FastAPI
- Celery + Redis
- PostgreSQL
- SQLAlchemy
- aiogram
- Docker Compose

## Repository Layout

- `app/api` HTTP routes for the admin panel, runtime configuration, queue control, and the mini app
- `app/bot` Telegram bot commands, admin controls, and callback workflows
- `app/services` translation, formatting, publishing, analytics, and account preference services
- `app/tasks` Celery task entry points
- `app/templates` Persian admin and mini app templates
- `app/seed` categorized account seed file
- `scripts` smoke tests and install helpers

## Screenshots

### Admin overview

![Admin overview](docs/screenshots/admin-overview.png)

### Channel settings and controls

![Channel settings](docs/screenshots/channel-settings.png)

### Source selection

![Source selection](docs/screenshots/source-selection.png)

### Queue review

![Queue review](docs/screenshots/queue-review.png)

## Quick Start

1. Copy `.env.example` to `.env`
2. Fill in PostgreSQL, Redis, Telegram, and optional AI provider settings
3. Start the stack:

```bash
docker-compose up -d
```

4. Open the admin panel at:

```text
http://localhost:8010/admin
```

## Environment Variables

Important settings are documented in `.env.example`, including:

- Telegram bot token and channel identifiers
- Admin credentials
- AI provider keys
- Scrape batch sizes and publishing limits
- Webhook or polling mode

## Smoke Test

The repository includes a repeatable smoke-test script for validating the full dashboard-to-Telegram flow:

```bash
python scripts/dashboard_smoke_test.py --base-url http://localhost:8010 --username admin --password change-me
```

## Security Notes

- Real credentials are intentionally excluded from this repository
- Screenshots are sanitized and do not expose production identities
- Use a dedicated `.env` file for deployment
- Review publish permissions carefully before enabling automatic posting

## Deployment Notes

The default stack includes:

- `backend`
- `worker`
- `postgres`
- `redis`

You can run the backend with `main.py`, the worker with `worker.py`, and the polling bot with `bot.py` when webhook mode is not required.
