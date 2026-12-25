# PluckURL

Production-minded URL shortener & customizable QR code studio built with **Django**, **PostgreSQL/SQLite**, **Redis/LocMemCache**, **Docker**, and **Vercel** support.

## Features
- **Core Shortening & Redirects**: Base62 short codes, custom aliases (5+ chars, live availability check, reserved-word protection), atomic click counting, and persistence.
- **UX & Accessibility**: High-contrast dark scrims over animated moon/cloud backdrops, immediate post-create actions (`Copy`, `Download QR PNG/SVG`, `Open`), live alias feedback, and WCAG contrast ratio indicator for custom QR codes.
- **Link Management**: Edit destination URLs, set expiration dates or click caps, archive/unarchive, and delete links with ownership tokens.
- **Analytics**: Total clicks, 7-day SVG sparkline, top referrers, device types, and country breakdown + `/popular/` dashboard.
- **Trust & Safety**: SSRF/private-IP/loopback blocking, self-redirect loop prevention, live URL safety unfurl check, configurable rate limiting, and abuse reporting with auto-quarantine.

## Local Setup
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py runserver
```
Open `http://127.0.0.1:8000`.

## Running Automated Tests
```bash
python manage.py test tests
```

## Running the 200+ Concurrency & Cache Benchmark
Start the server in one terminal (`python manage.py runserver` or Docker), then run:
```bash
python load_test.py --base-url http://127.0.0.1:8000 --concurrency 200
```

## Docker (PostgreSQL + Redis + Gunicorn)
```bash
cp .env.example .env
docker compose up --build -d
```

## Deploying to Vercel (via GitHub)
1. Push this repository to GitHub.
2. Import the repository in Vercel.
3. Set environment variables in Vercel (`DJANGO_SECRET_KEY`, `DJANGO_DEBUG=False`, `DATABASE_URL` from Neon/Supabase/Postgres, `DJANGO_ALLOWED_HOSTS=.vercel.app`).
4. Deploy! `vercel.json` routes traffic to `api/index.py` and WhiteNoise serves static assets.
