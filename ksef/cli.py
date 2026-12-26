import asyncio
import functools
import json
import logging
import sys
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.table import Column, Table

from ksef import KsefClient, __version__
from ksef.exceptions import KsefError
from ksef.models import KsefEnvironment, SubjectType
from ksef.validation import validate_invoice

# Invoices contain text written by other companies, so never read it as markup.
console = Console(markup=False)
errors = Console(stderr=True, markup=False)

XML_FILE = click.Path(exists=True, dir_okay=False, path_type=Path)
OUTPUT_FILE = click.Path(dir_okay=False, path_type=Path)
json_option = click.option("--json", "as_json", is_flag=True, help="Print JSON")


@click.group()
@click.version_option(version=__version__)
@click.option("--verbose", "-v", is_flag=True, help="Show HTTP requests")
def main(verbose: bool) -> None:
    """Send and download invoices in KSeF, Poland's National e-Invoice System.

    Create a KSeF token in the KSeF taxpayer application and pass it in the
    KSEF_TOKEN environment variable.
    """
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING)


def ksef_command(
    function: Callable[..., Coroutine[Any, Any, None]],
) -> Callable[..., None]:
    """Add the connection options and run the command with a connected client."""

    @click.option("--nip", envvar="KSEF_NIP", required=True, help="Company NIP")
    @click.option(
        "--token",
        envvar="KSEF_TOKEN",
        required=True,
        help="KSeF token; prefer the KSEF_TOKEN variable over this option",
    )
    @click.option(
        "--env",
        envvar="KSEF_ENV",
        type=click.Choice([e.value for e in KsefEnvironment]),
        default="test",
        show_default=True,
    )
    @click.option("--base-url", envvar="KSEF_BASE_URL", help="Override the API URL")
    @functools.wraps(function)
    def wrapper(
        nip: str, token: str, env: str, base_url: str | None, **kwargs: Any
    ) -> None:
        async def run() -> None:
            async with KsefClient(nip, token, env, base_url=base_url) as client:
                await function(client, **kwargs)

        try:
            asyncio.run(run())
        except (KsefError, ValueError) as e:
            errors.print(f"Error: {e}", style="red", soft_wrap=True)
            if isinstance(e, KsefError):
                for name in ("session_reference", "invoice_reference"):
                    if name in e.details:
                        errors.print(f"{name}: {e.details[name]}")
            sys.exit(1)

    return wrapper


def print_problems(problems: list[str]) -> None:
    for problem in problems:
        errors.print(problem, style="red", soft_wrap=True)


@main.command()
@click.argument("xml_file", type=XML_FILE)
@json_option
@ksef_command
async def send(client: KsefClient, xml_file: Path, as_json: bool) -> None:
    """Validate an FA(3) invoice, send it and wait for its KSeF number."""
    content = xml_file.read_bytes()
    if problems := validate_invoice(content):
        print_problems(problems)
        sys.exit(1)
    sent = await client.send_invoice(content)
    if as_json:
        click.echo(sent.model_dump_json(indent=2))
        return
    console.print(f"KSeF number:       {sent.ksef_number}")
    console.print(f"Session reference: {sent.session_reference}")
    console.print(f"Invoice reference: {sent.invoice_reference}")


@main.command()
@click.argument("session_reference")
@click.argument("invoice_reference")
@json_option
@ksef_command
async def status(
    client: KsefClient, session_reference: str, invoice_reference: str, as_json: bool
) -> None:
    """Check a sent invoice by the references printed by `send`."""
    result = await client.get_invoice_status(session_reference, invoice_reference)
    if as_json:
        click.echo(result.model_dump_json(indent=2))
        return
    console.print(f"{result.status.code} {result.status.description}")
    for detail in result.status.details or []:
        console.print(detail)
    if result.ksef_number:
        console.print(f"KSeF number: {result.ksef_number}")


@main.command()
@click.argument("session_reference")
@click.argument("invoice_reference")
@click.option("--output", "-o", type=OUTPUT_FILE, required=True)
@ksef_command
async def upo(
    client: KsefClient, session_reference: str, invoice_reference: str, output: Path
) -> None:
    """Download the official receipt (UPO) of a sent invoice."""
    output.write_bytes(await client.get_upo(session_reference, invoice_reference))
    console.print(f"Saved {output}")


