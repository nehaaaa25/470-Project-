"""#1 Pickup plans: pause subscriptions that are unpaid after their grace period. #18: send the reminders that are due.

The app also does this whenever a plan page or dashboard is opened; run this once a day as well
(e.g. with Windows Task Scheduler or cron) so it happens even when nobody opens the site:

    python -m scripts.check_subscriptions
"""
import sys

from app.database import SessionLocal
from app.services import notification_events  # noqa: F401 (switches the notifications on)
from app.services import notification_service, plan_service


def main() -> int:
    with SessionLocal() as db:
        paused = plan_service.sync_all(db)
        reminders = notification_service.send_due(db)
    print(f"Checked subscriptions: {paused} paused for non-payment; upcoming plan pickups are scheduled.")
    print(f"Sent {reminders} reminders.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
