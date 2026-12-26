import pytest

from ksef import validate_invoice


def test_valid_invoice(invoice):
    assert validate_invoice(invoice) == []
    assert validate_invoice(invoice.decode("utf-8")) == []


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        (b"<P_1>2026-02-01</P_1>", b"<P_1>01.02.2026</P_1>", "P_1"),
        (b"<P_2>FV/2026/02/001</P_2>", b"", "P_2"),
        (b"<NIP>5265877635</NIP>", b"<NIP>123</NIP>", "NIP"),
        (b"</Faktura>", b"", "Malformed XML"),
        (b'encoding="UTF-8"', b'encoding="ISO-8859-2"', "Encoding must be UTF-8"),
        (b"<Naglowek>", b"<?php x?><Naglowek>", "Processing instructions"),
    ],
)
def test_problems_are_reported(invoice, old, new, problem):
    assert old in invoice
    problems = validate_invoice(invoice.replace(old, new, 1))
    assert any(problem in p for p in problems), problems


def test_byte_order_mark(invoice):
    [problem] = validate_invoice(b"\xef\xbb\xbf" + invoice)
    assert "byte order mark" in problem


def test_other_documents_are_not_invoices():
    assert validate_invoice("<not-an-invoice/>")


def test_external_entities_are_not_read(tmp_path, invoice):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET")
    doctype = f'<!DOCTYPE x [<!ENTITY e SYSTEM "file://{secret}">]><Faktura'.encode()
    attack = invoice.replace(b"<Faktura", doctype, 1).replace(b"FV/2026/02/001", b"&e;")
    assert validate_invoice(attack) == ["DOCTYPE declarations are not allowed"]
