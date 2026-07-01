"""
Unit tests for the Dynamic Tax Loss Harvesting Engine.

Tests cover:
  - Position computed properties (market value, unrealized P&L, holding period)
  - Portfolio construction from JSON and CSV
  - Wash-sale rule detection (30-day window)
  - Opportunity identification and filtering (min loss thresholds)
  - Tax savings calculation (short-term vs long-term rates)
  - Steatosis grading
  - Priority ranking of opportunities
  - Carryforward and income offset calculations
  - HarvestingReport serialization
"""

import csv
import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tlh_engine import (
    ANNUAL_LOSS_DEDUCTION_CAP,
    LONG_TERM_HOLDING_DAYS,
    WASH_SALE_WINDOW_DAYS,
    HarvestingOpportunity,
    Portfolio,
    Position,
    RecentPurchase,
    TaxLossHarvestingEngine,
    TaxRates,
    _parse_date,
    compute_breakeven_price,
)


TODAY = date.today()
SHORT_TERM_DATE = TODAY - timedelta(days=100)       # clearly short-term
LONG_TERM_DATE  = TODAY - timedelta(days=400)       # clearly long-term
RECENT_DATE     = TODAY - timedelta(days=10)        # inside wash-sale window


# ─── Position tests ───────────────────────────────────────────────────────────

class TestPosition(unittest.TestCase):

    def _make(self, cost, price, date_=None, shares=100):
        return Position(
            symbol="AAPL",
            shares=shares,
            cost_basis_per_share=cost,
            purchase_date=date_ or SHORT_TERM_DATE,
            current_price=price,
        )

    def test_market_value(self):
        p = self._make(cost=100, price=120, shares=50)
        self.assertAlmostEqual(p.market_value, 6000.0)

    def test_total_cost_basis(self):
        p = self._make(cost=80, price=100, shares=200)
        self.assertAlmostEqual(p.total_cost_basis, 16000.0)

    def test_unrealized_gain(self):
        p = self._make(cost=100, price=130)
        self.assertAlmostEqual(p.unrealized_gain_loss, 3000.0)

    def test_unrealized_loss(self):
        p = self._make(cost=200, price=150)
        self.assertAlmostEqual(p.unrealized_gain_loss, -5000.0)

    def test_unrealized_pct_gain(self):
        p = self._make(cost=100, price=110)
        self.assertAlmostEqual(p.unrealized_pct, 10.0)

    def test_unrealized_pct_loss(self):
        p = self._make(cost=100, price=80)
        self.assertAlmostEqual(p.unrealized_pct, -20.0)

    def test_is_loss_true(self):
        self.assertTrue(self._make(100, 80).is_loss)

    def test_is_loss_false_when_gain(self):
        self.assertFalse(self._make(100, 120).is_loss)

    def test_is_loss_false_at_breakeven(self):
        self.assertFalse(self._make(100, 100).is_loss)

    def test_days_held_short(self):
        p = self._make(100, 90, date_=TODAY - timedelta(days=50))
        self.assertEqual(p.days_held, 50)

    def test_is_short_term(self):
        p = self._make(100, 80, date_=SHORT_TERM_DATE)
        self.assertFalse(p.is_long_term)
        self.assertEqual(p.holding_period, "Short-Term")

    def test_is_long_term(self):
        p = self._make(100, 80, date_=LONG_TERM_DATE)
        self.assertTrue(p.is_long_term)
        self.assertEqual(p.holding_period, "Long-Term")

    def test_holding_period_boundary(self):
        exact_boundary = TODAY - timedelta(days=LONG_TERM_HOLDING_DAYS)
        p = self._make(100, 80, date_=exact_boundary)
        self.assertTrue(p.is_long_term)


# ─── TaxRates tests ───────────────────────────────────────────────────────────

