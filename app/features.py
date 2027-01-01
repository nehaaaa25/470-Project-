"""The features built so far: who owns each one, where it lives and who can open it.

Used by the navbar, home page and dashboard.
`roles` = the account types that can open the feature (None = everyone, even logged-out visitors).
"""
FEATURES = [
    {
        "no": 4, "title": "Waste Sorting Guide & Material Catalogue", "short": "Sorting Guide", "owner": "Neha",
        "url": "/materials", "icon": "recycle", "roles": None,
        "blurb": "Search materials or scan a photo, see which bin they go in and how to prepare them.",
    },
    {
        "no": 10, "title": "Collector & Service Zone Management", "short": "Zones & Collectors", "owner": "Esha",
        "url": "/zones", "icon": "geo-alt", "roles": ("manager", "administrator"),
        "blurb": "Register collectors and assign them to service zones.",
    },
    {
        "no": 14, "title": "Collection Centre Management", "short": "Centres", "owner": "Nowrin",
        "url": "/centres", "icon": "building", "roles": None,
        "blurb": "Find centres, their accepted materials, capacity and opening hours.",
    },
    {
        "no": 20, "title": "Sponsor & Reward Commitment Management", "short": "Sponsors", "owner": "Rifa",
        "url": "/sponsors", "icon": "gift", "roles": ("administrator", "sponsor"),
        "blurb": "Register sponsors and track the rewards they commit to provide.",
    },
    {
        "no": 5, "title": "Special Item Collection Requests", "short": "Special Items", "owner": "Neha",
        "url": "/special-items", "icon": "box-seam", "roles": ("resident", "manager", "administrator"),
        "blurb": "Request help with bulky, electronic or hazardous items.",
    },
    {
        "no": 1, "title": "Waste Pickup Plans & Online Payment", "short": "Pickup Plans", "owner": "Neha",
        "url": "/plans", "icon": "calendar-check", "roles": ("resident", "manager", "administrator"),
        "blurb": "Choose a weekly or twice-weekly plan, pay online (bKash / SSLCommerz sandbox) and book extra pickups.",
    },
    {
        "no": 2, "title": "Recyclables Marketplace", "short": "Marketplace", "owner": "Neha",
        "url": "/marketplace", "icon": "shop", "roles": ("resident", "recycler", "administrator"),
        "blurb": "Sell bulk recyclables to recyclers: offers, live chat, pickup, weighing and online payment.",
    },
    {
        "no": 3, "title": "Nearby Recycling Centre Map", "short": "Centre Map", "owner": "Neha",
        "url": "/map", "icon": "map", "roles": None,
        "blurb": "See centres on a map, filter by the materials they accept and find the nearest one.",
    },
    {
        "no": 6, "title": "Waste Pickup Booking", "short": "Book a Pickup", "owner": "Esha",
        "url": "/pickups", "icon": "truck", "roles": ("resident", "manager", "administrator"),
        "blurb": "Book a collection time slot for your sorted waste, then move or cancel it before the cut-off.",
    },
    {
        "no": 7, "title": "Recycling Centre Drop-off Appointments", "short": "Drop-offs", "owner": "Esha",
        "url": "/dropoffs", "icon": "box-arrow-in-down",
        "roles": ("resident", "centre_staff", "manager", "administrator"),
        "blurb": "Reserve a time to bring waste to a recycling centre; centre staff check residents in on arrival.",
    },
    {
        "no": 8, "title": "Collector Assignment & Collection Rounds", "short": "Rounds", "owner": "Esha",
        "url": "/rounds", "icon": "signpost-split", "roles": ("collector", "manager", "administrator"),
        "blurb": "Assign pickups to collectors, work through the round sheet and record every stop's outcome.",
    },
    {
        "no": 9, "title": "Missed Pickup Complaints", "short": "Complaints", "owner": "Esha",
        "url": "/complaints", "icon": "exclamation-circle", "roles": ("resident", "manager", "administrator"),
        "blurb": "Report a missed pickup, track review status and accept a new pickup time slot.",
    },
    {
        "no": 19, "title": "Eco-Points Wallet & Dispute Management", "short": "Eco-Points", "owner": "Rifa",
        "url": "/wallet", "icon": "wallet2", "roles": ("resident", "administrator"),
        "blurb": "View pending and officially issued eco-points, dispute incorrect entries and track audit records.",
    },
    {
        "no": 16, "title": "Reward Shop & Points Redemption", "short": "Reward Shop", "owner": "Rifa",
        "url": "/rewards", "icon": "bag-heart", "roles": ("resident", "sponsor", "administrator"),
        "blurb": "Redeem eco-points for sponsor rewards with a one-time collection code, verified at handover.",
    },
    {
        "no": 17, "title": "Community Challenges & Team Chat", "short": "Challenges", "owner": "Rifa",
        "url": "/challenges", "icon": "trophy", "roles": ("resident", "administrator"),
        "blurb": "Join a neighbourhood team, complete challenge activities, chat live and climb the leaderboard.",
    },
    {
        "no": 18, "title": "Real-Time Notification System", "short": "Notifications", "owner": "Rifa",
        "url": "/notifications", "icon": "bell", "roles": ("resident",),
        "blurb": "Hear at once about pickups, booking changes, eco-points, rewards and challenges.",
    },
    {
        "no": 11, "title": "Weighed Waste Handover & Quality Inspection", "short": "Handovers", "owner": "Nowrin",
        "url": "/handovers", "icon": "clipboard-check", "roles": ("resident", "collector", "manager", "administrator"),
        "blurb": "Check the weights and sorting quality recorded at pickup, then confirm or dispute them.",
    },
    {
        "no": 12, "title": "Waste Batch Transfer & Centre Acceptance", "short": "Batches", "owner": "Nowrin",
        "url": "/batches", "icon": "boxes", "roles": ("collector", "centre_staff", "manager", "administrator"),
        "blurb": "Group collected waste into batches for a centre, which weighs them and accepts or rejects each portion.",
    },
    {
        "no": 13, "title": "Environmental Impact & Collection Analytics Dashboard", "short": "Analytics", "owner": "Nowrin",
        "url": "/analytics", "icon": "graph-up-arrow", "roles": ("manager", "administrator"),
        "blurb": "Track collected vs accepted waste (kg), sorting quality, area participation and traced handovers.",
    },
    {
        "no": 15, "title": "Household Waste Collection History", "short": "History", "owner": "Nowrin",
        "url": "/history", "icon": "clock-history", "roles": ("resident", "collector", "manager", "administrator"),
        "blurb": "View pickup history, collected material weights, quality inspection results and earned points.",
    },
]


def get_feature(no: int) -> dict:
    return next(f for f in FEATURES if f["no"] == no)


def can_open(feature: dict, user) -> bool:
    return feature["roles"] is None or (user is not None and user.role in feature["roles"])
