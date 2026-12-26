import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import ksef.client
from ksef import (
    KsefAuthenticationError,
    KsefClient,
    KsefInvoiceRejectedError,
    KsefNetworkError,
    KsefRateLimitError,
    KsefServerError,
    KsefTimeoutError,
    KsefValidationError,
)
from ksef.models import TokenInfo
from tests.conftest import NIP


class Intercept(httpx.AsyncBaseTransport):
    """Pass requests to the client's transport, except those a handler answers."""

    def __init__(self, client: KsefClient, handler) -> None:
        self.inner = client._transport
        self.handler = handler
        self.requests: list[str] = []
        client._transport = self

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v2")
        self.requests.append(f"{request.method} {path}")
        response = self.handler(request.method, path)
        return response or await self.inner.handle_async_request(request)


def count(intercept: Intercept, request: str) -> int:
    return intercept.requests.count(request)


@pytest.mark.parametrize("nip", ["5265877635", "526-587-76-35", "526 587 76 35"])
def test_nip_separators_are_ignored(nip):
    assert KsefClient(nip, "token").nip == NIP


@pytest.mark.parametrize("nip", ["", "123456789", "12345678901", "PL5265877635"])
def test_invalid_nip(nip):
    with pytest.raises(ValueError, match="10 digits"):
        KsefClient(nip, "token")


@pytest.mark.parametrize(
    ("env", "url"),
    [
        ("test", "https://api-test.ksef.mf.gov.pl/v2"),
        ("demo", "https://api-demo.ksef.mf.gov.pl/v2"),
        ("prod", "https://api.ksef.mf.gov.pl/v2"),
    ],
)
def test_environment_urls(env, url):
    assert KsefClient(NIP, "token", env).base_url == url


async def test_send_and_fetch_invoice(client, invoice):
    async with client:
        sent = await client.send_invoice(invoice)
        assert sent.ksef_number.startswith(f"{NIP}-")
        assert await client.get_invoice(sent.ksef_number) == invoice

        references = (sent.session_reference, sent.invoice_reference)
        status = await client.get_invoice_status(*references)
        assert status.is_accepted
        assert status.ksef_number == sent.ksef_number
        assert sent.ksef_number.encode() in await client.get_upo(*references)


async def test_text_is_sent_as_utf8(client, invoice):
    async with client:
        sent = await client.send_invoice(invoice.decode("utf-8"))
        assert await client.get_invoice(sent.ksef_number) == invoice


def test_sync_methods_can_be_called_repeatedly(client, invoice):
    sent = client.send_invoice_sync(invoice)
    assert client.get_invoice_sync(sent.ksef_number) == invoice
    assert client.get_upo_sync(sent.session_reference, sent.invoice_reference)


async def test_query_invoices(client, invoice):
    async with client:
        sent = await client.send_invoice(invoice)
        page = await client.query_invoices(datetime.now() - timedelta(hours=1))
        assert not page.has_more
        [found] = page.invoices
        assert found.ksef_number == sent.ksef_number
        assert found.invoice_number == "FV/2026/02/001"
        assert found.gross_amount == 1230

        old = await client.query_invoices(
            datetime.now() - timedelta(hours=2), datetime.now() - timedelta(hours=1)
        )
        assert old.invoices == []


async def test_invalid_invoice_is_rejected(client):
    async with client:
        with pytest.raises(KsefInvoiceRejectedError) as error:
            await client.send_invoice("<Faktura/>")
    assert error.value.error_code == "450"
    assert error.value.details["session_reference"]
    assert error.value.details["invoice_reference"]


async def test_duplicate_reports_the_original(client, invoice):
    async with client:
        sent = await client.send_invoice(invoice)
        with pytest.raises(KsefInvoiceRejectedError) as error:
            await client.send_invoice(invoice)
    assert error.value.error_code == "440"
    assert error.value.details["originalKsefNumber"] == sent.ksef_number


async def test_connection_lost_after_upload_keeps_references(client, invoice):
    def fail_status(method, path):
        if method == "GET" and "/invoices/" in path:
            raise httpx.ConnectError("lost")

    intercept = Intercept(client, fail_status)
    async with client:
        with pytest.raises(KsefNetworkError) as error:
            await client.send_invoice(invoice)
        details = error.value.details
        intercept.handler = lambda method, path: None
        await client.get_invoice_status(
            details["session_reference"], details["invoice_reference"]
        )


async def test_failed_upload_is_not_repeated_and_closes_session(client, invoice):
    def fail_upload(method, path):
        if method == "POST" and path.endswith("/invoices"):
            raise httpx.ReadTimeout("slow")

    intercept = Intercept(client, fail_upload)
    async with client:
        with pytest.raises(KsefTimeoutError) as error:
            await client.send_invoice(invoice)
    session = error.value.details["session_reference"]
    assert count(intercept, f"POST /sessions/online/{session}/invoices") == 1
    assert count(intercept, f"POST /sessions/online/{session}/close") == 1


async def test_failing_to_close_session_does_not_hide_success(client, invoice):
    Intercept(client, lambda m, p: httpx.Response(500) if "/close" in p else None)
    async with client:
        assert (await client.send_invoice(invoice)).ksef_number


