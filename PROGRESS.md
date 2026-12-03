# PROGRESS — Real Estate Hub upgrade

Read this first in every new session, then README.md and TESTING.md.
The master plan (phases 1–6) is the "MASTER DEVELOPMENT PROMPT" the owner pastes at the start of a session.
Note: README/TESTING also mention "Phases 2–7" — those are the *original* build's modules
(analyzer, pipeline, money, marketing, rentals, team), not the upgrade phases below.

## Status at a glance

| Upgrade phase | Branch | State |
|---|---|---|
| 1. Critical foundation (security) | `phase-1-security` | **Live** (merged into main 2026-12-01 after owner approval) |
| 2. UI and CRM | `phase-2-ui-crm` | **Live** (merged into main 2026-12-01 after owner approval) |
| Extra: "Remember me" login | `remember-me` | **Live** |
| Extra: live-site login off switch | `login-off-switch` | **Live**, switch ON (owner's request 2026-12-03) |
| Speed-to-lead plan 1: hardening | `phase-1-hardening` | **Live** |
| Speed-to-lead plan 2: speed to lead | `phase-2-speed-to-lead` | Preview, waiting for OK |
| 3. BI and automation | — | Not started |
| 4. Property and transaction intelligence | — | Not started |
| 5. Investment portfolio | — | Not started |
| 6. Polish and scalability | — | Not started |

## Exact next step

**Roadmap changed 2026-12-03.** The owner's "Real Estate Hub Upgrade Prompt" (speed to lead) replaces the old phases 3–6.
Investment portfolio work comes AFTER it ("then we will add the investment part"). New phases:
1. Quick hardening — **Live** (merged 2026-12-03)
2. Speed to lead — branch `phase-2-speed-to-lead` (built 2026-12-03; waiting for OK). Details below.
3. Buyer agreement workflow
4. Appointments and calendar (start with an ICS feed; Google two-way sync needs a verified Google app)
5. AI assist (Claude API, approval before sending)
6. Nurture and polish (power hour, home-value touches, listing-alert links, referrals, PWA, Resend/Postmark)
Then: investment portfolio.
Owner rules from that prompt: leave the login setup alone (owner manages LOGIN_OFF_ONLINE); never flip the license or
preview-mode settings; every new sending path except alerts to the owner goes through the existing compliance checks;
ask before paid services or new dependencies; stop for OK after each phase.

Decided: frequent checks use the free cron-job.org pinger hitting `/api/check` (owner chose "free checker"), not Vercel Pro.
Still open: Twilio account + US texting registration (owner hasn't signed up; all Twilio features stay off until then);
how Facebook leads arrive (Facebook's own emails often lack details; Zapier → webhook is the reliable path).

## Speed-to-lead phase 2 — done on `phase-2-speed-to-lead`
- Migration 6 (additive): `leads.received_at`, `leads.first_human_contact_at`, tables `lead_alerts`, `api_keys`,
  `processed_lead_emails`. Old inbound leads get `received_at = created_at`.
- `speed.py`: intake from any channel, owner alerts (email, optional text; alert hours 7–21 default; hot leads and
  missed calls alert immediately; others held, then sent by the checker), missed-call handling, speed metric.
- `lead_email.py`: Zillow / Realtor.com / Homes.com / Facebook parsers (portal wording + generic "Name:/Email:/Phone:"
  fallback), read-only IMAP of a Gmail label (default "Leads"), each message processed once. Sample emails in
  `tests/fixtures/lead_emails/` are modeled on typical layouts, not copies of real ones; the owner should paste a real
  one into the "Test a lead email" box to confirm.
- `speed_views.py`: `POST /api/leads` (hashed, revocable keys; docs/LEAD_WEBHOOK.md), `/api/check` (separate checker
  key), `/api/twilio/sms`, `/api/twilio/voice`, `/api/twilio/voice/after` (Twilio signature required), owner page
  `/settings/speed`.
- Guardrails: missed-call text-back calls `engine.send_to_lead` (license lock, preview mode, consent-or-texted-first,
  calling hours, 3/24h, DNC, STOP). Otherwise an urgent call-back task. Stranger texting STOP → DNC only.
- Metric: first outbound message/logged call by a person (not "Automation", "Phone system" or a webhook).
  Dashboard KPI "Speed to lead (median)".
- Tests: tests/test_speed_to_lead.py (52, incl. one on Postgres). Full suite 238 passing.

## Upgrade plan phase 1 (hardening) — done on `phase-1-hardening`
Most was already in place from the security phase (encrypted secrets never sent to the browser; rate limits, honeypot
and fill-time token on public forms). Added: IMAP password "clear" option and "saved / type a new one to replace it"
wording for all three secrets; one per-connection cap across all public forms (80/hour) on top of each form's own cap;
tests that crawl every page, export and backup to prove no secret (plain or encrypted) is ever sent.

## Live-site login switch (2026-12-03, owner's explicit request)
The owner asked to disable the password on the live site after being told the risk (anyone with the link gets full
access; brokerage client-data obligations). Implemented as `LOGIN_OFF_ONLINE=1` (Vercel, Production only), read in
`security.online_login_off()`; never applies when `VERCEL_ENV=preview`. A warning banner shows on every page; audit
entries record the actor as "anyone with the link (login turned off)". Public lead forms stay locked as before.
Turning it back on = delete the variable and redeploy. Recommend turning it back on before storing real client data
or sharing the link.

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

## Phase 2 — what was done

New files: `crm.py` (lead pipeline logic, duplicates/merge, search, per-person prefs), `crm_views.py` (their pages),
`dashboard.py` (KPIs, priority actions, schedule, charts), `ui.py` (permission-aware sidebar + inline SVG icons),
templates `lead_pipeline.html`, `lead_stages.html`, `search.html`, `duplicates.html`, `merge.html`, `score_settings.html`.
Rewritten: `static/style.css` (design system with tokens; old class names kept), `base.html` (sidebar shell),
`dashboard.html`, `lead_detail.html`. Changed: `scoring.py` (v2 `explain()` + `facts_for()`, v1 `compute()` kept),
`core.py` (`rescore` uses v2, `rescore_all`, `actor_label`, set_status advances pipeline), `engine.py` (message actor,
daily rescore), `migrations.py` (migration 5).

Migration 5 (additive): `lead_stages`, `lead_stage_history`, `user_prefs`, `duplicate_dismissals`;
`leads.pipeline_stage` (default 'new_lead', backfilled from status), `leads.pipeline_furthest`, `leads.next_action_note`;
`activities.actor`, `messages.actor` (who did it; older rows show "not recorded").

Decisions:
- Lead pipeline is separate from deals. Status → stage auto-advance is forward-only; Lost/Won stay put unless moved by hand.
  Stage keys are fixed (automation depends on them); owners rename/reorder/add/hide (can't hide a stage with leads).
- Conversion = leads whose furthest stage ≥ each stage ("ever reached"), so lost leads still count for stages they passed.
- Merging needs contacts.delete (owner/admin). Opt-out/DNC/has_agent flags are OR-ed; consent texts concatenated;
  automation enrollment is not carried over.
- Dashboard money: "estimate" (open deals' terms), "calculated" (closed deals' terms), "actual" (records/incomes).
  "Messages sent" = handed to provider, not delivered (Gmail gives no delivery reports).
- Charts are plain HTML/CSS (no chart library, works with the strict CSP).
- Investments section shows only a "later phase" note for the owner (no empty pages).

Known limitations: no calendar view yet (phase 3), no saved searches, duplicate scan reads all contacts in memory
(fine to a few thousand), timeline "who" only for entries made after phase 2.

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

- Turn on Neon preview branching so previews get their own database copy (free tier; changes how preview data works)?
- Repo is public: consider making it private (no secrets are in it, but the code and audit details are visible).

## Known limitations / remaining work after phase 1

- Single workspace; background jobs (engine/cron) run as "system" across all records (fine for one agency).
- No 2-factor login yet; no email-based password reset (needs an email provider decision).
- Rate limits are per IP; a determined attacker with many IPs is only slowed by the per-account lockout.
- Inline styles/scripts in templates mean CSP allows `'unsafe-inline'`; tighten during the phase 2 redesign.
- Legacy routes return 403 (not 404) for records that exist but aren't yours.