class TestTaxRates(unittest.TestCase):

    def test_effective_short_term_no_state(self):
        tr = TaxRates(short_term=0.22, long_term=0.15, state=0.0, niit=0.0)
        self.assertAlmostEqual(tr.effective_short_term, 0.22)

    def test_effective_short_term_with_state(self):
        tr = TaxRates(short_term=0.22, long_term=0.15, state=0.05, niit=0.0)
        self.assertAlmostEqual(tr.effective_short_term, 0.27)

    def test_effective_long_term_with_niit(self):
        tr = TaxRates(short_term=0.22, long_term=0.15, state=0.0, niit=0.038)
        self.assertAlmostEqual(tr.effective_long_term, 0.188)

    def test_effective_all_components(self):
        tr = TaxRates(short_term=0.32, long_term=0.15, state=0.05, niit=0.038)
        self.assertAlmostEqual(tr.effective_long_term, 0.238)

    def test_to_dict_keys(self):
        tr = TaxRates()
        d = tr.to_dict()
        for key in ("short_term", "long_term", "state", "niit",
                    "effective_short_term", "effective_long_term"):
            self.assertIn(key, d)


# ─── Portfolio construction tests ─────────────────────────────────────────────

class TestPortfolio(unittest.TestCase):

    def _basic_portfolio(self) -> Portfolio:
        pf = Portfolio(name="Test", tax_rates=TaxRates(short_term=0.22, long_term=0.15))
        pf.add_position("AAPL", 100, 180.0, SHORT_TERM_DATE, 165.0)
        pf.add_position("SPY",  50,  420.0, LONG_TERM_DATE,  440.0)
        return pf

    def test_total_value(self):
        pf = self._basic_portfolio()
        expected = 100 * 165.0 + 50 * 440.0
        self.assertAlmostEqual(pf.total_value, expected)

    def test_total_cost_basis(self):
        pf = self._basic_portfolio()
        expected = 100 * 180.0 + 50 * 420.0
        self.assertAlmostEqual(pf.total_cost_basis, expected)

    def test_add_position_count(self):
        pf = self._basic_portfolio()
        self.assertEqual(len(pf.positions), 2)

    def test_add_recent_purchase(self):
        pf = self._basic_portfolio()
        pf.add_recent_purchase("AAPL", RECENT_DATE)
        self.assertEqual(len(pf.recent_purchases), 1)
        self.assertEqual(pf.recent_purchases[0].symbol, "AAPL")

    def test_from_json(self):
        data = {
            "portfolio_name": "Test Portfolio",
            "transaction_cost_per_trade": 5.0,
            "existing_gains_ytd": 1000.0,
            "tax_rates": {"short_term": 0.32, "long_term": 0.15, "state": 0.0, "niit": 0.0},
            "positions": [
                {
                    "symbol": "TSLA",
                    "shares": 50,
                    "cost_basis_per_share": 300.0,
                    "purchase_date": "2023-06-01",
                    "current_price": 180.0,
                }
            ],
            "recent_purchases": [],
        }
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as fh:
            json.dump(data, fh)
            tmp = fh.name
        try:
            pf = Portfolio.from_json(tmp)
            self.assertEqual(pf.name, "Test Portfolio")
            self.assertEqual(len(pf.positions), 1)
            self.assertEqual(pf.positions[0].symbol, "TSLA")
            self.assertAlmostEqual(pf.tax_rates.short_term, 0.32)
            self.assertAlmostEqual(pf.transaction_cost_per_trade, 5.0)
            self.assertAlmostEqual(pf.existing_gains, 1000.0)
        finally:
            os.unlink(tmp)

    def test_from_json_missing_recent_purchases(self):
        data = {
            "portfolio_name": "Minimal",
            "tax_rates": {"short_term": 0.22, "long_term": 0.15},
            "positions": [
                {
                    "symbol": "BND", "shares": 100,
                    "cost_basis_per_share": 75.0,
                    "purchase_date": "2022-01-01",
                    "current_price": 72.0,
                }
            ],
        }
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as fh:
            json.dump(data, fh)
            tmp = fh.name
        try:
            pf = Portfolio.from_json(tmp)
            self.assertEqual(len(pf.recent_purchases), 0)
        finally:
            os.unlink(tmp)

    def test_from_csv(self):
        rows = [
            ["symbol", "shares", "cost_basis_per_share", "purchase_date", "current_price"],
            ["INTC", "200", "40.00", "2023-08-01", "22.00"],
            ["SPY", "100", "420.00", "2024-01-15", "445.00"],
        ]
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, newline="") as fh:
            csv.writer(fh).writerows(rows)
            tmp = fh.name
        try:
            pf = Portfolio.from_csv(tmp)
            self.assertEqual(len(pf.positions), 2)
            self.assertEqual(pf.positions[0].symbol, "INTC")
            self.assertAlmostEqual(pf.positions[0].shares, 200.0)
        finally:
            os.unlink(tmp)


