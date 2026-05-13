# Changelog

All notable changes to this project are documented in this file.

The format is loosely based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [PEP 440](https://peps.python.org/pep-0440/) for versioning.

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
