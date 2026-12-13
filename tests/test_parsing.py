"""Unit tests for broker parsers, field normalization, and deduplication."""

import json
from pathlib import Path
import tempfile
import unittest

from ledger.parsers import parse_broker_a, parse_broker_b, parse_broker_c
from ledger.pnl import deduplicate_trades


class TestBrokerParsers(unittest.TestCase):
    def test_broker_a_bom_blank_lines_and_validation(self) -> None:
        content = (
            "\ufeffDate,Symbol,Side,Quantity,Price,Commission\n"
            "04/01/2026,AAPL,BUY,10,200.50,\n"
            "\n"
            "13/45/2026,NVDA,BUY,5,100.00,1.00\n"
            "04/02/2026,AAPL,SELL,0,205.00,1.00\n"
            "04/03/2026,MSFT,BUY,3,-12.5,1.00\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broker_a.csv"
            path.write_text(content, encoding="utf-8")

            trades, anomalies = parse_broker_a(path)

        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual(t.trade_id, "A-2")
        self.assertEqual(t.executed_at_utc, "2026-04-01T00:00:00Z")
        self.assertEqual(t.ticker, "AAPL")
        self.assertEqual(str(t.fee), "0")

        self.assertEqual([(a.source_row, a.reason) for a in anomalies], [
            (4, "bad_date"),
            (5, "non_positive_quantity"),
            (6, "non_positive_price"),
        ])

    def test_broker_b_eu_numbers_suffixes_and_validation(self) -> None:
        content = (
            "Trade Date;Instrument;Direction;Quantity;Price;Currency;Fee\n"
            "01.04.2026; sap.de ;Buy;5;1 179,46;EUR;8,50\n"
            "02.04.2026;;Sell;10;200,00;EUR;2,50\n"
            "03.04.2026;SAP.DE;Buy;7;100,00;XYZ;2,50\n"
            "04.04.2026;ASML.NL;Buy;3;-5;EUR;2,50\n"
            "05.04.2026;ASML.NL;Buy;abc;10,00;EUR;2,50\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broker_b.csv"
            path.write_text(content, encoding="utf-8")

            trades, anomalies = parse_broker_b(path)

        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual(t.trade_id, "B-2")
        self.assertEqual(t.ticker, "SAP")
        self.assertEqual(t.side, "BUY")
        self.assertEqual(str(t.price), "1179.46")
        self.assertEqual(str(t.fee), "8.50")

        self.assertEqual([(a.source_row, a.reason) for a in anomalies], [
            (3, "missing_ticker"),
            (4, "unknown_currency"),
            (5, "non_positive_price"),
            (6, "unparseable_number"),
        ])

    def test_broker_c_json_offsets_sides_and_dedup(self) -> None:
        payload = {
            "account": "C-1",
            "orders": [
                {
                    "order_id": "O-1",
                    "symbol": "AZN",
                    "side": "B",
                    "currency": "GBP",
                    "fills": [
                        {
                            "fill_id": "F-1",
                            "executed_at": "2026-04-13T12:49:02+02:00",
                            "quantity": "10",
                            "price": 104.98,
                            "fee": 0.42,
                        },
                        {
                            "fill_id": "F-2",
                            "executed_at": "2026-04-13T12:49:03+02:00",
                            "quantity": "10",
                            "price": 104.98,
                            "fee": 0.42,
                        },
                        {
                            "fill_id": "F-3",
                            "executed_at": "2026-04-13T12:49:05+02:00",
                            "quantity": "10",
                            "price": 104.98,
                            "fee": 0.42,
                        },
                    ],
                },
                {
                    "order_id": "O-2",
                    "symbol": "ADS",
                    "side": "S",
                    "currency": "EUR",
                    "fills": [
                        {
                            "fill_id": "F-4",
                            "executed_at": "2026-05-05T00:40:00+02:00",
                            "quantity": "1O",
                            "price": 190.0,
                            "fee": 1.0,
                        },
                        {
                            "fill_id": "F-5",
                            "executed_at": "2026-05-05T00:40:00+02:00",
                            "quantity": "5",
                            "price": 190.0,
                            "fee": 1.0,
                        },
                    ],
                },
                {
                    "order_id": "O-3",
                    "symbol": "AZN",
                    "side": "hold",
                    "currency": "GBP",
                    "fills": [
                        {
                            "fill_id": "F-6",
                            "executed_at": "2026-05-06T10:00:00Z",
                            "quantity": "1",
                            "price": 100.0,
                            "fee": 0.1,
                        }
                    ],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broker_c.json"
            path.write_text(json.dumps(payload), encoding="utf-8")

            trades, parse_anomalies = parse_broker_c(path)

        self.assertEqual([(a.source_row, a.reason) for a in parse_anomalies], [
            (4, "unparseable_number"),
            (6, "bad_side"),
        ])

        kept, dup_anomalies = deduplicate_trades(trades)
        self.assertEqual([t.trade_id for t in kept], ["C-1", "C-3", "C-5"])
        self.assertEqual(kept[0].executed_at_utc, "2026-04-13T10:49:02Z")
        self.assertEqual(kept[2].executed_at_utc, "2026-05-04T22:40:00Z")
        self.assertEqual(kept[2].side, "SELL")
        self.assertEqual([(a.source_row, a.reason) for a in dup_anomalies], [(2, "duplicate")])


if __name__ == "__main__":
    unittest.main()
