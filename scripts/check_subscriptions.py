"""#1 Pickup plans: pause subscriptions that are unpaid after their grace period.

The app also does this whenever a plan page or dashboard is opened; run this once a day as well
(e.g. with Windows Task Scheduler or cron) so it happens even when nobody opens the site:

    python -m scripts.check_subscriptions
"""
import sys

from app.database import SessionLocal
from app.services import plan_service


def main() -> int:
    with SessionLocal() as db:
        paused = plan_service.sync_all(db)
    print(f"Checked subscriptions: {paused} paused for non-payment; upcoming plan pickups are scheduled.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
