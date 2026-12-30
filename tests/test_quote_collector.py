"""Mocked tests for the read-only Kite CLI quote collector."""

import json
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import Mock

from nifty_quant_engine.broker.kite_cli.cli_runner import (
    KiteCLIRunner,
    KiteCLIResult,
)
from nifty_quant_engine.broker.kite_cli.quote_collector import (
    KiteQuoteCollector,
    QuoteBatchStatus,
    QuoteInstrument,
)


def instrument(token: int) -> QuoteInstrument:
    return QuoteInstrument(
        instrument_token=token,
        trading_symbol=f"NIFTY25JAN{token}CE",
        exchange="NFO",
        underlying="NIFTY",
        expiry=date(2025, 1, 30),
        strike=Decimal(token),
        option_type="CE",
    )


def cli_result(
    stdout: str,
    *,
    returncode: int | None = 0,
    stderr: str = "",
    timed_out: bool = False,
) -> KiteCLIResult:
    return KiteCLIResult(
        command_category="market",
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        execution_duration=0.01,
        timed_out=timed_out,
        success=returncode == 0 and not timed_out,
    )


class KiteQuoteCollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = Mock(spec=KiteCLIRunner)
        self.runner.run.return_value = cli_result('{"opaque": true}')

    def collector(self, **kwargs: object) -> KiteQuoteCollector:
        return KiteQuoteCollector(
            self.runner,
            requests_per_second=100,
            sleep=lambda _: None,
            **kwargs,
        )

    def test_requires_an_explicit_configured_request_rate(self) -> None:
        with self.assertRaisesRegex(ValueError, "explicit"):
            KiteQuoteCollector(self.runner)

    def test_chunks_full_input_and_uses_only_read_only_quote_command(self) -> None:
        contracts = tuple(instrument(token) for token in range(1, 502))
        parser = lambda _payload, requested: {
            contract.instrument_token: {"opaque": True}
            for contract in requested
        }
        collector = self.collector(validated_response_parser=parser)

        result = collector.collect(contracts)

        self.assertEqual(len(result.batches), 2)
        self.assertEqual(
            [len(batch.requested_instruments) for batch in result.batches],
            [500, 1],
        )
        self.assertEqual(
            [batch.batch_number for batch in result.batches],
            [1, 2],
        )
        self.assertTrue(all(
            batch.status is QuoteBatchStatus.SUCCESS
            for batch in result.batches
        ))
        self.assertEqual(len(result.quotes), 501)
        for call, batch in zip(self.runner.run.call_args_list, result.batches):
            args = call.args
            self.assertEqual(args[0], "market")
            self.assertEqual(args[1][0:2], ["market", "quote"])
            self.assertLessEqual(len(args[1]) - 2, 500)
            self.assertTrue(call.kwargs["json_mode"])
            self.assertEqual(
                tuple(args[1][2:]),
                tuple(item.cli_symbol for item in batch.requested_instruments),
            )
        self.assertTrue(result.started_at <= result.ended_at)
        self.assertTrue(all(
            batch.started_at <= batch.ended_at for batch in result.batches
        ))

    def test_unvalidated_response_stays_opaque_and_is_not_called_a_quote(self) -> None:
        result = self.collector().collect((instrument(1),))

        batch = result.batches[0]
        self.assertIs(
            batch.status,
            QuoteBatchStatus.RESPONSE_SCHEMA_UNVALIDATED,
        )
        self.assertFalse(batch.response_schema_validated)
        self.assertEqual(batch.response_payload, {"opaque": True})
        self.assertEqual(batch.quotes, ())
        self.assertEqual(batch.missing_instruments, ())

    def test_parser_preserves_contract_identity_and_detects_missing_quotes(self) -> None:
        requested = (instrument(1), instrument(2))
        parser = lambda _payload, _requested: {1: {"opaque": "quote"}}

        batch = self.collector(
            validated_response_parser=parser
        ).collect(requested).batches[0]

        self.assertIs(batch.status, QuoteBatchStatus.INCOMPLETE_RESPONSE)
        self.assertTrue(batch.response_schema_validated)
        self.assertEqual(batch.quotes[0].instrument, requested[0])
        self.assertEqual(batch.quotes[0].payload, {"opaque": "quote"})
        self.assertEqual(batch.missing_instruments, (requested[1],))

    def test_reports_timeout_nonzero_exit_and_malformed_json(self) -> None:
        cases = (
            (
                cli_result("", returncode=None, timed_out=True),
                QuoteBatchStatus.TIMED_OUT,
            ),
            (
                cli_result("", returncode=2, stderr="CLI failed"),
                QuoteBatchStatus.PROCESS_ERROR,
            ),
            (
                cli_result("{malformed"),
                QuoteBatchStatus.MALFORMED_JSON,
            ),
        )
        for response, expected_status in cases:
            with self.subTest(status=expected_status):
                self.runner.run.return_value = response
                batch = self.collector().collect((instrument(1),)).batches[0]
                self.assertIs(batch.status, expected_status)
                self.assertEqual(batch.attempts, 1)

    def test_retries_rate_limits_with_bounded_exponential_jitter(self) -> None:
        self.runner.run.side_effect = [
            cli_result("", returncode=1, stderr="HTTP 429 Too Many Requests"),
            cli_result("", returncode=1, stderr="rate limit exceeded"),
            cli_result("", returncode=1, stderr="HTTP 429"),
        ]
        delays: list[float] = []
        now = [0.0]

        def sleep(seconds: float) -> None:
            delays.append(seconds)
            now[0] += seconds

        collector = KiteQuoteCollector(
            self.runner,
            requests_per_second=100,
            max_retries=2,
            base_backoff_seconds=1,
            max_backoff_seconds=5,
            sleep=sleep,
            jitter_source=lambda: 0.5,
            monotonic=lambda: now[0],
        )

        batch = collector.collect((instrument(1),)).batches[0]

        self.assertIs(batch.status, QuoteBatchStatus.RATE_LIMITED)
        self.assertEqual(batch.attempts, 3)
        self.assertEqual(self.runner.run.call_count, 3)
        self.assertEqual(delays, [0.5, 1.0])

    def test_incomplete_mapping_does_not_replace_missing_data_with_zero(self) -> None:
        self.runner.run.return_value = cli_result(json.dumps({"opaque": 1}))
        parser = lambda _payload, _requested: {1: None, 2: {"price": 0}}

        batch = self.collector(
            validated_response_parser=parser
        ).collect((instrument(1), instrument(2))).batches[0]

        self.assertIs(batch.status, QuoteBatchStatus.INCOMPLETE_RESPONSE)
        self.assertEqual(batch.missing_instruments, (instrument(1),))
        self.assertEqual(batch.quotes[0].instrument, instrument(2))
        self.assertEqual(batch.quotes[0].payload, {"price": 0})

    def test_rejects_unrequested_instrument_tokens_from_validated_parser(self) -> None:
        parser = lambda _payload, _requested: {999: {"opaque": "quote"}}

        batch = self.collector(
            validated_response_parser=parser
        ).collect((instrument(1),)).batches[0]

        self.assertIs(batch.status, QuoteBatchStatus.INVALID_RESPONSE_SCHEMA)
        self.assertEqual(batch.unexpected_instrument_tokens, (999,))
        self.assertEqual(batch.missing_instruments, (instrument(1),))
        self.assertEqual(batch.quotes, ())

    def test_rate_limiter_paces_requests_using_explicit_configuration(self) -> None:
        now = [0.0]
        delays: list[float] = []

        def sleep(seconds: float) -> None:
            delays.append(seconds)
            now[0] += seconds

        collector = KiteQuoteCollector(
            self.runner,
            requests_per_second=2,
            sleep=sleep,
            monotonic=lambda: now[0],
        )

        collector.collect(tuple(instrument(token) for token in range(1, 502)))

        self.assertEqual(delays, [0.5])


if __name__ == "__main__":
    unittest.main()
