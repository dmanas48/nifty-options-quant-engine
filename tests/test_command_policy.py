"""Tests for the strict Kite CLI command policy."""

import unittest

from nifty_quant_engine.broker.kite_cli.command_policy import (
    CommandPolicyError,
    KiteCLICommandPolicy,
)


class KiteCLICommandPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = KiteCLICommandPolicy()

    def test_allows_verified_read_only_command_patterns(self) -> None:
        allowed = (
            ["market", "instruments", "--limit", "50"],
            ["market", "search", "NSE:infy", "--exchange", "NSE"],
            ["market", "resolve", "INFY"],
            ["market", "quote", "NSE:INFY"],
            ["market", "ohlc", "NSE:INFY"],
            ["market", "ltp", "NSE:INFY"],
            [
                "historical",
                "candles",
                "--instrument-token",
                "408065",
                "--interval",
                "day",
                "--from",
                "2024-01-01 09:15:00",
                "--to",
                "2024-01-02 15:30:00",
                "--oi",
            ],
            ["options", "chain", "NIFTY", "--expiry", "2024-01-25", "--strikes", "10"],
            [
                "stream",
                "ticks",
                "NSE:INFY",
                "--mode",
                "quote",
                "--limit",
                "10",
                "--timeout-seconds",
                "30",
            ],
        )

        for arguments in allowed:
            with self.subTest(arguments=arguments):
                self.policy.validate(arguments)

    def test_allows_full_instrument_master_limit(self) -> None:
        self.policy.validate(["market", "instruments", "--limit", "0"])

    def test_rejects_write_raw_and_unknown_command_families(self) -> None:
        rejected = (
            ["orders", "place", "NSE:INFY"],
            ["orders", "modify", "1234"],
            ["orders", "cancel", "1234"],
            ["gtt", "create", "NSE:INFY"],
            ["gtt", "modify", "1234"],
            ["request", "get", "user.margins"],
            ["arbitrary", "command"],
        )

        for arguments in rejected:
            with self.subTest(arguments=arguments):
                with self.assertRaises(CommandPolicyError):
                    self.policy.validate(arguments)

    def test_rejects_confirm_and_shell_operators(self) -> None:
        rejected = (
            ["market", "ltp", "NSE:INFY", "--confirm"],
            ["market", "ltp", "NSE:INFY", "--confirm=true"],
            ["market", "ltp", "NSE:INFY;orders", "place"],
            ["market", "ltp", "NSE:INFY", "&&", "orders", "place"],
            ["market", "ltp", "NSE:INFY", "|", "more"],
            ["market", "search", "NSE:INFY`whoami`"],
        )

        for arguments in rejected:
            with self.subTest(arguments=arguments):
                with self.assertRaises(CommandPolicyError):
                    self.policy.validate(arguments)

    def test_rejects_unsafe_or_unknown_options_and_unbounded_modes(self) -> None:
        rejected = (
            ["market", "instruments", "--out", "instruments.json"],
            ["market", "quote", "--instrument", "NSE:INFY"],
            ["historical", "candles", "--instrument-token", "1"],
            ["options", "chain", "NIFTY", "--watch"],
            ["stream", "ticks", "NSE:INFY", "--timeout-seconds", "0"],
            ["doctor"],
            ["doctor", "--no-live"],
            ["doctor", "--config", "secrets.toml"],
            ["market", "ltp", "NSE:INFY", "--json"],
        )

        for arguments in rejected:
            with self.subTest(arguments=arguments):
                with self.assertRaises(CommandPolicyError):
                    self.policy.validate(arguments)


if __name__ == "__main__":
    unittest.main()
