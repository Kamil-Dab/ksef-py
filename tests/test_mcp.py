import sys
from datetime import date
from pathlib import Path

import httpx
import pytest
from mcp import Client, StdioServerParameters

from ksef.mcp_server import create_server
from tests.conftest import NIP
from tests.test_client import Intercept

READ_TOOLS = {
    "list_invoices",
    "get_invoice",
    "get_invoice_status",
    "get_upo",
    "validate_invoice",
}
TODAY = {"date_from": date.today().isoformat()}


async def test_read_only_by_default(client, invoice):
    intercept = Intercept(client, lambda method, path: None)
    async with client, Client(create_server(client)) as agent:
        tools = (await agent.list_tools()).tools
        assert {t.name for t in tools} == READ_TOOLS
        assert all(t.annotations.read_only_hint for t in tools)
        assert "Sending invoices is disabled" in agent.instructions

        result = await agent.call_tool("send_invoice", {"xml": invoice.decode()})
        assert result.is_error
        assert "Unknown tool" in result.content[0].text
    assert intercept.requests == []


async def test_send_tool_is_marked_as_destructive(client):
    async with client, Client(create_server(client, allow_send=True)) as agent:
        tools = {t.name: t for t in (await agent.list_tools()).tools}
        assert set(tools) == READ_TOOLS | {"send_invoice"}
        assert tools["send_invoice"].annotations.destructive_hint
        assert not tools["send_invoice"].annotations.read_only_hint
        assert "explicit approval" in agent.instructions


@pytest.mark.parametrize(("env", "binding"), [("test", False), ("prod", True)])
async def test_agent_knows_the_environment(client, env, binding):
    client.env = type(client.env)(env)
    async with Client(create_server(client)) as agent:
        assert f"Environment: {env}" in agent.instructions
        assert NIP in agent.instructions
        assert ("legally binding" in agent.instructions) == binding


async def test_whole_workflow(client, invoice):
    xml = invoice.decode("utf-8")
    async with client, Client(create_server(client, allow_send=True)) as agent:
        valid = await agent.call_tool("validate_invoice", {"xml": xml})
        assert valid.structured_content == {"result": []}

        sent = (await agent.call_tool("send_invoice", {"xml": xml})).structured_content
        number = sent.pop("ksef_number")

        page = await agent.call_tool("list_invoices", TODAY | {"role": "buyer"})
        [listed] = page.structured_content["invoices"]
        assert listed["ksef_number"] == number

        fetched = await agent.call_tool("get_invoice", {"ksef_number": number})
        assert fetched.content[0].text == xml

        status = await agent.call_tool("get_invoice_status", sent)
        assert status.structured_content["status"]["code"] == 200
        upo = await agent.call_tool("get_upo", sent)
        assert number in upo.content[0].text


async def test_invalid_invoice_is_not_sent(client):
    intercept = Intercept(client, lambda method, path: None)
    async with client, Client(create_server(client, allow_send=True)) as agent:
        result = await agent.call_tool("send_invoice", {"xml": "<Faktura/>"})
    assert result.is_error
    assert "Not sent" in result.content[0].text
    assert intercept.requests == []


async def test_errors_tell_the_agent_what_to_check(client, invoice):
    def lose_connection(method, path):
        if method == "GET" and "/invoices/" in path:
            raise httpx.ConnectError("lost")

    Intercept(client, lose_connection)
    async with client, Client(create_server(client, allow_send=True)) as agent:
        failed = await agent.call_tool("send_invoice", {"xml": invoice.decode()})
        bad = await agent.call_tool("get_invoice", {"ksef_number": "../tokens"})
    assert failed.is_error
    assert "session_reference: " in failed.content[0].text
    assert "invoice_reference: " in failed.content[0].text
    assert bad.is_error
    assert "Invalid KSeF number" in bad.content[0].text


async def test_ksef_token_is_never_shown(client, invoice):
    async with client, Client(create_server(client, allow_send=True)) as agent:
        tools = (await agent.list_tools()).model_dump_json()
        sent = await agent.call_tool("send_invoice", {"xml": invoice.decode()})
        visible = agent.instructions + tools + sent.model_dump_json()
    assert "secret-token" not in visible


@pytest.mark.parametrize("arguments", [[], ["--allow-send"]])
async def test_command_over_stdio(stub_url, arguments):
    """Start the server like Claude Desktop and other hosts do."""
    server = StdioServerParameters(
        command=str(Path(sys.executable).parent / "ksef"),
        args=["mcp", *arguments],
        env={"KSEF_NIP": NIP, "KSEF_TOKEN": "token", "KSEF_BASE_URL": stub_url},
    )
    async with Client(server) as agent:
        tools = {t.name for t in (await agent.list_tools()).tools}
        assert ("send_invoice" in tools) == bool(arguments)
        page = await agent.call_tool("list_invoices", TODAY)
        assert page.structured_content["has_more"] is False
