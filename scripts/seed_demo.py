"""Fill the database with sample data for the features, so the pages are not empty in a demo.

Run from the project folder (with .venv active), after `alembic upgrade head`:
    python -m scripts.seed_demo                 # sample bins, materials, zones, centres, services, plans
    python -m scripts.seed_demo --demo-users    # ...plus one demo account per role (see DEMO_USERS)

Safe to run again: anything that already exists (same name / email) is skipped.
"""
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import (
    AcceptanceStatus,
    AuditLog,
    BinType,
    BookingStatus,
    CentreStaff,
    CollectionCentre,
    CollectionRecord,
    HandoverEvent,
    ComplaintStatus,
    Collector,
    DisputeStatus,
    CollectionRound,
    CollectionStop,
    DropOffSlot,
    Challenge,
    ChallengeActivity,
    ChallengeParticipation,
    EcoPointsWallet,
    MarketplaceListing,
    MaterialCategory,
    MissedPickupComplaint,
    PickupBooking,
    PickupPlan,
    PickupSlot,
    PickupType,
    PointsDispute,
    PointsEntry,
    PointsEntryStatus,
    PointsEntryType,
    PointsIssueStatus,
    PreparationInstruction,
    QualityStatus,
    Resident,
    Reward,
    RewardCommitment,
    Role,
    ServiceZone,
    SpecialistService,
    Sponsor,
    Team,
    TeamChat,
    User,
)
from app.services.auth_service import register_user

DEMO_PASSWORD = "Demo@12345"
DEMO_USERS = [
    # role, name, email, profile
    (Role.ADMINISTRATOR, "Demo Admin", "admin@ecowaste.test", {"admin_level": "1"}),
    (Role.MANAGER, "Demo Manager", "manager@ecowaste.test", {"employee_code": "MGR-01"}),
    (Role.RESIDENT, "Demo Resident", "resident@ecowaste.test", {"address": "House 12, Road 5, Mohakhali, Dhaka"}),
    (Role.COLLECTOR, "Rahim Uddin", "collector@ecowaste.test", {"vehicle_no": "DHA-KA-11-2233"}),
    (Role.COLLECTOR, "Karim Mia", "collector2@ecowaste.test", {"vehicle_no": "DHA-KA-14-7788"}),
    (Role.CENTRE_STAFF, "Salma Akter", "centre@ecowaste.test", {"designation": "Front desk"}),
    (Role.SPONSOR, "Nadia Rahman", "sponsor@ecowaste.test", {"organization_name": "GreenLeaf Superstore",
                                                              "contact_person": "Nadia Rahman"}),
    (Role.RECYCLER, "Sohel Rana", "recycler@ecowaste.test", {"company_name": "Dhaka Paper & Plastic Recyclers",
                                                              "trade_license_no": "TL-2026-0420"}),
    (Role.RESIDENT, "Corner Shop Banani", "shop@ecowaste.test", {"address": "Shop 4, Road 11, Banani, Dhaka",
                                                                 "resident_type": "business"}),
]

BINS = [
    ("Blue bin", "#1e6fd9", "Clean, dry paper and cardboard"),
    ("Yellow bin", "#f2c200", "Plastic bottles, containers and metal cans"),
    ("Green bin", "#2e7d4f", "Food scraps and garden waste (organic)"),
    ("Grey bin", "#6c757d", "Residual waste that cannot be recycled"),
    ("Red box", "#c62828", "Special handling: e-waste, batteries, hazardous items. Never mix with other bins"),
]

