"""CONTROLLER: home page, dashboard, health check."""
from datetime import date

from fastapi import APIRouter, Request
from sqlalchemy import func, select, text

from app.dependencies import DbSession, LoggedInUser
from app.models import (
    AppointmentStatus,
    BatchStatus,
    CollectionCentre,
    CollectionRecord,
    ComplaintStatus,
    DisputeStatus,
    ListingStatus,
    MarketplaceListing,
    MissedPickupComplaint,
    OfferStatus,
    PointsDispute,
    PurchaseOffer,
    Subscription,
    SubscriptionStatus,
    Collector,
    HandoverStatus,
    RedemptionStatus,
    MaterialCategory,
    Reward,
    Role,
    ServiceZone,
    SpecialItemRequest,
    Sponsor,
)
from app.services import (
    analytics_service, batch_service, chat_service, dropoff_service, handover_service, history_service, pickup_service,
    plan_service, points_service, redemption_service, round_service, special_item_service,
    team_service,
)
from app.services.auth_service import FIELD_LABELS, PROFILE_FIELDS
from app.templating import render

router = APIRouter(tags=["Pages"])


@router.get("/")
def home(request: Request):
    return render(request, "home.html")


def _count(db, model, *where) -> int:
    return db.scalar(select(func.count()).select_from(model).where(*where)) or 0