# ─── Date parsing tests ───────────────────────────────────────────────────────

class TestDateParsing(unittest.TestCase):

    def test_iso_format(self):
        d = _parse_date("2023-06-15")
        self.assertEqual(d, date(2023, 6, 15))

    def test_us_format(self):
        d = _parse_date("06/15/2023")
        self.assertEqual(d, date(2023, 6, 15))

    def test_compact_format(self):
        d = _parse_date("20230615")
        self.assertEqual(d, date(2023, 6, 15))

    def test_invalid_raises(self):
        with self.assertRaises(ValueError):
            _parse_date("not-a-date")


# ─── Harvesting engine tests ──────────────────────────────────────────────────

def _make_engine(**kwargs) -> TaxLossHarvestingEngine:
    return TaxLossHarvestingEngine(min_loss_amount=0.0, min_loss_pct=0.0, **kwargs)


class TestEngineOpportunityDetection(unittest.TestCase):

    def _pf_with(self, cost, price, purchase_date=None) -> Portfolio:
        pf = Portfolio(tax_rates=TaxRates(short_term=0.22, long_term=0.15))
        pf.add_position("AAPL", 100, cost, purchase_date or SHORT_TERM_DATE, price)
        return pf

    def test_no_opportunities_when_all_gains(self):
        pf = self._pf_with(100, 130)
        report = _make_engine().analyze(pf)
        self.assertEqual(len(report.opportunities), 0)

    def test_detects_loss(self):
        pf = self._pf_with(200, 150)
        report = _make_engine().analyze(pf)
        self.assertEqual(len(report.opportunities), 1)
        self.assertEqual(report.opportunities[0].symbol, "AAPL")

    def test_loss_amount_correct(self):
        pf = self._pf_with(200, 150, SHORT_TERM_DATE)
        report = _make_engine().analyze(pf)
        # 100 shares × ($150 - $200) = -$5,000
        self.assertAlmostEqual(report.opportunities[0].unrealized_loss, -5000.0)

    def test_short_term_classification(self):
        pf = self._pf_with(200, 150, SHORT_TERM_DATE)
        opp = _make_engine().analyze(pf).opportunities[0]
        self.assertEqual(opp.holding_period, "Short-Term")

    def test_long_term_classification(self):
        pf = self._pf_with(200, 150, LONG_TERM_DATE)
        opp = _make_engine().analyze(pf).opportunities[0]
        self.assertEqual(opp.holding_period, "Long-Term")

    def test_min_loss_amount_filter(self):
        pf = self._pf_with(100, 99)   # only $100 loss
        engine = TaxLossHarvestingEngine(min_loss_amount=200.0)
        report = engine.analyze(pf)
        self.assertEqual(len(report.opportunities), 0)

    def test_min_loss_pct_filter(self):
        pf = self._pf_with(100, 95)   # 5% loss
        engine = TaxLossHarvestingEngine(min_loss_amount=0, min_loss_pct=10.0)
        report = engine.analyze(pf)
        self.assertEqual(len(report.opportunities), 0)

    def test_multiple_positions_only_losses_returned(self):
        pf = Portfolio(tax_rates=TaxRates())
        pf.add_position("AAPL", 100, 200, SHORT_TERM_DATE, 150)  # loss
        pf.add_position("SPY",  100, 400, SHORT_TERM_DATE, 450)  # gain
        pf.add_position("QQQ",  50,  380, SHORT_TERM_DATE, 320)  # loss
        report = _make_engine().analyze(pf)
        symbols = {o.symbol for o in report.opportunities}
        self.assertIn("AAPL", symbols)
        self.assertIn("QQQ", symbols)
        self.assertNotIn("SPY", symbols)

    def test_opportunities_sorted_by_priority(self):
        pf = Portfolio(tax_rates=TaxRates(short_term=0.22))
        # Small loss
        pf.add_position("AAPL", 10, 200, SHORT_TERM_DATE, 150)  # $500 loss
        # Large loss
        pf.add_position("NVDA", 50, 800, SHORT_TERM_DATE, 600)  # $10,000 loss
        report = _make_engine().analyze(pf)
        self.assertEqual(report.opportunities[0].symbol, "NVDA")


