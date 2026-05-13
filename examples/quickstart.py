#!/usr/bin/env python3
"""Quickstart for ksef-py — load a sample FA(3) invoice and send it (sync).

Set ``KSEF_NIP`` to use your own NIP; otherwise the placeholder ``1234567890``
is used. For real submission, generate a JWT and point ``token_path`` at it.
"""

import os
import xml.etree.ElementTree as ET
from pathlib import Path

from ksef import KsefClient

SAMPLE_INVOICE = Path(__file__).parent / "sample_invoice_FA3.xml"


def main() -> None:
    nip = os.environ.get("KSEF_NIP", "1234567890")

    tokens_dir = Path.home() / ".ksef"
    tokens_dir.mkdir(exist_ok=True)

    client = KsefClient(nip=nip, env="test", token_path=tokens_dir / "ksef.jwt")

    xml_content = SAMPLE_INVOICE.read_text(encoding="utf-8")
    root = ET.fromstring(xml_content)
    print(f"Loaded {len(xml_content)} chars, root element: {root.tag}")

    ksef_number = client.send_invoice_sync(xml_content, filename=SAMPLE_INVOICE.name)
    print(f"KSeF number: {ksef_number}")

    status = client.get_status_sync(ksef_number)
    print(f"Status: {status.value}")


if __name__ == "__main__":
    main()
