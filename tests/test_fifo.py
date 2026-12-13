"""Unit tests for FX resolution, cross-broker FIFO P&L, and CSV pipeline output."""

import csv
from datetime import date, datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from ledger.cli import run_pipeline
from ledger.fx import FxRateResolver
from ledger.models import RawTrade
from ledger.pnl import compute_fifo_pnl, enrich_with_fx


class TestFxAndFifo(unittest.TestCase):
    def test_fx_weekend_fallback_and_single_fetch(self) -> None:
        calls: list[tuple[date, date]] = []

        def fake_fetcher(start: date, end: date) -> dict[str, dict[str, Decimal]]:
            calls.append((start, end))
            return {
                "2026-04-02": {"EUR": Decimal("1.1525")},
                "2026-04-07": {"EUR": Decimal("1.1557")},
            }

        resolver = FxRateResolver(fetcher=fake_fetcher, lookback_days=7)
        resolver.preload([date(2026, 4, 6), date(2026, 4, 7)])

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], (date(2026, 3, 30), date(2026, 4, 7)))

        eur_rate, eur_date = resolver.resolve("EUR", date(2026, 4, 6))
        self.assertEqual(eur_date, "2026-04-02")
        self.assertEqual(eur_rate, Decimal("1.1525"))

        usd_rate, usd_date = resolver.resolve("USD", date(2026, 4, 6))
        self.assertEqual(usd_date, "2026-04-06")
        self.assertEqual(usd_rate, Decimal("1"))

    def test_cross_broker_fifo_and_sell_exceeds_holdings(self) -> None:
        resolver = FxRateResolver(
            rates_by_date={
                "2026-04-01": {"EUR": Decimal("2")},
                "2026-04-02": {"EUR": Decimal("2")},
                "2026-04-03": {"EUR": Decimal("2")},
            }
        )
        trades = [
            RawTrade(
                broker="A",
                source_file="broker_a.csv",
                source_row=2,
                executed_at=datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc),
                ticker="AAPL",
                side="BUY",
                quantity=Decimal("10"),
                price=Decimal("100"),
                currency="USD",
                fee=Decimal("1"),
                raw="buy1",
            ),
            RawTrade(
                broker="B",
                source_file="broker_b.csv",
                source_row=2,
                executed_at=datetime(2026, 4, 2, 0, 0, tzinfo=timezone.utc),
                ticker="AAPL",
                side="BUY",
                quantity=Decimal("5"),
                price=Decimal("60"),  # 120 USD at fx_rate=2
                currency="EUR",
                fee=Decimal("1"),  # 2 USD at fx_rate=2
                raw="buy2",
            ),
            RawTrade(
                broker="A",
                source_file="broker_a.csv",
                source_row=3,
                executed_at=datetime(2026, 4, 3, 0, 0, tzinfo=timezone.utc),
                ticker="AAPL",
                side="SELL",
                quantity=Decimal("12"),
                price=Decimal("130"),
                currency="USD",
                fee=Decimal("2"),
                raw="sell1",
            ),
            RawTrade(
                broker="C",
                source_file="broker_c.json",
                source_row=1,
                executed_at=datetime(2026, 4, 4, 0, 0, tzinfo=timezone.utc),
                ticker="TSLA",
                side="BUY",
                quantity=Decimal("3"),
                price=Decimal("200"),
                currency="USD",
                fee=Decimal("1"),
                raw="tsla_buy1",
            ),
            RawTrade(
                broker="C",
                source_file="broker_c.json",
                source_row=2,
                executed_at=datetime(2026, 4, 5, 0, 0, tzinfo=timezone.utc),
                ticker="TSLA",
                side="SELL",
                quantity=Decimal("5"),
                price=Decimal("220"),
                currency="USD",
                fee=Decimal("1"),
                raw="tsla_sell_short",
            ),
            RawTrade(
                broker="C",
                source_file="broker_c.json",
                source_row=3,
                executed_at=datetime(2026, 4, 6, 0, 0, tzinfo=timezone.utc),
                ticker="TSLA",
                side="BUY",
                quantity=Decimal("4"),
                price=Decimal("210"),
                currency="USD",
                fee=Decimal("1"),
                raw="tsla_buy2",
            ),
        ]

        entries = enrich_with_fx(trades, resolver)
        summaries, anomalies = compute_fifo_pnl(entries)

        by_ticker = {s.ticker: s for s in summaries}

        # AAPL: 10*(130-100) + 2*(130-120) - (1 + 2 + 2) = 300 + 20 - 5 = 315
        aapl = by_ticker["AAPL"]
        self.assertEqual(aapl.buys, 2)
        self.assertEqual(aapl.sells, 1)
        self.assertEqual(aapl.quantity_bought, Decimal("15"))
        self.assertEqual(aapl.quantity_sold, Decimal("12"))
        self.assertEqual(aapl.realized_pnl_usd, Decimal("315"))
        self.assertEqual(aapl.fees_usd, Decimal("5"))
        self.assertEqual(aapl.open_quantity, Decimal("3"))

        # TSLA: matched 3*(220-200) - (1+1+1) = 60 - 3 = 57; open_quantity = 7 - 3 = 4
        tsla = by_ticker["TSLA"]
        self.assertEqual(tsla.quantity_bought, Decimal("7"))
        self.assertEqual(tsla.quantity_sold, Decimal("5"))
        self.assertEqual(tsla.realized_pnl_usd, Decimal("57"))
        self.assertEqual(tsla.fees_usd, Decimal("3"))
        self.assertEqual(tsla.open_quantity, Decimal("4"))

        self.assertEqual(len(anomalies), 1)
        self.assertEqual(anomalies[0].reason, "sell_exceeds_holdings")
        self.assertEqual(anomalies[0].source_row, 2)

    def test_end_to_end_pipeline_sorting_and_rounding(self) -> None:
        resolver = FxRateResolver(
            rates_by_date={"2026-04-01": {"EUR": Decimal("1.1234567")}}
        )
        with tempfile.TemporaryDirectory() as tmp:
            in_dir = Path(tmp) / "in"
            out_dir = Path(tmp) / "out"
            in_dir.mkdir()

            # Row 10 sorts before Row 2 in plain string order at the same timestamp.
            lines = ["Date,Symbol,Side,Quantity,Price,Commission"]
            for i in range(2, 11):
                if i == 2:
                    lines.append("04/01/2026,AAPL,BUY,1,100.00,1.00")
                elif i == 10:
                    lines.append("04/01/2026,AAPL,BUY,1,101.00,1.00")
                else:
                    lines.append("")
            (in_dir / "broker_a.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
            (in_dir / "broker_b.csv").write_text(
                "Trade Date;Instrument;Direction;Quantity;Price;Currency;Fee\n"
                "01.04.2026;AAPL.US;Sell;1;100,00;EUR;1,00\n",
                encoding="utf-8",
            )
            (in_dir / "broker_c.json").write_text(json.dumps({"orders": []}), encoding="utf-8")

            run_pipeline(in_dir, out_dir, fx_resolver=resolver)

            with (out_dir / "ledger.csv").open(encoding="utf-8") as f:
                ledger_rows = list(csv.DictReader(f))
            # Plain string order: A-10 < A-2 < B-2
            self.assertEqual([r["trade_id"] for r in ledger_rows], ["A-10", "A-2", "B-2"])
            self.assertEqual(ledger_rows[2]["fx_rate"], "1.123457")
            self.assertEqual(ledger_rows[2]["price_usd"], "112.3457")
            self.assertEqual(ledger_rows[2]["fee_usd"], "1.1235")

            with (out_dir / "pnl.csv").open(encoding="utf-8") as f:
                pnl_rows = list(csv.DictReader(f))
            # B-2 matches first FIFO lot A-10 (price=101): 112.34567 - 101 - (1 + 1 + 1.1234567) = 8.2222133 -> 8.22
            self.assertEqual(pnl_rows[0]["realized_pnl_usd"], "8.22")
            self.assertEqual(pnl_rows[0]["fees_usd"], "3.12")


if __name__ == "__main__":
    unittest.main()