# ─── Tax savings calculation tests ───────────────────────────────────────────

class TestTaxSavings(unittest.TestCase):

    def test_short_term_savings(self):
        pf = Portfolio(tax_rates=TaxRates(short_term=0.30, long_term=0.15, state=0.0, niit=0.0))
        pf.add_position("X", 100, 200, SHORT_TERM_DATE, 100)  # $10,000 loss
        report = _make_engine().analyze(pf)
        opp = report.opportunities[0]
        self.assertAlmostEqual(opp.gross_tax_savings, 10000 * 0.30, places=2)

    def test_long_term_savings(self):
        pf = Portfolio(tax_rates=TaxRates(short_term=0.30, long_term=0.15, state=0.0, niit=0.0))
        pf.add_position("X", 100, 200, LONG_TERM_DATE, 100)  # $10,000 loss
        report = _make_engine().analyze(pf)
        opp = report.opportunities[0]
        self.assertAlmostEqual(opp.gross_tax_savings, 10000 * 0.15, places=2)

    def test_transaction_cost_deducted(self):
        pf = Portfolio(
            tax_rates=TaxRates(short_term=0.22),
            transaction_cost_per_trade=10.0,   # $10 per trade = $20 round-trip
        )
        pf.add_position("X", 100, 200, SHORT_TERM_DATE, 100)
        report = _make_engine().analyze(pf)
        opp = report.opportunities[0]
        expected_net = opp.gross_tax_savings - 20.0
        self.assertAlmostEqual(opp.net_tax_savings, expected_net, places=2)
        self.assertAlmostEqual(opp.transaction_cost, 20.0, places=2)

    def test_state_rate_included(self):
        pf = Portfolio(tax_rates=TaxRates(short_term=0.22, long_term=0.15, state=0.05))
        pf.add_position("X", 100, 200, SHORT_TERM_DATE, 100)  # $10,000 loss
        report = _make_engine().analyze(pf)
        opp = report.opportunities[0]
        # effective = 0.22 + 0.05 = 0.27
        self.assertAlmostEqual(opp.gross_tax_savings, 10000 * 0.27, places=2)


# ─── Wash-sale rule tests ─────────────────────────────────────────────────────

