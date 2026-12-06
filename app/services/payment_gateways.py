"""Sandbox payment gateways for #1 (pickup plans) and #2 (marketplace).

Three gateways share one small interface:

    TestGateway        built into EcoWaste. Used for a method whose sandbox keys are not in .env,
                       and by the automated tests. Shows a checkout page with Pay / Fail / Cancel.
    SSLCommerzGateway  https://developer.sslcommerz.com/doc/v4/  (sandbox.sslcommerz.com only)
    BkashGateway       bKash Tokenized Checkout, sandbox only (tokenized.sandbox.bka.sh/v2)

Only SANDBOX addresses are written here, so this code can never move real money.
The services never trust what the browser says about a payment: every success is checked with a
server-to-server call to the gateway (SSLCommerz validation API / bKash Execute + Query Payment).
"""
import logging
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import httpx

from app.config import settings
from app.models import Payment, PaymentMethod
from app.services.validation import ServiceError

log = logging.getLogger(__name__)

SSLCOMMERZ_SESSION_URL = "https://sandbox.sslcommerz.com/gwprocess/v4/api.php"
SSLCOMMERZ_VALIDATION_URL = "https://sandbox.sslcommerz.com/validator/api/validationserverAPI.php"
BKASH_BASE_URL = "https://tokenized.sandbox.bka.sh/v2/tokenized-checkout"
TIMEOUT_SECONDS = 30


@dataclass
class Checkout:
    redirect_url: str  # send the payer's browser here
    session: str | None = None  # gateway's id for this checkout (SSLCommerz sessionkey / bKash paymentId)


@dataclass
class Verification:
    ok: bool
    gateway_ref: str | None = None  # bank_tran_id / trxId
    message: str = ""


@dataclass
class ReturnUrls:
    """Where the gateway sends the payer back to (built from the site address by payment_service)."""
    success: str
    fail: str
    cancel: str


def http_client() -> httpx.Client:
    """Tests replace this with a client that answers from a fake gateway."""
    return httpx.Client(timeout=TIMEOUT_SECONDS)


def _same_amount(value, payment: Payment) -> bool:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01")) == Decimal(payment.amount).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        return False


def _amount_text(payment: Payment) -> str:
    return f"{Decimal(payment.amount):.2f}"


class TestGateway:
    """EcoWaste's own pretend gateway: a page where the payer chooses Pay, Fail or Cancel."""

    is_test = True

    def __init__(self, method: PaymentMethod):
        self.method = method

    def start(self, payment: Payment, urls: ReturnUrls, base_url: str) -> Checkout:
        return Checkout(f"{base_url}/payments/test-gateway/{payment.transaction_id}")


class SSLCommerzGateway:
    is_test = False
    method = PaymentMethod.SSLCOMMERZ

    def start(self, payment: Payment, urls: ReturnUrls, base_url: str) -> Checkout:
        payer = payment.payer
        form = {
            "store_id": settings.sslcommerz_store_id,
            "store_passwd": settings.sslcommerz_store_password,
            "total_amount": _amount_text(payment),
            "currency": "BDT",
            "tran_id": payment.transaction_id,
            "success_url": urls.success,
            "fail_url": urls.fail,
            "cancel_url": urls.cancel,
            "cus_name": payer.name[:50],
            "cus_email": payer.email[:50],
            "cus_add1": (getattr(payer, "address", None) or "Dhaka")[:50],
            "cus_city": "Dhaka",
            "cus_postcode": "1000",
            "cus_country": "Bangladesh",
            "cus_phone": (payer.phone or "01700000000")[:20],
            "shipping_method": "NO",
            "num_of_item": "1",
            "product_name": payment.description[:255],
            "product_category": "Waste management",
            "product_profile": "non-physical-goods",
        }
        try:
            with http_client() as client:
                data = client.post(SSLCOMMERZ_SESSION_URL, data=form).json()
        except (httpx.HTTPError, ValueError):
            log.exception("SSLCommerz session request failed")
            raise ServiceError("Could not reach the SSLCommerz sandbox. Please try again.") from None
        if data.get("status") != "SUCCESS" or not data.get("GatewayPageURL"):
            log.warning("SSLCommerz refused the session: %s", data.get("failedreason"))
            raise ServiceError(f"SSLCommerz could not start the payment: {data.get('failedreason') or 'unknown error'}.")
        return Checkout(data["GatewayPageURL"], data.get("sessionkey"))

    def validate(self, payment: Payment, val_id: str) -> Verification:
        """Ask SSLCommerz (server to server) whether val_id is a real, successful payment of this amount."""
        params = {"val_id": val_id, "store_id": settings.sslcommerz_store_id,
                  "store_passwd": settings.sslcommerz_store_password, "v": "1", "format": "json"}
        try:
            with http_client() as client:
                data = client.get(SSLCOMMERZ_VALIDATION_URL, params=params).json()
        except (httpx.HTTPError, ValueError):
            log.exception("SSLCommerz validation request failed")
            return Verification(False, message="Could not reach SSLCommerz to confirm the payment.")
        if data.get("status") not in ("VALID", "VALIDATED"):
            return Verification(False, message="SSLCommerz did not confirm this payment.")
        if data.get("tran_id") != payment.transaction_id:
            return Verification(False, message="The confirmation belongs to a different transaction.")
        if data.get("currency_type", "BDT") != "BDT" or not _same_amount(data.get("currency_amount", data.get("amount")), payment):
            return Verification(False, message="The paid amount does not match.")
        return Verification(True, data.get("bank_tran_id") or val_id)


