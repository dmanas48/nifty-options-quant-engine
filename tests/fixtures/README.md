# Synthetic Kite CLI parser fixtures

Every file in this directory is synthetic test data created to exercise generic
JSON parsing, redaction, and error handling. These examples do not describe or
prove any real Kite CLI response schema.

`empty_output.txt` contains only whitespace so it is treated as empty output.

`synthetic_instrument_master.json` is a small synthetic instrument-master
envelope used to test filtering, validation, expiry classification, and
duplicate reporting. Its records and counts are not real broker data.
