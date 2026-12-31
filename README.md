# NIFTY Quant Engine

NIFTY Quant Engine is a Python project scaffold for paper-trading research and
decision support. It is intended to grow into a modular engine while keeping
broker access isolated behind the future Zerodha Kite CLI interface.

## Development stage

The project includes a basic application entry point and a Kite CLI subprocess
runner guarded by a strict read-only command allowlist. The configured
executable path must be absolute and end in `kite.exe`; existence and
launchability are checked when a command is run. The runner passes argument
lists directly to the executable with `shell=False` and `stdin` disconnected.
It defaults to a 30-second timeout, permits configured timeouts up to 300
seconds, and caps captured stdout and stderr at 1 MiB each (2 MiB combined).
The child is killed and reaped on timeout or output-limit violation. On
Windows, the runner starts the process suspended and assigns it to a
kill-on-close Job Object before resuming it; on POSIX it starts a separate
process group. Reader threads poll nonblocking pipes and use bounded shutdown
joins so inherited handles cannot stall the runner indefinitely. If Windows
Job Object assignment is unavailable in a restricted hosting environment,
the suspended child is terminated without being resumed. Output is decoded
with replacement for invalid UTF-8 and
sensitive values are redacted before results or diagnostics are returned.
Valid JSON formatting and JSONL record boundaries are preserved. The policy
permits only verified read-oriented command patterns and rejects unknown or
write-oriented commands; `doctor` is not currently allowlisted because its
no-live behavior has not been independently verified. No authentication flow
or automatic broker request is implemented; a caller must explicitly invoke
an allowlisted read command.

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
