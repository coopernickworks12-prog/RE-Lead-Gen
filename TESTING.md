# Test checklists

Run these with **preview mode on** in Settings, so nothing is actually sent.

## Automated tests

`pytest` runs about 238 checks: login rules, every role against every page, "change the number in the address bar" attempts on contacts, deals, tasks, appointments, analyses, properties and rentals, forged-form protection, public form limits, encrypted passwords, the activity log, database upgrades from the old format on SQLite and Postgres, and the phase 2 dashboard, lead pipeline, search, duplicate merging (opt-outs kept) and scoring, and speed to lead (each lead-email parser against sample emails, the lead webhook, Twilio signatures, STOP, and every missed-call text-back guardrail). Set `TEST_DATABASE_URL` to include Postgres.

## Speed-to-lead plan, phase 2 (on the preview link)
1. Settings → **Speed to lead** opens. Click **Send me a test alert**: with email set up you get an email about your newest contact; without it the "Recent alerts" list says "not set up".
2. Paste a real Zillow/Realtor.com/Homes.com lead email into **Test a lead email** → the name, email, phone and property it would pick up are shown. Nothing is saved.
3. **Make webhook key** → the key shows once; reload and it's gone (only the start is listed). **Turn off** works.
4. Dashboard shows **Speed to lead (median)** (a dash until a lead arrives and you contact it).
5. Twilio, the checker and lead-email reading need setup first (see the phase report); until then they do nothing.

## Speed-to-lead plan, phase 1: hardening (on the preview link)
1. Settings → Email: each saved password shows a green **saved** tag with an empty box ("Type a new one to replace it"). Right-click → View page source and search for part of your password: it isn't there.
2. The IMAP password (under "Reply checking") now has a **clear** box like the others.
3. Public forms: nothing visible changes; the protections are covered by the automated tests.

## Upgrade phase 2: interface and CRM (on the preview link)
Remember: the preview uses your live database.
1. The menu is now on the left. Click « to collapse it; on your phone, use ☰. Press `/` and search for a contact's last name.
2. **Dashboard:** switch between 7 days, Month and Year; the "in range" numbers change. Find a number marked *estimate*. Click ⚙, untick a couple of sections, Save; they disappear. Reset.
3. In **Priority actions**, click **Done** on a task.
4. Open a contact. Use the quick actions: add a note, log a call, set a follow-up. They appear in the timeline with "by Owner". Click the timeline's **Notes** filter. Open **Why this score**.
5. **Lead pipeline:** drag a card to another column, reload, and check it stayed. Switch to **Table**, use **Note / next step** to set a next action with a task. Filter by source.
6. Settings → **Lead pipeline stages:** rename a stage, Save, check the board. (Deal stages don't change.)
7. Settings → **Lead scoring weights:** raise "Came from a referral", Save; referral contacts' scores go up. Then **Reset to defaults**.
8. Contacts → **Find duplicates:** if any show up, open **Review**. Only merge two records you're sure are the same person; it can't be undone.

## Upgrade phase 1: security (on the preview link)
Remember: the preview uses your live database.
1. Open the preview link in a private window. You should land on the login page, not the dashboard.
2. Sign in with the wrong password: "Wrong email or password". Then the right one (email blank). If your password is under 12 characters you'll be asked to pick a new one; do it.
3. More → **Activity log**: your sign-in and the failed attempt are listed.
4. More → **Team**: add a test agent with a 12+ character password. (On the preview only Owner/Administrator/Agent can be given out.) Assign one contact to them.
5. In another private window, sign in as the agent. They see only that contact. Note another contact's number from your owner window and type `/leads/<that number>` in the agent's address bar: "Not available". Money, Settings, Team changes and the activity log are blocked.
6. As the agent, click **Log out**, then try the Back button: you're asked to sign in.
7. Settings → **Security → Sign out everywhere else**: your other window is signed out.
8. Deactivate the test agent and un-assign the contact.

## Phase 2: deal analyzer
1. **Analyzer → New analysis.** Enter a real Sarasota listing: price, repairs and ARV, plus tax and insurance from the county appraiser and a quote. Save.
2. Check the numbers make sense. Change the down payment to 100% and confirm the loan payment drops to $0.
3. Pick an investor as the client and save. Open that contact: the analysis shows on their page.
4. Click **Client summary**, then Print → Save as PDF. Check that your brokerage name is at the bottom.
5. The dashboard's "Deal analyses" goal should go up by one.

## Phase 3: pipeline and transactions
1. Open a buyer contact → **Start a deal**. Enter an address and price.
2. On the deal, type an effective date, tick "Fill empty dates with the usual FR/BAR defaults", and Save. The dates should fill in.
3. Change the stage to **Under contract**. A checklist with due dates should appear.
4. Tick a step done. Click **calendar** on another step: Google Calendar should open with the date filled in.
5. The dashboard should show "Deal deadlines". Tomorrow morning, check that tasks appear for steps due within 2 days.
6. Paste your broker's transaction-file link and check that the **Broker file** button opens it.
7. Change the stage to **Closed**. The client becomes a past client, and the deal appears in Money.

## Phase 4: money
1. **Money:** the closed deal shows gross commission, net to you after split and fees, and the tax set-aside.
2. Add an expense (for example your MLS dues) and log a trip with its miles and purpose.
3. Click **Export CSV** for income, expenses and mileage, and open each in Excel.
4. Set your income goal in Settings → Money and check that the goal bar updates.

## Phase 5: marketing
1. **Marketing → Just listed.** Fill in the fields, including "perfect for families". You should see a fair housing warning, and your brokerage name should be in the text.
2. Click **Add to calendar** and check that it appears in the content calendar.
3. **Monthly market update:** enter numbers, Preview, then Send to sphere and past clients. With preview mode on, open a sphere contact: the email appears with their own first name.
4. Open a property → **Listing flyer** → Print.
5. Paste an old ad into the **Fair housing checker**.

## Phase 6: rentals
1. Add two renter contacts, one with a budget below your rent.
2. **Rentals → List a rental.** Only the renter whose budget fits should show under "Matching renters". Email them.
3. Book a showing, log an application, change it to Approved, then **Record a lease** ending within 60 days.
4. Tomorrow, check that a "Lease ends…" task appears.

## Phase 7: team
1. **Settings:** set your own login password first.
2. **More → Team:** add a test agent (any email, temporary password 12+ characters).
3. Assign one contact to them. Set lead routing to "Always to [agent]".
4. Open a private browser window and log in as the agent. They should see only their contact, and Money and Settings should be blocked.
5. Submit a web form as a new lead. It should be assigned to the agent.
6. Deactivate the test agent when you're done.
