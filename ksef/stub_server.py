"""In-memory imitation of the KSeF API 2.0 endpoints used by KsefClient.

It decrypts and checks requests like the real API does, but it is not a complete
KSeF: any token is accepted and nothing is stored between runs.
"""

import base64
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from lxml import etree

from ksef.crypto import RSA_OAEP_SHA256, SymmetricKey, b64, sha256_b64
from ksef.validation import validate_invoice

FA3 = "{http://crd.gov.pl/wzor/2025/06/25/13775/}"


@dataclass
class _Invoice:
    reference: str
    session: str
    content: bytes
    received: datetime
    status: dict[str, Any]
    ksef_number: str | None = None
    status_checks: int = 0
    downloads: int = 0

    def field(self, path: str) -> str:
        return etree.fromstring(self.content).findtext(path) or ""

    @property
    def unique_key(self) -> tuple[str, ...]:
        return (
            self.field(f"{FA3}Podmiot1//{FA3}NIP"),
            self.field(f"{FA3}Fa/{FA3}RodzajFaktury"),
            self.field(f"{FA3}Fa/{FA3}P_2"),
        )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _reference() -> str:
    return str(uuid.uuid4()).upper()


def _self_signed_certificate(key: rsa.RSAPrivateKey) -> dict[str, Any]:
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "KSeF stub")])
    valid_from, valid_to = _now() - timedelta(days=1), _now() + timedelta(days=365)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from)
        .not_valid_after(valid_to)
        .sign(key, hashes.SHA256())
    )
    public_key_der = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    der = certificate.public_bytes(serialization.Encoding.DER)
    return {
        "certificate": b64(der),
        "certificateId": sha256_b64(der),
        "publicKeyId": sha256_b64(public_key_der),
        "validFrom": valid_from.isoformat(),
        "validTo": valid_to.isoformat(),
        "usage": ["KsefTokenEncryption", "SymmetricKeyEncryption"],
    }


def _bad_request(code: int, description: str) -> HTTPException:
    return HTTPException(
        400,
        {
            "title": "Bad Request",
            "status": 400,
            "detail": "Żądanie jest nieprawidłowe.",
            "errors": [{"code": code, "description": description}],
        },
    )


