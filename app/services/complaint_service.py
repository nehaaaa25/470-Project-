"""Business rules for #9 Missed Pickup Complaints (owner: Esha).

Rules:
- Only residents submit complaints, and only against their own pickup bookings
  (attempting to file against someone else's booking raises PermissionError -> 403).
- A booking can be reported missed only if it is scheduled (or marked missed/delayed)
  and its scheduled date is on or before today (future bookings cannot be missed yet).
- A booking cannot have multiple open or already-resolved complaints; cancelled or
  rejected complaints do not block re-filing if needed.
- Managers and administrators review complaints:
    * Offer a new pickup time slot (future date within 30 days + time window);
      the resident can accept it (creating a confirmed replacement PickupBooking)
      or decline it to request a different slot.
    * Or resolve directly with a resolution note, or reject with a reason.
- Only pending complaints can be cancelled by the resident.
"""
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    BookingStatus,
    ComplaintStatus,
    MissedPickupComplaint,
    PickupBooking,
    Resident,
    Role,
    TIME_SLOTS,
    User,
)
from app.services import validation as v
from app.services.validation import ServiceError

REVIEWER_ROLES = (Role.MANAGER, Role.ADMINISTRATOR)
ELIGIBLE_BOOKING_STATUSES = (BookingStatus.SCHEDULED.value, "missed", "delayed")
BLOCKING_COMPLAINT_STATUSES = (
    ComplaintStatus.PENDING.value,
    ComplaintStatus.SLOT_OFFERED.value,
    ComplaintStatus.RESOLVED.value,
)
MAX_OFFER_DAYS = 30


def is_reviewer(user: User) -> bool:
    return user.role in {r.value for r in REVIEWER_ROLES}


def can_view(user: User, complaint: MissedPickupComplaint) -> bool:
    return is_reviewer(user) or complaint.resident_id == user.id


# ---------- Queries ----------


def list_complaints(
    db: Session, *, resident: Resident | None = None, status: str = ""
) -> list[MissedPickupComplaint]:
    stmt = (
        select(MissedPickupComplaint)
        .options(
            selectinload(MissedPickupComplaint.resident),
            selectinload(MissedPickupComplaint.booking),
            selectinload(MissedPickupComplaint.reviewed_by),
            selectinload(MissedPickupComplaint.replacement_booking),
        )
        .order_by(MissedPickupComplaint.submitted_at.desc(), MissedPickupComplaint.id.desc())
    )
    if resident is not None:
        stmt = stmt.where(MissedPickupComplaint.resident_id == resident.id)
    if status:
        stmt = stmt.where(MissedPickupComplaint.status == status)
    return list(db.scalars(stmt))


def count_by_status(db: Session, resident: Resident | None = None) -> dict[str, int]:
    stmt = select(MissedPickupComplaint.status, func.count()).group_by(MissedPickupComplaint.status)
    if resident is not None:
        stmt = stmt.where(MissedPickupComplaint.resident_id == resident.id)
    counts = {s.value: 0 for s in ComplaintStatus}
    counts.update({status: n for status, n in db.execute(stmt)})
    return counts


def get_complaint(db: Session, complaint_id: int) -> MissedPickupComplaint | None:
    return db.scalar(
        select(MissedPickupComplaint)
        .where(MissedPickupComplaint.id == complaint_id)
        .options(
            selectinload(MissedPickupComplaint.resident),
            selectinload(MissedPickupComplaint.booking),
            selectinload(MissedPickupComplaint.reviewed_by),
            selectinload(MissedPickupComplaint.replacement_booking),
        )
    )


def eligible_bookings(db: Session, resident: Resident, *, today: date | None = None) -> list[PickupBooking]:
    """Past or today's scheduled bookings belonging to this resident with no active/resolved complaint."""
    today = today or date.today()
    blocked_ids = select(MissedPickupComplaint.booking_id).where(
        MissedPickupComplaint.resident_id == resident.id,
        MissedPickupComplaint.status.in_(BLOCKING_COMPLAINT_STATUSES),
    )
    stmt = (
        select(PickupBooking)
        .where(
            PickupBooking.resident_id == resident.id,
            PickupBooking.scheduled_date <= today,
            PickupBooking.status.in_(ELIGIBLE_BOOKING_STATUSES),
            PickupBooking.id.not_in(blocked_ids),
        )
        .order_by(PickupBooking.scheduled_date.desc(), PickupBooking.id.desc())
    )
    return list(db.scalars(stmt))


# ---------- Resident actions ----------


def check_booking_for_complaint(
    db: Session, booking: PickupBooking, resident: Resident, *, today: date | None = None
) -> None:
    today = today or date.today()
    if booking.resident_id != resident.id:
        raise PermissionError("You can only file a complaint for your own pickup booking.")
    if booking.status not in ELIGIBLE_BOOKING_STATUSES:
        raise ServiceError(
            f"This pickup booking is {booking.status.replace('_', ' ')} and cannot be reported as missed."
        )
    if booking.scheduled_date > today:
        raise ServiceError("You can only report a missed pickup on or after its scheduled date.")
    existing = db.scalar(
        select(MissedPickupComplaint).where(
            MissedPickupComplaint.booking_id == booking.id,
            MissedPickupComplaint.status.in_(BLOCKING_COMPLAINT_STATUSES),
        )
    )
    if existing is not None:
        raise ServiceError(f"Complaint #{existing.id} has already been submitted for this pickup booking.")