# name, bin, recyclable, points/kg, examples, description, steps
MATERIALS = [
    ("Paper & Cardboard", "Blue bin", True, 5, "newspaper, cereal boxes, egg cartons, office paper",
     "Dry paper and cardboard can be recycled into new paper products.",
     ["Remove plastic wrap and tape", "Flatten boxes to save space", "Keep it dry. Wet or greasy paper goes in the grey bin"]),
    ("Plastic Bottles (PET)", "Yellow bin", True, 8, "water bottles, soft drink bottles, cooking oil bottles",
     "Clear PET bottles are the most valuable household plastic.",
     ["Empty the bottle completely", "Rinse with a little water", "Crush the bottle and put the cap back on"]),
    ("Metal Cans", "Yellow bin", True, 10, "drink cans, food tins, aerosol cans (empty)",
     "Aluminium and steel cans can be recycled again and again.",
     ["Empty and rinse", "Do not crush aerosol cans", "Put lids inside the can"]),
    ("Glass Bottles & Jars", "Yellow bin", True, 3, "sauce jars, juice bottles",
     "Glass is fully recyclable. Broken window glass and mirrors are not accepted.",
     ["Rinse out food", "Remove metal lids (they go with metal cans)", "Do not break the glass"]),
    ("Food & Garden Waste", "Green bin", True, 2, "vegetable peels, rice, tea leaves, leaves, flowers",
     "Organic waste is composted. Keep plastic bags out of it.",
     ["Drain liquids", "Remove stickers and plastic bags", "Wrap in newspaper if wet"]),
    ("Soiled & Mixed Waste", "Grey bin", False, 0, "used tissues, diapers, chip packets, greasy pizza boxes",
     "Items that cannot be recycled. Keep this bin as small as possible.",
     ["Bag it securely"]),
    ("Electronic Waste", "Red box", True, 15, "old phones, chargers, laptops, cables",
     "E-waste contains valuable metals and toxic parts. Request a special collection for big items.",
     ["Delete your personal data", "Remove batteries if you can do it safely", "Keep cables bundled together"]),
    ("Batteries", "Red box", False, 0, "AA/AAA batteries, power banks, phone batteries",
     "Batteries can leak or catch fire. Never put them in a normal bin.",
     ["Tape over the terminals", "Store in a dry box until drop-off"]),
]

BIODEGRADABLE = {"Paper & Cardboard", "Food & Garden Waste"}

ZONES = [
    ("Mohakhali", "Mohakhali DOHS, Wireless Gate, TB Gate area"),
    ("Gulshan-1", "Gulshan Circle-1, Roads 1-30"),
    ("Banani", "Banani Blocks A-H, Kamal Ataturk Avenue"),
]

# name, address, hours, capacity, lat, lng, phone, materials
CENTRES = [
    ("Mohakhali Recycling Hub", "Plot 7, Mohakhali C/A, Dhaka", "Sat-Thu 9:00-17:00", 2500, 23.7781, 90.4057,
     "01700-000001", ["Paper & Cardboard", "Plastic Bottles (PET)", "Metal Cans", "Glass Bottles & Jars"]),
    ("Gulshan Green Point", "Road 32, Gulshan-1, Dhaka", "Daily 8:00-20:00", 800, 23.7806, 90.4167,
     "01700-000002", ["Paper & Cardboard", "Plastic Bottles (PET)", "Food & Garden Waste"]),
    ("Dhaka E-Waste Centre", "Tejgaon Industrial Area, Dhaka", "Sun-Thu 10:00-16:00", 400, 23.7639, 90.3973,
     "01700-000003", ["Electronic Waste", "Batteries", "Metal Cans"]),
]

# #1 pickup plans: name, frequency, monthly fee (taka), description
PLANS = [
    ("Weekly Basic", "weekly", "300.00", "One pickup a week on the day you choose. Good for small households."),
    ("Twice Weekly", "twice_weekly", "550.00", "Two pickups a week. For larger families and small shops."),
]

# #6 pickup time slots opened in every zone for the next week: start, end, capacity (cut-off: 12 hours before)
SLOT_WINDOWS = [(time(8), time(11), 10), (time(14), time(17), 6)]
SLOT_DAYS = 7

# #7 drop-off time slots opened at every centre for the same days: start, end, capacity
DROPOFF_WINDOWS = [(time(10), time(12), 8), (time(13), time(15), 5)]

# #20, #16 rewards of the demo sponsor: name, description, points cost, stock
DEMO_REWARDS = [
    ("Reusable jute shopping bag", "Handmade jute bag from a local cooperative.", 150, 50),
    ("Bamboo toothbrush", "Collect it at the customer desk, every day from 10:00 to 20:00.", 60, 30),
]

# #17 a challenge that runs now: title, description, activities
DEMO_CHALLENGE = ("Plastic-Free Week", "One week without single-use plastic, together with your neighbours.",
                  ["Shop with a reusable bag", "Carry your own water bottle", "Say no to plastic cutlery",
                   "Sort and rinse all plastic at home", "Get a neighbour to join"])

