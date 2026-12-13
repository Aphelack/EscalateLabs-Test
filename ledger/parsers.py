"""Parsers and field validators for broker A, B, and C exports."""

import csv
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .models import KNOWN_CURRENCIES, Anomaly, RawTrade

_SIDE_MAP = {
    "BUY": "BUY",
    "B": "BUY",
    "SELL": "SELL",
    "S": "SELL",
}


def normalize_ticker(raw_symbol: object) -> str:
    """Return uppercase ticker without exchange suffix, or empty string if missing."""
    if raw_symbol is None:
        return ""
    cleaned = str(raw_symbol).strip().upper()
    if not cleaned:
        return ""
    return cleaned.split(".", 1)[0].strip()


def normalize_side(raw_side: object) -> str | None:
    """Normalize BUY/SELL variants, returning None for unknown sides."""
    if raw_side is None:
        return None
    return _SIDE_MAP.get(str(raw_side).strip().upper())


def parse_decimal(raw_value: object, *, eu_style: bool = False) -> Decimal | None:
    """Parse a finite Decimal; return None if unparseable or non-finite."""
    if raw_value is None or isinstance(raw_value, bool):
        return None
    text = str(raw_value).strip()
    if not text:
        return None
    if eu_style:
        text = text.replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
        text = text.replace(",", ".")
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    return value


def parse_fee(raw_fee: object, *, eu_style: bool = False) -> tuple[Decimal | None, bool]:
    """Parse fee, treating missing/blank as 0. Returns (value, is_valid)."""
    if raw_fee is None or str(raw_fee).strip() == "":
        return Decimal("0"), True
    parsed = parse_decimal(raw_fee, eu_style=eu_style)
    if parsed is None:
        return None, False
    return parsed, True


def _validate_and_build_trade(
    *,
    broker: str,
    source_file: str,
    source_row: int,
    raw_text: str,
    executed_at: datetime | None,
    raw_ticker: object,
    raw_side: object,
    raw_currency: object,
    raw_qty: object,
    raw_price: object,
    raw_fee: object,
    eu_numbers: bool = False,
) -> tuple[RawTrade | None, Anomaly | None]:
    """Validate normalized fields and construct either a RawTrade or an Anomaly."""
    if executed_at is None:
        return None, Anomaly(source_file, source_row, "bad_date", raw_text)

    ticker = normalize_ticker(raw_ticker)
    if not ticker:
        return None, Anomaly(source_file, source_row, "missing_ticker", raw_text)

    side = normalize_side(raw_side)
    if side is None:
        return None, Anomaly(source_file, source_row, "bad_side", raw_text)

    currency = str(raw_currency or "").strip().upper()
    if currency not in KNOWN_CURRENCIES:
        return None, Anomaly(source_file, source_row, "unknown_currency", raw_text)

    quantity = parse_decimal(raw_qty, eu_style=eu_numbers)
    price = parse_decimal(raw_price, eu_style=eu_numbers)
    fee, fee_ok = parse_fee(raw_fee, eu_style=eu_numbers)
    if quantity is None or price is None or not fee_ok:
        return None, Anomaly(source_file, source_row, "unparseable_number", raw_text)

    if quantity <= 0:
        return None, Anomaly(source_file, source_row, "non_positive_quantity", raw_text)
    if price <= 0:
        return None, Anomaly(source_file, source_row, "non_positive_price", raw_text)

    return (
        RawTrade(
            broker=broker,
            source_file=source_file,
            source_row=source_row,
            executed_at=executed_at,
            ticker=ticker,
            side=side,
            quantity=quantity,
            price=price,
            currency=currency,
            fee=fee,
            raw=raw_text,
        ),
        None,
    )


