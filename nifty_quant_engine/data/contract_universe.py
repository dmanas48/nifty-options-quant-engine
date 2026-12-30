"""Build a validated NIFTY option universe from instrument-master records.

Expiry classification uses the latest eligible listed expiry date in each
calendar month as monthly; earlier eligible dates in that month are weekly.
The as-of date is injectable so expiry filtering and classification are
deterministic in tests and offline analysis.

For duplicate groups that all qualify, the first source occurrence is the
canonical record and later occurrences are excluded with a reported issue.
If a token collides with a non-candidate or invalid record, the candidate is
excluded as ambiguous.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation


REQUIRED_OPTION_FIELDS = (
    "instrument_token",
    "tradingsymbol",
    "name",
    "exchange",
    "expiry",
    "strike",
    "tick_size",
    "lot_size",
    "instrument_type",
    "segment",
    "freeze_quantity",
    "max_order_quantity",
)

_CLASSIFICATION_FIELDS = ("exchange", "name", "instrument_type")
_TEXT_FIELDS = ("tradingsymbol", "name", "exchange", "instrument_type", "segment")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True, slots=True)
class NiftyOptionContract:
    """Validated option fields plus a copy of the complete original record."""

    instrument_token: int
    tradingsymbol: str
    name: str
    exchange: str
    expiry: date
    strike: Decimal
    tick_size: Decimal
    lot_size: int
    instrument_type: str
    segment: str
    expiry_class: str
    metadata: Mapping[str, object]

    @property
    def identity(self) -> tuple[str, str, date, Decimal, str]:
        return (
            self.exchange,
            self.name,
            self.expiry,
            self.strike,
            self.instrument_type,
        )


@dataclass(frozen=True, slots=True)
class RecordIssue:
    """A record that was invalid or excluded, with its source index and data."""

    record_index: int
    reason: str
    record: object


@dataclass(frozen=True, slots=True)
class DuplicateGroup:
    """All source indices sharing one token or contract identity."""

    kind: str
    value: object
    record_indices: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class ContractUniverse:
    """NIFTY option contracts and a complete audit of filtered input records."""

    as_of: date
    source_count: int
    contracts: tuple[NiftyOptionContract, ...]
    invalid_records: tuple[RecordIssue, ...]
    excluded_records: tuple[RecordIssue, ...]
    duplicate_instrument_tokens: tuple[DuplicateGroup, ...]
    duplicate_contract_identities: tuple[DuplicateGroup, ...]

    @property
    def expiry_dates(self) -> tuple[date, ...]:
        return tuple(sorted({contract.expiry for contract in self.contracts}))

    @property
    def strikes(self) -> tuple[Decimal, ...]:
        return tuple(sorted({contract.strike for contract in self.contracts}))


def build_nifty_option_universe(
    records: Iterable[object],
    *,
    as_of: date | None = None,
) -> ContractUniverse:
    """Validate, classify, and audit all records without hardcoded counts."""
    if as_of is None:
        as_of = date.today()
    elif not isinstance(as_of, date) or isinstance(as_of, datetime):
        raise TypeError("as_of must be a date")

    source_records = list(records)
    invalid_records: list[RecordIssue] = []
    excluded_records: list[RecordIssue] = []
    token_indices: dict[int, list[int]] = defaultdict(list)
    candidate_contracts: dict[int, NiftyOptionContract] = {}
    identity_indices: dict[
        tuple[str, str, date, Decimal, str], list[int]
    ] = defaultdict(list)

    for index, source_record in enumerate(source_records):
        if not isinstance(source_record, Mapping):
            invalid_records.append(
                RecordIssue(index, "record is not an object", source_record)
            )
            continue

        record = dict(source_record)
        token = _parse_integer(record.get("instrument_token"))
        if token is not None and token > 0:
            token_indices[token].append(index)

        classification_values = {
            field: record.get(field) for field in _CLASSIFICATION_FIELDS
        }
        missing_classification = [
            field
            for field, value in classification_values.items()
            if not isinstance(value, str) or not value.strip()
        ]
        if missing_classification:
            invalid_records.append(
                RecordIssue(
                    index,
                    "missing or invalid classification fields: "
                    + ", ".join(missing_classification),
                    record,
                )
            )
            continue

        exchange = str(record["exchange"]).strip().upper()
        name = str(record["name"]).strip().upper()
        instrument_type = str(record["instrument_type"]).strip().upper()
        outside_reasons = []
        if exchange != "NFO":
            outside_reasons.append("exchange is not NFO")
        if name != "NIFTY":
            outside_reasons.append("underlying name is not NIFTY")
        if instrument_type not in {"CE", "PE"}:
            outside_reasons.append("instrument type is not CE or PE")
        if outside_reasons:
            excluded_records.append(
                RecordIssue(
                    index,
                    "; ".join(outside_reasons),
                    record,
                )
            )
            continue

        contract, errors = _validated_contract_fields(record)
        if errors:
            invalid_records.append(
                RecordIssue(index, "; ".join(errors), record)
            )
            continue
        if contract is None:
            invalid_records.append(
                RecordIssue(index, "record could not be validated", record)
            )
            continue
        identity_indices[contract.identity].append(index)
        if contract.expiry < as_of:
            excluded_records.append(
                RecordIssue(
                    index,
                    f"expiry {contract.expiry.isoformat()} is before "
                    f"as-of date {as_of.isoformat()}",
                    record,
                )
            )
            continue

        candidate_contracts[index] = contract

    duplicate_tokens = tuple(
        DuplicateGroup("instrument_token", token, tuple(indices))
        for token, indices in sorted(token_indices.items())
        if len(indices) > 1
    )
    duplicate_identities = tuple(
        DuplicateGroup("contract_identity", identity, tuple(indices))
        for identity, indices in identity_indices.items()
        if len(indices) > 1
    )
    duplicate_token_indices: set[int] = set()
    for group in duplicate_tokens:
        candidate_indices = [
            index
            for index in group.record_indices
            if index in candidate_contracts
        ]
        if not candidate_indices:
            continue
        if len(candidate_indices) != len(group.record_indices):
            duplicate_token_indices.update(candidate_indices)
        else:
            duplicate_token_indices.update(candidate_indices[1:])
    duplicate_identity_indices: set[int] = set()
    for group in duplicate_identities:
        duplicate_identity_indices.update(
            index
            for index in group.record_indices[1:]
            if index in candidate_contracts
        )
    duplicate_indices = duplicate_token_indices | duplicate_identity_indices

    eligible = []
    for index, contract in candidate_contracts.items():
        if index in duplicate_indices:
            reasons = []
            if index in duplicate_token_indices:
                reasons.append("duplicate instrument token")
            if index in duplicate_identity_indices:
                reasons.append("duplicate contract identity")
            excluded_records.append(
                RecordIssue(
                    index,
                    "; ".join(reasons),
                    dict(source_records[index]),
                )
            )
        else:
            eligible.append(contract)

    monthly_expiries = _last_expiry_by_month(
        contract.expiry for contract in eligible
    )
    classified = tuple(
        replace(
            contract,
            expiry_class=(
                "monthly" if contract.expiry in monthly_expiries else "weekly"
            ),
        )
        for contract in eligible
    )
    return ContractUniverse(
        as_of=as_of,
        source_count=len(source_records),
        contracts=classified,
        invalid_records=tuple(invalid_records),
        excluded_records=tuple(excluded_records),
        duplicate_instrument_tokens=duplicate_tokens,
        duplicate_contract_identities=duplicate_identities,
    )


def _validated_contract_fields(
    record: dict[str, object],
) -> tuple[NiftyOptionContract | None, list[str]]:
    errors = [
        f"missing required field {field}"
        for field in REQUIRED_OPTION_FIELDS
        if field not in record
    ]
    if errors:
        return None, errors

    for field in _TEXT_FIELDS:
        value = record[field]
        if not isinstance(value, str) or not value.strip():
            errors.append(f"invalid {field}")

    token = _parse_integer(record["instrument_token"])
    if token is None or token <= 0:
        errors.append("invalid instrument_token")
    lot_size = _parse_integer(record["lot_size"])
    if lot_size is None or lot_size <= 0:
        errors.append("invalid lot_size")

    strike = _parse_decimal(record["strike"])
    if strike is None or strike < 0:
        errors.append("invalid strike")
    tick_size = _parse_decimal(record["tick_size"])
    if tick_size is None or tick_size <= 0:
        errors.append("invalid tick_size")

    expiry = _parse_expiry(record["expiry"])
    if expiry is None:
        errors.append("invalid expiry")

    for field in ("freeze_quantity", "max_order_quantity"):
        value = record[field]
        if value is not None:
            parsed = _parse_integer(value)
            if parsed is None or parsed < 0:
                errors.append(f"invalid {field}")

    if errors:
        return None, errors

    assert token is not None
    assert lot_size is not None
    assert strike is not None
    assert tick_size is not None
    assert expiry is not None
    exchange = str(record["exchange"]).strip().upper()
    name = str(record["name"]).strip().upper()
    instrument_type = str(record["instrument_type"]).strip().upper()
    return (
        NiftyOptionContract(
            instrument_token=token,
            tradingsymbol=str(record["tradingsymbol"]).strip(),
            name=name,
            exchange=exchange,
            expiry=expiry,
            strike=strike,
            tick_size=tick_size,
            lot_size=lot_size,
            instrument_type=instrument_type,
            segment=str(record["segment"]).strip(),
            expiry_class="",
            metadata=dict(record),
        ),
        [],
    )


def _parse_integer(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        return int(value)
    return None


def _parse_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def _parse_expiry(value: object) -> date | None:
    if not isinstance(value, str) or _ISO_DATE.fullmatch(value) is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _last_expiry_by_month(expiries: Iterable[date]) -> set[date]:
    last_by_month: dict[tuple[int, int], date] = {}
    for expiry in expiries:
        month = (expiry.year, expiry.month)
        if month not in last_by_month or expiry > last_by_month[month]:
            last_by_month[month] = expiry
    return set(last_by_month.values())
