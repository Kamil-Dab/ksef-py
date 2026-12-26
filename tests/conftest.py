from pathlib import Path

import httpx
import pytest

from ksef import KsefClient
from ksef.stub_server import create_app

NIP = "5265877635"
SAMPLE_INVOICE = Path(__file__).parent.parent / "examples" / "sample_invoice_FA3.xml"


@pytest.fixture
def invoice() -> bytes:
    return SAMPLE_INVOICE.read_bytes()


@pytest.fixture
def client() -> KsefClient:
    """A client connected to a fresh stub server."""
    return KsefClient(
        NIP,
        "secret-token",
        base_url="http://stub/v2",
        poll_interval=0,
        transport=httpx.ASGITransport(create_app()),
    )
