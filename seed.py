"""Starter follow-up sequences. Loaded once, the first time the app runs.
Edit them any time on the Sequences page.

Merge fields: {first_name} {last_name} {full_name} {address} {city} {state} {zip}
{area} {price_range} {agent_name} {agent_first} {agent_phone} {agent_email} {brokerage}
"""
from util import iso, now_utc

ORIGINAL_SEQUENCES = {
    "Seller: Home value request (inbound)", "Seller: Expired listing", "Seller: For sale by owner",
    "Seller: Homeowner prospecting", "Buyer: New inquiry (inbound)", "Buyer: Long-term nurture",
}

# (name, lead_type, sources, audience, [(day, channel, subject_or_task_title, body)])
SEQUENCES = [
    (
        "Seller: Home value request (inbound)", "seller", "website,zillow,realtor,facebook,referral,open_house,sphere,*", "inbound",
        [
            (0, "sms", "", "Hi {first_name}, it's {agent_name} with {brokerage}. Thanks for reaching out about {address}! I'm pulling recent sales nearby now. Any updates to the home I should factor in (kitchen, roof, baths)?"),
            (0, "email", "Your home value for {address}",
             "Hi {first_name},\n\nThanks for reaching out. I'm putting together a value range for {address} based on recent sales in {city}.\n\n"
             "Online estimates can be off by quite a bit because they can't see condition, updates, or the layout. "
             "If you can share any recent improvements, I'll make the numbers a lot more accurate.\n\n"
             "Would a quick 10-minute call or a short walk-through this week work for you?\n\nBest,\n{agent_name}"),
            (1, "call", "Call {full_name}: home value request for {address}",
             "Ask: timing, reason for moving, recent updates, what they'd want to net. Offer walk-through."),
            (3, "email", "What's selling near {address}",
             "Hi {first_name},\n\nI took a closer look at what's sold near you recently. A few things stand out: well-prepared homes are still "
             "moving quickly, and pricing right from day one makes the biggest difference in the final number.\n\n"
             "I'm happy to walk you through the comparable sales and what I'd expect {address} to bring. Just reply with a time that works.\n\n{agent_name}"),
            (7, "sms", "", "Hi {first_name}, {agent_first} here. Just checking in. Still curious about what {address} could sell for? Happy to send over the comps."),
            (14, "email", "Still thinking about selling?",
             "Hi {first_name},\n\nI didn't want to keep filling your inbox, so this is my last check-in for now. If your plans have changed "
             "or the timing isn't right, no problem at all. Just reply whenever you're ready and I'll put together an updated value.\n\n{agent_name}"),
        ],
    ),
    (
        "Seller: Expired listing", "seller", "expired", "cold",
        [
            (0, "email", "Your home at {address}",
             "Hi {first_name},\n\nI noticed the listing for {address} came off the market recently. I know that can be frustrating after all the work "
             "of getting a home ready to sell.\n\nI'm {agent_name} with {brokerage}, and I work with homeowners in {city}. If you're still "
             "planning to sell, I'd be glad to share an honest take on what may have held it back and what the market looks like now. "
             "No pressure and no obligation.\n\nWould a quick call this week be helpful?\n\nBest,\n{agent_name}"),
            (2, "call", "Call {full_name}: expired listing at {address}",
             "Ask: still want to sell? What did they think went wrong (price, photos, showings, feedback)? Offer a no-obligation review."),
            (4, "email", "A few ideas for {address}",
             "Hi {first_name},\n\nWhen a home doesn't sell the first time, it usually comes down to one of three things: price, presentation, or exposure.\n\n"
             "I'd be happy to put together a free review of your listing: recent comparable sales, what buyers in {city} are responding to, "
             "and the specific changes I'd make. You can use it whether or not we work together.\n\nWant me to send it over?\n\n{agent_name}"),
            (9, "email", "Quick question, {first_name}",
             "Hi {first_name},\n\nAre you still thinking about selling {address}, or have your plans changed? Either answer is completely fine. "
             "Just reply so I know whether to keep you posted.\n\n{agent_name}"),
            (20, "email", "Planning your next move",
             "Hi {first_name},\n\nIf you're thinking about trying again later in the year, now is a good time to plan. I can put together a "
             "simple game plan for {address}, including pricing, prep, and timing, so you're ready when you are.\n\nJust reply \"yes\" and I'll get started.\n\n{agent_name}"),
        ],
    ),
    (
        "Seller: For sale by owner", "seller", "fsbo", "cold",
        [
            (0, "email", "Your home for sale at {address}",
             "Hi {first_name},\n\nI saw that you're selling {address} yourself. I respect that, and I'm not writing to talk you into listing.\n\n"
             "I'm {agent_name}, an agent in {city}. A lot of owners selling on their own find a few free resources helpful: recent comparable "
             "sales, a disclosure checklist, and a list of the inspection items that most often trip up a sale. I'm happy to send any of those, "
             "no strings attached.\n\nJust reply with what would help.\n\n{agent_name}"),
            (1, "call", "Call {full_name}: FSBO at {address}",
             "Offer free comps / checklist. Ask how showings are going and what their timeline is. Don't push a listing."),
            (5, "email", "How's the sale going?",
             "Hi {first_name},\n\nJust checking in on how things are going with {address}. If you're getting showings but not offers, "
             "that's usually a pricing or presentation signal, and I'm glad to give you a second opinion for free.\n\n{agent_name}"),
            (12, "email", "Still on the market?",
             "Hi {first_name},\n\nIs {address} still available? If you've sold, congratulations! If not, and you'd like a hand, "
             "I'm around. Either way, I'll stop checking in after this unless you'd like me to.\n\n{agent_name}"),
        ],
    ),
    (
        "Seller: Homeowner prospecting", "seller", "absentee,longtime,equity,preforeclosure,*", "cold",
        [
            (0, "email", "Question about {address}",
             "Hi {first_name},\n\nI'm {agent_name} with {brokerage}. I help homeowners in {city} understand what their property is worth "
             "in today's market.\n\nIf you've ever wondered what {address} might sell for, I'll put together a free, no-obligation value "
             "estimate based on recent sales nearby. Just reply \"yes\".\n\n{agent_name}"),
            (10, "email", "What homes near {address} are selling for",
             "Hi {first_name},\n\nA few homes near {address} have sold recently, and values in {city} have moved since many owners last checked. "
             "If you'd like a quick summary of what's sold and what that could mean for your property, just reply and I'll send it over.\n\n{agent_name}"),
            (25, "email", "Thinking about a move this year?",
             "Hi {first_name},\n\nWhether you're thinking about selling, renting the property out, or just holding, it helps to know your numbers. "
             "I'm happy to run them for {address}. No pressure, just information.\n\n{agent_name}"),
            (50, "email", "Checking in",
             "Hi {first_name},\n\nLast note from me for a while. If you ever want an updated value for {address} or have questions about the "
             "{city} market, just reply to this email. I'm always glad to help.\n\n{agent_name}"),
        ],
    ),
    (
        "Buyer: New inquiry (inbound)", "buyer", "website,zillow,realtor,facebook,referral,open_house,sign_call,sphere,*", "inbound",
        [
            (0, "sms", "", "Hi {first_name}, it's {agent_name} with {brokerage}. Thanks for reaching out about homes in {area}! Are you hoping to move in the next few months, or just starting to look?"),
            (0, "email", "Homes in {area}",
             "Hi {first_name},\n\nThanks for reaching out! I'd love to help you find the right home in {area}.\n\n"
             "To send you listings that actually fit, could you tell me:\n"
             "1. Your price range\n2. Must-haves (beds, baths, yard, schools, commute)\n"
             "3. When you'd ideally like to move\n4. Whether you've talked with a lender yet\n\n"
             "Just reply here, or call/text me at {agent_phone}.\n\n{agent_name}"),
            (1, "call", "Call {full_name}: new buyer inquiry ({area})",
             "Ask: timeline, price range, must-haves, pre-approval status, currently renting or owning? Offer to set up a listing alert and a showing."),
            (3, "email", "Step one: getting pre-approved",
             "Hi {first_name},\n\nOne quick tip: in {area}, sellers usually expect a pre-approval letter with any offer. Getting pre-approved early "
             "also tells you exactly what your budget is, so there are no surprises.\n\nIf you'd like, I can connect you with a couple of trusted "
             "local lenders. Just reply and let me know.\n\n{agent_name}"),
            (7, "sms", "", "Hi {first_name}, {agent_first} here. Want me to set up an alert so you see new {area} listings ({price_range}) the day they hit the market?"),
            (14, "email", "What's coming up in {area}",
             "Hi {first_name},\n\nJust checking in. Have any homes caught your eye? I'm happy to pull details on any listing, set up showings, "
             "or tell you about homes coming soon that aren't online yet.\n\n{agent_name}"),
            (30, "email", "Still looking?",
             "Hi {first_name},\n\nI wanted to check in and see where you are in your search. If the timing has shifted, no problem. "
             "Just reply and let me know when you'd like to pick things back up.\n\n{agent_name}"),
        ],
    ),
    (
        "Buyer: Long-term nurture", "buyer", "*", "cold",
        [
            (0, "email", "Thinking about buying in {area}?",
             "Hi {first_name},\n\nI'm {agent_name} with {brokerage}. If you're thinking about buying a home in {area}, whether that's this year or "
             "down the road, I'm happy to be a resource: market updates, lender introductions, or just answering questions.\n\n"
             "Reply anytime.\n\n{agent_name}"),
            (14, "email", "Renting vs. buying in {area}",
             "Hi {first_name},\n\nA question I hear a lot: is it better to keep renting or buy now? The honest answer depends on how long you plan "
             "to stay, your down payment, and current rates. If you'd like, I can run the numbers for your situation. No obligation.\n\n{agent_name}"),
            (30, "email", "{area} market snapshot",
             "Hi {first_name},\n\nIf you'd like a quick snapshot of what homes in {area} are selling for and how fast, just reply and I'll send one over.\n\n{agent_name}"),
            (60, "email", "Checking in",
             "Hi {first_name},\n\nJust a quick check-in. If buying a home is on your radar, I'd be glad to help you put together a plan. "
             "Reply anytime.\n\n{agent_name}"),
        ],
    ),

    (
        "Buyer: Open house visitor", "buyer", "open_house", "any",
        [
            (0, "sms", "", "Hi {first_name}, it's {agent_name} with {brokerage}. Thanks for stopping by {open_house} today! Any questions about the home, or want details on similar homes nearby?"),
            (0, "email", "Thanks for stopping by {open_house}",
             "Hi {first_name},\n\nThanks for visiting {open_house} today. It was great to meet you.\n\n"
             "If the home wasn't quite the one, tell me what you liked and what you'd change, and I'll send you similar homes as soon as they hit the market. "
             "I'm also happy to answer any questions about the area or the buying process.\n\n{agent_name}"),
            (2, "call", "Call {full_name}: open house visitor ({open_house})",
             "Ask what they thought of the home, what they're looking for, timeline, and whether they're pre-approved. Offer to set up a search and showings."),
            (5, "email", "Homes like {open_house}",
             "Hi {first_name},\n\nI've been keeping an eye out for homes similar to {open_house}. Would you like me to set up a search so you see new ones the day they're listed? "
             "Just reply with your price range and must-haves.\n\n{agent_name}"),
            (14, "email", "Still looking?",
             "Hi {first_name},\n\nJust checking in on your home search. If your plans have changed, no problem at all. If you're still looking, I'd be glad to help.\n\n{agent_name}"),
        ],
    ),
    (
        "Renter: New inquiry", "renter", "*", "inbound",
        [
            (0, "sms", "", "Hi {first_name}, it's {agent_name} with {brokerage}. Thanks for reaching out about rentals in {area}! When are you hoping to move?"),
            (0, "email", "Rentals in {area}",
             "Hi {first_name},\n\nThanks for reaching out! To find rentals that fit, could you tell me:\n"
             "1. Your monthly budget\n2. Bedrooms / bathrooms\n3. Your ideal move-in date\n4. Any must-haves (pets, parking, commute)\n\n"
             "Just reply here or call/text me at {agent_phone}.\n\n{agent_name}"),
            (1, "call", "Call {full_name}: rental inquiry ({area})", "Ask: budget, move-in date, size, pets, must-haves. Explain the application process."),
            (4, "email", "Getting your rental application ready",
             "Hi {first_name},\n\nGood rentals in {area} can go quickly, so it helps to have your application ready: a photo ID, recent pay stubs or proof of income, "
             "and landlord references. Having these ready can help you move fast when the right place comes up.\n\n{agent_name}"),
            (10, "email", "Still looking for a rental?",
             "Hi {first_name},\n\nJust checking in. Are you still looking, or have you found a place? Either way, let me know and I'll update my notes.\n\n{agent_name}"),
        ],
    ),
    (
        "Landlord: Leasing inquiry", "landlord", "*", "any",
        [
            (0, "email", "Renting out {address}",
             "Hi {first_name},\n\nThanks for reaching out about {address}. I'd be glad to put together a rent estimate based on similar rentals nearby, "
             "and walk you through how I market a rental and screen applicants.\n\nWould a quick call this week work?\n\n{agent_name}"),
            (2, "call", "Call {full_name}: landlord inquiry for {address}", "Ask: when is it available, current condition, target rent, and whether they want leasing only or ongoing help."),
            (7, "email", "What {address} could rent for",
             "Hi {first_name},\n\nI'd be happy to send over a rent estimate for {address} with recent comparable rentals. Just reply and I'll put it together.\n\n{agent_name}"),
            (21, "email", "Checking in on {address}",
             "Hi {first_name},\n\nJust checking in. If you'd still like help renting out {address}, or if you're thinking about selling instead, I'm happy to run the numbers both ways.\n\n{agent_name}"),
        ],
    ),
    (
        "Investor: New inquiry", "investor", "*", "inbound",
        [
            (0, "sms", "", "Hi {first_name}, it's {agent_name} with {brokerage}. Thanks for reaching out! Are you focused on flips, long-term rentals, or BRRRR?"),
            (0, "email", "Investment properties in {area}",
             "Hi {first_name},\n\nThanks for reaching out! To find deals that fit, could you tell me:\n"
             "1. Your strategy (fix-and-flip, long-term rental, BRRRR)\n2. Your budget and how you're financing (cash, hard money, conventional)\n"
             "3. Areas you're interested in\n4. Your target returns\n\n"
             "When a property looks promising, I'll run the numbers for you: repairs, after-repair value, rent, cash flow, and returns.\n\n{agent_name}"),
            (2, "call", "Call {full_name}: investor inquiry", "Ask: strategy, budget, financing, areas, target returns, experience level. Offer to analyze any deal they're looking at."),
            (7, "email", "How I analyze a deal",
             "Hi {first_name},\n\nWhen I look at an investment property, I check purchase price, repairs, after-repair value, rent, taxes, insurance (including flood), HOA, "
             "vacancy, and management. That gives cash flow, cash-on-cash return, cap rate, and a quick 70%-rule check for flips.\n\n"
             "Send me any property you're considering and I'll run it for you.\n\n{agent_name}"),
            (21, "email", "Checking in",
             "Hi {first_name},\n\nJust checking in. Have any properties caught your eye? I'm happy to run numbers on anything you're looking at.\n\n{agent_name}"),
        ],
    ),
    (
        "Investor: Prospecting", "investor", "*", "cold",
        [
            (0, "email", "Investment properties in {area}",
             "Hi {first_name},\n\nI'm {agent_name} with {brokerage}. I work with investors buying flips and rentals in {area}, and I run the numbers on every deal "
             "I send: repairs, after-repair value, cash flow, and returns.\n\nIf you're buying this year, reply with your criteria and I'll keep an eye out.\n\n{agent_name}"),
            (10, "email", "Deals that pencil out",
             "Hi {first_name},\n\nIf you're looking at a property and want a second set of eyes on the numbers, send it my way. No obligation.\n\n{agent_name}"),
            (30, "email", "Checking in",
             "Hi {first_name},\n\nLast note from me for now. If you're ever looking for investment property in {area}, just reply to this email.\n\n{agent_name}"),
        ],
    ),
]


