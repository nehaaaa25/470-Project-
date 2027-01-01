# EcoWaste (CSE470)

FastAPI + MySQL web app with an MVC structure. The pages use Jinja2 templates styled with Bootstrap 5.

## Folder map (MVC)

| Layer | Folder | What goes there |
|---|---|---|
| **Model** | `app/models/` | SQLAlchemy classes; each one is a MySQL table |
| **View** | `app/templates/` | Jinja2 + Bootstrap HTML pages |
| **Controller** | `app/routers/` | URL handlers that read forms, call services and render views |
| Services | `app/services/` | Business rules, so controllers stay thin |
| Static | `app/static/` | CSS and JS |
| Migrations | `alembic/versions/` | Changes to the database structure |
| Tests | `tests/` | Automated tests (run on a throwaway SQLite database) |

Shared pieces you will reuse:
- `app/dependencies.py` gives you `DbSession`, `LoggedInUser`, `CurrentUser`, `AdminUser`, `StaffUser` (manager or admin), `require_roles(Role.MANAGER, ...)` and `found(obj)` (shows the 404 page when obj is None).
- `app/templating.py` gives you `render(request, "page.html", {...})` and `flash(request, "Saved!")`.
- `app/services/validation.py` turns form text into clean values or raises `ServiceError` with a friendly message.
- `app/templates/_macros.html` has form helpers: `input`, `textarea`, `checkbox`, `select`, `multi_check`, `post_button`, and more.

## Features (done)