def submit_complaint(
    db: Session,
    resident: Resident,
    *,
    booking_id: str | int,
    description: str,
    today: date | None = None,
) -> MissedPickupComplaint:
    bid = v.integer(booking_id, "Pickup booking")
    booking = db.get(PickupBooking, bid)
    if booking is None:
        raise ServiceError("Please choose a valid pickup booking.")
    check_booking_for_complaint(db, booking, resident, today=today)

    clean_description = v.text(description, "Description", max_len=2000)
    complaint = MissedPickupComplaint(
        resident_id=resident.id,
        booking_id=booking.id,
        description=clean_description,
        status=ComplaintStatus.PENDING.value,
    )
    db.add(complaint)
    db.commit()
    return complaint


def accept_offered_slot(
    db: Session, complaint: MissedPickupComplaint, resident: Resident, *, today: date | None = None
) -> PickupBooking:
    today = today or date.today()
    if complaint.resident_id != resident.id:
        raise PermissionError("You can only respond to your own complaints.")
    if not complaint.has_offered_slot or complaint.offered_date is None or not complaint.offered_time_slot:
        raise ServiceError("There is no offered pickup slot waiting for your confirmation.")
    if complaint.offered_date < today:
        raise ServiceError("The offered date has already passed. Please request a different slot.")

    replacement = PickupBooking(
        resident_id=complaint.resident_id,
        subscription_id=None,
        pickup_type=complaint.booking.pickup_type,
        scheduled_date=complaint.offered_date,
        address=complaint.booking.address,
        notes=(
            f"Replacement pickup ({complaint.offered_time_slot}) "
            f"for missed pickup #{complaint.booking_id} (Complaint #{complaint.id})"
        )[:255],
        status=BookingStatus.SCHEDULED.value,
    )
    db.add(replacement)
    db.flush()
    complaint.accept_offered_slot(replacement)
    db.commit()
    return replacement


def decline_offered_slot(
    db: Session, complaint: MissedPickupComplaint, resident: Resident, *, note: str = ""
) -> None:
    if complaint.resident_id != resident.id:
        raise PermissionError("You can only respond to your own complaints.")
    if not complaint.has_offered_slot:
        raise ServiceError("There is no offered pickup slot to decline.")
    clean_note = v.text(note, "Reason", required=False, max_len=500)
    complaint.decline_offered_slot(clean_note)
    db.commit()


def cancel(db: Session, complaint: MissedPickupComplaint, user: User) -> None:
    if complaint.resident_id != user.id:
        raise PermissionError("You can only cancel your own complaints.")
    if not complaint.is_pending:
        raise ServiceError("Only pending complaints can be cancelled.")
    complaint.cancel()
    db.commit()


# ---------- Management review actions ----------


def _check_reviewable(complaint: MissedPickupComplaint, reviewer: User) -> None:
    if not is_reviewer(reviewer):
        raise PermissionError("Only managers and administrators can review complaints.")
    if not complaint.is_open:
        raise ServiceError(f"This complaint is already {complaint.status.replace('_', ' ')}.")


def offer_new_slot(
    db: Session,
    complaint: MissedPickupComplaint,
    reviewer: User,
    *,
    offered_date: str,
    time_slot: str,
    note: str = "",
    today: date | None = None,
) -> None:
    _check_reviewable(complaint, reviewer)
    today = today or date.today()
    slot_day = v.date_value(offered_date, "New pickup date")
    if slot_day <= today:
        raise ServiceError("Replacement pickup date must be at least one day ahead.")
    if slot_day > today + timedelta(days=MAX_OFFER_DAYS):
        raise ServiceError(f"Replacement pickup date must be within {MAX_OFFER_DAYS} days.")
    slot_window = v.choice(time_slot, "Time slot", [code for code, _ in TIME_SLOTS])
    clean_note = v.text(note, "Note for the resident", required=False, max_len=2000)
    complaint.offer_new_slot(slot_day, slot_window, clean_note, reviewer)
    db.commit()


def resolve(db: Session, complaint: MissedPickupComplaint, reviewer: User, *, note: str) -> None:
    _check_reviewable(complaint, reviewer)
    clean_note = v.text(note, "Resolution note", max_len=2000)
    complaint.resolve(clean_note, reviewer)
    db.commit()


def reject(db: Session, complaint: MissedPickupComplaint, reviewer: User, *, note: str) -> None:
    _check_reviewable(complaint, reviewer)
    clean_note = v.text(note, "Reason for rejection", max_len=2000)
    complaint.reject(clean_note, reviewer)
    db.commit()
