# ksef-py

Async Python client and command-line tool for **KSeF API 2.0**, Poland's National e-Invoice System.

[![CI](https://github.com/Kamil-Dab/ksef-py/actions/workflows/ci.yml/badge.svg)](https://github.com/Kamil-Dab/ksef-py/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/ksef-py.svg)](https://pypi.org/project/ksef-py/)
[![Python](https://img.shields.io/pypi/pyversions/ksef-py.svg)](https://pypi.org/project/ksef-py/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

- **Send FA(3) invoices** and get their KSeF number and official receipt (UPO)
- **Download and search** sent and received invoices
- **Validate offline** against the official FA(3) schema
- **Connect AI agents** through a built-in MCP server, read-only by default
- **Develop locally** with a stub server that decrypts and checks requests like KSeF does

Encryption, sign-in, token refresh, status polling and rate limits are handled for you.

## Quick start

```bash
pip install ksef-py
```

You need a KSeF token with permission to read and issue invoices. Create one in the KSeF taxpayer application for the environment you use.

```python
import asyncio
from pathlib import Path

from ksef import KsefClient


async def main():
    async with KsefClient(nip="5265877635", token="...", env="test") as client:
        sent = await client.send_invoice(Path("invoice.xml").read_bytes())
        print(sent.ksef_number)

        upo = await client.get_upo(sent.session_reference, sent.invoice_reference)
        Path("upo.xml").write_bytes(upo)


asyncio.run(main())
```

Not using asyncio? Call `send_invoice_sync`, `get_upo_sync` and `get_invoice_sync` instead.

## Command line

```bash
export KSEF_NIP=5265877635
export KSEF_TOKEN=...
export KSEF_ENV=test          # test (default), demo or prod

ksef validate invoice.xml     # offline check, needs no token
ksef send invoice.xml         # prints the KSeF number and references
ksef upo SESSION_REFERENCE INVOICE_REFERENCE -o upo.xml
ksef download KSEF_NUMBER
ksef list --role buyer --from 2026-02-01
```

Add `--json` to `send`, `status`, `list` or `validate` for output that scripts and agents can parse. Errors go to stderr and give a non-zero exit code.

## AI agents (MCP)

`ksef mcp` lets Claude, Cursor and other [MCP](https://modelcontextprotocol.io) hosts work with your invoices. It needs [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer.

Claude Code:

```bash
claude mcp add ksef -e KSEF_NIP=5265877635 -e KSEF_TOKEN=... -e KSEF_ENV=test \
  -- uvx --python 3.12 --from "ksef-py[mcp]" ksef mcp
```

Claude Desktop, Cursor and other hosts with a JSON configuration:

```json
{
  "mcpServers": {
    "ksef": {
      "command": "uvx",
      "args": ["--python", "3.12", "--from", "ksef-py[mcp]", "ksef", "mcp"],
      "env": {
        "KSEF_NIP": "5265877635",
        "KSEF_TOKEN": "...",
        "KSEF_ENV": "test"
      }
    }
  }
}
```

Then ask, for example, "Which invoices did I receive last week, and what is the total?"

| Tool | Does |
|---|---|
| `list_invoices` | Lists issued or received invoices by date |
| `get_invoice` | Gets the XML of an invoice |
| `validate_invoice` | Checks invoice XML offline |
| `get_invoice_status`, `get_upo` | Checks a sent invoice and gets its receipt |
| `send_invoice` | Issues an invoice; only with `--allow-send` |

**Sending is off by default.** An invoice issued in `prod` is legally binding, and received invoices contain text written by others, which could try to manipulate an agent. If you add `--allow-send` after `mcp`, keep your host's confirmation for `send_invoice` turned on. For an agent that only reads, also use a KSeF token without permission to issue invoices.

The server has no access to your files, and the KSeF token is not shown to the model. Invoice contents are, so they reach your AI provider.

## Python API

| Method | Returns |
|---|---|
| `send_invoice(xml)` | `SentInvoice` with `ksef_number`, `session_reference` and `invoice_reference` |
| `get_invoice_status(session_reference, invoice_reference)` | `InvoiceStatus` |
| `get_upo(session_reference, invoice_reference)` | Receipt XML as `bytes` |
| `get_invoice(ksef_number)` | Invoice XML as `bytes` |
| `query_invoices(date_from, date_to, subject_type=...)` | `InvoicePage` with invoice summaries |
| `validate_invoice(xml)` (function) | List of problems, empty if valid |

### Errors

All errors inherit from `KsefError` and have `error_code` and `details`.

| Error | Meaning |
|---|---|
| `KsefInvoiceRejectedError` | KSeF processed the invoice and refused it, e.g. code `440` for a duplicate |
| `KsefValidationError` | KSeF rejected the request |
| `KsefAuthenticationError` | Wrong token or missing permission |
| `KsefRateLimitError` | Rate limit exceeded for longer than a minute |
| `KsefTimeoutError`, `KsefNetworkError` | No answer in time, or no connection |
| `KsefServerError` | Any other unexpected response |

If sending fails after the upload, **check before you send again**: `error.details` has the `session_reference` and `invoice_reference` to pass to `get_invoice_status`.

## Local development without KSeF

```bash
pip install "ksef-py[stub]"
ksef stub-server
```

Then point the client at it with `KSEF_BASE_URL=http://127.0.0.1:8000/v2`, or `base_url=` in Python. Any token works.

## Not supported

- Batch sessions, invoices with attachments and offline mode
- Signing in with a certificate (XAdES)
- Schemas other than FA(3)
- PDF: KSeF API 2.0 only returns XML
- Managing permissions, tokens and certificates

## Contributing

```bash
poetry install --all-extras
poetry run pytest
poetry run ruff check . && poetry run ruff format --check . && poetry run mypy ksef
```

`KSEF_E2E=1 poetry run pytest tests/test_e2e.py` sends an invoice through the real KSeF TEST environment, using a random company and a self-signed certificate.

## License

[MIT](LICENSE). The schemas in `ksef/xsd` come from the Ministry of Finance's [ksef-api](https://github.com/CIRFMF/ksef-api) repository, also under [MIT](ksef/xsd/LICENSE.txt).

This is an independent project, not affiliated with the Ministry of Finance.
