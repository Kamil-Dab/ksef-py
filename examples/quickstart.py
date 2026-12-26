#!/usr/bin/env python3
"""Send the sample FA(3) invoice and save its official receipt (UPO).

Set KSEF_NIP and KSEF_TOKEN, and use the same NIP as the seller in the invoice.
To try it offline, run `ksef stub-server` and set KSEF_BASE_URL as it prints.
"""

import asyncio
import os
from pathlib import Path

from ksef import KsefClient, validate_invoice

SAMPLE_INVOICE = Path(__file__).parent / "sample_invoice_FA3.xml"


async def main() -> None:
    xml = SAMPLE_INVOICE.read_bytes()
    problems = validate_invoice(xml)
    if problems:
        raise SystemExit("\n".join(problems))

    async with KsefClient(
        nip=os.environ["KSEF_NIP"],
        token=os.environ["KSEF_TOKEN"],
        env="test",
        base_url=os.environ.get("KSEF_BASE_URL"),
    ) as client:
        sent = await client.send_invoice(xml)
        print(f"KSeF number: {sent.ksef_number}")

        upo = await client.get_upo(sent.session_reference, sent.invoice_reference)
        Path("upo.xml").write_bytes(upo)
        print("Receipt saved to upo.xml")


if __name__ == "__main__":
    asyncio.run(main())
