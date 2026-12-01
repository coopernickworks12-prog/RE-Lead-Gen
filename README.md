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
- **Security and backups:** password-protected login with lockout after repeated wrong passwords, email and Twilio passwords encrypted when hosted, protection against forged form posts, and a one-click full backup (a zip of spreadsheets).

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
3. Add environment variables:
   - `ADMIN_PASSWORD`: your login
   - `SECRET_KEY`: a long random string; it also encrypts stored passwords, so don't lose it
   - `CRON_SECRET`: another long random string
4. Redeploy.

Follow-ups then run daily at about 10 a.m. Eastern (see `vercel.json`) and whenever you open the dashboard. Vercel's free Hobby plan is for non-commercial use, so switch to Pro ($20/month) when you start working with clients.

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
- **Phase 7, team (More → Team):** owner, assistant and agent logins. Agents only see their own contacts and deals, and assistants can't see money or settings. New web and open house leads can be routed to you, rotated between agents, or sent to one agent. Notes and calls record who made them.