| # | Feature | Owner | URL | Files |
|---|---|---|---|---|
| 4 | Waste Sorting Guide & Material Catalogue | Neha | `/materials` | `models/material.py`, `services/material_service.py`, `routers/materials.py`, `templates/materials/` |
| 10 | Collector & Service Zone Management | Esha | `/zones` | `models/zone.py`, `services/zone_service.py`, `routers/zones.py`, `templates/zones/` |
| 14 | Collection Centre Management | Nowrin | `/centres` | `models/centre.py`, `services/centre_service.py`, `routers/centres.py`, `templates/centres/` |
| 20 | Sponsor & Reward Commitment Management | Rifa | `/sponsors` | `models/reward.py`, `services/reward_service.py`, `routers/sponsors.py`, `templates/sponsors/` |
| 5 | Special Item Collection Requests | Neha | `/special-items` | `models/special_item.py`, `services/special_item_service.py`, `routers/special_items.py`, `templates/special_items/` |
| 1 | Waste Pickup Plans & Online Payment | Neha | `/plans`, `/payments` | `models/plan.py`, `models/payment.py`, `services/plan_service.py`, `services/payment_service.py`, `services/payment_gateways.py`, `routers/plans.py`, `routers/payments.py`, `templates/plans/`, `templates/payments/` |
| 2 | Recyclables Marketplace & Negotiation Chat | Neha | `/marketplace` | `models/marketplace.py`, `models/chat.py`, `services/marketplace_service.py`, `services/chat_service.py`, `routers/marketplace.py`, `templates/marketplace/`, `static/js/chat.js` |
| 3 | Nearby Recycling Centre Map | Neha | `/map` | `routers/centre_map.py` (uses `services/centre_service.py`), `templates/map/`, `static/js/centre_map.js` |
| 6 | Waste Pickup Booking | Esha | `/pickups` | `models/pickup.py` (and `PickupBooking` in `models/plan.py`), `services/pickup_service.py`, `routers/pickups.py`, `templates/pickups/` |
| 7 | Recycling Centre Drop-off Appointments | Esha | `/dropoffs` | `models/dropoff.py`, `services/dropoff_service.py`, `services/slot_windows.py` (shared with #6), `routers/dropoffs.py`, `templates/dropoffs/` |
| 8 | Collector Assignment & Collection Round Management | Esha | `/rounds` | `models/round.py`, `services/round_service.py`, `routers/rounds.py`, `templates/rounds/` |
| 9 | Missed Pickup Complaints | Esha | `/complaints` | `models/complaint.py`, `services/complaint_service.py`, `routers/complaints.py`, `templates/complaints/` |
| 19 | Eco-Points Wallet & Dispute Management | Rifa | `/wallet` | `models/wallet.py`, `services/points_service.py`, `routers/wallet.py`, `templates/wallet/` |
| 16 | Reward Shop & Points Redemption | Rifa | `/rewards` | `models/redemption.py`, `services/redemption_service.py`, `routers/rewards.py`, `templates/rewards/` |
| 17 | Community Challenges & Team Chat | Rifa | `/challenges` | `models/challenge.py`, `services/challenge_service.py`, `services/team_service.py`, `routers/challenges.py`, `templates/challenges/`, `static/js/chat.js` (shared with #2) |
| 18 | Real-Time Notification System | Rifa | `/notifications` | `models/notification.py`, `services/notification_service.py`, `services/notification_events.py`, `routers/notifications.py`, `templates/notifications/`, `static/js/notifications.js`, bell in `templates/base.html` |
| 11 | Weighed Waste Handover & Quality Inspection | Nowrin | `/handovers` | `models/handover.py` (and `CollectionRecord` in `models/history.py`), `services/handover_service.py`, `routers/handovers.py`, `templates/handovers/` |
| 12 | Waste Batch Transfer & Centre Acceptance | Nowrin | `/batches` | `models/batch.py`, `services/batch_service.py`, `routers/batches.py`, `templates/batches/` |
| 15 | Household Waste Collection History | Nowrin | `/history` | `models/history.py`, `services/history_service.py`, `routers/history.py`, `templates/history/` |
| 13 | Environmental Impact & Collection Analytics Dashboard | Nowrin | `/analytics` | `models/analytics.py`, `services/analytics_service.py`, `routers/analytics.py`, `templates/analytics/` |

### Who can do what

| Feature | Visitors & everyone | Resident | Collector | Recycler | Sponsor | Manager | Administrator |
|---|---|---|---|---|---|---|---|
| #4 Sorting guide | Browse and search | ✓ + AI photo scan | ✓ + AI photo scan | ✓ + AI photo scan | ✓ + AI photo scan | ✓ + AI photo scan | + manage categories, steps, bin types |
| #10 Zones | — | — | Sees own zones on dashboard | — | — | Manage zones, register/manage collectors | Same as manager |
| #14 Centres | Browse active centres, filter by material | ✓ | ✓ | ✓ | ✓ | ✓ | + register, edit, deactivate, delete; sees inactive |
| #20 Sponsors | — | — | — | — | Views own rewards and commitments | — | Register/manage sponsors, rewards, commitments |
| #5 Special items | — | Submit, track, cancel own requests | — | — | — | Review (approve + refer / reject), manage specialist services | Same as manager |
| #1 Pickup plans | — | Choose a plan and pickup days, pay monthly, book and pay extra/special pickups, receipts | — | — | — | See all subscriptions (pending/active/paused/cancelled) and all payments | + add, edit, deactivate, delete plans |
| #2 Marketplace | — | List recyclables (quantity, photo, price per kg), accept one offer, chat, confirm weight | — | Browse, make offers, chat, schedule pickup, record weight, pay | — | — | See all listings, close listings that break the rules |
| #3 Centre map | Map of active centres, filter by materials, sort by distance | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| #6 Pickup booking | — | Book a time slot for sorted waste, move or cancel it before the cut-off | — | — | — | Open time slots per zone, set capacity and cut-off, see who booked | Same as manager |
| #7 Drop-offs | — | Reserve a time at a centre, cancel before it starts | — | — | — | Check in residents and manage slots at every centre, assign centre staff | Same as manager |
| #8 Collection rounds | — | — | Accept or refuse stops, record an outcome for each, close the round | — | — | Assign pickups to collectors per day, take stops off, follow and close rounds | Same as manager |
| #9 Complaints | — | File complaints linked to own bookings, accept/decline offered slot, cancel pending | — | — | — | Review complaints, offer new pickup slot, resolve, reject | Same as manager |
| #19 Eco-Points Wallet | — | View issued vs pending balance and history, dispute entries, cancel pending disputes | — | — | — | — | Inspect resident wallets, resolve/reject disputes, issue/reverse/adjust points, view audit log |
| #16 Reward shop | — | Browse rewards, redeem them with issued points, see own codes | — | — | Add own rewards with stock, verify codes and hand rewards over | — | See all redemptions, undo one by reversing its points entry (#19) |
| #17 Challenges | — | Start, join or leave a team, enter it in challenges, tick activities, use the team chat | — | — | — | — | Create, edit, cancel, delete challenges; sees leaderboards, not the team chats |
| #18 Notifications | — | Bell with unread count, live pop-ups, open and mark as read (own only) | — | — | — | — | — |
| #11 Waste handovers | — | Check own recorded weights and quality, confirm or dispute them | Record handovers, answer disputes of own handovers | — | — | See all handovers, answer any dispute | Same as manager |
| #12 Waste batches | — | — | Batch own collected materials, transfer them to a centre | — | — | Batch all collected materials, inspect at every centre | Same as manager |
| #15 Collection History | — | View own pickup history, weights, quality results, points and progress | Record collections, view households | — | — | Record collections, view households, issue pending points | Same as manager |
| #13 Analytics Dashboard | — | — | — | — | — | View collected vs accepted charts, area sorting & participation insights, trace totals to handovers | Same as manager |

### Main business rules
- **#4 AI waste scanner** (`/materials/scan`, any logged-in user): the user takes or uploads a photo; Google Gemini picks **one category from our own guide** (or "unknown"), and the page shows that category's bin, biodegradable/recyclable status and preparation steps from the database. The AI never writes the advice itself. Photos are checked like special-item photos, sent to Gemini and **not stored**. Login is required so visitors cannot use up the free AI quota. Code: `services/waste_scan_service.py`; tests fake the AI, so they run offline.
- **#4:** names are unique (case-insensitive); each material has a biodegradable flag set by the admin; non-recyclable materials earn 0 points; steps are numbered 1..n and renumber after a delete; a bin type in use cannot be deleted; deleting a category deletes its steps (composition).
- **#10:** unique zone names; collectors are created by staff (no self-registration); an inactive collector cannot log in; deleting a zone keeps its collectors.
- **#14:** capacity must be > 0; at least one accepted material; latitude and longitude are both given or both empty; inactive centres are hidden from the public.
- **#20:** commitment end date ≥ start date and quantity ≥ 1; each commitment adds to the reward's stock; removing one can never make stock negative; a reward is redeemable only if active, in stock and covered by a currently valid commitment.
- **#5:** only pending requests can be reviewed or cancelled; approval needs an active specialist service of the same item type; rejection needs a reason; residents only see their own requests and photos; photos are checked by file signature (JPG/PNG/WEBP, ≤ 5 MB) and stored outside `static/`.
- **#1:** a resident has at most one open plan. Weekly plans need 1 pickup day, twice-weekly plans need 2. A new plan stays *pending* until the first month is paid; each payment covers one month (from today if the plan was pending or paused, otherwise from the due date). The next month can be paid from 7 days before it is due. After the due date there is a **7-day grace period**; then the plan is **paused** and its scheduled pickups are paused too. Paying resumes it (past paused pickups are marked skipped). Plan pickups are scheduled 14 days ahead. Extra (৳150) and special (৳400) pickups are booked 1–60 days ahead and confirmed only once paid; unpaid ones are cancelled once their pickup day arrives. A plan with subscribers cannot be deleted, only deactivated. Fees are set in `.env` (`EXTRA_PICKUP_FEE`, `SPECIAL_PICKUP_FEE`).
- **#1 payments and receipts:** every payment (bKash or SSLCommerz) gets a unique transaction ID. A success is **verified server-to-server** with the gateway (amount, currency and transaction ID must match) before anything changes, and handling it twice is harmless. Every successful payment gets a receipt (`EW-<year>-<number>`) that can be printed or downloaded. A payment that arrives after the item was already paid or cancelled is kept and marked *refund due*. Residents see only their own payments; a seller also sees marketplace payments made to them; managers and admins see all.
- **#2:** only recyclable categories can be listed. Prices are per kg; the final amount is **confirmed weight × agreed price**. A recycler has one pending offer per listing (making another updates it). The seller accepts one offer: the others are turned down, their chats close and the listing becomes *reserved*. The buyer schedules the pickup (future, within 60 days), records the weight at collection; the seller confirms that exact weight (or disputes it); then the buyer pays. Paying marks the listing *sold* and closes the chat. Either side can call off an unpaid deal, which reopens the listing.
- **#2 chat:** each offer has its own negotiation chat that only the seller and that recycler can read. Messages are sent live over a WebSocket (`/marketplace/offers/<id>/chat/ws`), with a normal form as a fallback; text is limited to 1000 characters and always shown as plain text. The live part runs inside one server process, which is enough for this project.
- **#3:** uses Leaflet with OpenStreetMap tiles. Only active centres that have coordinates appear on the map (the others are still listed). Ticking several materials shows only centres that accept **all** of them. "Use my location" sorts centres by distance and can limit them to a radius; the location stays in the browser.
- **#6:** managers open time slots per service zone (date, time window, capacity, cut-off in hours before the start), up to 60 days ahead. Residents book open slots up to 14 days ahead, free of charge. A full slot takes no more bookings, even when two people book the last place at the same moment (the slot row is locked). A resident cannot hold two overlapping bookings. Until the cut-off a booking can be moved or cancelled, and its place is free again at once, because free places are counted from the bookings. Capacity cannot go below the places already booked; a slot with active bookings can only be closed, and a zone with booked pickups can only be deactivated.
- **#7:** every centre has appointment slots (date, time window, capacity). **Centre staff** work at one centre and can open slots and check residents in only there; managers and administrators can do so for every centre and assign staff to centres (`/dropoffs/slots`). Residents reserve a place up to 14 days ahead, until the slot starts; full slots and overlapping appointments are refused. They can cancel until the slot starts. Check-in works once, only on the day of the appointment, and records the time and the staff member. Appointments are never deleted: a booked one whose day has passed shows as *not attended*. A slot or centre with appointment records can only be closed or deactivated.
- **#8:** managers and administrators assign scheduled pickups of today or later to an active collector who is not on leave; a collector's pickups for one day go on one open round sheet, ordered by time. A pickup is on at most one round at a time, even when two managers assign it at the same moment (the rows are locked). The collector accepts or refuses each stop; a refused pickup goes back to the list with the reason. From the day of the round, each accepted stop is marked **Collected, Delayed or Missed**, which sets the pickup to completed, delayed or missed (the resident can report the last two, #9). Outcomes can be corrected until the round is closed. **A round cannot be closed until every stop has an outcome.** If a pickup is moved, paused or cancelled after it was assigned, its stop stays on the sheet but no longer counts. Recording the weighed collection of a pickup (#15) also marks its accepted stop as collected.
- **#9:** residents can report missed pickups linked to their own scheduled bookings whose date is on or before today (future, cancelled, unpaid, paused, or already completed bookings cannot be reported, and a booking cannot have duplicate active/resolved complaints). Managers and administrators review complaints: they can offer a replacement pickup date (1–30 days ahead) and time window, resolve directly with a note, or reject with a reason. Accepting an offered slot automatically creates a confirmed replacement `PickupBooking` and marks the complaint resolved.
- **#19:** each resident has an `EcoPointsWallet` separating **pending** points (awaiting handover/centre confirmation) from **officially issued** points. Only officially issued points can be spent or deducted; pending points cannot be spent. Residents can dispute non-reversed entries in their own wallet. Administrators review and resolve or reject disputes, issue pending entries, reverse entries, or apply manual adjustments—every adjustment and administrative action creates an immutable `AuditLog` record. The points of a weighed handover (#15) go into the wallet, pending or issued like the handover. A correction (#11) changes them too, but never takes back more than the resident still has. Handovers recorded before this link only get a wallet entry when their pending points are issued.
- **#16:** the shop shows active rewards of active sponsors that are covered by a currently valid commitment. Residents pay with **issued** points only. The points and one unit of stock are taken together, with the resident and the reward locked, so **neither can become negative** even when two people redeem the last unit at once. Each redemption gets a unique, random, one-time collection code. Only the sponsor of that reward can verify it: first the page shows what the code is for, then *Mark as handed over* uses it up. If the price or balance changed after the page was opened, nothing is redeemed (this also stops double clicks). An administrator can undo an uncollected redemption by reversing its points entry: points and stock go back and the code stops working. A reward that was redeemed can only be paused, not deleted.
- **#17:** administrators create challenges with a start date, an end date and 1–20 activities. Residents start or join a team based in a service zone; they are in one team at a time, and a team has at most 30 members. Any member can enter the team in a challenge until it ends. While it runs, members tick the activities they did; an activity counts once per person, for the team they were in, even if they change teams later. **The leaderboard ranks teams by completed activities, then by the number of members taking part, never by weight.** A challenge with teams can only be cancelled, a completed activity cannot be removed, and a zone with teams cannot be deleted.
- **#17 team chat:** only members can read or write it. It works like the marketplace chat (WebSocket `/challenges/teams/<id>/chat/ws`, form as a fallback, 1000 characters, plain text), and every member has their own unread count. Someone who leaves the team receives nothing more, even with the page still open.
- **#18:** residents are notified about pickup and drop-off reminders, booking changes, eco-points, available rewards and challenges. `services/notification_events.py` watches what is saved and adds the notification to the same transaction, so other features do not have to call it; to notify about something new, add a rule there. After the commit it goes live over the WebSocket `/notifications/ws` to every page the resident has open. Reminders are sent once, the day before (or on the day itself when booked late); the app checks every 10 minutes while it runs. Like the chats, live delivery needs the app to run as one process.
- **#11:** collectors weigh each material separately and mark its sorting quality on the form of #15 (`/history/record`); a pickup can be weighed only once. Each handover then *awaits review* by the resident, who **confirms** it (final) or **disputes** it with a reason. The collector of that handover or a manager answers a dispute with an explanation and, if needed, corrects weights and quality, removes a material or adds one; the handover then goes back to the resident. A resident cannot confirm values that were corrected after the page was opened. Corrected materials get new points and accepted weights, so #13 and #15 show the corrected figures. Points of a disputed handover cannot be issued. Every answer stays in the handover log, with old and new values. Handovers recorded before this feature also await review.
- **#12:** a collector groups collected materials into a batch for one active centre; only materials that centre accepts, that are in no other batch and whose handover is not disputed can go in. An open batch can be changed or deleted; transferring it fixes its contents. **Centre staff** of that centre (or a manager) weigh the whole batch once and accept or reject every portion, which is final. **A measured weight that differs from the recorded weight must be explained**, a rejected or reduced portion needs a reason, and the accepted total cannot exceed the measured weight. The decisions become the accepted weights in #13 and #15 and can no longer be set by hand there; eco-points do not change. A pending collection stays pending until all its materials are inspected. The inspection keeps the recorded weights it saw; if a handover is corrected later (#11), the centre's decision stands, capped at the corrected weight, and a material already sent cannot be removed.
- **#15:** residents only see their own household's collection history, weights, quality inspection results, earned points, material breakdown, and monthly progress (opening another household's history returns 403). Collectors, managers, and administrators can record weighed collections with per-item quality inspection results; non-recyclable or contaminated items earn 0 points, partially contaminated items earn 50%, and properly sorted recyclable items earn `round(weight_kg × points_per_kg)`. **Only managers and administrators can issue points**: the points of what a collector records stay pending until one of them does.
- **#13:** managers and administrators view Chart.js analytics comparing collected vs. accepted waste (kg), incorrect sorting frequency, and participation across service zones, along with automated area-based insights. Every KPI, area row, and material total links directly to `/analytics/records` listing the exact underlying handover records whose weights sum to that dashboard figure.

## First-time setup (each team member)

1. Install Python 3.12 and MySQL 8.4.
2. In this folder:
   ```bash
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   copy .env.example .env
   ```
3. Open `.env` and set `DB_PASSWORD` and a random `SECRET_KEY`. You can generate the key with `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
   For the AI waste scanner, also set `GEMINI_API_KEY` (free key from https://aistudio.google.com/apikey). Without it the rest of the app works and the scanner page explains what is missing.
4. Create the MySQL database and app user. The script asks for the MySQL **root** password (hidden):
   ```bash
   python -m scripts.setup_mysql
   ```
   Wait for "Check passed".
5. Create the tables, then add sample data and demo accounts:
   ```bash
   alembic upgrade head
   python -m scripts.seed_demo --demo-users
   ```
   Or make your own admin account with `python -m scripts.create_user`.
6. Run the app:
   ```bash
   uvicorn app.main:app --reload
   ```
   Open http://127.0.0.1:8000. The page http://127.0.0.1:8000/health shows whether MySQL is reachable.

### Demo accounts (from `seed_demo --demo-users`)

Password for all of them: `Demo@12345`. They are for local demos only; never create them on a real server.

| Role | Email |
|---|---|
| Administrator | admin@ecowaste.test |
| Manager | manager@ecowaste.test |
| Resident | resident@ecowaste.test |
| Collector | collector@ecowaste.test, collector2@ecowaste.test |
| Centre staff | centre@ecowaste.test |
| Sponsor | sponsor@ecowaste.test |
| Recycler | recycler@ecowaste.test |
| Resident (business, has sample marketplace listings) | shop@ecowaste.test |

### Online payments (sandbox only)

No real money is ever moved. With no gateway keys in `.env`, EcoWaste uses a built-in **test gateway**: the payment button opens a pretend checkout where you can pay, fail or cancel. To try the real sandboxes, register free merchant sandbox accounts and fill in `.env`:
- SSLCommerz: `SSLCOMMERZ_STORE_ID`, `SSLCOMMERZ_STORE_PASSWORD`
- bKash (tokenized checkout): `BKASH_USERNAME`, `BKASH_PASSWORD`, `BKASH_APP_KEY`, `BKASH_APP_SECRET`

The gateways send the user back to `/payments/return/...`. If you open the app through a tunnel or another address, set `PUBLIC_BASE_URL` to that address.

### Daily job

Unpaid plans are paused whenever a plan page or the dashboard opens. To also do it once a day (e.g. Windows Task Scheduler or cron), run the command below. It also sends the reminders of #18, in case the app is not running all day.
```bash
python -m scripts.check_subscriptions
```

## Tests

```bash
python -m pytest
```
The tests create a fresh SQLite database for each test, so they never touch MySQL. They cover login/logout and registration, access rules per role, the business rules of all 20 features (including pickup slot capacity and cut-offs, drop-off check-in, closing collection rounds, handover disputes and corrections, batch inspections, the full marketplace deal, live chat over WebSocket, missed-pickup complaints, eco-points wallet/disputes/audit log, reward redemption and one-time codes, challenge leaderboards and live team chat, live notifications and reminders, household collection history, and analytics tracing), and that the Alembic migrations create exactly the tables in the models. The payment gateways are replaced by fake servers, so the tests run offline and never contact bKash or SSLCommerz.

## Adding a feature (the usual loop)

1. Write the model in `app/models/<name>.py`, then import it in `app/models/__init__.py`.
2. Run `alembic revision --autogenerate -m "add <name>"`, check the generated file, then run `alembic upgrade head`.
3. Put the business rules in `app/services/<name>_service.py`.
4. Write the URLs in `app/routers/<name>.py` and register the router in `app/main.py`.
5. Add the pages in `app/templates/<name>/` and extend `base.html`. Add the feature to `app/features.py` so it shows in the navbar and dashboard.
6. Add tests in `tests/test_<name>.py`.

Commit the migration file together with the model change, so teammates only need to run `alembic upgrade head`.

## Accounts and roles

`User` is abstract. Each role is a subclass with its own table (joined-table inheritance), matching the class diagram: Resident, Collector, CentreStaff, Recycler, Sponsor, Manager, Administrator.
- **Public Register page:** Resident, Recycler, Sponsor.
- **Staff accounts:** created with `python -m scripts.create_user`. Administrators can also register collectors (`/zones`) and sponsors (`/sponsors`) from the website.