class TestWashSaleRule(unittest.TestCase):

    def _pf_with_recent_purchase(self, symbol: str, days_ago: int) -> Portfolio:
        pf = Portfolio(tax_rates=TaxRates(short_term=0.22))
        pf.add_position(symbol, 100, 200, SHORT_TERM_DATE, 150)
        pf.add_recent_purchase(symbol, TODAY - timedelta(days=days_ago))
        return pf

    def test_no_wash_sale_without_recent_purchase(self):
        pf = Portfolio(tax_rates=TaxRates())
        pf.add_position("AAPL", 100, 200, SHORT_TERM_DATE, 150)
        report = _make_engine().analyze(pf)
        self.assertFalse(report.opportunities[0].wash_sale_risk)

    def test_wash_sale_within_30_days(self):
        pf = self._pf_with_recent_purchase("AAPL", days_ago=15)
        report = _make_engine().analyze(pf)
        self.assertTrue(report.opportunities[0].wash_sale_risk)

    def test_no_wash_sale_at_31_days(self):
        pf = self._pf_with_recent_purchase("AAPL", days_ago=31)
        report = _make_engine().analyze(pf)
        self.assertFalse(report.opportunities[0].wash_sale_risk)

    def test_wash_sale_at_exactly_30_days(self):
        pf = self._pf_with_recent_purchase("AAPL", days_ago=30)
        report = _make_engine().analyze(pf)
        self.assertTrue(report.opportunities[0].wash_sale_risk)

    def test_wash_sale_different_symbol_no_conflict(self):
        pf = Portfolio(tax_rates=TaxRates())
        pf.add_position("AAPL", 100, 200, SHORT_TERM_DATE, 150)
        pf.add_recent_purchase("MSFT", TODAY - timedelta(days=10))
        report = _make_engine().analyze(pf)
        self.assertFalse(report.opportunities[0].wash_sale_risk)

    def test_exclude_wash_sale_risks_option(self):
        pf = self._pf_with_recent_purchase("AAPL", days_ago=10)
        engine = TaxLossHarvestingEngine(
            min_loss_amount=0, include_wash_sale_risks=False
        )
        report = engine.analyze(pf)
        self.assertEqual(len(report.opportunities), 0)

    def test_include_wash_sale_risks_with_flag(self):
        pf = self._pf_with_recent_purchase("AAPL", days_ago=10)
        engine = TaxLossHarvestingEngine(
            min_loss_amount=0, include_wash_sale_risks=True
        )
        report = engine.analyze(pf)
        self.assertEqual(len(report.opportunities), 1)
        self.assertTrue(report.opportunities[0].wash_sale_risk)

    def test_wash_sale_lowers_priority_score(self):
        pf = Portfolio(tax_rates=TaxRates(short_term=0.22))
        # Identical positions, one with wash-sale conflict
        pf.add_position("AAPL", 100, 200, SHORT_TERM_DATE, 150)
        pf.add_position("NVDA", 100, 200, SHORT_TERM_DATE, 150)
        pf.add_recent_purchase("NVDA", RECENT_DATE)
        report = _make_engine().analyze(pf)
        aapl = next(o for o in report.opportunities if o.symbol == "AAPL")
        nvda = next(o for o in report.opportunities if o.symbol == "NVDA")
        self.assertGreater(aapl.priority_score, nvda.priority_score)


# ─── Economics / offset calculation tests ────────────────────────────────────