# #2 marketplace sample listings by the demo shop: title, material, kg, asking price per kg, description
LISTINGS = [
    ("40 kg of flattened cardboard boxes", "Paper & Cardboard", 40, "12.00",
     "Delivery boxes from the shop, flattened and kept dry. Bundled with string."),
    ("15 kg of PET bottles", "Plastic Bottles (PET)", 15, "25.00", "Rinsed water and soft drink bottles, caps on."),
]

# name, type, phone, email, notes
SERVICES = [
    ("BulkAway Movers", "bulky", "01800-111111", "hello@bulkaway.test", "Furniture and large appliance removal"),
    ("E-Cycle Bangladesh", "electronic", "01800-222222", "pickup@ecycle.test", "Certified e-waste recycler"),
    ("SafeHaz Disposal", "hazardous", "01800-333333", None, "Licensed hazardous waste handler"),
]


def _by_name(db: Session, model, name: str):
    return db.scalar(select(model).where(model.name == name))


def seed_reference_data(db: Session) -> None:
    for name, colour, desc in BINS:
        if not _by_name(db, BinType, name):
            db.add(BinType(name=name, colour=colour, description=desc))
    db.flush()

    for name, bin_name, recyclable, points, examples, desc, steps in MATERIALS:
        if not _by_name(db, MaterialCategory, name):
            category = MaterialCategory(
                name=name, is_recyclable=recyclable, is_biodegradable=name in BIODEGRADABLE,
                points_per_kg=points, examples=examples, description=desc,
                bin_type=_by_name(db, BinType, bin_name),
            )
            category.instructions = [PreparationInstruction(step_no=i, instruction=s) for i, s in enumerate(steps, 1)]
            db.add(category)
    db.flush()

    for name, area in ZONES:
        if not _by_name(db, ServiceZone, name):
            db.add(ServiceZone(name=name, area_description=area))

    for name, address, hours, cap, lat, lng, phone, materials in CENTRES:
        if not _by_name(db, CollectionCentre, name):
            db.add(CollectionCentre(
                name=name, address=address, opening_hours=hours, processing_capacity_kg=cap, latitude=lat,
                longitude=lng, phone=phone, materials=[_by_name(db, MaterialCategory, m) for m in materials],
            ))

    for name, stype, phone, email, notes in SERVICES:
        if not _by_name(db, SpecialistService, name):
            db.add(SpecialistService(name=name, service_type=stype, contact_phone=phone, email=email, notes=notes))

    for name, frequency, fee, desc in PLANS:
        if not _by_name(db, PickupPlan, name):
            db.add(PickupPlan(name=name, frequency=frequency, pickups_per_week=2 if frequency == "twice_weekly" else 1,
                              monthly_fee=Decimal(fee), description=desc))
    db.flush()

    # Zones without upcoming time slots get a week of them, so running this again later refreshes the demo.
    for name, _ in ZONES:
        zone = _by_name(db, ServiceZone, name)
        if db.scalar(select(PickupSlot).where(PickupSlot.zone_id == zone.id, PickupSlot.slot_date > date.today())
                     .limit(1)) is None:
            for offset in range(2, SLOT_DAYS + 2):
                day = date.today() + timedelta(days=offset)
                for start, end, capacity in SLOT_WINDOWS:
                    db.add(PickupSlot(zone_id=zone.id, slot_date=day, start_time=start, end_time=end, capacity=capacity,
                                      cutoff_at=datetime.combine(day, start) - timedelta(hours=12)))

    for centre_row in CENTRES:
        centre = _by_name(db, CollectionCentre, centre_row[0])
        if db.scalar(select(DropOffSlot).where(DropOffSlot.centre_id == centre.id, DropOffSlot.slot_date > date.today())
                     .limit(1)) is None:
            for offset in range(1, SLOT_DAYS + 1):
                for start, end, capacity in DROPOFF_WINDOWS:
                    db.add(DropOffSlot(centre_id=centre.id, slot_date=date.today() + timedelta(days=offset),
                                       start_time=start, end_time=end, capacity=capacity))
    db.commit()


