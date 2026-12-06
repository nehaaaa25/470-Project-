"""Online payments: real-sandbox code paths (with a fake SSLCommerz / bKash server), receipts, access rules."""
import json
from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import select

from app.config import settings
from app.models import PickupPlan, Role, Subscription, SubscriptionPayment
from app.services import payment_gateways
from tests.conftest import login

TODAY = date.today()


@pytest.fixture
def fake_gateway(monkeypatch):
    """Answers SSLCommerz and bKash sandbox calls. Tests change `replies` to act out different outcomes."""
    calls = []
    replies = {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        url = str(request.url)
        for key, reply in replies.items():
            if key in url:
                return httpx.Response(200, json=reply(request) if callable(reply) else reply)
        return httpx.Response(404, json={"error": "unexpected call " + url})

    monkeypatch.setattr(payment_gateways, "http_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    return calls, replies


@pytest.fixture
def sslcommerz_keys(monkeypatch):
    monkeypatch.setattr(settings, "sslcommerz_store_id", "teststore")
    monkeypatch.setattr(settings, "sslcommerz_store_password", "teststore@ssl")


@pytest.fixture
def bkash_keys(monkeypatch):
    for key, value in (("bkash_username", "u"), ("bkash_password", "p"), ("bkash_app_key", "k"),
                       ("bkash_app_secret", "s")):
        monkeypatch.setattr(settings, key, value)


def _pending_subscription(client, db, as_role, fee="300.00"):
    plan = PickupPlan(name="Weekly", frequency="weekly", pickups_per_week=1, monthly_fee=Decimal(fee))
    db.add(plan)
    db.commit()
    resident = as_role(Role.RESIDENT)
    client.post("/plans/subscribe", data={"plan_id": plan.id, "days": ["mon"]})
    return resident


def test_sslcommerz_success_is_validated_server_to_server(client, db, as_role, fake_gateway, sslcommerz_keys):
    calls, replies = fake_gateway
    _pending_subscription(client, db, as_role)
    replies["gwprocess/v4/api.php"] = {"status": "SUCCESS", "sessionkey": "SK123",
                                       "GatewayPageURL": "https://sandbox.sslcommerz.com/EasyCheckOut/abc"}
    start = client.post("/plans/pay", data={"method": "sslcommerz"}, follow_redirects=False)
    assert start.headers["location"] == "https://sandbox.sslcommerz.com/EasyCheckOut/abc"

    form = {k: v[0] for k, v in parse_qs(calls[0].content.decode()).items()}
    payment = db.scalar(select(SubscriptionPayment))
    assert calls[0].url == "https://sandbox.sslcommerz.com/gwprocess/v4/api.php"
    assert (form["store_id"], form["total_amount"], form["currency"], form["tran_id"]) == (
        "teststore", "300.00", "BDT", payment.transaction_id)
    assert form["success_url"] == "http://testserver/payments/return/sslcommerz/success"
    assert form["shipping_method"] == "NO" and form["product_profile"] == "non-physical-goods"
    assert payment.gateway_session == "SK123" and payment.status == "pending"

    # A browser post without a val_id (or a made-up one) is never believed.
    client.post("/payments/return/sslcommerz/success", data={"tran_id": payment.transaction_id, "status": "VALID"})
    db.expire_all()
    assert payment.status == "failed" and db.scalar(select(Subscription)).status == "pending"

    replies["validationserverAPI.php"] = lambda req: {
        "status": "VALID", "tran_id": payment.transaction_id, "amount": "300.00", "currency": "BDT",
        "currency_type": "BDT", "currency_amount": "300.00", "bank_tran_id": "BANK-777",
    }
    r = client.post("/payments/return/sslcommerz/success", data={"tran_id": payment.transaction_id, "val_id": "VAL-1"})
    assert r.url.path == f"/payments/{payment.id}" and "Payment successful" in r.text
    validation = calls[-1]
    assert validation.url.params["val_id"] == "VAL-1" and validation.url.params["store_id"] == "teststore"
    db.expire_all()
    assert (payment.status, payment.gateway_ref) == ("paid", "BANK-777")
    assert db.scalar(select(Subscription)).status == "active"

    # The same success arriving again (e.g. IPN + browser) changes nothing.
    client.post("/payments/return/sslcommerz/success", data={"tran_id": payment.transaction_id, "val_id": "VAL-1"})
    db.expire_all()
    from app.models.plan import add_months
    assert db.scalar(select(Subscription)).next_due_date == add_months(TODAY)  # advanced once, not twice
    assert len(db.scalars(select(SubscriptionPayment)).all()) == 1


def test_sslcommerz_rejects_wrong_amount_or_transaction(client, db, as_role, fake_gateway, sslcommerz_keys):
    _, replies = fake_gateway
    _pending_subscription(client, db, as_role)
    replies["gwprocess/v4/api.php"] = {"status": "SUCCESS", "sessionkey": "S", "GatewayPageURL": "https://sandbox.sslcommerz.com/x"}
    client.post("/plans/pay", data={"method": "sslcommerz"}, follow_redirects=False)
    payment = db.scalar(select(SubscriptionPayment))

    replies["validationserverAPI.php"] = {"status": "VALID", "tran_id": payment.transaction_id, "amount": "10.00",
                                          "currency_type": "BDT", "currency_amount": "10.00"}
    r = client.post("/payments/return/sslcommerz/success", data={"tran_id": payment.transaction_id, "val_id": "V"})
    assert "No money was taken" in r.text
    db.expire_all()
    assert payment.status == "failed"

    client.post("/plans/pay", data={"method": "sslcommerz"}, follow_redirects=False)
    second = db.scalars(select(SubscriptionPayment).order_by(SubscriptionPayment.id.desc())).first()
    replies["validationserverAPI.php"] = {"status": "VALID", "tran_id": "SOMEONE-ELSE", "amount": "300.00",
                                          "currency_type": "BDT", "currency_amount": "300.00"}
    client.post("/payments/return/sslcommerz/success", data={"tran_id": second.transaction_id, "val_id": "V"})
    db.expire_all()
    assert second.status == "failed" and db.scalar(select(Subscription)).status == "pending"


def test_sslcommerz_cancel_and_session_error(client, db, as_role, fake_gateway, sslcommerz_keys):
    _, replies = fake_gateway
    _pending_subscription(client, db, as_role)
    replies["gwprocess/v4/api.php"] = {"status": "FAILED", "failedreason": "Store Credential Error"}
    r = client.post("/plans/pay", data={"method": "sslcommerz"})
    assert "Store Credential Error" in r.text
    assert db.scalar(select(SubscriptionPayment)).status == "failed"

    replies["gwprocess/v4/api.php"] = {"status": "SUCCESS", "sessionkey": "S", "GatewayPageURL": "https://sandbox.sslcommerz.com/x"}
    client.post("/plans/pay", data={"method": "sslcommerz"}, follow_redirects=False)
    payment = db.scalars(select(SubscriptionPayment).order_by(SubscriptionPayment.id.desc())).first()
    client.post("/payments/return/sslcommerz/cancel", data={"tran_id": payment.transaction_id})
    db.expire_all()
    assert payment.status == "cancelled"
    # The built-in test gateway cannot be used for a method that has real sandbox keys
    r = client.post(f"/payments/test-gateway/{payment.transaction_id}", data={"outcome": "pay"})
    assert "real sandbox gateway" in r.text
    db.expire_all()
    assert payment.status == "cancelled"


def test_bkash_create_execute_and_token_cache(client, db, as_role, fake_gateway, bkash_keys):
    calls, replies = fake_gateway
    _pending_subscription(client, db, as_role)
    replies["auth/grant-token"] = {"statusCode": "0000", "id_token": "TOKEN-1", "expires_in": "3600"}
    replies["payment/create"] = {"paymentId": "PAY-1", "bkashURL": "https://sandbox.payment.bkash.com/?paymentId=PAY-1",
                                 "transactionStatus": "Initiated"}
    start = client.post("/plans/pay", data={"method": "bkash"}, follow_redirects=False)
    assert start.headers["location"] == "https://sandbox.payment.bkash.com/?paymentId=PAY-1"
    grant, create = calls[0], calls[1]
    assert grant.headers["username"] == "u" and json.loads(grant.content) == {"app_key": "k", "app_secret": "s"}
    body = json.loads(create.content)
    payment = db.scalar(select(SubscriptionPayment))
    assert (body["amount"], body["currency"], body["intent"], body["merchantInvoiceNumber"]) == (
        "300.00", "BDT", "sale", payment.transaction_id)
    assert body["callbackURL"] == "http://testserver/payments/return/bkash/success"
    assert create.headers["authorization"] == "TOKEN-1" and create.headers["x-app-key"] == "k"

    # bKash sends the browser back; we only believe it after Execute Payment says Completed.
    replies["payment/execute"] = {"paymentId": "PAY-1", "trxId": "TRX9", "transactionStatus": "Completed",
                                  "amount": "300", "currency": "BDT", "merchantInvoiceNumber": payment.transaction_id}
    r = client.get("/payments/return/bkash/success", params={"paymentID": "PAY-1", "status": "success"})
    assert "Payment successful" in r.text
    db.expire_all()
    assert (payment.status, payment.gateway_ref) == ("paid", "TRX9")
    assert sum("grant-token" in str(c.url) for c in calls) == 1


def test_bkash_failure_paths(client, db, as_role, fake_gateway, bkash_keys):
    calls, replies = fake_gateway
    _pending_subscription(client, db, as_role)
    replies["auth/grant-token"] = {"id_token": "T", "expires_in": "3600"}
    replies["payment/create"] = {"paymentID": "PAY-2", "bkashURL": "https://sandbox.payment.bkash.com/x"}
    client.post("/plans/pay", data={"method": "bkash"}, follow_redirects=False)
    payment = db.scalar(select(SubscriptionPayment))

    client.get("/payments/return/bkash/success", params={"paymentID": "PAY-2", "status": "cancel"})
    db.expire_all()
    assert payment.status == "cancelled"

    # "success" in the URL, but Execute and Query both say it is not completed -> not paid
    client.post("/plans/pay", data={"method": "bkash"}, follow_redirects=False)
    second = db.scalars(select(SubscriptionPayment).order_by(SubscriptionPayment.id.desc())).first()
    second.gateway_session = "PAY-3"
    db.commit()
    replies["payment/execute"] = {"internalCode": "x", "externalCode": "2056", "errorMessageEn": "Invalid Payment State"}
    replies["query/payment"] = {"paymentId": "PAY-3", "transactionStatus": "Initiated"}
    client.get("/payments/return/bkash/success", params={"paymentID": "PAY-3", "status": "success"})
    db.expire_all()
    assert second.status == "failed" and db.scalar(select(Subscription)).status == "pending"
    assert any("query/payment" in str(c.url) for c in calls)


def test_receipts_and_payment_lists_are_private(client, db, make_user, as_role):
    resident = _pending_subscription(client, db, as_role)
    start = client.post("/plans/pay", data={"method": "bkash"}, follow_redirects=False)
    client.post(start.headers["location"], data={"outcome": "pay"})
    payment = db.scalar(select(SubscriptionPayment))
    receipt_url = f"/payments/receipts/{payment.receipt.receipt_no}"

    download = client.get(receipt_url, params={"download": 1})
    assert download.headers["content-disposition"] == f'attachment; filename="{payment.receipt.receipt_no}.html"'
    assert "Print / save as PDF" not in download.text and payment.transaction_id in download.text
    assert "Monthly fee: Weekly" in client.get("/payments").text

    as_role(Role.RESIDENT)
    assert client.get(receipt_url).status_code == 403
    assert client.get(f"/payments/{payment.id}").status_code == 403
    assert "Monthly fee" not in client.get("/payments").text

    as_role(Role.MANAGER)
    assert client.get(receipt_url).status_code == 200
    assert resident.name in client.get("/payments?status=paid").text
    assert resident.name not in client.get("/payments?status=failed").text

    client.post("/logout")
    assert client.get("/payments", follow_redirects=False).status_code == 303  # login needed


def test_unknown_gateway_returns_are_harmless(client, db, as_role):
    _pending_subscription(client, db, as_role)
    assert client.post("/payments/return/sslcommerz/success", data={"tran_id": "NOPE", "val_id": "X"}).url.path == "/payments"
    assert client.get("/payments/return/bkash/success", params={"paymentID": "", "status": "success"}).url.path == "/payments"
    # A test-gateway payment cannot be finished through the real-gateway return URLs
    start = client.post("/plans/pay", data={"method": "sslcommerz"}, follow_redirects=False)
    tran_id = start.headers["location"].rsplit("/", 1)[1]
    client.post("/payments/return/sslcommerz/success", data={"tran_id": tran_id, "val_id": "X"})
    payment = db.scalar(select(SubscriptionPayment))
    assert payment.status == "pending"