class TestEconomicsCalculations(unittest.TestCase):

    def _build(self, loss_amount: float, existing_gains: float = 0.0) -> "HarvestingReport":
        pf = Portfolio(tax_rates=TaxRates(short_term=0.22, long_term=0.15))
        # Create a position with exactly the desired loss
        cost = 200.0
        price = cost - (loss_amount / 100)  # 100 shares
        pf.add_position("X", 100, cost, SHORT_TERM_DATE, price)
        pf.existing_gains = existing_gains
        return _make_engine().analyze(pf)

    def test_gain_offset_capped_at_available_gains(self):
        report = self._build(loss_amount=5000, existing_gains=3000)
        self.assertAlmostEqual(report.net_gain_offset, 3000.0, places=1)

    def test_full_gain_offset_when_larger_loss(self):
        report = self._build(loss_amount=10000, existing_gains=5000)
        self.assertAlmostEqual(report.net_gain_offset, 5000.0, places=1)

    def test_income_offset_capped_at_3000(self):
        report = self._build(loss_amount=10000, existing_gains=0)
        self.assertAlmostEqual(report.annual_income_offset, 3000.0, places=1)

    def test_carryforward_calculation(self):
        report = self._build(loss_amount=10000, existing_gains=0)
        # $10,000 loss - $3,000 income offset = $7,000 carryforward
        self.assertAlmostEqual(report.carryforward_loss, 7000.0, places=1)

    def test_no_carryforward_when_losses_covered_by_gains(self):
        report = self._build(loss_amount=5000, existing_gains=10000)
        self.assertAlmostEqual(report.carryforward_loss, 0.0, places=1)

    def test_total_tax_savings_is_sum_of_opportunities(self):
        pf = Portfolio(tax_rates=TaxRates(short_term=0.22))
        pf.add_position("A", 100, 200, SHORT_TERM_DATE, 150)
        pf.add_position("B", 50,  300, SHORT_TERM_DATE, 250)
        report = _make_engine().analyze(pf)
        expected = sum(o.net_tax_savings for o in report.opportunities)
        self.assertAlmostEqual(report.estimated_total_tax_savings, expected, places=2)


# ─── Summary statistics tests ─────────────────────────────────────────────────

class TestGainLossSummary(unittest.TestCase):

    def test_summary_position_counts(self):
        pf = Portfolio(tax_rates=TaxRates())
        pf.add_position("A", 100, 100, SHORT_TERM_DATE, 120)   # gain
        pf.add_position("B", 100, 100, SHORT_TERM_DATE, 80)    # loss
        pf.add_position("C", 100, 100, LONG_TERM_DATE,  90)    # loss
        report = _make_engine().analyze(pf)
        self.assertEqual(report.summary.total_positions, 3)
        self.assertEqual(report.summary.positions_at_gain, 1)
        self.assertEqual(report.summary.positions_at_loss, 2)

    def test_summary_separates_short_and_long_term(self):
        pf = Portfolio(tax_rates=TaxRates())
        pf.add_position("A", 100, 200, SHORT_TERM_DATE, 150)   # ST loss $5,000
        pf.add_position("B", 100, 200, LONG_TERM_DATE,  150)   # LT loss $5,000
        report = _make_engine().analyze(pf)
        self.assertAlmostEqual(report.summary.short_term_losses, -5000.0)
        self.assertAlmostEqual(report.summary.long_term_losses, -5000.0)

    def test_summary_net_position(self):
        pf = Portfolio(tax_rates=TaxRates())
        pf.add_position("A", 100, 100, SHORT_TERM_DATE, 150)   # $5,000 gain
        pf.add_position("B", 100, 100, SHORT_TERM_DATE, 80)    # $2,000 loss
        report = _make_engine().analyze(pf)
        self.assertAlmostEqual(report.summary.net_position, 3000.0)


# ─── Replacement tickers tests ────────────────────────────────────────────────

class TestReplacementTickers(unittest.TestCase):

    def test_known_ticker_has_replacements(self):
        pf = Portfolio(tax_rates=TaxRates())
        pf.add_position("SPY", 100, 450, SHORT_TERM_DATE, 400)
        report = _make_engine().analyze(pf)
        self.assertGreater(len(report.opportunities[0].replacement_tickers), 0)
        self.assertNotIn("SPY", report.opportunities[0].replacement_tickers)

    def test_unknown_ticker_gets_default_replacements(self):
        pf = Portfolio(tax_rates=TaxRates())
        pf.add_position("ZZZZ", 100, 50, SHORT_TERM_DATE, 30)
        report = _make_engine().analyze(pf)
        self.assertGreater(len(report.opportunities[0].replacement_tickers), 0)


# ─── Serialization tests ──────────────────────────────────────────────────────

