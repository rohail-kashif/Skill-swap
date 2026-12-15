# SkillSwap

A campus skill-exchange marketplace (Flask + SQLAlchemy). Students list skills they offer and want, get matched with
complementary partners, send one-for-one swap requests, track them on a dashboard and rate each other. No money involved.

## Run it

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python app.py            # http://127.0.0.1:5000
```

The first start creates `instance/skillswap.db` (SQLite) and loads the sample campus from the prototype.
Open **My matches** as Ayesha, request a swap with Bilal, switch "Viewing as" to Bilal, accept on the Dashboard,
mark it completed and rate.

## Layout

| File | Role |
|---|---|
| `app.py` | Entry point (`python app.py`, `flask --app app run`, `gunicorn app:app`) |
| `skillswap/__init__.py` | App factory: DB init, CSRF check, template helpers, CLI commands |
| `skillswap/config.py` | Environment-driven config (SQLite default, PostgreSQL via `DATABASE_URL`) |
| `skillswap/models.py` | `Student`, `Skill`, `OfferedSkill`, `DesiredSkill`, `ExchangeRequest` |
| `skillswap/utils.py` | Matching, search, request state machine, ratings, serialisers, demo seed |
| `skillswap/routes.py` | `web` blueprint (HTML pages) and `api` blueprint (JSON under `/api`) |
| `tests/` | pytest suite: `pip install pytest && pytest` |

## Data model

- `Skill` is the shared catalogue (unique name, category; custom skills land in "Other").
- `OfferedSkill` / `DesiredSkill` link a `Student` to a `Skill` (unique per student+skill, max 8 per list).
- `ExchangeRequest` links requester and recipient plus the two swapped skills, a `status`
  (`pending → accepted → completed`, or `pending → rejected`) and one 1-5 rating from each side.
  A pending request can be withdrawn by its sender (the row is deleted). DB `CHECK` constraints guard
  status, ratings and self-requests.

Matching: a **mutual match** is someone who wants a skill you offer *and* offers a skill you want. "Skill fit" is
`50% × (their offers that you want ÷ your wants) + 50% × (your offers that they want ÷ their wants)`.

## Pages

`/` marketplace (search, side, category, sort, mutual-only) · `/matches` · `/dashboard?tab=pending|accepted|completed|rejected` ·
`/profile` · `/students/<id>` · `/students/<id>/request`

## JSON API

Identify the acting student with an `X-Student-Id` header (or `?as=`). There is no real login in this prototype.

| Method & path | Purpose |
|---|---|
| `GET /api/skills` | Catalogue and categories |
| `GET /api/students?q=&side=offers\|wants&category=&sort=match\|rating\|name&mutual=1` | Marketplace with match info |
| `POST /api/students` | Create profile `{name, dept, sem, contact, bio, offers:[], wants:[]}` (no header needed) |
| `GET /api/students/<id>` · `PATCH /api/students/<id>` | View / edit own profile |
| `POST /api/students/<id>/skills/offers\|wants` `{name}` · `DELETE …/<skill_id>` | Manage own skills |
| `GET /api/matches` | `{mutual: [...], one_way: [...]}` |
| `POST /api/requests` `{recipient_id, offered_skill_id, desired_skill_id, message}` | Send request |
| `GET /api/requests?status=` | Your requests |
| `POST /api/requests/<id>/accept\|reject\|withdraw\|complete` | Move a request along (permission-checked) |
| `POST /api/requests/<id>/rate` `{stars: 1-5}` | Rate your partner once, after completion |
| `GET /api/dashboard?tab=` | Counts per status plus the selected tab's requests |

Errors are `{"error": "..."}` with 400/401/403/404/409.

## Production (PostgreSQL)

```bash
pip install psycopg2-binary gunicorn
export DATABASE_URL=postgresql+psycopg2://user:pass@host:5432/skillswap
export SECRET_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")
export SESSION_COOKIE_SECURE=1
flask --app app init-db          # creates tables + skill catalogue
gunicorn "app:app"
```

With `DATABASE_URL` set, demo mode (sample data and the reset button) is off unless you set `DEMO_MODE=1`.
Tables are created with `db.create_all()`; for schema changes over time add Flask-Migrate/Alembic.

## Prototype limits

- Anyone can pick any student in "Viewing as": add real authentication before exposing this publicly.
- Contact details are only returned/shown to partners of an accepted or completed swap.
- Form posts are CSRF-protected; the JSON API relies on the explicit header instead of cookies.
