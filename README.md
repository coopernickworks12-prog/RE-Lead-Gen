# Real Estate Hub

The operating system for a residential real estate business in Sarasota–Manatee, FL: one contact database, automated follow-up, lead capture, open houses, and a daily dashboard. The Florida and federal contact rules are built in.

**What's inside**

Phases 2–7 are summarized at the end. See TESTING.md for a checklist per phase.

**Phase 1: contacts, outreach and capture**

- **Contacts (CRM):** one record per person, with a main type (buyer, seller, renter, landlord, investor, past client, sphere, referral partner) plus extra tags. Each record tracks source, stage, score, next follow-up date, birthday, home anniversary, and a full history of every email, text, call, note and appointment.
- **Outreach:** 10 ready-made follow-up sequences (expired, FSBO, homeowner prospecting, inbound seller, inbound buyer, buyer nurture, open house visitor, renter, landlord, investor inquiry and prospecting). Replies are detected automatically and stop the automation.
- **Relationship nurture:** check-in reminders for your sphere, past clients and referral partners when you haven't been in touch (90 days by default), plus birthday and home-anniversary reminders and an optional anniversary email.
- **Lead capture:** web forms for sellers ("What's my home worth?"), buyers, renters, landlords and investors. Each open house gets a QR sign-in sheet; visitors scan it and land in your contacts with the right follow-up.
- **Appointments:** booked from a contact's page, with a one-click "Add to Google Calendar" link.
- **Daily dashboard:** today's follow-ups, appointments, new contacts, replies, top prospects, and progress on your weekly goals (calls, conversations, appointments, open houses, new contacts).
- **Security and backups:** see "Security and access" below. One-click full backup (a zip of spreadsheets, no passwords).

## The rules it enforces

This is a safety net, not legal advice. Confirm with your broker.

| Rule | What the app does |
|---|---|
| **No advertising before your license is active** | Nothing sends and every public form shows "coming soon" until you enter your license number and brokerage and tick "My license is active" (Settings → License). You can still build lists and preview everything. |
| **Brokerage's licensed name on all advertising** | Added to every email footer, added to texts if missing, and shown on every form and sign-in page. |
| **Florida calling hours (8 a.m.–8 p.m.)** | Automated texts only go out inside your contact hours, which can't be set outside 8–8. Call lists warn you when it's outside hours. |
| **Max 3 calls/texts on the same subject per 24 hours (FL)** | Automated texts wait if a contact already had 3 attempts. Logging a 4th call shows a warning. |
| **Texting consent (TCPA / Florida Telephone Solicitation Act)** | Automated texts only go to people with written consent on file (form checkbox or a recorded note). Purchased and skip-traced lists never get texts. |
| **Do Not Call** | Upload the National DNC list (area code 941 is free) and Florida's list. Cold contacts on it get no call tasks. |
| **Opt-outs everywhere** | STOP (or "remove me") by text ends all texts and call tasks. "Unsubscribe" by email ends all emails. "Do not contact" stops everything. |
| **CAN-SPAM** | Every email includes your brokerage's address, a clear unsubscribe line and an unsubscribe header. |
| **Fair housing** | Flags risky wording ("perfect for families", "adults only", "safe neighborhood", etc.) in sequences and before you send a manual message. |
| **Agency / ethics** | Anyone who says they're working with another agent is saved but never gets automated sales follow-up. |
| **MLS data** | Import only lists you're allowed to use. The app doesn't scrape. |

## Run it on your computer

1. Install **Python 3.10+** from python.org (Windows: tick "Add python.exe to PATH").
2. Double-click `start-windows.bat` (or `start-mac.command` on a Mac).
3. Your browser opens to http://127.0.0.1:5050.

## Run it online (Vercel + Neon)