def create_app() -> FastAPI:
    """Create a stub server with its own keys and storage."""
    app = FastAPI(title="KSeF Stub Server")
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    certificate = _self_signed_certificate(private_key)

    challenges: dict[str, int] = {}
    tokens: dict[str, str] = {}
    sessions: dict[str, SymmetricKey] = {}
    invoices: dict[str, _Invoice] = {}

    def issue_token(kind: str, lifetime: timedelta) -> dict[str, str]:
        token = f"stub-{kind}-{uuid.uuid4().hex}"
        tokens[token] = kind
        return {"token": token, "validUntil": (_now() + lifetime).isoformat()}

    def require(kind: str) -> Any:
        def check(authorization: str = Header(default="")) -> None:
            if tokens.get(authorization.removeprefix("Bearer ")) != kind:
                raise HTTPException(
                    401,
                    {"title": "Unauthorized", "status": 401, "detail": "Brak dostępu."},
                )

        return Depends(check)

    def decrypt_rsa(value: str) -> bytes:
        try:
            return private_key.decrypt(base64.b64decode(value), RSA_OAEP_SHA256)
        except ValueError:
            raise _bad_request(21405, "Nie można odszyfrować danych.") from None

    def find_invoice(session: str, reference: str) -> _Invoice:
        invoice = invoices.get(reference)
        if invoice is None or invoice.session != session:
            raise _bad_request(21173, "Brak faktury o podanym identyfikatorze.")
        return invoice

    @app.exception_handler(HTTPException)
    async def problem_details(request: Request, error: HTTPException) -> Response:
        return JSONResponse(error.detail, error.status_code)

    @app.get("/v2/security/public-key-certificates")
    def public_keys() -> list[dict[str, Any]]:
        return [certificate]

    @app.post("/v2/auth/challenge")
    def challenge() -> dict[str, Any]:
        value, now = _reference(), _now()
        challenges[value] = int(now.timestamp() * 1000)
        return {
            "challenge": value,
            "timestamp": now.isoformat(),
            "timestampMs": challenges[value],
            "clientIp": "127.0.0.1",
        }

    @app.post("/v2/auth/ksef-token", status_code=202)
    def authenticate(body: dict[str, Any]) -> dict[str, Any]:
        timestamp = challenges.pop(body["challenge"], None)
        token, _, token_timestamp = (
            decrypt_rsa(body["encryptedToken"]).decode().rpartition("|")
        )
        if timestamp is None or not token or token_timestamp != str(timestamp):
            raise _bad_request(21301, "Nieprawidłowy challenge lub token.")
        return {
            "referenceNumber": _reference(),
            "authenticationToken": issue_token("operation", timedelta(minutes=10)),
        }

    @app.get("/v2/auth/{reference}", dependencies=[require("operation")])
    def authentication_status(reference: str) -> dict[str, Any]:
        return {
            "status": {
                "code": 200,
                "description": "Uwierzytelnianie zakończone sukcesem",
            }
        }

    @app.post("/v2/auth/token/redeem", dependencies=[require("operation")])
    def redeem() -> dict[str, Any]:
        return {
            "accessToken": issue_token("access", timedelta(minutes=15)),
            "refreshToken": issue_token("refresh", timedelta(days=7)),
        }

    @app.post("/v2/auth/token/refresh", dependencies=[require("refresh")])
    def refresh() -> dict[str, Any]:
        return {"accessToken": issue_token("access", timedelta(minutes=15))}

    @app.post("/v2/sessions/online", status_code=201, dependencies=[require("access")])
    def open_session(body: dict[str, Any]) -> dict[str, Any]:
        encryption = body["encryption"]
        reference = _reference()
        sessions[reference] = SymmetricKey(
            key=decrypt_rsa(encryption["encryptedSymmetricKey"]),
            iv=base64.b64decode(encryption["initializationVector"]),
        )
        valid_until = _now() + timedelta(hours=12)
        return {"referenceNumber": reference, "validUntil": valid_until.isoformat()}

    @app.post(
        "/v2/sessions/online/{session}/invoices",
        status_code=202,
        dependencies=[require("access")],
    )
    def send_invoice(session: str, body: dict[str, Any]) -> dict[str, Any]:
        if session not in sessions:
            raise _bad_request(21180, "Sesja nie istnieje lub została zamknięta.")
        encrypted = base64.b64decode(body["encryptedInvoiceContent"])
        if sha256_b64(encrypted) != body["encryptedInvoiceHash"]:
            raise _bad_request(21402, "Nieprawidłowy skrót zaszyfrowanej faktury.")
        try:
            content = sessions[session].decrypt(encrypted)
        except ValueError:
            raise _bad_request(21405, "Nie można odszyfrować faktury.") from None
        if (sha256_b64(content), len(content)) != (
            body["invoiceHash"],
            body["invoiceSize"],
        ):
            raise _bad_request(21402, "Nieprawidłowy skrót lub rozmiar faktury.")

        invoice = _Invoice(_reference(), session, content, _now(), status={})
        problems = validate_invoice(content)
        duplicate = None
        if not problems:
            duplicate = next(
                (
                    i
                    for i in invoices.values()
                    if i.ksef_number and i.unique_key == invoice.unique_key
                ),
                None,
            )
        if problems:
            invoice.status = {
                "code": 450,
                "description": "Błąd weryfikacji semantyki dokumentu faktury",
                "details": problems,
            }
        elif duplicate:
            invoice.status = {
                "code": 440,
                "description": "Duplikat faktury",
                "extensions": {
                    "originalSessionReferenceNumber": duplicate.session,
                    "originalKsefNumber": duplicate.ksef_number,
                },
            }
        else:
            invoice.status = {"code": 200, "description": "Sukces"}
            invoice.ksef_number = (
                f"{invoice.unique_key[0]}-{invoice.received:%Y%m%d}"
                f"-{uuid.uuid4().hex[:12].upper()}-00"
            )
        invoices[invoice.reference] = invoice
        return {"referenceNumber": invoice.reference}

    @app.post(
        "/v2/sessions/online/{session}/close",
        status_code=204,
        dependencies=[require("access")],
    )
    def close_session(session: str) -> None:
        if sessions.pop(session, None) is None:
            raise _bad_request(21180, "Sesja nie istnieje lub została zamknięta.")

    @app.get(
        "/v2/sessions/{session}/invoices/{reference}", dependencies=[require("access")]
    )
    def invoice_status(session: str, reference: str) -> dict[str, Any]:
        invoice = find_invoice(session, reference)
        invoice.status_checks += 1
        result: dict[str, Any] = {
            "ordinalNumber": 1,
            "referenceNumber": reference,
            "invoiceHash": sha256_b64(invoice.content),
            "invoicingDate": invoice.received.isoformat(),
        }
        # Like the real API, make clients wait for the result.
        if invoice.status_checks == 1:
            return result | {
                "status": {"code": 150, "description": "Trwa przetwarzanie"}
            }
        return result | {"status": invoice.status, "ksefNumber": invoice.ksef_number}

    @app.get(
        "/v2/sessions/{session}/invoices/{reference}/upo",
        dependencies=[require("access")],
    )
    def upo(session: str, reference: str) -> Response:
        invoice = find_invoice(session, reference)
        if invoice.ksef_number is None:
            raise _bad_request(21178, "Nie znaleziono UPO.")
        xml = f"<Potwierdzenie>{invoice.ksef_number}</Potwierdzenie>"
        return Response(xml, media_type="application/xml")

    @app.get("/v2/invoices/ksef/{ksef_number}", dependencies=[require("access")])
    def get_invoice(ksef_number: str) -> Response:
        for invoice in invoices.values():
            if invoice.ksef_number == ksef_number:
                invoice.downloads += 1
                if invoice.downloads == 1:
                    raise _bad_request(21165, "Faktura nie jest jeszcze dostępna.")
                return Response(invoice.content, media_type="application/xml")
        raise _bad_request(21164, "Faktura o podanym identyfikatorze nie istnieje.")

    @app.post("/v2/invoices/query/metadata", dependencies=[require("access")])
    def query(
        body: dict[str, Any], pageOffset: int = 0, pageSize: int = 10
    ) -> dict[str, Any]:
        date_from = datetime.fromisoformat(body["dateRange"]["from"])
        date_to = datetime.fromisoformat(
            body["dateRange"].get("to") or _now().isoformat()
        )
        found = [
            i
            for i in invoices.values()
            if i.ksef_number and date_from <= i.received <= date_to
        ]
        start = pageOffset * pageSize
        return {
            "hasMore": len(found) > start + pageSize,
            "isTruncated": False,
            "invoices": [_metadata(i) for i in found[start : start + pageSize]],
        }

    return app


def _metadata(invoice: _Invoice) -> dict[str, Any]:
    gross = float(invoice.field(f"{FA3}Fa/{FA3}P_15"))
    net = float(invoice.field(f"{FA3}Fa/{FA3}P_13_1") or gross)
    return {
        "ksefNumber": invoice.ksef_number,
        "invoiceNumber": invoice.field(f"{FA3}Fa/{FA3}P_2"),
        "issueDate": invoice.field(f"{FA3}Fa/{FA3}P_1"),
        "invoicingDate": invoice.received.isoformat(),
        "seller": {
            "nip": invoice.field(f"{FA3}Podmiot1//{FA3}NIP"),
            "name": invoice.field(f"{FA3}Podmiot1//{FA3}Nazwa"),
        },
        "buyer": {
            "identifier": {
                "type": "Nip",
                "value": invoice.field(f"{FA3}Podmiot2//{FA3}NIP"),
            },
            "name": invoice.field(f"{FA3}Podmiot2//{FA3}Nazwa"),
        },
        "netAmount": net,
        "vatAmount": round(gross - net, 2),
        "grossAmount": gross,
        "currency": invoice.field(f"{FA3}Fa/{FA3}KodWaluty"),
        "invoiceType": "Vat",
    }