def seed_demo_users(db: Session) -> None:
    for role, name, email, profile in DEMO_USERS:
        if db.scalar(select(User).where(User.email == email)) is None:
            register_user(db, role=role, name=name, email=email, password=DEMO_PASSWORD, profile=profile)
            print(f"  created {role.label:<14} {email}")

    # Give the demo collectors zones, and the demo sponsor a reward with a commitment.
    zones = {z.name: z for z in db.scalars(select(ServiceZone))}
    for email, zone_names in (("collector@ecowaste.test", ["Mohakhali", "Banani"]),
                              ("collector2@ecowaste.test", ["Gulshan-1"])):
        collector = db.scalar(select(Collector).where(Collector.email == email))
        if collector and not collector.zones:
            collector.zones = [zones[n] for n in zone_names if n in zones]

    centre_staff = db.scalar(select(CentreStaff).where(CentreStaff.email == "centre@ecowaste.test"))
    if centre_staff and centre_staff.centre_id is None:
        centre_staff.centre = _by_name(db, CollectionCentre, "Mohakhali Recycling Hub")

    sponsor = db.scalar(select(Sponsor).where(Sponsor.email == "sponsor@ecowaste.test"))
    for name, description, cost, stock in DEMO_REWARDS:
        if sponsor and name not in {r.name for r in sponsor.rewards}:
            reward = Reward(name=name, description=description, points_cost=cost, stock_quantity=stock)
            reward.commitments = [RewardCommitment(quantity=stock, valid_from=date.today(),
                                                   valid_until=date.today() + timedelta(days=90),
                                                   note="Quarterly sponsorship")]
            sponsor.rewards.append(reward)

    # The demo shop has bulk recyclables for sale, so the demo recycler has something to buy.
    shop = db.scalar(select(Resident).where(Resident.email == "shop@ecowaste.test"))
    if shop and db.scalar(select(MarketplaceListing).where(MarketplaceListing.seller_id == shop.id)) is None:
        for title, material, kg, price, desc in LISTINGS:
            category = _by_name(db, MaterialCategory, material)
            if category:
                db.add(MarketplaceListing(seller_id=shop.id, category=category, title=title, quantity_kg=kg,
                                          asking_price=Decimal(price), description=desc, pickup_address=shop.address))

    # Give the demo resident sample past bookings and one pending missed-pickup complaint (#9).
    demo_resident = db.scalar(select(Resident).where(Resident.email == "resident@ecowaste.test"))
    if demo_resident and db.scalar(select(PickupBooking).where(PickupBooking.resident_id == demo_resident.id)) is None:
        older_booking = PickupBooking(
            resident_id=demo_resident.id, pickup_type=PickupType.REGULAR.value,
            scheduled_date=date.today() - timedelta(days=5), address=demo_resident.address,
            notes="Weekly household pickup", status=BookingStatus.SCHEDULED.value,
        )
        recent_booking = PickupBooking(
            resident_id=demo_resident.id, pickup_type=PickupType.REGULAR.value,
            scheduled_date=date.today() - timedelta(days=2), address=demo_resident.address,
            notes="Weekly household pickup", status=BookingStatus.SCHEDULED.value,
        )
        db.add_all([older_booking, recent_booking])
        db.flush()
        db.add(MissedPickupComplaint(
            resident_id=demo_resident.id, booking_id=older_booking.id,
            description="Sorted bins were placed at the main gate before 8:00 AM, but no truck arrived.",
            status=ComplaintStatus.PENDING.value,
        ))

    # Today's round for the demo collector (#8): two stops to accept, and one pickup the manager can still assign.
    demo_collector = db.scalar(select(Collector).where(Collector.email == "collector@ecowaste.test"))
    demo_manager = db.scalar(select(User).where(User.email == "manager@ecowaste.test"))
    if demo_resident and shop and demo_collector and db.scalar(select(CollectionRound)) is None:
        todays = [PickupBooking(resident_id=person.id, pickup_type=kind.value, scheduled_date=date.today(),
                                address=person.address, notes=notes, status=BookingStatus.SCHEDULED.value)
                  for person, kind, notes in ((demo_resident, PickupType.REGULAR, "Weekly household pickup"),
                                              (shop, PickupType.EXTRA, "6 flattened cardboard boxes"),
                                              (shop, PickupType.EXTRA, "2 sacks of plastic bottles"))]
        db.add_all(todays)
        db.add(CollectionRound(collector=demo_collector, created_by=demo_manager, round_date=date.today(), stops=[
            CollectionStop(booking=b, sequence_no=n) for n, b in enumerate(todays[:2], 1)]))

    # Give the demo resident a seeded Eco-Points wallet with issued, pending, disputed, and audited entries (#19).
    demo_admin = db.scalar(select(User).where(User.email == "admin@ecowaste.test"))
    if demo_resident and db.scalar(select(EcoPointsWallet).where(EcoPointsWallet.resident_id == demo_resident.id)) is None:
        wallet = EcoPointsWallet(resident_id=demo_resident.id)
        e1 = wallet.credit(
            80, entry_type=PointsEntryType.EARNED, status=PointsEntryStatus.ISSUED,
            description="10 kg Plastic Bottles (PET) · Verified handover", reference="HANDOVER-101",
        )
        e2 = wallet.credit(
            25, entry_type=PointsEntryType.EARNED, status=PointsEntryStatus.ISSUED,
            description="5 kg Metal Cans · Recorded as 2.5 kg", reference="HANDOVER-102",
        )
        wallet.credit(
            40, entry_type=PointsEntryType.EARNED, status=PointsEntryStatus.PENDING,
            description="8 kg Paper & Cardboard · Awaiting centre acceptance", reference="HANDOVER-103",
        )
        db.add(wallet)
        db.flush()
        db.add(PointsDispute(
            resident_id=demo_resident.id, entry_id=e2.id, expected_points=50,
            reason="We weighed 5 kg of Metal Cans (10 pts/kg = 50 pts), but only 25 pts were credited.",
            status=DisputeStatus.PENDING.value,
        ))
        if demo_admin is not None:
            db.add(AuditLog.record(
                actor=demo_admin, action="entry_issued", wallet=wallet, entry=e1, points_delta=80,
                details="Officially issued entry #1 (+80 pts) after centre acceptance of HANDOVER-101.",
            ))

    # Give the demo resident sample collection history records with weights, quality inspections, and points (#15, #13).
    mohakhali_hub = _by_name(db, CollectionCentre, "Mohakhali Recycling Hub")
    gulshan_point = _by_name(db, CollectionCentre, "Gulshan Green Point")
    pet = _by_name(db, MaterialCategory, "Plastic Bottles (PET)")
    paper = _by_name(db, MaterialCategory, "Paper & Cardboard")
    cans = _by_name(db, MaterialCategory, "Metal Cans")
    food = _by_name(db, MaterialCategory, "Food & Garden Waste")
    collector = db.scalar(select(Collector).where(Collector.email == "collector@ecowaste.test"))
    collector2 = db.scalar(select(Collector).where(Collector.email == "collector2@ecowaste.test"))

    if demo_resident and db.scalar(select(CollectionRecord).where(CollectionRecord.resident_id == demo_resident.id)) is None:
        if pet and paper and cans and food:
            r1 = CollectionRecord(
                resident_id=demo_resident.id, collector=collector, zone=zones.get("Mohakhali"),
                centre=mohakhali_hub,
                collected_at=datetime.combine(date.today() - timedelta(days=35), datetime.min.time().replace(hour=9)),
                quality_note="Clean and well sorted.", acceptance_status=AcceptanceStatus.ACCEPTED.value,
                points_status=PointsIssueStatus.ISSUED.value,
            )
            r1.add_item(pet, 4.5, quality_status=QualityStatus.PROPERLY_SORTED.value)
            r1.add_item(paper, 6.0, quality_status=QualityStatus.PROPERLY_SORTED.value)
            r1.refresh_overall_quality()
            r1.refresh_acceptance_status()

            r2 = CollectionRecord(
                resident_id=demo_resident.id, collector=collector, zone=zones.get("Mohakhali"),
                centre=mohakhali_hub,
                collected_at=datetime.combine(date.today() - timedelta(days=14), datetime.min.time().replace(hour=10)),
                quality_note="Cans were clean; some cardboard was damp.",
                acceptance_status=AcceptanceStatus.PARTIALLY_ACCEPTED.value,
                points_status=PointsIssueStatus.ISSUED.value,
            )
            r2.add_item(cans, 3.0, quality_status=QualityStatus.PROPERLY_SORTED.value)
            r2.add_item(paper, 2.0, quality_status=QualityStatus.PARTIALLY_CONTAMINATED.value,
                        quality_note="Slightly damp cardboard", accepted_weight_kg=1.0)
            r2.refresh_overall_quality()
            r2.refresh_acceptance_status()

            r3 = CollectionRecord(
                resident_id=demo_resident.id, collector=collector, zone=zones.get("Mohakhali"),
                centre=gulshan_point,
                collected_at=datetime.combine(date.today() - timedelta(days=2), datetime.min.time().replace(hour=9, minute=30)),
                quality_note="Awaiting centre confirmation.", acceptance_status=AcceptanceStatus.PENDING.value,
                points_status=PointsIssueStatus.PENDING.value,
            )
            r3.add_item(pet, 5.0, quality_status=QualityStatus.PROPERLY_SORTED.value)
            r3.add_item(food, 4.0, quality_status=QualityStatus.PROPERLY_SORTED.value)
            r3.refresh_overall_quality()

            # One handover of each kind for the resident's review (#11); r3 still waits for it.
            r1.confirm()
            r1.events.append(HandoverEvent(actor=demo_resident, action="confirmed", created_at=r1.reviewed_at))
            r2.dispute("I gave about 3 kg of cardboard, not 2 kg.")
            r2.events.append(HandoverEvent(actor=demo_resident, action="disputed", note=r2.resident_remark,
                                           created_at=r2.reviewed_at))

            db.add_all([r1, r2, r3])

    if shop and db.scalar(select(CollectionRecord).where(CollectionRecord.resident_id == shop.id)) is None:
        if pet and paper and cans:
            s1 = CollectionRecord(
                resident_id=shop.id, collector=collector2 or collector, zone=zones.get("Banani"),
                centre=mohakhali_hub,
                collected_at=datetime.combine(date.today() - timedelta(days=18), datetime.min.time().replace(hour=11)),
                quality_note="Dry commercial cardboard and bottles.", acceptance_status=AcceptanceStatus.ACCEPTED.value,
                points_status=PointsIssueStatus.ISSUED.value,
            )
            s1.add_item(paper, 18.0, quality_status=QualityStatus.PROPERLY_SORTED.value)
            s1.add_item(pet, 7.0, quality_status=QualityStatus.PROPERLY_SORTED.value)
            s1.refresh_overall_quality()
            s1.refresh_acceptance_status()

            s2 = CollectionRecord(
                resident_id=shop.id, collector=collector2 or collector, zone=zones.get("Banani"),
                centre=mohakhali_hub,
                collected_at=datetime.combine(date.today() - timedelta(days=5), datetime.min.time().replace(hour=14)),
                quality_note="Food residue mixed into plastic batch.",
                acceptance_status=AcceptanceStatus.REJECTED.value,
                points_status=PointsIssueStatus.ISSUED.value,
            )
            s2.add_item(pet, 6.0, quality_status=QualityStatus.CONTAMINATED.value,
                        quality_note="Oil & food contamination", accepted_weight_kg=0.0)
            s2.refresh_overall_quality()
            s2.refresh_acceptance_status()

            db.add_all([s1, s2])

    # A running challenge with two neighbourhood teams (#17).
    title, description, activities = DEMO_CHALLENGE
    if demo_resident and shop and db.scalar(select(Challenge)) is None and db.scalar(select(Team)) is None:
        challenge = Challenge(title=title, description=description, start_date=date.today(),
                              end_date=date.today() + timedelta(days=6), created_by=demo_admin,
                              activities=[ChallengeActivity(title=a) for a in activities])
        for name, zone_name, resident in (("Mohakhali Green Team", "Mohakhali", demo_resident),
                                          ("Banani Recyclers", "Banani", shop)):
            if zone_name in zones:
                team = Team(name=name, zone=zones[zone_name], chat=TeamChat())
                team.add_member(resident)
                challenge.participations.append(ChallengeParticipation(team=team))
        db.add(challenge)
    db.commit()


def main() -> int:
    with SessionLocal() as db:
        seed_reference_data(db)
        print("Sample bins, materials, zones, pickup and drop-off slots, centres and specialist services are in place.")
        if "--demo-users" in sys.argv:
            seed_demo_users(db)
            print(f"Demo accounts ready. Password for all of them: {DEMO_PASSWORD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