def _stats(db, user) -> list[dict]:
    """Small numbers shown at the top of the dashboard, different for each role."""
    role = Role(user.role)
    if role in (Role.MANAGER, Role.ADMINISTRATOR):
        stats = [
            {"label": "Materials", "value": _count(db, MaterialCategory), "url": "/materials"},
            {"label": "Active centres", "value": _count(db, CollectionCentre, CollectionCentre.is_active.is_(True)),
             "url": "/centres"},
            {"label": "Service zones", "value": _count(db, ServiceZone), "url": "/zones"},
            {"label": "Collectors", "value": _count(db, Collector), "url": "/zones#collectors"},
            {"label": "Pending special requests",
             "value": _count(db, SpecialItemRequest, SpecialItemRequest.status == "pending"),
             "url": "/special-items?status=pending"},
            {"label": "Pending complaints",
             "value": _count(db, MissedPickupComplaint, MissedPickupComplaint.status == ComplaintStatus.PENDING),
             "url": "/complaints?status=pending"},
        ]
        dash, _ = analytics_service.build_dashboard(db)
        stats.append({"label": "Total waste collected", "value": f"{dash.total_collected_kg:g} kg",
                      "url": "/analytics"})
        stats.append({"label": "Disputed handovers",
                      "value": handover_service.count_by_status(db, user)[HandoverStatus.DISPUTED],
                      "url": "/handovers?status=disputed"})
        stats.append({"label": "Batches in transit",
                      "value": batch_service.count_by_status(db, user)[BatchStatus.IN_TRANSIT],
                      "url": "/batches?status=in_transit"})
        stats.append({"label": "Paused (unpaid) plans",
                      "value": _count(db, Subscription, Subscription.status == SubscriptionStatus.PAUSED),
                      "url": "/plans?status=paused"})
        if role == Role.ADMINISTRATOR:
            stats.append({"label": "Sponsors", "value": _count(db, Sponsor), "url": "/sponsors"})
            stats.append({"label": "Pending points disputes",
                          "value": _count(db, PointsDispute, PointsDispute.status == DisputeStatus.PENDING),
                          "url": "/wallet/disputes?status=pending"})
            stats.append({"label": "Open marketplace listings",
                          "value": _count(db, MarketplaceListing, MarketplaceListing.status == ListingStatus.OPEN),
                          "url": "/marketplace?status=open"})
        return stats
    if role == Role.RESIDENT:
        counts = special_item_service.count_by_status(db, resident=user)
        plan_service.sync_resident(db, user)
        subscription = plan_service.current_subscription(db, user)
        wallet = points_service.get_or_create_wallet(db, user)
        history = history_service.get_history(db, user)
        return [
            {"label": "Pickup plan", "value": subscription.status.capitalize() if subscription else "Not yet",
             "url": "/plans"},
            {"label": "Booked pickup slots", "value": len(pickup_service.upcoming_bookings(db, user)),
             "url": "/pickups/my"},
            {"label": "Booked drop-offs",
             "value": sum(dropoff_service.is_upcoming(a) for a in dropoff_service.my_appointments(db, user)),
             "url": "/dropoffs/my"},
            {"label": "Eco-points (issued)", "value": wallet.issued_balance, "url": "/wallet"},
            {"label": "Rewards to collect",
             "value": redemption_service.count_by_status(db, user)[RedemptionStatus.READY], "url": "/rewards/my"},
            {"label": "Handovers to review",
             "value": handover_service.count_by_status(db, user)[HandoverStatus.AWAITING_REVIEW],
             "url": "/handovers?status=awaiting_review"},
            {"label": "Total recycled", "value": f"{history.total_collected_kg:g} kg", "url": "/history"},
            {"label": "Pending requests", "value": counts["pending"], "url": "/special-items?status=pending"},
            {"label": "Approved requests", "value": counts["approved"], "url": "/special-items?status=approved"},
            {"label": "Open complaints",
             "value": _count(db, MissedPickupComplaint, MissedPickupComplaint.resident_id == user.id,
                             MissedPickupComplaint.status.in_([ComplaintStatus.PENDING, ComplaintStatus.SLOT_OFFERED])),
             "url": "/complaints"},
            {"label": "Open listings", "value": _count(db, MarketplaceListing, MarketplaceListing.seller_id == user.id,
                                                        MarketplaceListing.status == ListingStatus.OPEN),
             "url": "/marketplace"},
            {"label": "Unread chat messages", "value": chat_service.unread_count(db, user), "url": "/marketplace"},
            {"label": "Unread team messages", "value": team_service.unread_count(db, user), "url": "/challenges"},
            {"label": "Materials in guide", "value": _count(db, MaterialCategory), "url": "/materials"},
        ]
    if role == Role.RECYCLER:
        return [
            {"label": "Open listings to buy",
             "value": _count(db, MarketplaceListing, MarketplaceListing.status == ListingStatus.OPEN),
             "url": "/marketplace"},
            {"label": "Your pending offers", "value": _count(db, PurchaseOffer, PurchaseOffer.recycler_id == user.id,
                                                             PurchaseOffer.status == OfferStatus.PENDING),
             "url": "/marketplace"},
            {"label": "Deals in progress", "value": _count(
                db, PurchaseOffer, PurchaseOffer.recycler_id == user.id, PurchaseOffer.status == OfferStatus.ACCEPTED,
                PurchaseOffer.listing.has(MarketplaceListing.status == ListingStatus.RESERVED)),
             "url": "/marketplace"},
            {"label": "Unread chat messages", "value": chat_service.unread_count(db, user), "url": "/marketplace"},
        ]
    if role == Role.SPONSOR:
        return [
            {"label": "Your rewards", "value": _count(db, Reward, Reward.sponsor_id == user.id),
             "url": f"/sponsors/{user.id}"},
            {"label": "Units in stock",
             "value": db.scalar(select(func.coalesce(func.sum(Reward.stock_quantity), 0))
                                .where(Reward.sponsor_id == user.id)),
             "url": f"/sponsors/{user.id}"},
            {"label": "Rewards to hand over",
             "value": redemption_service.count_by_status(db, user)[RedemptionStatus.READY],
             "url": "/rewards?status=ready"},
        ]
    if role == Role.CENTRE_STAFF:
        centres = dropoff_service.managed_centres(db, user)
        appointments = dropoff_service.appointments_on(db, date.today(), [c.id for c in centres])
        return [
            {"label": "Your centre", "value": centres[0].name if centres else "Not assigned", "url": None},
            {"label": "Drop-offs waiting today", "value": sum(a.status == AppointmentStatus.BOOKED for a in appointments),
             "url": "/dropoffs"},
            {"label": "Checked in today", "value": sum(a.status == AppointmentStatus.CHECKED_IN for a in appointments),
             "url": "/dropoffs"},
            {"label": "Batches to inspect", "value": batch_service.count_by_status(db, user)[BatchStatus.IN_TRANSIT],
             "url": "/batches?status=in_transit"},
        ]
    if role == Role.COLLECTOR:
        rounds = round_service.rounds_of(db, user)
        return [
            {"label": "Stops to accept", "value": sum(r.waiting_count for r in rounds), "url": "/rounds"},
            {"label": "Stops left today", "value": sum(len(r.live_stops) - r.done_count for r in rounds
                                                       if r.round_date == date.today()), "url": "/rounds"},
            {"label": "Your service zones", "value": len(user.zones), "url": None},
            {"label": "Collections recorded",
             "value": _count(db, CollectionRecord, CollectionRecord.collector_id == user.id),
             "url": "/history"},
            {"label": "Disputed handovers",
             "value": handover_service.count_by_status(db, user)[HandoverStatus.DISPUTED],
             "url": "/handovers?status=disputed"},
            {"label": "Materials to batch", "value": len(batch_service.waiting_items(db, user)), "url": "/batches/new"},
        ]
    return []


@router.get("/dashboard")
def dashboard(request: Request, db: DbSession, user: LoggedInUser):
    profile = [
        (FIELD_LABELS[f], getattr(user, f)) for f in PROFILE_FIELDS[Role(user.role)]
    ]
    return render(request, "dashboard.html", {"profile": profile, "stats": _stats(db, user)})


@router.get("/health")
def health(db: DbSession):
    """Open http://127.0.0.1:8000/health to check the app can reach MySQL."""
    try:
        db.execute(text("SELECT 1"))
        return {"app": "ok", "database": "ok"}
    except Exception as e:  # noqa: BLE001 - report any DB problem
        return {"app": "ok", "database": "error", "detail": type(e).__name__ + ": " + str(e).splitlines()[0]}
