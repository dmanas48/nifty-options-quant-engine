"""Mocked tests for the Kite CLI instrument-master loader."""

import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from nifty_quant_engine.broker.kite_cli.cli_runner import (
    KiteCLIRunner,
    KiteCLIResult,
)
from nifty_quant_engine.broker.kite_cli.instrument_loader import (
    InstrumentMasterLoadError,
    KiteInstrumentMasterLoader,
)


FIXTURE = Path(__file__).parent / "fixtures" / "synthetic_instrument_master.json"


def fixture_text() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def cli_result(stdout: str, *, returncode: int = 0) -> KiteCLIResult:
    return KiteCLIResult(
        command_category="market",
        returncode=returncode,
        stdout=stdout,
        stderr="",
        execution_duration=0.01,
        timed_out=False,
        success=returncode == 0,
    )


class KiteInstrumentMasterLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = Mock(spec=KiteCLIRunner)

    def test_loads_complete_master_using_json_cli_command(self) -> None:
        self.runner.run.return_value = cli_result(fixture_text())
        loader = KiteInstrumentMasterLoader(self.runner, timeout=90)

        master = loader.load()

        self.runner.run.assert_called_once_with(
            "market",
            ["market", "instruments", "--limit", "0"],
            json_mode=True,
            timeout=90,
        )
        self.assertEqual(master.envelope["endpoint"], "/instruments.json")
        self.assertEqual(master.envelope["limit"], 0)
        self.assertFalse(master.envelope["truncated"])
        self.assertEqual(len(master.records), len(master.envelope["records"]))
        self.assertEqual(master.records[0]["instrument_token"], 70001)
        self.assertIn("vendor_extension", master.records[1])

    def test_rejects_truncated_master(self) -> None:
        envelope = json.loads(fixture_text())
        envelope["truncated"] = True
        self.runner.run.return_value = cli_result(json.dumps(envelope))
        loader = KiteInstrumentMasterLoader(self.runner)

        with self.assertRaisesRegex(
            InstrumentMasterLoadError, "truncated or unverified"
        ):
            loader.load()

    def test_surfaces_cli_failure_without_exposing_secrets(self) -> None:
        self.runner.run.return_value = KiteCLIResult(
            command_category="market",
            returncode=2,
            stdout="",
            stderr="access_token=synthetic-loader-secret",
            execution_duration=0.01,
            timed_out=False,
            success=False,
        )
        loader = KiteInstrumentMasterLoader(self.runner)

        with self.assertRaises(InstrumentMasterLoadError) as raised:
            loader.load()

        self.assertNotIn("synthetic-loader-secret", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
