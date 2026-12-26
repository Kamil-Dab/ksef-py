import json
import re

import pytest
from click.testing import CliRunner
from rich.console import Console

from ksef.cli import main
from tests.conftest import NIP, SAMPLE_INVOICE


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


def test_json_output(run, tmp_path):
    invoice = tmp_path / "invoice.xml"
    text = SAMPLE_INVOICE.read_text("utf-8")
    invoice.write_text(text.replace("FV/2026/02/001", "FV/JSON"), "utf-8")

    sent = json.loads(run("send", invoice, "--json").stdout)
    references = (sent["session_reference"], sent["invoice_reference"])
    status = json.loads(run("status", *references, "--json").stdout)
    assert status["status"]["code"] == 200
    assert status["ksef_number"] == sent["ksef_number"]

    listed = json.loads(run("list", "--json").stdout)
    [found] = [i for i in listed["invoices"] if i["invoice_number"] == "FV/JSON"]
    assert found["ksef_number"] == sent["ksef_number"]
    assert listed["has_more"] is False

    assert json.loads(run("validate", invoice, "--json").stdout)["valid"] is True
    invoice.write_text("<not-an-invoice/>")
    invalid = run("validate", invoice, "--json")
    assert invalid.exit_code == 1
    assert json.loads(invalid.stdout)["problems"]


def test_narrow_output_keeps_whole_ksef_numbers(run, tmp_path, monkeypatch):
    invoice = tmp_path / "invoice.xml"
    text = SAMPLE_INVOICE.read_text("utf-8")
    invoice.write_text(text.replace("FV/2026/02/001", "FV/NARROW"), "utf-8")
    number = json.loads(run("send", invoice, "--json").stdout)["ksef_number"]
    monkeypatch.setattr("ksef.cli.console", Console(markup=False, width=80))
    assert number in run("list").output
