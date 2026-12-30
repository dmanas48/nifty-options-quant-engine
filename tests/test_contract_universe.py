"""Tests for independently buildable NIFTY option universes."""

import json
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from nifty_quant_engine.data.contract_universe import (
    build_nifty_option_universe,
)


FIXTURE = Path(__file__).parent / "fixtures" / "synthetic_instrument_master.json"


def synthetic_records() -> list[object]:
    envelope = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return envelope["records"]


class ContractUniverseTests(unittest.TestCase):
    def test_keeps_all_valid_nifty_calls_puts_strikes_and_expiries(self) -> None:
        universe = build_nifty_option_universe(
            synthetic_records(),
            as_of=date(2025, 1, 1),
        )

        self.assertEqual(universe.source_count, len(synthetic_records()))
        self.assertEqual(len(universe.contracts), 5)
        self.assertEqual(
            {contract.instrument_type for contract in universe.contracts},
            {"CE", "PE"},
        )
        self.assertEqual(
            universe.expiry_dates,
            (
                date(2025, 1, 2),
                date(2025, 1, 9),
                date(2025, 1, 30),
            ),
        )
        self.assertEqual(
            universe.strikes,
            (
                Decimal("17000.0"),
                Decimal("18000.0"),
                Decimal("20000.0"),
                Decimal("22000.0"),
            ),
        )
        self.assertEqual(
            {
                contract.expiry: contract.expiry_class
                for contract in universe.contracts
            },
            {
                date(2025, 1, 2): "weekly",
                date(2025, 1, 9): "weekly",
                date(2025, 1, 30): "monthly",
            },
        )

        metadata_contract = next(
            contract
            for contract in universe.contracts
            if contract.instrument_token == 70002
        )
        self.assertEqual(
            metadata_contract.metadata["vendor_extension"],
            {"marker": "synthetic-extra-metadata"},
        )

    def test_reports_invalid_excluded_and_duplicate_records(self) -> None:
        universe = build_nifty_option_universe(
            synthetic_records(),
            as_of=date(2025, 1, 1),
        )

        self.assertEqual(
            {issue.record_index for issue in universe.invalid_records},
            {8, 9, 12},
        )
        excluded_by_index = {
            issue.record_index: issue.reason
            for issue in universe.excluded_records
        }
        self.assertEqual(set(excluded_by_index), {5, 6, 7, 10, 11})
        self.assertIn("before as-of date", excluded_by_index[5])
        self.assertIn("underlying name is not NIFTY", excluded_by_index[6])
        self.assertIn("duplicate instrument token", excluded_by_index[10])
        self.assertIn("duplicate contract identity", excluded_by_index[11])

        self.assertEqual(len(universe.duplicate_instrument_tokens), 1)
        token_group = universe.duplicate_instrument_tokens[0]
        self.assertEqual(token_group.value, 70001)
        self.assertEqual(token_group.record_indices, (0, 10))
        self.assertEqual(len(universe.duplicate_contract_identities), 1)
        self.assertEqual(
            universe.duplicate_contract_identities[0].record_indices,
            (0, 11),
        )

    def test_as_of_date_excludes_expired_contracts_deterministically(self) -> None:
        universe = build_nifty_option_universe(
            synthetic_records(),
            as_of=date(2025, 1, 15),
        )

        self.assertEqual(universe.as_of, date(2025, 1, 15))
        self.assertEqual(
            {contract.expiry for contract in universe.contracts},
            {date(2025, 1, 30)},
        )
        self.assertTrue(all(
            contract.expiry >= universe.as_of
            for contract in universe.contracts
        ))


if __name__ == "__main__":
    unittest.main()
