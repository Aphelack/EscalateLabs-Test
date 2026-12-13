"""CLI entrypoint and CSV serialization for the trade ledger pipeline."""

import argparse
import csv
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Sequence

from .fx import FxRateResolver
from .models import Anomaly, LedgerEntry, PnlSummary, RawTrade
from .parsers import parse_broker_a, parse_broker_b, parse_broker_c
from .pnl import compute_fifo_pnl, deduplicate_trades, enrich_with_fx

LEDGER_COLUMNS = [
    "trade_id",
    "broker",
    "executed_at_utc",
    "ticker",
    "side",
    "quantity",
    "price",
    "currency",
    "fee",
    "price_usd",
    "fee_usd",
    "fx_rate",
    "fx_date",
    "source_file",
    "source_row",
]

PNL_COLUMNS = [
    "ticker",
    "buys",
    "sells",
    "quantity_bought",
    "quantity_sold",
    "realized_pnl_usd",
    "fees_usd",
    "open_quantity",
]

ANOMALIES_COLUMNS = ["source_file", "source_row", "reason", "raw"]


def _format_fixed(value: Decimal, decimals: int) -> str:
    """Round a Decimal only at output serialization time."""
    quantum = Decimal(10) ** -decimals
    return f"{value.quantize(quantum, rounding=ROUND_HALF_UP):f}"


def _format_plain_decimal(value: Decimal) -> str:
    """Format an unrounded quantity/price/fee cleanly without scientific notation."""
    normalized = value.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _write_ledger_csv(path: Path, entries: list[LedgerEntry]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(LEDGER_COLUMNS)
        for e in entries:
            writer.writerow(
                [
                    e.trade_id,
                    e.broker,
                    e.executed_at_utc,
                    e.ticker,
                    e.side,
                    _format_plain_decimal(e.quantity),
                    _format_plain_decimal(e.price),
                    e.currency,
                    _format_plain_decimal(e.fee),
                    _format_fixed(e.price_usd, 4),
                    _format_fixed(e.fee_usd, 4),
                    _format_fixed(e.fx_rate, 6),
                    e.fx_date,
                    e.source_file,
                    e.source_row,
                ]
            )


def _write_pnl_csv(path: Path, summaries: list[PnlSummary]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(PNL_COLUMNS)
        for s in summaries:
            writer.writerow(
                [
                    s.ticker,
                    s.buys,
                    s.sells,
                    _format_plain_decimal(s.quantity_bought),
                    _format_plain_decimal(s.quantity_sold),
                    _format_fixed(s.realized_pnl_usd, 2),
                    _format_fixed(s.fees_usd, 2),
                    _format_plain_decimal(s.open_quantity),
                ]
            )


def _write_anomalies_csv(path: Path, anomalies: list[Anomaly]) -> None:
    ordered = sorted(anomalies, key=lambda a: (a.source_file, a.source_row, a.reason))
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(ANOMALIES_COLUMNS)
        for a in ordered:
            writer.writerow([a.source_file, a.source_row, a.reason, a.raw])


def run_pipeline(
    input_dir: Path,
    out_dir: Path,
    *,
    fx_resolver: FxRateResolver | None = None,
) -> tuple[list[LedgerEntry], list[PnlSummary], list[Anomaly]]:
    """Run parsing, deduplication, FX conversion, FIFO P&L, and CSV export."""
    parsers = (
        ("broker_a.csv", parse_broker_a),
        ("broker_b.csv", parse_broker_b),
        ("broker_c.json", parse_broker_c),
    )

    all_trades: list[RawTrade] = []
    all_anomalies: list[Anomaly] = []

    for filename, parser in parsers:
        file_path = input_dir / filename
        if not file_path.exists():
            continue
        trades, anomalies = parser(file_path)
        all_trades.extend(trades)
        all_anomalies.extend(anomalies)

    kept_trades, dup_anomalies = deduplicate_trades(all_trades)
    all_anomalies.extend(dup_anomalies)

    resolver = fx_resolver or FxRateResolver()
    ledger_entries = enrich_with_fx(kept_trades, resolver)
    pnl_summaries, fifo_anomalies = compute_fifo_pnl(ledger_entries)
    all_anomalies.extend(fifo_anomalies)

    out_dir.mkdir(parents=True, exist_ok=True)
    _write_ledger_csv(out_dir / "ledger.csv", ledger_entries)
    _write_pnl_csv(out_dir / "pnl.csv", pnl_summaries)
    _write_anomalies_csv(out_dir / "anomalies.csv", all_anomalies)

    return ledger_entries, pnl_summaries, all_anomalies


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Merge broker exports into a clean USD ledger and FIFO P&L.")
    parser.add_argument("--input", required=True, type=Path, help="Input directory containing broker exports")
    parser.add_argument("--out", required=True, type=Path, help="Output directory for ledger, pnl, and anomalies CSVs")
    args = parser.parse_args(argv)

    run_pipeline(args.input, args.out)
    return 0