def _parse_date_only(raw_date: str, fmt: str) -> datetime | None:
    """Parse a date-only string into UTC midnight."""
    try:
        return datetime.strptime(raw_date.strip(), fmt).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_iso_timestamp(raw_ts: object) -> datetime | None:
    """Parse an ISO-8601 timestamp with offset or Z into UTC."""
    if raw_ts is None:
        return None
    text = str(raw_ts).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_csv_broker(
    path: Path,
    *,
    broker: str,
    delimiter: str,
    date_fmt: str,
    eu_numbers: bool,
    fixed_currency: str | None = None,
) -> tuple[list[RawTrade], list[Anomaly]]:
    """Shared CSV parser for Broker A and Broker B formats."""
    trades: list[RawTrade] = []
    anomalies: list[Anomaly] = []
    source_file = path.name

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for line_no, raw_line in enumerate(handle, start=1):
            raw_text = raw_line.rstrip("\r\n")
            if line_no == 1 or not raw_text.strip():
                continue

            row = next(csv.reader([raw_text], delimiter=delimiter))
            if fixed_currency is not None:
                if len(row) != 6:
                    anomalies.append(Anomaly(source_file, line_no, "unparseable_number", raw_text))
                    continue
                raw_date, raw_ticker, raw_side, raw_qty, raw_price, raw_fee = row
                raw_currency = fixed_currency
            else:
                if len(row) != 7:
                    anomalies.append(Anomaly(source_file, line_no, "unparseable_number", raw_text))
                    continue
                raw_date, raw_ticker, raw_side, raw_qty, raw_price, raw_currency, raw_fee = row

            trade, anomaly = _validate_and_build_trade(
                broker=broker,
                source_file=source_file,
                source_row=line_no,
                raw_text=raw_text,
                executed_at=_parse_date_only(raw_date, date_fmt),
                raw_ticker=raw_ticker,
                raw_side=raw_side,
                raw_currency=raw_currency,
                raw_qty=raw_qty,
                raw_price=raw_price,
                raw_fee=raw_fee,
                eu_numbers=eu_numbers,
            )
            if anomaly is not None:
                anomalies.append(anomaly)
            elif trade is not None:
                trades.append(trade)

    return trades, anomalies


def parse_broker_a(path: Path) -> tuple[list[RawTrade], list[Anomaly]]:
    """Parse Broker A US-style CSV export."""
    return _parse_csv_broker(
        path,
        broker="A",
        delimiter=",",
        date_fmt="%m/%d/%Y",
        eu_numbers=False,
        fixed_currency="USD",
    )


def parse_broker_b(path: Path) -> tuple[list[RawTrade], list[Anomaly]]:
    """Parse Broker B EU-style semicolon CSV export."""
    return _parse_csv_broker(
        path,
        broker="B",
        delimiter=";",
        date_fmt="%d.%m.%Y",
        eu_numbers=True,
        fixed_currency=None,
    )


def parse_broker_c(path: Path) -> tuple[list[RawTrade], list[Anomaly]]:
    """Parse Broker C JSON export with nested orders and fills."""
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    source_file = path.name
    trades: list[RawTrade] = []
    anomalies: list[Anomaly] = []

    fill_index = 0
    for order in payload.get("orders", []):
        raw_ticker = order.get("symbol")
        raw_side = order.get("side")
        raw_currency = order.get("currency")
        for fill in order.get("fills", []):
            fill_index += 1
            raw_text = json.dumps(fill, ensure_ascii=False)
            trade, anomaly = _validate_and_build_trade(
                broker="C",
                source_file=source_file,
                source_row=fill_index,
                raw_text=raw_text,
                executed_at=_parse_iso_timestamp(fill.get("executed_at")),
                raw_ticker=raw_ticker,
                raw_side=raw_side,
                raw_currency=raw_currency,
                raw_qty=fill.get("quantity"),
                raw_price=fill.get("price"),
                raw_fee=fill.get("fee"),
                eu_numbers=False,
            )
            if anomaly is not None:
                anomalies.append(anomaly)
            elif trade is not None:
                trades.append(trade)

    return trades, anomalies
