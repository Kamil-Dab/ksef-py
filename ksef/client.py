import asyncio
import logging
import re
from collections.abc import Coroutine
from datetime import datetime, timedelta, timezone
from importlib.metadata import version
from typing import Any, TypeVar

import httpx
from pydantic import TypeAdapter

from ksef.crypto import SymmetricKey, b64, encrypt_with_certificate, sha256_b64
from ksef.exceptions import (
    KsefAuthenticationError,
    KsefError,
    KsefInvoiceRejectedError,
    KsefNetworkError,
    KsefRateLimitError,
    KsefServerError,
    KsefTimeoutError,
    KsefValidationError,
)
from ksef.models import (
    BASE_URLS,
    DateType,
    InvoicePage,
    InvoiceStatus,
    KsefEnvironment,
    PublicKeyCertificate,
    SentInvoice,
    StatusInfo,
    SubjectType,
    TokenInfo,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

FA3_FORM_CODE = {"systemCode": "FA (3)", "schemaVersion": "1-0E", "value": "FA"}
KSEF_NUMBER = re.compile(r"\d{10}-\d{8}-[0-9A-F]{6}-?[0-9A-F]{6}-[0-9A-F]{2}")
REFERENCE_NUMBER = re.compile(r"[0-9A-Za-z-]+")
INVOICE_NOT_YET_AVAILABLE = "21165"
TOKEN_EXPIRY_MARGIN = timedelta(minutes=1)
MAX_RATE_LIMIT_RETRIES = 3
MAX_RATE_LIMIT_WAIT = 60

_certificates = TypeAdapter(list[PublicKeyCertificate])


class KsefClient:
    """
    Async client for KSeF (Poland's National e-Invoice System) API 2.0.

    Example:
        >>> async with KsefClient(nip="5265877635", token="...") as client:
        ...     sent = await client.send_invoice(xml)
        ...     upo = await client.get_upo(sent.session_reference, sent.invoice_reference)
    """

    def __init__(
        self,
        nip: str,
        token: str,
        env: str | KsefEnvironment = KsefEnvironment.TEST,
        *,
        base_url: str | None = None,
        timeout: float = 30,
        poll_interval: float = 1,
        poll_timeout: float = 120,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """
        Args:
            nip: Company NIP number (10 digits, separators allowed)
            token: KSeF token generated in the KSeF taxpayer application
            env: "test", "demo" or "prod"
            base_url: Override the environment's URL, e.g. for the stub server
            timeout: Timeout of a single HTTP request, in seconds
            poll_interval: Delay between status checks, in seconds
            poll_timeout: How long to wait for KSeF to finish processing, in seconds
            transport: Custom httpx transport, e.g. for testing
        """
        self.nip = re.sub(r"[\s-]", "", nip)
        if not re.fullmatch(r"[0-9]{10}", self.nip):
            raise ValueError("NIP must contain exactly 10 digits")
        self.env = KsefEnvironment(env)
        self.base_url = (base_url or BASE_URLS[self.env]).rstrip("/")

        self._ksef_token = token
        self._timeout = timeout
        self._poll_interval = poll_interval
        self._poll_timeout = poll_timeout
        self._transport = transport

        self._http: httpx.AsyncClient | None = None
        self._auth_lock = asyncio.Lock()
        self._access_token: TokenInfo | None = None
        self._refresh_token: TokenInfo | None = None

    async def __aenter__(self) -> "KsefClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the HTTP connection."""
        if self._http:
            await self._http.aclose()
            self._http = None

    async def send_invoice(self, xml: str | bytes) -> SentInvoice:
        """
        Send an FA(3) invoice and wait until KSeF accepts it.

        If anything fails after KSeF received the invoice, the raised error carries
        ``session_reference`` and ``invoice_reference`` in ``details``. Check them with
        ``get_invoice_status`` before sending the invoice again. If the upload itself
        was interrupted, only ``session_reference`` is known.

        Raises:
            KsefInvoiceRejectedError: If KSeF refused the invoice
            KsefTimeoutError: If processing did not finish within ``poll_timeout``
        """
        content = xml.encode("utf-8") if isinstance(xml, str) else xml
        key = SymmetricKey()
        session_reference = await self._open_session(key)
        try:
            invoice_reference = await self._submit(session_reference, key, content)
        except KsefError as e:
            e.details["session_reference"] = session_reference
            await self._close_session_quietly(session_reference)
            raise

        await self._close_session_quietly(session_reference)
        try:
            ksef_number = await self._wait_for_ksef_number(
                session_reference, invoice_reference
            )
        except KsefError as e:
            e.details["session_reference"] = session_reference
            e.details["invoice_reference"] = invoice_reference
            raise
        return SentInvoice(
            ksef_number=ksef_number,
            session_reference=session_reference,
            invoice_reference=invoice_reference,
        )

    async def get_invoice_status(
        self, session_reference: str, invoice_reference: str
    ) -> InvoiceStatus:
        """Get the processing status of a sent invoice."""
        response = await self._authorized(
            "GET", _sent_invoice_path(session_reference, invoice_reference)
        )
        return InvoiceStatus.model_validate_json(response.content)

    async def get_upo(self, session_reference: str, invoice_reference: str) -> bytes:
        """Get the official receipt (UPO) of an accepted invoice, as XML."""
        response = await self._authorized(
            "GET", _sent_invoice_path(session_reference, invoice_reference) + "/upo"
        )
        return response.content

    async def get_invoice(self, ksef_number: str) -> bytes:
        """
        Get the XML of an invoice by its KSeF number.

        KSeF makes a new invoice downloadable shortly after assigning its number, so
        this waits up to ``poll_timeout`` for one that is not available yet.
        """
        if not KSEF_NUMBER.fullmatch(ksef_number):
            raise ValueError(f"Invalid KSeF number: {ksef_number}")
        deadline = self._deadline()
        while True:
            try:
                response = await self._authorized(
                    "GET", f"/invoices/ksef/{ksef_number}"
                )
                return response.content
            except KsefValidationError as e:
                if e.error_code != INVOICE_NOT_YET_AVAILABLE:
                    raise
            await self._sleep_until_next_poll(deadline, "storing the invoice")

    async def query_invoices(
        self,
        date_from: datetime,
        date_to: datetime | None = None,
        *,
        subject_type: SubjectType = SubjectType.SELLER,
        date_type: DateType = DateType.INVOICING,
        page: int = 0,
        page_size: int = 100,
    ) -> InvoicePage:
        """
        Search invoices by date. KSeF allows a range of up to 100 days.

        Args:
            date_from: Start of the range; naive datetimes are read as local time
            date_to: End of the range (default: now)
            subject_type: Your company's role on the invoices
            date_type: Which invoice date the range applies to
            page: Page number, starting from 0
            page_size: Invoices per page (10-250)
        """
        date_range = {
            "dateType": date_type.value,
            "from": date_from.astimezone(timezone.utc).isoformat(),
        }
        if date_to:
            date_range["to"] = date_to.astimezone(timezone.utc).isoformat()
        response = await self._authorized(
            "POST",
            "/invoices/query/metadata",
            params={"pageOffset": page, "pageSize": page_size},
            json={"subjectType": subject_type.value, "dateRange": date_range},
        )
        return InvoicePage.model_validate_json(response.content)

    def send_invoice_sync(self, xml: str | bytes) -> SentInvoice:
        """Synchronous version of send_invoice."""
        return self._run_sync(self.send_invoice(xml))

    def get_upo_sync(self, session_reference: str, invoice_reference: str) -> bytes:
        """Synchronous version of get_upo."""
        return self._run_sync(self.get_upo(session_reference, invoice_reference))

    def get_invoice_sync(self, ksef_number: str) -> bytes:
        """Synchronous version of get_invoice."""
        return self._run_sync(self.get_invoice(ksef_number))

    def _run_sync(self, call: Coroutine[Any, Any, T]) -> T:
        async def run() -> T:
            async with self:
                return await call

        return asyncio.run(run())

    async def _open_session(self, key: SymmetricKey) -> str:
        certificate = await self._public_key("SymmetricKeyEncryption")
        response = await self._authorized(
            "POST",
            "/sessions/online",
            json={
                "formCode": FA3_FORM_CODE,
                "encryption": {
                    "encryptedSymmetricKey": encrypt_with_certificate(
                        key.key, certificate.certificate
                    ),
                    "initializationVector": b64(key.iv),
                    "publicKeyId": certificate.public_key_id,
                },
            },
        )
        return str(response.json()["referenceNumber"])

    async def _submit(
        self, session_reference: str, key: SymmetricKey, content: bytes
    ) -> str:
        encrypted = key.encrypt(content)
        response = await self._authorized(
            "POST",
            f"/sessions/online/{session_reference}/invoices",
            json={
                "invoiceHash": sha256_b64(content),
                "invoiceSize": len(content),
                "encryptedInvoiceHash": sha256_b64(encrypted),
                "encryptedInvoiceSize": len(encrypted),
                "encryptedInvoiceContent": b64(encrypted),
            },
        )
        return str(response.json()["referenceNumber"])

    async def _close_session_quietly(self, session_reference: str) -> None:
        # KSeF closes abandoned sessions itself, so a failure here must not hide
        # the outcome of the invoice.
        try:
            await self._authorized(
                "POST", f"/sessions/online/{session_reference}/close"
            )
        except KsefError as e:
            logger.warning("Could not close session %s: %s", session_reference, e)

    async def _wait_for_ksef_number(
        self, session_reference: str, invoice_reference: str
    ) -> str:
        deadline = self._deadline()
        while True:
            result = await self.get_invoice_status(session_reference, invoice_reference)
            if result.is_accepted and result.ksef_number:
                return result.ksef_number
            if not (result.is_accepted or result.is_processing):
                raise KsefInvoiceRejectedError(
                    _describe(result.status),
                    details=dict(result.status.extensions or {}),
                    error_code=str(result.status.code),
                )
            await self._sleep_until_next_poll(deadline, "invoice processing")

    async def _authorized(
        self, method: str, path: str, **kwargs: Any
    ) -> httpx.Response:
        token = await self._get_access_token()
        return await self._request(method, path, token=token, **kwargs)

    async def _get_access_token(self) -> str:
        async with self._auth_lock:
            if not _is_valid(self._access_token):
                if _is_valid(self._refresh_token):
                    await self._refresh()
                else:
                    await self._authenticate()
            assert self._access_token is not None
            return self._access_token.token

    async def _refresh(self) -> None:
        assert self._refresh_token is not None
        try:
            response = await self._request(
                "POST", "/auth/token/refresh", token=self._refresh_token.token
            )
        except (KsefAuthenticationError, KsefValidationError):
            await self._authenticate()
            return
        self._access_token = TokenInfo.model_validate(response.json()["accessToken"])

    async def _authenticate(self) -> None:
        certificate = await self._public_key("KsefTokenEncryption")
        challenge = (await self._request("POST", "/auth/challenge")).json()
        secret = f"{self._ksef_token}|{challenge['timestampMs']}".encode()
        response = await self._request(
            "POST",
            "/auth/ksef-token",
            json={
                "challenge": challenge["challenge"],
                "contextIdentifier": {"type": "Nip", "value": self.nip},
                "encryptedToken": encrypt_with_certificate(
                    secret, certificate.certificate
                ),
                "publicKeyId": certificate.public_key_id,
            },
        )
        operation = response.json()
        operation_token = operation["authenticationToken"]["token"]
        await self._wait_for_authentication(
            operation["referenceNumber"], operation_token
        )

        tokens = await self._request(
            "POST", "/auth/token/redeem", token=operation_token
        )
        self._access_token = TokenInfo.model_validate(tokens.json()["accessToken"])
        self._refresh_token = TokenInfo.model_validate(tokens.json()["refreshToken"])

    async def _wait_for_authentication(self, reference: str, token: str) -> None:
        deadline = self._deadline()
        while True:
            response = await self._request("GET", f"/auth/{reference}", token=token)
            status = StatusInfo.model_validate(response.json()["status"])
            if status.code == 200:
                return
            if status.code > 200:
                raise KsefAuthenticationError(
                    _describe(status), error_code=str(status.code)
                )
            await self._sleep_until_next_poll(deadline, "authentication")

    async def _public_key(self, usage: str) -> PublicKeyCertificate:
        # Fetched on every use: KSeF may rotate the keys at any time.
        response = await self._request("GET", "/security/public-key-certificates")
        now = datetime.now(timezone.utc)
        candidates = [
            c
            for c in _certificates.validate_json(response.content)
            if usage in c.usage and c.valid_from <= now < c.valid_to
        ]
        if not candidates:
            raise KsefServerError(f"KSeF published no valid certificate for {usage}")
        return max(candidates, key=lambda c: c.valid_from)

    async def _request(
        self, method: str, path: str, *, token: str | None = None, **kwargs: Any
    ) -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
            try:
                response = await self._http_client().request(
                    method, self.base_url + path, headers=headers, **kwargs
                )
            except httpx.TimeoutException as e:
                raise KsefTimeoutError(f"{method} {path} timed out") from e
            except httpx.RequestError as e:
                raise KsefNetworkError(f"{method} {path} failed: {e}") from e

            retry_after = _retry_after(response)
            if (
                response.status_code != 429
                or attempt == MAX_RATE_LIMIT_RETRIES
                or retry_after > MAX_RATE_LIMIT_WAIT
            ):
                break
            logger.warning("KSeF rate limit hit, retrying in %s s", retry_after)
            await asyncio.sleep(retry_after)

        if not response.is_success:
            raise _error_from(response)
        return response

    def _http_client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
                headers={
                    "User-Agent": f"ksef-py/{version('ksef-py')}",
                    "X-Error-Format": "problem-details",
                },
            )
        return self._http

    def _deadline(self) -> float:
        return asyncio.get_running_loop().time() + self._poll_timeout

    async def _sleep_until_next_poll(self, deadline: float, operation: str) -> None:
        if asyncio.get_running_loop().time() + self._poll_interval > deadline:
            raise KsefTimeoutError(
                f"KSeF did not finish {operation} within {self._poll_timeout} s"
            )
        await asyncio.sleep(self._poll_interval)


def _sent_invoice_path(session_reference: str, invoice_reference: str) -> str:
    for reference in (session_reference, invoice_reference):
        if not REFERENCE_NUMBER.fullmatch(reference):
            raise ValueError(f"Invalid reference number: {reference}")
    return f"/sessions/{session_reference}/invoices/{invoice_reference}"


def _is_valid(token: TokenInfo | None) -> bool:
    return (
        token is not None
        and token.valid_until > datetime.now(timezone.utc) + TOKEN_EXPIRY_MARGIN
    )


def _describe(status: StatusInfo) -> str:
    return ": ".join([status.description, *(status.details or [])])


def _retry_after(response: httpx.Response) -> int:
    value = response.headers.get("Retry-After", "")
    return int(value) if value.isdigit() else 1


def _error_from(response: httpx.Response) -> KsefError:
    error_type = {
        400: KsefValidationError,
        401: KsefAuthenticationError,
        403: KsefAuthenticationError,
        429: KsefRateLimitError,
    }.get(response.status_code, KsefServerError)

    try:
        problem = response.json()
    except ValueError:
        problem = {}
    messages = [problem.get("detail") or f"HTTP {response.status_code}"]
    errors = problem.get("errors") or []
    for error in errors:
        messages.append(
            ": ".join([error["description"], *(error.get("details") or [])])
        )

    code = errors[0]["code"] if errors else problem.get("reasonCode")
    return error_type(
        "; ".join(messages),
        details=problem,
        error_code=str(code or response.status_code),
    )
