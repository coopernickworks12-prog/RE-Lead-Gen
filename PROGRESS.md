# PROGRESS — Real Estate Hub upgrade

Read this first in every new session, then README.md and TESTING.md.
The master plan (phases 1–6) is the "MASTER DEVELOPMENT PROMPT" the owner pastes at the start of a session.
Note: README/TESTING also mention "Phases 2–7" — those are the *original* build's modules
(analyzer, pipeline, money, marketing, rentals, team), not the upgrade phases below.

## Status at a glance

| Upgrade phase | Branch | State |
|---|---|---|
| 1. Critical foundation (security) | `phase-1-security` | **Built and tested. Waiting for owner review on the preview link and approval to merge.** |
| 2. UI and CRM | — | Not started (starts only after phase 1 is approved and merged) |
| 3. BI and automation | — | Not started |
| 4. Property and transaction intelligence | — | Not started |
| 5. Investment portfolio | — | Not started |
| 6. Polish and scalability | — | Not started |

## Exact next step

1. Owner runs `push-phase-branch.bat` on the PC (this session couldn't push to GitHub: the Claude GitHub app
   isn't installed for the repo) → Vercel builds a preview for `phase-1-security`.
2. Owner tests the preview with TESTING.md → "Upgrade phase 1".
3. On approval: merge `phase-1-security` into `main` (fast-forward; main hasn't moved since 3f2034f).
4. Then start phase 2 on branch `phase-2-ui-crm`.

## Environment facts (checked 2026-12-01)

- Repo `coopernickworks12-prog/RE-Lead-Gen` (public). Vercel project `re-lead-gen`, team slug `lootlens`.
- Vercel env vars present for **Production and Preview**: `SECRET_KEY`, `ADMIN_PASSWORD`, `CRON_SECRET`, and the Neon
  integration's `DATABASE_URL`/`POSTGRES_URL`/etc. **Preview and Production share one Neon database** (no Neon branching).
  Consequence: every migration must be backward compatible with the code on `main`, and testing on a preview touches live data.
- Owner's local copy: `C:\Users\Cooper Nickelson\Desktop\RE Lead Gen\real-estate-hub` (git checkout of main, SQLite in
  `data/`, also has `.env.local` which the app does not load). Never overwrite or delete anything there; only add files.
- Budget: < $25/month. Nothing paid has been added.

## Phase 1 — what was done

Audit findings (before):
- `login_off` defaulted to `1` → **the hosted dashboard was open to anyone with the URL**, including exports and backups.
- Only three roles; checks scattered (`web.scope`, `phase7_team.BLOCKED`); many routes had no record checks
  (appointments, task add, analyses, properties, flyers, rentals applications/leases, export, open-house visitors, dashboard counts).
- No CSRF tokens (Origin/Referer check only); `?next=/\evil.com` open redirect; `ProxyFix` trusted forwarded headers even locally.
- Stored secrets silently saved **unencrypted** when no `SECRET_KEY`; decrypt failures silently returned "".
- No migration tracking (CREATE/ALTER on every startup), no audit log, no tests, CSV exports open to formula injection,
  error messages leaked exception text, public forms had only a honeypot.
- `push-to-github.bat` force-merged into `main` (`-X ours`) — conflicts with the branch rule.

Changes (new files: `permissions.py`, `security.py`, `audit.py`, `migrations.py`, `tests/`, templates
`account_password.html`, `audit.html`, `csrf_failed.html`, `error.html`, `logout.html`, `push-phase-branch.bat`):
- **Auth:** hosted always requires login (`login_off` ignored when hosted/Postgres/Vercel env detected). No-login mode only
  on the owner's PC, only from 127.0.0.1 with no proxy headers and Host=localhost. Passwords ≥12 chars, not common; weak
  passwords (incl. a short `ADMIN_PASSWORD`) force a change at sign-in. Stored hash wins over env; `ADMIN_PASSWORD_RESET=1`
  is the recovery switch. Lockout per IP (8/15 min) and per account (10/15 min). New session on login (no fixation),
  12 h absolute / 3 h idle expiry, password change or deactivation revokes sessions, owner "sign out everywhere".
  `__Host-` Secure cookie when hosted. Logout is POST. ProxyFix only when hosted. Cron accepts only the Authorization header.
- **RBAC:** `permissions.py` = roles, permission matrix, endpoint→permission map (fail closed; test checks every route is
  mapped), record scopes (contacts, deals, properties, analyses) and `can_see_*` checks. Applied to every route in
  app.py and phase2–7, including bulk actions, imports (no merging into someone else's contact), pickers, lists and counts.
- **CSRF:** per-session token in every POST form (76 forms) + Origin check. Public forms: signed fill-time token, honeypot,
  per-IP rate limits (`rate_events` table).
- **Hardening:** CSP, HSTS (hosted), Permissions-Policy, COOP, `Cache-Control: no-store`; safe redirects (`security.back`);
  only http(s) links for photo/broker URLs; CSV formula neutralizing in all exports; CSV upload checks (type, binary, 20k rows,
  uploader-bound token); generic 400/413/500 pages with a log reference.
- **Secrets:** never stored unencrypted (raises `SecretStoreError`); local key file `data/secret.key`; MultiFernet rotation via
  `SECRET_KEY_PREVIOUS`; undecryptable values flagged on Settings; startup refuses to run hosted without `SECRET_KEY`.
- **Audit log:** `audit_events` table, written at request end; viewer at More → Activity log (owner).
- **Migrations:** `migrations.py`, versioned (`schema_migrations`), additive/idempotent, PG advisory lock, SQLite file backup
  to `data/backups/` before upgrading. Versions: 1 baseline, 2 security tables, 3 ownership columns + indexes,
  4 hash plain owner password / encrypt plain secrets.
- **Tests:** 142 pytest tests (SQLite + Postgres). Legacy-format DB built with the frozen pre-phase-1 `db.py`
  (`tests/fixtures/legacy_db_v0.py`) to prove data survives and old code still works after migrating.

## Decisions made

- Role key `assistant` kept in the database and shown as "Administrator" (older code recognizes it).
- While on a **preview** deployment, only owner/assistant/agent can be assigned: old live code gives unknown roles full access.
- Administrator: all agency records, assign leads, view team; no money, settings, backups, audit log, stored credentials, team changes.
- Transaction coordinator: only deals where `deals.coordinator_id` = them, plus those deals' contacts; can't change commission fields or delete.
- Marketing assistant: marketing + broadcasts to groups; no individual contact records; properties except the owner's own rentals.
- Property manager: rentals + renter/landlord/tenant contacts; Investment manager: analyzer + properties, no contacts.
- Agents see properties they created, on their deals/analyses, or public rental listings (not the owner's own rentals).
- Workspace separation (agency vs. personal investments) deferred to phase 5, where the investment workspace is built.
- Temporary CSV uploads stay in the `uploads` table (deleted after import or 1 day); real file storage (Vercel Blob) waits for document features.

## Open questions for the owner

- Install the Claude GitHub app on the repo so future sessions can push branches directly (free)?
- Turn on Neon preview branching so previews get their own database copy (free tier; changes how preview data works)?
- Repo is public: consider making it private (no secrets are in it, but the code and audit details are visible).

## Known limitations / remaining work after phase 1

- Single workspace; background jobs (engine/cron) run as "system" across all records (fine for one agency).
- No 2-factor login yet; no email-based password reset (needs an email provider decision).
- Rate limits are per IP; a determined attacker with many IPs is only slowed by the per-account lockout.
- Inline styles/scripts in templates mean CSP allows `'unsafe-inline'`; tighten during the phase 2 redesign.
- Legacy routes return 403 (not 404) for records that exist but aren't yours.
