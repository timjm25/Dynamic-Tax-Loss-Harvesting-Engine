"""
Dynamic Tax Loss Harvesting Engine — CLI
=========================================
Analyzes a portfolio and outputs a ranked list of harvesting opportunities.

Usage:
    python run_tlh.py portfolio.json
    python run_tlh.py portfolio.json --output results/report.json
    python run_tlh.py --csv portfolio.csv --st-rate 0.32 --lt-rate 0.15
    python run_tlh.py --interactive

Interactive mode guides you through entering positions one at a time.
"""

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

from tlh_engine import (
    ANNUAL_LOSS_DEDUCTION_CAP,
    Portfolio,
    TaxLossHarvestingEngine,
    TaxRates,
    _parse_date,
)

# ─── ANSI colours (degrades gracefully if not supported) ─────────────────────

def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m"

RED    = lambda t: _c("91", t)
GREEN  = lambda t: _c("92", t)
YELLOW = lambda t: _c("93", t)
CYAN   = lambda t: _c("96", t)
BOLD   = lambda t: _c("1",  t)
DIM    = lambda t: _c("2",  t)

LINE = "─" * 66


# ─── Display helpers ──────────────────────────────────────────────────────────

def _fmt_dollar(v: float, width: int = 12) -> str:
    sign = "-" if v < 0 else " "
    return f"{sign}${abs(v):>{width - 2},.2f}"


def _colour_dollar(v: float, width: int = 12) -> str:
    s = _fmt_dollar(v, width)
    return GREEN(s) if v >= 0 else RED(s)


def _colour_pct(v: float) -> str:
    s = f"{v:+.2f}%"
    return GREEN(s) if v >= 0 else RED(s)