class BkashGateway:
    is_test = False
    method = PaymentMethod.BKASH
    _token: dict = {}  # shared id_token cache: bKash allows only a few Grant Token calls per hour

    def _id_token(self, client: httpx.Client) -> str:
        if self._token.get("expires", 0) > time.time() + 60:
            return self._token["id_token"]
        response = client.post(
            f"{BKASH_BASE_URL}/auth/grant-token",
            headers={"username": settings.bkash_username, "password": settings.bkash_password,
                     "Content-Type": "application/json", "Accept": "application/json"},
            json={"app_key": settings.bkash_app_key, "app_secret": settings.bkash_app_secret},
        ).json()
        if not response.get("id_token"):
            log.warning("bKash grant token failed: %s", response.get("statusMessage"))
            raise ServiceError("bKash sandbox rejected the app credentials. Check the BKASH_* values in .env.")
        BkashGateway._token = {"id_token": response["id_token"],
                               "expires": time.time() + int(response.get("expires_in") or 3600)}
        return response["id_token"]

    def _headers(self, client: httpx.Client) -> dict:
        return {"Authorization": self._id_token(client), "X-App-Key": settings.bkash_app_key,
                "Content-Type": "application/json", "Accept": "application/json"}

    def start(self, payment: Payment, urls: ReturnUrls, base_url: str) -> Checkout:
        body = {
            "payerReference": str(payment.payer_id),
            "callbackURL": urls.success,  # bKash adds ?paymentID=...&status=success|failure|cancel
            "amount": _amount_text(payment),
            "currency": "BDT",
            "intent": "sale",
            "merchantInvoiceNumber": payment.transaction_id,
        }
        try:
            with http_client() as client:
                data = client.post(f"{BKASH_BASE_URL}/payment/create", headers=self._headers(client), json=body).json()
        except (httpx.HTTPError, ValueError):
            log.exception("bKash create payment failed")
            raise ServiceError("Could not reach the bKash sandbox. Please try again.") from None
        payment_id = data.get("paymentId") or data.get("paymentID")
        url = data.get("bkashURL") or data.get("bKashURL")
        if not payment_id or not url:
            raise ServiceError(f"bKash could not start the payment: {data.get('errorMessageEn') or data.get('statusMessage') or 'unknown error'}.")
        return Checkout(url, payment_id)

    def execute(self, payment: Payment) -> Verification:
        """After the success callback: Execute Payment, and if that gives no clear answer, Query Payment."""
        try:
            with http_client() as client:
                headers = self._headers(client)
                body = {"paymentId": payment.gateway_session, "paymentID": payment.gateway_session}
                try:
                    data = client.post(f"{BKASH_BASE_URL}/payment/execute", headers=headers, json=body).json()
                except (httpx.HTTPError, ValueError):
                    data = {}
                if data.get("transactionStatus") != "Completed":
                    data = client.post(f"{BKASH_BASE_URL}/query/payment", headers=headers, json=body).json()
        except (httpx.HTTPError, ValueError):
            log.exception("bKash execute/query failed")
            return Verification(False, message="Could not reach bKash to confirm the payment.")
        except ServiceError as e:
            return Verification(False, message=str(e))
        if data.get("transactionStatus") != "Completed":
            return Verification(False, message=data.get("errorMessageEn") or "bKash did not complete this payment.")
        invoice = data.get("merchantInvoiceNumber") or data.get("merchantInvoice")
        if invoice and invoice != payment.transaction_id:
            return Verification(False, message="The confirmation belongs to a different transaction.")
        if not _same_amount(data.get("amount"), payment):
            return Verification(False, message="The paid amount does not match.")
        return Verification(True, data.get("trxId") or data.get("trxID"))


def uses_test_gateway(method: str) -> bool:
    if method == PaymentMethod.SSLCOMMERZ:
        return not (settings.sslcommerz_store_id and settings.sslcommerz_store_password)
    return not all((settings.bkash_username, settings.bkash_password, settings.bkash_app_key, settings.bkash_app_secret))


def gateway_for(method: str):
    method = PaymentMethod(method)
    if uses_test_gateway(method):
        return TestGateway(method)
    return SSLCommerzGateway() if method == PaymentMethod.SSLCOMMERZ else BkashGateway()
