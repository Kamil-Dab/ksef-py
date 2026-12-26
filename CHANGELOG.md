# Changelog

All notable changes to this project are documented in this file.

The format is loosely based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [PEP 440](https://peps.python.org/pep-0440/) for versioning.

## [0.2.0]

First version that works with the real KSeF. Rewritten for KSeF API 2.0; not compatible with earlier versions.

### Added
- Sign-in with a KSeF token, with automatic refresh.
- Invoice encryption (AES-256-CBC, RSA-OAEP) and waiting for the KSeF number.
- `get_upo`, `query_invoices` and the `upo` and `list` commands.
- Offline validation against the official FA(3) schema.
- MCP server for AI agents: `ksef mcp`, installed with `ksef-py[mcp]`.
- `--json` output in `send`, `status`, `list` and `validate`.
- The `demo` environment.
- End-to-end test against the KSeF TEST environment.

### Changed
- `KsefClient` takes a KSeF `token` instead of `token_path`.
- `send_invoice` returns `SentInvoice` instead of a string.
- `get_status(ksef_number)` is now `get_invoice_status(session_reference, invoice_reference)`.
- `download(...)` is now `get_invoice(ksef_number)` and returns the XML.
- The stub server implements the API 2.0 endpoints and is installed with `ksef-py[stub]`.
- Python 3.10 or newer is required.

### Removed
- PDF download, which API 2.0 does not offer.
- Placeholder schemas and the script that updated them.

## [0.1.0a2] — 2026-05-13

### Added
- `examples/quickstart.py` and `examples/sample_invoice_FA3.xml` — minimal sync entry point with a real FA(3) invoice.
- README troubleshooting section (REPL `await`, token directory, 307 redirects).
- README table of KSeF environments (prod / demo / test) with URLs and auth requirements.
- `tokens/` and `*.jwt` added to `.gitignore`.
- `LICENSE` file (MIT) and this `CHANGELOG.md`.

### Changed
- `KsefClient` authentication refactored to the API v2 flow: `auth/challenge` → `auth/ksef-token` → status poll → `auth/token/redeem`.
- `KsefClient.send_invoice` refactored to the v2 sessions flow: open online session → upload encrypted invoice → close session → fetch KSeF number.
- `KsefClient.get_status` and `KsefClient.download` switched to the v2 `/invoices/ksef/{ksefNumber}` endpoint.
- `KSEF_CONFIGS` base URLs moved from `/api` to `/api/v2`.
- Stub server endpoints renamed from `/v1/*` to `/v2/*`.

### Known Limitations
- The v2 auth and send flows use placeholder values for the encryption layer
  (`simulated_encrypted_token`, `simulated_key`, `simulated_iv`). The library
  is fully exercisable end-to-end against the bundled stub server, but it
  will **not** authenticate against the real KSeF API until proper RSA key
  wrap and AES invoice encryption are implemented (planned for the next
  release).

## [0.0.1a1]

Initial alpha — REST client skeleton, CLI commands, Pydantic models, stub server.
