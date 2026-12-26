import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from ksef import KsefClient
from ksef.stub_server import create_app

# The MCP SDK does not support older versions.
collect_ignore = ["test_mcp.py"] if sys.version_info < (3, 11) else []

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


@pytest.fixture(scope="module")
def stub_url():
    """The stub server on a real local port, as started by `ksef stub-server`."""
    server = uvicorn.Server(uvicorn.Config(create_app(), port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/v2"
    server.should_exit = True
    thread.join()