async def test_processing_timeout(client, invoice):
    client._poll_interval, client._poll_timeout = 1, 0
    async with client:
        with pytest.raises(KsefTimeoutError, match="invoice processing") as error:
            await client.send_invoice(invoice)
    assert error.value.details["invoice_reference"]


async def test_download_timeout(client, invoice):
    async with client:
        sent = await client.send_invoice(invoice)
        client._poll_interval, client._poll_timeout = 1, 0
        with pytest.raises(KsefTimeoutError, match="storing the invoice"):
            await client.get_invoice(sent.ksef_number)


async def test_authenticates_once(client, invoice):
    intercept = Intercept(client, lambda method, path: None)
    async with client:
        await client.send_invoice(invoice)
        await client.query_invoices(datetime.now())
    assert count(intercept, "POST /auth/ksef-token") == 1


async def test_expired_access_token_is_refreshed(client):
    intercept = Intercept(client, lambda method, path: None)
    async with client:
        await client.query_invoices(datetime.now())
        client._access_token = TokenInfo(
            token="old", valid_until=datetime.now(timezone.utc)
        )
        await client.query_invoices(datetime.now())
    assert count(intercept, "POST /auth/token/refresh") == 1
    assert count(intercept, "POST /auth/ksef-token") == 1


async def test_rejected_refresh_token_falls_back_to_authentication(client):
    intercept = Intercept(client, lambda method, path: None)
    client._refresh_token = TokenInfo(
        token="revoked", valid_until=datetime.now(timezone.utc) + timedelta(days=1)
    )
    async with client:
        await client.query_invoices(datetime.now())
    assert count(intercept, "POST /auth/ksef-token") == 1


async def test_failed_authentication(client):
    status = {
        "code": 450,
        "description": "Uwierzytelnianie zakończone niepowodzeniem",
        "details": ["Nieprawidłowy token"],
    }

    def reject(method, path):
        if method == "GET" and path.startswith("/auth/"):
            return httpx.Response(200, json={"status": status})

    Intercept(client, reject)
    async with client:
        with pytest.raises(KsefAuthenticationError, match="Nieprawidłowy token") as e:
            await client.query_invoices(datetime.now())
    assert e.value.error_code == "450"


async def test_bad_request_details(client):
    async with client:
        with pytest.raises(KsefValidationError, match="nie istnieje") as error:
            await client.get_invoice(f"{NIP}-20260201-0100001AF629-AF")
    assert error.value.error_code == "21164"


@pytest.mark.parametrize("number", ["", "../tokens", "5265877635-20260201"])
async def test_malformed_ksef_number(client, number):
    with pytest.raises(ValueError, match="Invalid KSeF number"):
        await client.get_invoice(number)


@pytest.mark.parametrize("reference", ["", "..", "../../tokens", "a/b", "a?b", "a%2Fb"])
async def test_malformed_reference(client, reference):
    intercept = Intercept(client, lambda method, path: None)
    for method in (client.get_invoice_status, client.get_upo):
        for references in ((reference, "ABC-1"), ("ABC-1", reference)):
            with pytest.raises(ValueError, match="Invalid reference number"):
                await method(*references)
    assert intercept.requests == []


async def test_forbidden(client):
    problem = {"detail": "Brak uprawnień", "reasonCode": "missing-permissions"}
    Intercept(
        client,
        lambda m, p: httpx.Response(403, json=problem) if "/query/" in p else None,
    )
    async with client:
        with pytest.raises(KsefAuthenticationError, match="Brak uprawnień") as error:
            await client.query_invoices(datetime.now())
    assert error.value.error_code == "missing-permissions"


async def test_server_error_without_json(client):
    Intercept(
        client,
        lambda m, p: httpx.Response(502, text="<html>") if "/query/" in p else None,
    )
    async with client:
        with pytest.raises(KsefServerError, match="HTTP 502"):
            await client.query_invoices(datetime.now())


async def test_rate_limit_is_retried(client, monkeypatch):
    waits = []

    async def record(seconds):
        waits.append(seconds)

    monkeypatch.setattr(ksef.client.asyncio, "sleep", record)
    responses = [httpx.Response(429, headers={"Retry-After": "7"})]
    Intercept(
        client, lambda m, p: responses.pop() if "/query/" in p and responses else None
    )
    async with client:
        await client.query_invoices(datetime.now())
    assert waits == [7]


async def test_long_rate_limit_is_raised_immediately(client):
    limited = httpx.Response(429, headers={"Retry-After": "3600"}, json={"detail": "x"})
    intercept = Intercept(client, lambda m, p: limited if "/query/" in p else None)
    async with client:
        with pytest.raises(KsefRateLimitError):
            await client.query_invoices(datetime.now())
    assert count(intercept, "POST /invoices/query/metadata") == 1


async def test_secrets_are_not_sent_in_plain_text(client, invoice):
    bodies = []

    class Recorder(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            bodies.append(await request.aread())
            return await inner.handle_async_request(request)

    inner, client._transport = client._transport, Recorder()
    async with client:
        await client.send_invoice(invoice)
    sent = b"".join(bodies)
    assert b"secret-token" not in sent
    assert "Usługi programistyczne".encode() not in sent
    assert any("encryptedInvoiceContent" in json.loads(b) for b in bodies if b)