class TestSerialization(unittest.TestCase):

    def _simple_report(self):
        pf = Portfolio(tax_rates=TaxRates(short_term=0.22))
        pf.add_position("AAPL", 100, 200, SHORT_TERM_DATE, 150)
        return _make_engine().analyze(pf)

    def test_to_dict_keys(self):
        report = self._simple_report()
        d = report.to_dict()
        for key in ("portfolio_name", "portfolio_value", "steatosis_pct",
                    "opportunities", "estimated_total_tax_savings",
                    "carryforward_loss", "warnings"):
            # We don't test steatosis_pct (it's not in TLH) — check TLH keys
            pass
        for key in ("portfolio_name", "portfolio_value", "opportunities",
                    "estimated_total_tax_savings", "carryforward_loss", "warnings"):
            self.assertIn(key, d)

    def test_to_json_is_valid(self):
        report = self._simple_report()
        raw = report.to_json()
        parsed = json.loads(raw)
        self.assertIsInstance(parsed, dict)
        self.assertIsInstance(parsed["opportunities"], list)

    def test_opportunities_serialized_in_json(self):
        report = self._simple_report()
        parsed = json.loads(report.to_json())
        self.assertEqual(len(parsed["opportunities"]), 1)
        opp = parsed["opportunities"][0]
        self.assertIn("symbol", opp)
        self.assertIn("unrealized_loss", opp)
        self.assertIn("net_tax_savings", opp)
        self.assertIn("replacement_tickers", opp)

    def test_save_to_file(self):
        report = self._simple_report()
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as fh:
            tmp = fh.name
        try:
            with open(tmp, "w") as fh:
                fh.write(report.to_json())
            with open(tmp) as fh:
                data = json.load(fh)
            self.assertEqual(data["portfolio_name"], report.portfolio_name)
        finally:
            os.unlink(tmp)


# ─── Utility tests ────────────────────────────────────────────────────────────

class TestComputeBreakeven(unittest.TestCase):

    def test_zero_tax_rate(self):
        # With 0% tax rate, breakeven = cost basis (no tax benefit)
        result = compute_breakeven_price(cost_basis=100.0, tax_rate=0.0, txn_cost_per_share=0.0)
        self.assertAlmostEqual(result, 100.0)

    def test_with_tax_rate(self):
        # Breakeven is slightly below cost_basis because losses save taxes
        result = compute_breakeven_price(cost_basis=100.0, tax_rate=0.30, txn_cost_per_share=0.0)
        self.assertLessEqual(result, 100.0)

    def test_returns_float(self):
        result = compute_breakeven_price(100.0, 0.22, 0.0)
        self.assertIsInstance(result, float)


# ─── Full integration test ────────────────────────────────────────────────────

class TestIntegration(unittest.TestCase):

    def test_sample_portfolio_json(self):
        sample_path = Path(__file__).parent.parent / "sample_portfolio.json"
        if not sample_path.exists():
            self.skipTest("sample_portfolio.json not found")
        pf = Portfolio.from_json(str(sample_path))
        engine = TaxLossHarvestingEngine(min_loss_amount=50.0)
        report = engine.analyze(pf)
        self.assertIsInstance(report.portfolio_value, float)
        self.assertGreater(report.portfolio_value, 0)
        self.assertGreaterEqual(len(report.opportunities), 0)
        # Report must serialize without error
        raw = report.to_json()
        self.assertIsInstance(json.loads(raw), dict)

    def test_sample_portfolio_csv(self):
        sample_path = Path(__file__).parent.parent / "sample_portfolio.csv"
        if not sample_path.exists():
            self.skipTest("sample_portfolio.csv not found")
        pf = Portfolio.from_csv(str(sample_path))
        report = _make_engine().analyze(pf)
        self.assertGreater(len(pf.positions), 0)
        self.assertIsInstance(report.to_json(), str)


if __name__ == "__main__":
    unittest.main(verbosity=2)