def seed(conn):
    """Add any starter sequence that isn't in the database yet (matched by name),
    so new versions of the app bring their new sequences along."""
    if getattr(conn, "pg", False):
        conn.execute("SELECT pg_advisory_xact_lock(4244)")
    have = {r[0] for r in conn.execute("SELECT name FROM sequences").fetchall()}
    row = conn.execute("SELECT value FROM settings WHERE key='seeded_sequences'").fetchone()
    if row and row[0]:
        seeded = set(row[0].split("|"))
    else:
        seeded = set(ORIGINAL_SEQUENCES) if have else set()
    now = iso(now_utc())
    for name, lead_type, sources, audience, steps in SEQUENCES:
        if name in have or name in seeded:
            seeded.add(name)
            continue  # already there, or added before and deleted on purpose
        seeded.add(name)
        cur = conn.execute(
            "INSERT INTO sequences(name, lead_type, sources, audience, active, created_at) VALUES(?,?,?,?,1,?)",
            (name, lead_type, sources, audience, now),
        )
        sid = cur.lastrowid
        for i, (day, channel, subject, body) in enumerate(steps):
            conn.execute(
                "INSERT INTO sequence_steps(sequence_id, step_order, day_offset, channel, subject, body) VALUES(?,?,?,?,?,?)",
                (sid, i, day, channel, subject, body),
            )
    conn.execute(
        "INSERT INTO settings(key, value) VALUES('seeded_sequences', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        ("|".join(sorted(seeded)),),
    )
    conn.commit()
