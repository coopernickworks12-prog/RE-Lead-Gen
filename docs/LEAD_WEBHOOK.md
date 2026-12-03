# Lead webhook: `POST /api/leads`

Lets other apps (Zapier, Make, Facebook Lead Ads via Zapier, a website builder,
an AI phone receptionist) add leads to the Hub. Each new lead gets an instant
alert to you, the right follow-up sequence, and a task.

## Getting a key

Settings → Speed to lead → **Make webhook key**. The key is shown once. Only a
hash is stored, so a database leak can't reveal it. Turn a key off on the same page;
it stops working right away. Use a separate key for each app so you can turn one off
without breaking the others.

## Request

```
POST https://YOUR-APP/api/leads
Authorization: Bearer reh_lead_xxxxxxxx      (or the header X-API-Key: reh_lead_xxxxxxxx)
Content-Type: application/json
```

Form-encoded bodies also work, for tools that can't send JSON.

| Field | Type | Notes |
|---|---|---|
| `email` / `phone` | text | **At least one is required** (or `call.caller_phone`). |
| `name` or `first_name` + `last_name` | text | |
| `lead_type` | text | `buyer` (default), `seller`, `renter`, `landlord`, `investor`, … Also takes `buy`, `sell`, `rent`. |
| `source` | text | A Hub source key, e.g. `facebook`, `zillow`, `website`, `voice_agent`. Unknown values become `api`. |
| `message` | text | What they wrote. Saved on the contact. |
| `address` | text | The property (sellers) or the address they asked about. |
| `area`, `city`, `state`, `zip` | text | |
| `price_min`, `price_max` | number | `450000`, `"$450,000"` |
| `timeframe_months` | number | |
| `preapproved`, `has_agent` | true/false | A lead that says they have an agent gets no automated sales messages. |
| `sms_consent` | true/false | Only counts with `consent_text` (the exact words they agreed to). Without consent, the Hub won't text them. |
| `consent_text` | text | Required when `sms_consent` is true. |
| `call` | object | A phone call summary (see below). |

### Call summaries (AI receptionist)

```json
{
  "source": "voice_agent",
  "name": "Jordan Lee",
  "phone": "941-555-0123",
  "call": {
    "caller_phone": "+19415550123",
    "summary": "Relocating from Ohio, wants 3 bed near good schools.",
    "intent": "buyer",
    "timeline": "3 months",
    "area": "Lakewood Ranch",
    "price_range": "$450k - $550,000",
    "preapproved": true,
    "has_agent": false,
    "transcript_url": "https://example.com/calls/123",
    "duration_seconds": 214
  }
}
```

The call becomes a call note on the contact's timeline. `intent`, `area`, `timeline`
and `price_range` fill in the contact's fields when the top-level ones are missing.

## Responses

| Code | Meaning |
|---|---|
| `201` | `{"status":"ok","id":123,"created":true}`: new contact |
| `200` | `{"status":"ok","id":123,"created":false}`: matched an existing contact by email or phone and updated it |
| `401` | Missing, wrong or turned-off key |
| `422` | `{"error":"..."}`: the body didn't make sense (says what's wrong) |
| `429` | More than 300 requests in an hour from one key |

## What it never does

- It never sends anything to the lead by itself. Follow-ups go through the same
  license lock, preview mode, consent, calling hours, 3-per-24-hours, Do Not Call
  and STOP/unsubscribe checks as everything else.
- It doesn't overwrite fields you've already filled in with blanks.

## The 5-minute checker: `GET /api/check?key=reh_chk_…`

Separate key type (Settings → Speed to lead → **Make checker key**). Point
cron-job.org (free) at it every 5 minutes. Each visit reads new portal lead
emails, sends held alerts, and runs due follow-ups. Visits less than a minute
apart are skipped.

## Twilio (optional)

In the Twilio console, set your number's webhooks:

- **A message comes in** → `https://YOUR-APP/api/twilio/sms` (HTTP POST)
- **A call comes in** → `https://YOUR-APP/api/twilio/voice` (HTTP POST)

Every request is checked against Twilio's signature (made with your auth token),
so nobody else can post fake texts or calls. Set "Public address of this app" in
Speed to lead settings to your live address so the signature check uses the
right URL.
