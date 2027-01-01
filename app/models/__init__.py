"""MODEL layer. Import every model here so Alembic can see all tables.

When you add a new model file (e.g. booking.py), add one import line below.
"""
from app.database import Base
from app.models.user import (
    ROLE_MODELS,
    Administrator,
    CentreStaff,
    Collector,
    Manager,
    Recycler,
    Resident,
    Role,
    Sponsor,
    User,
)
from app.models.material import BinType, MaterialCategory, PreparationInstruction          # #4  Neha
from app.models.zone import ServiceZone, collector_zones                                   # #10 Esha
from app.models.centre import CollectionCentre, centre_materials                           # #14 Nowrin
from app.models.reward import Reward, RewardCommitment, RewardStatus                       # #20 Rifa
from app.models.special_item import (                                                      # #5  Neha
    ItemType,
    RequestStatus,
    SpecialistService,
    SpecialItemRequest,
)
from app.models.plan import (                                                              # #1  Neha
    BookingStatus,
    PickupBooking,
    PickupPlan,
    PickupType,
    PlanFrequency,
    Subscription,
    SubscriptionStatus,
)
from app.models.pickup import PickupSlot                                                   # #6  Esha
from app.models.dropoff import AppointmentStatus, DropOffAppointment, DropOffSlot           # #7  Esha
from app.models.round import (                                                             # #8  Esha
    AssignmentStatus,
    CollectionRound,
    CollectionStop,
    RoundStatus,
    StopOutcome,
)
from app.models.marketplace import (                                                       # #2  Neha
    ListingStatus,
    MarketPickupStatus,
    MarketplaceListing,
    MarketplacePickup,
    OfferStatus,
    PurchaseOffer,
)
from app.models.chat import ChatMessage, ChatRoom, NegotiationChat                         # #2  Neha
from app.models.challenge import (                                                         # #17 Rifa
    ActivityCompletion,
    Challenge,
    ChallengeActivity,
    ChallengeParticipation,
    ChallengeStatus,
    Team,
    TeamChat,
    TeamMember,
)
from app.models.notification import Notification, NotificationType                          # #18 Rifa
from app.models.payment import (                                                           # #1, #2 Neha
    MarketplacePayment,
    Payment,
    PaymentMethod,
    PaymentStatus,
    PickupPayment,
    Receipt,
    SubscriptionPayment,
)
from app.models.complaint import (                                                         # #9  Esha
    TIME_SLOT_LABELS,
    TIME_SLOTS,
    ComplaintStatus,
    MissedPickupComplaint,
)
from app.models.wallet import (                                                            # #19 Rifa
    AuditLog,
    DisputeStatus,
    EcoPointsWallet,
    PointsDispute,
    PointsEntry,
    PointsEntryStatus,
    PointsEntryType,
)
from app.models.redemption import Redemption, RedemptionStatus                               # #16 Rifa
from app.models.history import (                                                           # #15 Nowrin
    AcceptanceStatus,
    CollectionHistory,
    CollectionRecord,
    CollectionRecordItem,
    HandoverStatus,
    PointsIssueStatus,
    QualityStatus,
)
from app.models.handover import HandoverEvent                                                # #11 Nowrin
from app.models.batch import BatchInspection, BatchStatus, PortionDecision, WasteBatch       # #12 Nowrin
from app.models.analytics import AnalyticsDashboard                                          # #13 Nowrin

__all__ = [
    "Base", "Role", "ROLE_MODELS", "User", "Resident", "Collector", "CentreStaff",
    "Recycler", "Sponsor", "Manager", "Administrator",
    "BinType", "MaterialCategory", "PreparationInstruction",
    "ServiceZone", "collector_zones",
    "CollectionCentre", "centre_materials",
    "Reward", "RewardCommitment", "RewardStatus",
    "ItemType", "RequestStatus", "SpecialistService", "SpecialItemRequest",
    "BookingStatus", "PickupBooking", "PickupPlan", "PickupType", "PlanFrequency", "Subscription",
    "SubscriptionStatus",
    "PickupSlot",
    "AssignmentStatus", "CollectionRound", "CollectionStop", "RoundStatus", "StopOutcome",
    "AppointmentStatus", "DropOffAppointment", "DropOffSlot",
    "ListingStatus", "MarketPickupStatus", "MarketplaceListing", "MarketplacePickup", "OfferStatus", "PurchaseOffer",
    "ChatMessage", "ChatRoom", "NegotiationChat",
    "ActivityCompletion", "Challenge", "ChallengeActivity", "ChallengeParticipation", "ChallengeStatus",
    "Team", "TeamChat", "TeamMember",
    "Notification", "NotificationType",
    "MarketplacePayment", "Payment", "PaymentMethod", "PaymentStatus", "PickupPayment", "Receipt",
    "SubscriptionPayment",
    "ComplaintStatus", "MissedPickupComplaint", "TIME_SLOTS", "TIME_SLOT_LABELS",
    "AuditLog", "DisputeStatus", "EcoPointsWallet", "PointsDispute", "PointsEntry", "PointsEntryStatus",
    "PointsEntryType",
    "Redemption", "RedemptionStatus",
    "AcceptanceStatus", "CollectionHistory", "CollectionRecord", "CollectionRecordItem", "PointsIssueStatus",
    "QualityStatus",
    "HandoverEvent", "HandoverStatus",
    "BatchInspection", "BatchStatus", "PortionDecision", "WasteBatch",
    "AnalyticsDashboard",
]