1. Create a Vercel project from this folder.
2. In the project's **Storage** tab, add a free **Neon** Postgres database. This sets `DATABASE_URL`.
3. Add environment variables (for Production and Preview):
   - `ADMIN_PASSWORD`: your first login. If it's shorter than 12 characters the app makes you choose a stronger one the first time you sign in; from then on the password you chose wins.
   - `SECRET_KEY`: a random string of at least 32 characters. It signs logins and encrypts stored email/Twilio passwords. **Required**: the online version refuses to start without it. Don't lose it.
   - `CRON_SECRET`: another long random string (lets Vercel's daily scheduled run in).
4. Redeploy.

**Preview links share your live database.** Vercel gives preview builds the same `DATABASE_URL` as the live site, so anything you do on a preview (add a contact, delete a deal) happens to your real data, and database upgrades run as soon as a preview starts. Every upgrade is written to be safe for the older live version (see `migrations.py`). To give previews their own copy, turn on Neon's preview branching in the Vercel Neon integration (free; ask before relying on it).

Follow-ups then run daily at about 10 a.m. Eastern (see `vercel.json`) and whenever you open the dashboard. Vercel's free Hobby plan is for non-commercial use, so switch to Pro ($20/month) when you start working with clients.

## Workspace (upgrade phase 2)

- **Sidebar menu** grouped into Workspace, Transactions, Business and System. It only lists pages your role can open. Collapse it with the « button; on a phone it slides out from the ☰ button. Press `/` to jump to search.
- **Dashboard:** key numbers for a date range you pick (7 days to 12 months), each marked *actual* (counted from your records), *estimate* (projected from open deals' terms) or *calculated* (worked out from closed deals' terms; not money received). **Priority actions** lists what needs you now: replies waiting on you, hot leads gone quiet, overdue follow-ups, today's tasks (tick them off right there), appointments in the next 48 hours, failed messages, deal deadlines and overdue checklist items, leases ending soon, and unassigned new leads. Also today's schedule, weekly goals, and charts (new leads, appointments, sent vs. replies, closed deals, leads by source, pipeline conversion). The ⚙ button picks which sections you see; it's remembered per person.
- **Contact page** is now a workspace: quick actions (call, email, text, note, log call, appointment, follow-up, task, start a deal, analyze, add property, tag, assign), lead intelligence with the score and *why*, contact info, consent and opt-out history, real estate relationships (deals, properties, analyses, rentals, open house), and one timeline of everything with filters and who did each thing.
- **Lead pipeline** (Workspace → Lead pipeline): prospects from New lead to Closed won / Lost, as a board (drag cards) or a table. Filter by agent, source, temperature and type. Set next actions, add notes, assign. Shows conversion between stages. The owner can rename, reorder and add stages (Settings → Lead pipeline stages). This is separate from the **deal pipeline**, which tracks transactions. Replies, appointments, "not interested" and contracts move leads forward automatically.
- **Search** across contacts, properties, deals (type `#12` for deal 12) and notes. Results only include records you can see.
- **Duplicates** (Contacts → Find duplicates): likely matches (same email or phone) and possible ones (same name and address/city/ZIP). Review side by side and choose values; nothing merges automatically. Merging keeps all history, and any opt-out, Do Not Call or "working with another agent" flag from either record.
- **Lead scoring** is explained on every contact and adjustable in Settings → Lead scoring weights. It uses intent, engagement, stated financing, relationship and activity, never protected characteristics or stand-ins for them, and it is not a credit judgment. Scores refresh daily.

## Speed to lead

Settings → **Speed to lead**. Everything here is optional and off until set up.

- **Alerts to you** about every new inbound lead (email; text too if Twilio is set up), with tap-to-call. Outside your alert hours they wait until morning, except hot leads and missed calls.
- **Portal lead emails**: a Gmail filter labels Zillow, Realtor.com, Homes.com and Facebook lead emails "Leads"; the app reads that label (read-only) and creates the contact, the follow-up and the task.
- **Lead webhook** `POST /api/leads` for Zapier, Facebook Lead Ads, website builders and AI receptionists. See `docs/LEAD_WEBHOOK.md`.
- **5-minute checker**: a free cron-job.org job calls `/api/check?key=…` every 5 minutes (Vercel's free plan only runs the app's own timer daily).
- **Twilio (optional, paid)**: incoming texts are handled instantly (STOP takes effect immediately); calls ring your cell, and missed callers get a text back only when every outreach rule allows it, otherwise you get an urgent call-back task. Optional AI receptionist forwarding.
- **Speed to lead (median)** on the dashboard: minutes from a lead arriving to the first call, text or email by a person.

## Security and access

- **Login:** the online version requires a login unless the owner turns it off (see "Turning the online login off"). "No login" mode exists only on your own computer, and even there only for the computer itself (not phones or other devices on your Wi-Fi).
- **Passwords:** at least 12 characters, not a common password. Stored only as one-way hashes. 8 wrong tries from one address, or 10 on one account, lock sign-in for 15 minutes.
- **Sessions:** end when you close the browser, 12 hours after sign-in, or after 3 hours without activity. Tick **Remember me** on the login page to stay signed in on that device for up to 30 days (signed out after a week without use); don't tick it on a shared computer. Changing a password signs out every other device; **Settings → Security → Sign out everywhere else** does the same for the owner.
- **Roles** (More → Team): Owner/Broker, Administrator, Agent, Transaction coordinator, Marketing assistant, Property manager, Investment manager. What each can see is defined in one file, `permissions.py`, and checked on the server for every page, form and record. Agents only reach the contacts, deals and analyses that are theirs, even if they type another record's number into the address bar.
- **Forged forms:** every form carries a secret token (CSRF protection), and posts from other websites are refused.
- **Public forms:** bot trap, minimum fill time, and a limit per connection (6 per hour on web forms, 60 per hour at an open house tablet).
- **Stored passwords** (email, IMAP, Twilio) are encrypted. The app refuses to save them unencrypted. On your computer the key lives in `data/secret.key`; keep it with your database if you move computers.
- **Activity log** (More → Activity log, owner only): sign-ins, refused access, exports, backups, deletions (with what was deleted), setting changes (names only, never values), team changes and broadcasts.
- **Database upgrades** are versioned (`migrations.py`). On your computer the app copies `data/outreach.db` to `data/backups/` before every upgrade.

### Turning the online login off (and back on)
The owner chose to be able to run the live site without a password. In Vercel → the project → Settings → Environment Variables,
`LOGIN_OFF_ONLINE` = `1` (Production only) turns the login off after the next deploy; every page then shows a yellow warning.
**While it's off, anyone with the link can see, export and change everything, and send messages as you.** To require a
password again, delete `LOGIN_OFF_ONLINE` and redeploy (Deployments → ⋯ → Redeploy). Preview links always require a login.

### Forgot the owner password?
In Vercel, set `ADMIN_PASSWORD` to a new strong password and add `ADMIN_PASSWORD_RESET=1`, redeploy, sign in, change your password under More → Change my password, then delete `ADMIN_PASSWORD_RESET` and redeploy.

### Rotating the secret key
1. In Vercel, add `SECRET_KEY_PREVIOUS` with the current `SECRET_KEY` value.
2. Change `SECRET_KEY` to a new random value (32+ characters) and redeploy. Everyone has to sign in again.
3. The app re-encrypts stored passwords with the new key when it starts (or Settings → Security → Re-encrypt).
4. Delete `SECRET_KEY_PREVIOUS` and redeploy.

## Your data

- **On your computer:** stored in `data/outreach.db`.
- **Online:** stored in your Neon database.
- **Backups:** Settings → **Download full backup** gives a zip of spreadsheets (passwords left out). The dashboard reminds you weekly.

## Phases 2–7

- **Phase 2, deal analyzer (Analyzer):** long-term rental (cash flow, cash-on-cash, cap rate, DSCR, 1% rule), fix and flip (70% rule, profit, ROI), and BRRRR refinance (cash left in, cash flow after refinance). Each analysis is saved to the property and the client, with a printable client summary.
- **Phase 3, pipeline and transactions (Pipeline):** deals move through Lead → Appointment → Active → Under contract → Closed / Lost. Contract key dates can be filled from the usual FR/BAR defaults (deposit 3 days, additional deposit 10, loan application 5, inspection 15, loan approval 30), and you always check them against the real contract. Buyer, seller, tenant, landlord and referral checklists come with due dates, a task 2 days before each step, Google Calendar links, and a link to your broker's transaction file. Closing a deal makes the client a past client and starts their anniversary reminders.
- **Phase 4, money (Money):** commissions from closed deals (split, fees and referral fees applied), other income, expenses by category, a mileage log at the IRS rate for the trip date (72.5¢ Jan–Jun 2026, 76¢ from Jul 1, 2026), a tax set-aside on every check, a yearly income goal vs. actual, and CSV exports for your tax professional.
- **Phase 5, marketing (Marketing):**
  - Post and email templates with your brokerage name added automatically.
  - A content calendar.
  - A monthly market update you email to your sphere and past clients. It sends within your daily limit, skips anyone who opted out, and won't send before your license is active.
  - Printable listing flyers.
  - A fair housing wording checker.
- **Phase 6, rentals (Rentals):** rental listings, automatic matching to renters by budget and area, emailing matches, showings, applications (with a fair-screening reminder), and leases with a reminder 60 days before they end. Mark a property "my own rental" to track your own rentals.
- **Phase 7, team (More → Team):** team logins with roles (see "Security and access"). Agents only see their own contacts and deals; only the owner sees money, settings, backups and the activity log. New web and open house leads can be routed to you, rotated between agents, or sent to one agent. Notes and calls record who made them.

## For developers

```
pip install -r requirements.txt -r requirements-dev.txt
pytest                      # SQLite
TEST_DATABASE_URL=postgresql://user@host/postgres pytest   # also runs the Postgres tests
```

Tests never send email or texts. Progress, decisions and next steps are in `PROGRESS.md`.