def print_report(report) -> None:
    print()
    print(BOLD(f"  Tax Loss Harvesting Report — {report.portfolio_name}"))
    print(DIM(f"  Generated: {report.generated_at}"))
    print()

    # Portfolio summary
    print(BOLD("  PORTFOLIO OVERVIEW"))
    print(LINE)
    tr = report.tax_rates
    print(f"  {'Portfolio value':<30} {_fmt_dollar(report.portfolio_value):>18}")
    print(f"  {'Positions':<30} {report.summary.total_positions:>18}")
    print(f"  {'Positions at gain':<30} {report.summary.positions_at_gain:>18}")
    print(f"  {'Positions at loss':<30} {report.summary.positions_at_loss:>18}")
    print(LINE)

    # Unrealized P&L breakdown
    print(BOLD("  UNREALIZED GAIN/LOSS BREAKDOWN"))
    print(LINE)
    print(f"  {'Short-term gains':<30} {_colour_dollar(report.summary.short_term_gains):>28}")
    print(f"  {'Short-term losses':<30} {_colour_dollar(report.summary.short_term_losses):>28}")
    print(f"  {'Long-term gains':<30} {_colour_dollar(report.summary.long_term_gains):>28}")
    print(f"  {'Long-term losses':<30} {_colour_dollar(report.summary.long_term_losses):>28}")
    print(LINE)
    print(f"  {'Net unrealized position':<30} {_colour_dollar(report.summary.net_position):>28}")
    print()

    # Tax rates
    print(BOLD("  TAX RATES"))
    print(LINE)
    print(f"  {'Short-term (effective)':<30} {tr.effective_short_term * 100:.1f}%")
    print(f"  {'Long-term (effective)':<30} {tr.effective_long_term * 100:.1f}%")
    print()

    # Opportunities
    if not report.opportunities:
        print(YELLOW("  No qualifying harvesting opportunities found."))
    else:
        print(BOLD(f"  HARVESTING OPPORTUNITIES  ({len(report.opportunities)} found, ranked by net benefit)"))
        print(LINE)
        _hdr = (
            f"  {'#':<3} {'Symbol':<8} {'Shares':>8} {'Loss ($)':>14} "
            f"{'Loss %':>8} {'Period':<12} {'Tax Savings':>12} {'Net Benefit':>12} {'Wash?':<6}"
        )
        print(DIM(_hdr))
        print(LINE)

        for i, opp in enumerate(report.opportunities, 1):
            wash = YELLOW("YES ⚠") if opp.wash_sale_risk else GREEN("No")
            period = (
                RED(opp.holding_period) if opp.holding_period == "Short-Term"
                else GREEN(opp.holding_period)
            )
            row = (
                f"  {i:<3} {opp.symbol:<8} {opp.shares:>8.2f} "
                f"{RED(_fmt_dollar(opp.unrealized_loss)):>23} "
                f"{RED(f'{opp.loss_pct:+.1f}%'):>17} "
                f"{period:<21} "
                f"{GREEN(_fmt_dollar(opp.gross_tax_savings)):>21} "
                f"{GREEN(_fmt_dollar(opp.net_tax_savings)):>21} "
                f"{wash}"
            )
            print(row)

        print(LINE)
        print()

        # Detail per opportunity
        print(BOLD("  OPPORTUNITY DETAILS"))
        for opp in report.opportunities:
            print(LINE)
            print(BOLD(f"  {opp.symbol}"))
            print(f"    {'Unrealized loss':<28} {_colour_dollar(opp.unrealized_loss)}")
            print(f"    {'Loss %':<28} {_colour_pct(opp.loss_pct)}")
            print(f"    {'Holding period':<28} {opp.holding_period}  ({opp.days_held} days)")
            print(f"    {'Gross tax savings':<28} {_fmt_dollar(opp.gross_tax_savings)}")
            print(f"    {'Transaction cost (round-trip)':<28} {_fmt_dollar(-opp.transaction_cost)}")
            print(f"    {'Net tax savings':<28} {GREEN(_fmt_dollar(opp.net_tax_savings))}")
            if opp.wash_sale_risk:
                print(f"    {YELLOW('⚠  Wash-sale risk:')} {opp.wash_sale_note}")
            else:
                print(f"    {DIM('Wash-sale:')} {opp.wash_sale_note}")
            print(f"    {'Replacement tickers':<28} {', '.join(opp.replacement_tickers)}")

        print(LINE)
        print()

    # Summary economics
    print(BOLD("  ECONOMICS SUMMARY"))
    print(LINE)
    print(f"  {'Total harvestable losses':<34} {RED(_fmt_dollar(report.total_harvestable_loss)):>22}")
    print(f"  {'Offsets existing realized gains':<34} {GREEN(_fmt_dollar(report.net_gain_offset)):>22}")
    print(f"  {'Offsets ordinary income (≤$3,000)':<34} {GREEN(_fmt_dollar(report.annual_income_offset)):>22}")
    print(f"  {'Losses carried forward':<34} {_colour_dollar(report.carryforward_loss):>22}")
    print(f"  {'Estimated total tax savings':<34} {GREEN(BOLD(_fmt_dollar(report.estimated_total_tax_savings))):>31}")
    print(LINE)
    print()

    # Warnings
    if report.warnings:
        print(BOLD("  WARNINGS"))
        for w in report.warnings:
            print(f"  {YELLOW('⚠')}  {w}")
        print()

    print(DIM("  Disclaimer: This is not tax advice. Consult a qualified tax professional."))
    print()


# ─── Interactive portfolio builder ────────────────────────────────────────────

def _input_float(prompt: str, default: float = None) -> float:
    while True:
        raw = input(prompt).strip()
        if not raw and default is not None:
            return default
        try:
            return float(raw)
        except ValueError:
            print("  Please enter a number.")


def _input_date(prompt: str) -> date:
    while True:
        raw = input(prompt).strip()
        try:
            return _parse_date(raw)
        except ValueError:
            print("  Use YYYY-MM-DD format (e.g. 2022-03-15).")


