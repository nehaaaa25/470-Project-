"""Online payments and receipts, shared by #1 Pickup Plans and #2 Marketplace (owner: Neha)

MVC files:
    Model      -> app/models/payment.py               Payment {abstract} + 3 kinds, Receipt
    Service    -> app/services/payment_service.py     payment rules; payment_gateways.py talks to the sandboxes
    Controller -> this file                           URLs under /payments
    View       -> app/templates/payments/             list, status page, test gateway, receipt

Payments are *started* by the feature pages (/plans/pay, /marketplace/offers/{id}/pay).
This file shows them, hosts the built-in test gateway and receives the gateways' return calls.

The gateway return URLs need no login: SSLCommerz posts from its own site, so the browser does not send
our login cookie (SameSite=Lax). They are safe because nothing the browser sends is trusted: the result
is confirmed with the gateway server-to-server, then the browser is redirected (303) to a normal page.
"""
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.dependencies import DbSession, LoggedInUser, found
from app.models import PaymentStatus
from app.services import payment_service as svc
from app.services.validation import ServiceError
from app.templating import flash, render, templates

router = APIRouter(prefix="/payments", tags=["#1/#2 Payments"])


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _load(db, payment_id: int, user):
    payment = found(svc.get_payment(db, payment_id), "Payment")
    if not svc.can_view(user, payment):
        raise HTTPException(status_code=403, detail="You can only view your own payments.")
    return payment


@router.get("")
def payments_index(request: Request, db: DbSession, user: LoggedInUser, status: str = ""):
    status = status if status in {s.value for s in PaymentStatus} else ""
    staff = svc.is_staff(user)
    ctx = {"payments": svc.list_payments(db, None if staff else user, status), "staff": staff, "status": status,
           "statuses": list(PaymentStatus)}
    return render(request, "payments/index.html", ctx)


# ---------- Built-in test gateway (used when no sandbox keys are in .env) ----------


def _test_payment(db, tran_id: str, user):
    payment = found(svc.get_by_transaction(db, tran_id), "Payment")
    if payment.payer_id != user.id:
        raise HTTPException(status_code=403, detail="Only the payer can open this payment.")
    return payment


@router.get("/test-gateway/{tran_id}")
def test_gateway_page(request: Request, db: DbSession, user: LoggedInUser, tran_id: str):
    payment = _test_payment(db, tran_id, user)
    try:
        svc.check_test_payable(payment, user)
    except ServiceError as e:
        flash(request, str(e), "info")
        return _go(f"/payments/{payment.id}")
    return render(request, "payments/test_gateway.html", {"payment": payment})


@router.post("/test-gateway/{tran_id}")
def test_gateway_submit(request: Request, db: DbSession, user: LoggedInUser, tran_id: str,
                        outcome: Annotated[str, Form()] = "pay"):
    payment = _test_payment(db, tran_id, user)
    try:
        svc.finish_test_payment(db, payment, user, outcome)
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/payments/{payment.id}")


# ---------- Return calls from the real sandboxes ----------


@router.api_route("/return/sslcommerz/{outcome}", methods=["GET", "POST"], include_in_schema=False)
async def sslcommerz_return(request: Request, db: DbSession, outcome: str):
    data = dict(request.query_params)
    if request.method == "POST":
        data.update({k: v for k, v in (await request.form()).items() if isinstance(v, str)})
    # The validation call is blocking network I/O, so it runs in a worker thread.
    payment = await run_in_threadpool(svc.handle_sslcommerz_return, db, outcome, data.get("tran_id", ""),
                                      data.get("val_id", ""))
    return _go(f"/payments/{payment.id}" if payment else "/payments")


@router.get("/return/bkash/{outcome}", include_in_schema=False)
def bkash_return(db: DbSession, outcome: str, paymentID: str = "", status: str = ""):  # noqa: N803 (bKash's name)
    payment = svc.handle_bkash_return(db, paymentID, status or outcome)
    return _go(f"/payments/{payment.id}" if payment else "/payments")


# ---------- One payment and its receipt ----------


@router.get("/receipts/{receipt_no}")
def receipt_page(request: Request, db: DbSession, user: LoggedInUser, receipt_no: str, download: bool = False):
    receipt = found(svc.get_receipt(db, receipt_no), "Receipt")
    _load(db, receipt.payment_id, user)
    ctx = {"receipt": receipt, "payment": receipt.payment, "payee_id": svc.payee_id(receipt.payment),
           "download": download}
    if download:
        html = templates.get_template("payments/receipt.html").render({**ctx, "request": request,
                                                                         "current_user": user, "flashes": []})
        return HTMLResponse(html, headers={"Content-Disposition": f'attachment; filename="{receipt.download()}"'})
    return render(request, "payments/receipt.html", ctx)


@router.get("/{payment_id}")
def payment_detail(request: Request, db: DbSession, user: LoggedInUser, payment_id: int):
    payment = _load(db, payment_id, user)
    return render(request, "payments/detail.html", {"payment": payment, "staff": svc.is_staff(user)})
