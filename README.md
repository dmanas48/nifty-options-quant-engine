# NIFTY Quant Engine

NIFTY Quant Engine is a Python project scaffold for paper-trading research and
decision support. It is intended to grow into a modular engine while keeping
broker access isolated behind the future Zerodha Kite CLI interface.

## Development stage

The project includes a basic application entry point and a Kite CLI subprocess
runner guarded by a strict read-only command allowlist. It passes argument
lists directly to the configured executable without using a shell. The policy
permits only verified read-oriented command patterns and rejects unknown or
write-oriented commands. `doctor` is allowed only with `--no-live`. No
authentication flow or automatic broker request is implemented; a caller must
explicitly invoke an allowlisted read command.

Python 3.14 or newer is required. No runtime dependencies are currently
required.

Run the entry point from the project root:

```powershell
python -m nifty_quant_engine
```

## Package layout

- `nifty_quant_engine.broker.kite_cli`: runs the installed Kite CLI as a local
  subprocess; it does not authenticate or issue broker requests by itself.
- `nifty_quant_engine.config`: reserved for project configuration.
- `nifty_quant_engine.data`: reserved for market and derived data handling.
- `nifty_quant_engine.database`: reserved for persistence.
- `tests`: package for future automated tests.
