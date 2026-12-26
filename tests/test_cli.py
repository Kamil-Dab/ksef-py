import re
import threading
import time

import pytest
import uvicorn
from click.testing import CliRunner

from ksef.cli import main
from ksef.stub_server import create_app
from tests.conftest import NIP, SAMPLE_INVOICE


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


@pytest.fixture
def run(stub_url):
    env = {
        "KSEF_NIP": NIP,
        "KSEF_TOKEN": "token",
        "KSEF_BASE_URL": stub_url,
        "COLUMNS": "250",
    }
    return lambda *args: CliRunner(env=env).invoke(main, [str(a) for a in args])


def test_whole_workflow(run, tmp_path):
    sent = run("send", SAMPLE_INVOICE)
    assert sent.exit_code == 0, sent.output
    number, session, invoice = re.findall(r": +(\S+)", sent.output)

    assert number in run("status", session, invoice).output
    assert number in run("list").output

    xml = tmp_path / "invoice.xml"
    assert run("download", number, "-o", xml).exit_code == 0
    assert xml.read_bytes() == SAMPLE_INVOICE.read_bytes()

    upo = tmp_path / "upo.xml"
    assert run("upo", session, invoice, "-o", upo).exit_code == 0
    assert number in upo.read_text()

    duplicate = run("send", SAMPLE_INVOICE)
    assert duplicate.exit_code == 1
    assert "Duplikat faktury" in duplicate.output
    assert "session_reference" in duplicate.output


def test_names_from_invoices_are_printed_literally(run, tmp_path):
    name = "[link=https://evil.example]ACME[/link] [/red]"
    invoice = tmp_path / "invoice.xml"
    invoice.write_text(
        SAMPLE_INVOICE.read_text("utf-8")
        .replace("FV/2026/02/001", "FV/MARKUP")
        .replace("Przykładowy Klient Sp. z o.o.", name),
        "utf-8",
    )
    assert run("send", invoice).exit_code == 0
    result = run("list")
    assert result.exit_code == 0
    assert name in result.output


def test_send_refuses_invalid_invoice(run, tmp_path):
    invalid = tmp_path / "invalid.xml"
    invalid.write_text("<not-an-invoice/>")
    result = run("send", invalid)
    assert result.exit_code == 1
    assert "KSeF number" not in result.output


def test_validate(run, tmp_path):
    assert run("validate", SAMPLE_INVOICE).exit_code == 0
    invalid = tmp_path / "invalid.xml"
    invalid.write_text("<not-an-invoice/>")
    assert run("validate", invalid).exit_code == 1


def test_credentials_are_required():
    result = CliRunner().invoke(main, ["list"])
    assert result.exit_code == 2
    assert "--nip" in result.output
