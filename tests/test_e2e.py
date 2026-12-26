"""Full invoice round trip on the real KSeF TEST environment.

TEST accepts self-signed certificates, so the test registers a random company,
creates a KSeF token for it and uses the client like a real user would.
"""

import asyncio
import os
import random
import sys
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from lxml import etree
from signxml.xades import XAdESSigner

from ksef import KsefClient, KsefInvoiceRejectedError
from ksef.models import BASE_URLS, KsefEnvironment
from tests.conftest import NIP

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(not os.environ.get("KSEF_E2E"), reason="KSEF_E2E is not set"),
]

AUTH_REQUEST = """\
<AuthTokenRequest xmlns="http://ksef.mf.gov.pl/auth/token/2.0">
  <Challenge>{challenge}</Challenge>
  <ContextIdentifier><Nip>{nip}</Nip></ContextIdentifier>
  <SubjectIdentifierType>certificateSubject</SubjectIdentifierType>
</AuthTokenRequest>"""


def random_nip() -> str:
    while True:
        digits = [random.randint(1, 9) for _ in range(9)]
        weights = (6, 5, 7, 2, 3, 4, 5, 6, 7)
        checksum = sum(d * w for d, w in zip(digits, weights, strict=True)) % 11
        if checksum < 10:
            return "".join(map(str, [*digits, checksum]))


def company_seal(nip: str) -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ksef-py test"),
            x509.NameAttribute(NameOID.ORGANIZATION_IDENTIFIER, f"VATPL-{nip}"),
            x509.NameAttribute(NameOID.COMMON_NAME, "ksef-py test"),
            x509.NameAttribute(NameOID.COUNTRY_NAME, "PL"),
        ]
    )
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return key, certificate


async def create_ksef_token(nip: str) -> str:
    key, certificate = company_seal(nip)
    async with httpx.AsyncClient(
        base_url=BASE_URLS[KsefEnvironment.TEST], timeout=30
    ) as http:

        async def call(method: str, path: str, token: str = "", **kwargs) -> dict:
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            headers |= kwargs.pop("headers", {})
            response = await http.request(method, path, headers=headers, **kwargs)
            assert (
                response.is_success
            ), f"{path}: {response.status_code} {response.text}"
            return response.json()

        async def poll(path: str, token: str, done) -> dict:
            for _ in range(30):
                result = await call("GET", path, token)
                if done(result):
                    return result
                await asyncio.sleep(1)
            raise AssertionError(f"{path} did not finish: {result}")

        challenge = (await call("POST", "/auth/challenge"))["challenge"]
        document = etree.fromstring(AUTH_REQUEST.format(challenge=challenge, nip=nip))
        signed = XAdESSigner().sign(document, key=key, cert=[certificate])
        operation = await call(
            "POST",
            "/auth/xades-signature",
            content=etree.tostring(signed, xml_declaration=True, encoding="UTF-8"),
            headers={"Content-Type": "application/xml"},
        )
        operation_token = operation["authenticationToken"]["token"]
        result = await poll(
            f"/auth/{operation['referenceNumber']}",
            operation_token,
            lambda r: r["status"]["code"] >= 200,
        )
        assert result["status"]["code"] == 200, result
        tokens = await call("POST", "/auth/token/redeem", operation_token)
        access_token = tokens["accessToken"]["token"]

        created = await call(
            "POST",
            "/tokens",
            access_token,
            json={
                "permissions": ["InvoiceRead", "InvoiceWrite"],
                "description": "ksef-py e2e test",
            },
        )
        await poll(
            f"/tokens/{created['referenceNumber']}",
            access_token,
            lambda r: r["status"] == "Active",
        )
        return created["token"]


async def test_send_and_fetch_invoice(invoice):
    nip = random_nip()
    today = datetime.now().date().isoformat()
    invoice = invoice.replace(NIP.encode(), nip.encode())
    invoice = invoice.replace(b"2026-02-01</P", today.encode() + b"</P")

    async with KsefClient(nip, await create_ksef_token(nip)) as client:
        sent = await client.send_invoice(invoice)
        assert sent.ksef_number.startswith(f"{nip}-")
        assert await client.get_invoice(sent.ksef_number) == invoice

        upo = await client.get_upo(sent.session_reference, sent.invoice_reference)
        assert sent.ksef_number.encode() in upo

        with pytest.raises(KsefInvoiceRejectedError) as error:
            await client.send_invoice(invoice)
        assert error.value.error_code == "440"
        assert error.value.details["originalKsefNumber"] == sent.ksef_number

        for _ in range(30):
            page = await client.query_invoices(datetime.now() - timedelta(hours=1))
            if page.invoices:
                break
            await asyncio.sleep(2)
        assert [i.ksef_number for i in page.invoices] == [sent.ksef_number]


@pytest.mark.skipif(sys.version_info < (3, 11), reason="mcp needs Python 3.11")
async def test_agent_sends_and_reads_invoice(invoice):
    from mcp import Client

    from ksef.mcp_server import create_server

    nip = random_nip()
    today = datetime.now().date().isoformat()
    xml = invoice.decode().replace(NIP, nip).replace("2026-02-01</P", f"{today}</P")

    async with (
        KsefClient(nip, await create_ksef_token(nip)) as client,
        Client(create_server(client, allow_send=True)) as agent,
    ):
        sent = await agent.call_tool("send_invoice", {"xml": xml})
        assert not sent.is_error, sent.content
        number = sent.structured_content["ksef_number"]
        fetched = await agent.call_tool("get_invoice", {"ksef_number": number})
        assert fetched.content[0].text == xml
        again = await agent.call_tool("send_invoice", {"xml": xml})
        assert again.is_error
        assert "Duplikat" in again.content[0].text