def build_portfolio_interactive() -> Portfolio:
    print()
    print(BOLD("  Dynamic Tax Loss Harvesting Engine — Portfolio Builder"))
    print(LINE)

    name = input("  Portfolio name [My Portfolio]: ").strip() or "My Portfolio"

    print()
    print(BOLD("  Tax Rates"))
    st_rate = _input_float("  Short-term (ordinary income) rate [0.22]: ", 0.22)
    lt_rate = _input_float("  Long-term capital gains rate      [0.15]: ", 0.15)
    state   = _input_float("  State tax rate on capital gains   [0.00]: ", 0.00)
    niit    = _input_float("  NIIT rate (0 or 0.038)            [0.00]: ", 0.00)

    txn_cost = _input_float("\n  Transaction cost per trade ($)    [0.00]: ", 0.00)
    existing_gains = _input_float("  Realized capital gains YTD  ($)  [0.00]: ", 0.00)

    pf = Portfolio(
        name=name,
        tax_rates=TaxRates(short_term=st_rate, long_term=lt_rate, state=state, niit=niit),
        transaction_cost_per_trade=txn_cost,
    )
    pf.existing_gains = existing_gains

    print()
    print(BOLD("  Enter Portfolio Positions"))
    print(DIM("  Press Enter with blank symbol to finish."))

    while True:
        print()
        symbol = input("  Symbol: ").strip().upper()
        if not symbol:
            break
        shares = _input_float(f"  Shares of {symbol}: ")
        cost   = _input_float(f"  Cost basis per share ($): ")
        pdate  = _input_date(f"  Purchase date (YYYY-MM-DD): ")
        price  = _input_float(f"  Current price ($): ")
        pf.add_position(symbol, shares, cost, pdate, price)
        gain_loss = (price - cost) * shares
        print(f"  → Added {symbol}  |  Unrealized: {_colour_dollar(gain_loss)}")

    print()
    print(BOLD("  Recent Purchases (for wash-sale check)"))
    print(DIM("  Enter any securities purchased in the last 30 days."))
    print(DIM("  Press Enter with blank symbol to skip."))
    while True:
        sym = input("\n  Symbol (or Enter to skip): ").strip().upper()
        if not sym:
            break
        pdate = _input_date(f"  Purchase date of {sym}: ")
        pf.add_recent_purchase(sym, pdate)

    return pf


# ─── CLI ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Dynamic Tax Loss Harvesting Engine",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
examples:
  python run_tlh.py sample_portfolio.json
  python run_tlh.py sample_portfolio.json --output report.json
  python run_tlh.py --csv holdings.csv --st-rate 0.32 --lt-rate 0.15
  python run_tlh.py --interactive
        """,
    )
    parser.add_argument("portfolio_json", nargs="?",
                        help="Path to portfolio JSON file")
    parser.add_argument("--csv", metavar="FILE",
                        help="Load positions from CSV instead of JSON")
    parser.add_argument("--interactive", "-i", action="store_true",
                        help="Enter portfolio positions interactively")
    parser.add_argument("--st-rate", type=float, default=None,
                        help="Short-term tax rate (overrides JSON, e.g. 0.32)")
    parser.add_argument("--lt-rate", type=float, default=None,
                        help="Long-term capital gains rate (e.g. 0.15)")
    parser.add_argument("--state-rate", type=float, default=None,
                        help="State tax rate (e.g. 0.05)")
    parser.add_argument("--min-loss", type=float, default=100.0,
                        help="Minimum absolute loss ($) to flag (default: 100)")
    parser.add_argument("--min-loss-pct", type=float, default=0.0,
                        help="Minimum loss %% to flag (default: 0)")
    parser.add_argument("--exclude-wash-risks", action="store_true",
                        help="Exclude wash-sale conflicts from results")
    parser.add_argument("--output", "-o", metavar="FILE",
                        help="Save JSON report to this file")
    args = parser.parse_args()

    # ── Load portfolio ────────────────────────────────────────────────────────
    if args.interactive:
        portfolio = build_portfolio_interactive()
    elif args.csv:
        rates = TaxRates(
            short_term=args.st_rate or 0.22,
            long_term=args.lt_rate or 0.15,
            state=args.state_rate or 0.00,
        )
        portfolio = Portfolio.from_csv(args.csv, tax_rates=rates)
    elif args.portfolio_json:
        portfolio = Portfolio.from_json(args.portfolio_json)
    else:
        parser.print_help()
        sys.exit(1)

    # Override tax rates if provided on command line
    if args.st_rate is not None:
        portfolio.tax_rates.short_term = args.st_rate
    if args.lt_rate is not None:
        portfolio.tax_rates.long_term = args.lt_rate
    if args.state_rate is not None:
        portfolio.tax_rates.state = args.state_rate

    # ── Run engine ────────────────────────────────────────────────────────────
    engine = TaxLossHarvestingEngine(
        min_loss_amount=args.min_loss,
        min_loss_pct=args.min_loss_pct,
        include_wash_sale_risks=not args.exclude_wash_risks,
    )
    report = engine.analyze(portfolio)

    # ── Display ───────────────────────────────────────────────────────────────
    print_report(report)

    # ── Save JSON ─────────────────────────────────────────────────────────────
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w") as fh:
            fh.write(report.to_json())
        print(f"  Report saved → {out}")


if __name__ == "__main__":
    main()