@main.command()
@click.argument("ksef_number")
@click.option("--output", "-o", type=OUTPUT_FILE, help="Default: <KSeF number>.xml")
@ksef_command
async def download(client: KsefClient, ksef_number: str, output: Path | None) -> None:
    """Download the XML of an invoice by its KSeF number."""
    content = await client.get_invoice(ksef_number)
    output = output or Path(f"{ksef_number}.xml")
    output.write_bytes(content)
    console.print(f"Saved {output}")


@main.command("list")
@click.option(
    "--from",
    "date_from",
    type=click.DateTime(["%Y-%m-%d"]),
    help="First day (default: 30 days ago)",
)
@click.option("--to", "date_to", type=click.DateTime(["%Y-%m-%d"]), help="Last day")
@click.option(
    "--role",
    type=click.Choice(["seller", "buyer"]),
    default="seller",
    show_default=True,
    help="Your company's role on the invoices",
)
@click.option("--page", type=click.IntRange(min=0), default=0, show_default=True)
@json_option
@ksef_command
async def list_invoices(
    client: KsefClient,
    date_from: datetime | None,
    date_to: datetime | None,
    role: str,
    page: int,
    as_json: bool,
) -> None:
    """List invoices by the day KSeF received them."""
    result = await client.query_invoices(
        date_from or datetime.now() - timedelta(days=30),
        date_to and date_to + timedelta(days=1),
        subject_type=SubjectType[role.upper()],
        page=page,
    )
    if as_json:
        click.echo(result.model_dump_json(indent=2))
        return
    table = Table(
        Column("KSeF number", no_wrap=True, min_width=36),
        *(
            Column(name, overflow="fold")
            for name in ("Invoice", "Issued", "Seller", "Buyer", "Gross")
        ),
    )
    for invoice in result.invoices:
        table.add_row(
            invoice.ksef_number,
            invoice.invoice_number,
            str(invoice.issue_date),
            invoice.seller.name or invoice.seller.nip,
            invoice.buyer.name or invoice.buyer.identifier.value,
            f"{invoice.gross_amount} {invoice.currency}",
        )
    console.print(table)
    if result.has_more:
        console.print(f"More results: --page {page + 1}")
    if result.is_truncated:
        console.print("KSeF limits a search to 10,000 invoices; narrow the dates")


@main.command()
@click.argument("xml_file", type=XML_FILE)
@json_option
def validate(xml_file: Path, as_json: bool) -> None:
    """Check an invoice against the official FA(3) schema, offline."""
    problems = validate_invoice(xml_file.read_bytes())
    if as_json:
        result = {"valid": not problems, "problems": problems}
        click.echo(json.dumps(result, indent=2, ensure_ascii=False))
    elif problems:
        print_problems(problems)
    else:
        console.print("Valid FA(3) invoice")
    if problems:
        sys.exit(1)


@main.command()
@click.option(
    "--allow-send",
    is_flag=True,
    help="Let the agent issue invoices; without it the server is read-only",
)
@ksef_command
async def mcp(client: KsefClient, allow_send: bool) -> None:
    """Run an MCP server that gives AI agents access to KSeF."""
    try:
        from ksef.mcp_server import create_server
    except ImportError:
        errors.print("Needs Python 3.11+ and: pip install 'ksef-py[mcp]'", style="red")
        sys.exit(1)

    await create_server(client, allow_send=allow_send).run_stdio_async()


@main.command()
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", default=8000, show_default=True)
def stub_server(host: str, port: int) -> None:
    """Run a local imitation of KSeF for development."""
    try:
        import uvicorn

        from ksef.stub_server import create_app
    except ImportError:
        errors.print("Run: pip install 'ksef-py[stub]'", style="red")
        sys.exit(1)

    console.print(f"export KSEF_BASE_URL=http://{host}:{port}/v2 KSEF_TOKEN=anything")
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
