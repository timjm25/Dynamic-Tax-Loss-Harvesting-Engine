# Dynamic Tax Loss Harvesting Engine

A pure-Python engine that scans an investment portfolio, identifies unrealized capital losses, applies IRS wash-sale compliance checks, calculates tax savings, and ranks harvesting opportunities by net benefit.

No external dependencies — runs on Python 3.8+ with stdlib only.

---

## What Is Tax Loss Harvesting?

Tax loss harvesting (TLH) is the practice of selling securities that have declined below your purchase price to **realize a capital loss**. That loss can then:

1. **Offset realized capital gains** — reduces your tax bill dollar-for-dollar
2. **Offset up to $3,000 of ordinary income** per year if losses exceed gains
3. **Carry forward** remaining losses to future tax years indefinitely

After selling, you reinvest in a **replacement security** (similar, but not identical) to maintain your market exposure. The "dynamic" aspect: monitor thresholds continuously rather than just at year-end.

---

## IRS Rules Implemented

| Rule | Implementation |
|---|---|
| **Wash-sale rule (IRC §1091)** | Blocks harvesting if you purchased the same security within 30 days before or after the sale date |
| **Short-term vs long-term** | Held ≤ 365 days = short-term (ordinary income rate); held > 365 days = long-term (preferential rate) |
| **Loss ordering** | Short-term losses offset short-term gains first, then long-term gains |
| **Annual income cap** | Losses offset ordinary income by at most $3,000/year |
| **Carryforward** | Unused losses roll forward to future tax years |
| **NIIT** | 3.8% Net Investment Income Tax supported as an additive rate |

---

## Quick Start

```bash
# Clone and run — no pip install required
git clone https://github.com/timjm25/Dynamic-Tax-Loss-Harvesting-Engine
cd Dynamic-Tax-Loss-Harvesting-Engine

# Analyze the included sample portfolio
python run_tlh.py sample_portfolio.json

# Or use a CSV
python run_tlh.py --csv sample_portfolio.csv --st-rate 0.32 --lt-rate 0.15

# Interactive portfolio builder (enter positions at the prompt)
python run_tlh.py --interactive

# Save a JSON report
python run_tlh.py sample_portfolio.json --output results/report.json
```

---

## Portfolio Input

### JSON (recommended — supports all fields)

```json
{
  "portfolio_name": "Growth Portfolio 2024",
  "transaction_cost_per_trade": 0.00,
  "existing_gains_ytd": 12500.00,
  "tax_rates": {
    "short_term": 0.32,
    "long_term": 0.15,
    "state": 0.05,
    "niit": 0.00
  },
  "positions": [
    {
      "symbol": "AAPL",
      "shares": 150,
      "cost_basis_per_share": 192.50,
      "purchase_date": "2023-11-10",
      "current_price": 169.30
    },
    {
      "symbol": "INTC",
      "shares": 250,
      "cost_basis_per_share": 38.50,
      "purchase_date": "2023-08-01",
      "current_price": 21.00
    }
  ],
  "recent_purchases": [
    { "symbol": "TSLA", "date": "2024-12-15" }
  ]
}
```

### CSV

```csv
symbol,shares,cost_basis_per_share,purchase_date,current_price
AAPL,150,192.50,2023-11-10,169.30
INTC,250,38.50,2023-08-01,21.00
QQQ,80,398.00,2024-01-05,370.00
```

### Python API

```python
from tlh_engine import Portfolio, TaxRates, TaxLossHarvestingEngine
from datetime import date

pf = Portfolio(
    name="My Portfolio",
    tax_rates=TaxRates(short_term=0.32, long_term=0.15, state=0.05),
    transaction_cost_per_trade=0.00,
)
pf.existing_gains = 12500.00

pf.add_position("AAPL",  150, cost_basis_per_share=192.50,
                purchase_date=date(2023, 11, 10), current_price=169.30)
pf.add_position("INTC",  250, cost_basis_per_share=38.50,
                purchase_date=date(2023,  8,  1), current_price=21.00)

# Mark recent purchases for wash-sale detection
pf.add_recent_purchase("TSLA", date(2024, 12, 15))

engine = TaxLossHarvestingEngine(
    min_loss_amount=100.0,    # ignore trivial losses < $100
    min_loss_pct=0.0,         # no percentage floor
    include_wash_sale_risks=True,
)
report = engine.analyze(pf)

for opp in report.opportunities:
    print(f"{opp.symbol}: ${opp.net_tax_savings:,.2f} net savings  "
          f"({'⚠ WASH SALE RISK' if opp.wash_sale_risk else 'safe'})")

print(f"\nTotal estimated tax savings: ${report.estimated_total_tax_savings:,.2f}")
print(f"Losses carried forward:      ${report.carryforward_loss:,.2f}")

# Save report
with open("report.json", "w") as f:
    f.write(report.to_json())
```

---

## Example Output

```
  Tax Loss Harvesting Report — Growth Portfolio 2024
  Generated: 2024-12-27T14:30:00

  PORTFOLIO OVERVIEW
──────────────────────────────────────────────────────────────────
  Portfolio value                    $204,645.00
  Positions                                    9
  Positions at gain                            2
  Positions at loss                            7

  UNREALIZED GAIN/LOSS BREAKDOWN
──────────────────────────────────────────────────────────────────
  Long-term gains                     $  9,220.00
  Long-term losses                    -$ 17,455.00
  Net unrealized position             -$  8,235.00

  HARVESTING OPPORTUNITIES  (7 found, ranked by net benefit)
──────────────────────────────────────────────────────────────────
  #   Symbol  Shares      Loss ($)   Loss%  Period      Tax Savings  Net Benefit  Wash?
  1   INTC    250.00  -$  4,375.00  -45.5%  Long-Term   $  875.00   $  875.00    No
  2   TSLA     60.00  -$  4,140.00  -28.2%  Long-Term   $  828.00   $  828.00    No
  3   AAPL    150.00  -$  3,480.00  -12.1%  Long-Term   $  696.00   $  696.00    No
  ...

  ECONOMICS SUMMARY
──────────────────────────────────────────────────────────────────
  Total harvestable losses         $ 17,455.00
  Offsets existing realized gains  $ 12,500.00
  Offsets ordinary income (≤$3k)   $  3,000.00
  Losses carried forward           $  1,955.00
  Estimated total tax savings      $  3,491.00
```

---

## CLI Reference

```
python run_tlh.py [portfolio.json] [OPTIONS]

Positional:
  portfolio.json          Path to JSON portfolio file

Options:
  --csv FILE              Load from CSV instead of JSON
  --interactive, -i       Interactive portfolio entry mode
  --st-rate FLOAT         Override short-term tax rate (e.g. 0.32)
  --lt-rate FLOAT         Override long-term rate (e.g. 0.15)
  --state-rate FLOAT      State capital gains tax rate
  --min-loss FLOAT        Minimum dollar loss to consider (default: 100)
  --min-loss-pct FLOAT    Minimum percentage loss to consider
  --exclude-wash-risks    Omit wash-sale conflicts from output entirely
  --output FILE, -o FILE  Save full JSON report to this path
```

---

## Architecture

```
Dynamic-Tax-Loss-Harvesting-Engine/
├── tlh_engine.py           — core engine (no external dependencies)
│     Position              — holding with cost basis, P&L, holding period
│     TaxRates              — investor's marginal rates (ST, LT, state, NIIT)
│     Portfolio             — from_json(), from_csv(), add_position()
│     TaxLossHarvestingEngine.analyze() — returns HarvestingReport
│     HarvestingReport      — ranked opportunities + economics summary
│     HarvestingOpportunity — per-position: loss, savings, wash risk, replacements
│     REPLACEMENT_MAP       — ~50 tickers → accepted substitute ETFs
├── run_tlh.py              — CLI + coloured terminal output
├── sample_portfolio.json   — 9-position example with existing gains + wash-sale case
├── sample_portfolio.csv    — same portfolio in CSV format
├── tests/
│   └── test_tlh_engine.py — 70 unit tests
└── requirements.txt        — stdlib only (no pip install needed)
```

---

## Replacement Securities

The engine maintains a curated map of ~50 tickers to acceptable substitutes that maintain similar market exposure without triggering the wash-sale rule (not "substantially identical" under IRS §1091):

| Sold | Replacements |
|---|---|
| SPY | IVV, VOO, SPLG |
| QQQ | ONEQ, VGT, XLK |
| VTI | ITOT, SCHB, SPTM |
| AAPL | VGT, XLK, FTEC |
| NVDA | SOXX, SOXQ, VGT |
| TSLA | XLY, VCR, CARZ |
| BND | AGG, SCHZ, IUSB |
| VEA | EFA, IEFA, SCHF |
| INTC | SOXX, SOXQ, VGT |
| *unknown* | SPY, VTI, BND |

---

## Tests

70 tests covering position computed properties, portfolio construction (JSON + CSV), wash-sale detection (30-day boundary), opportunity identification, tax savings (ST vs LT, state + NIIT), gain/income offset calculations, carryforward math, priority ranking, replacement lookup, and JSON serialization.

```bash
python3 -m pytest tests/ -v
# 70 passed in 0.11s
```

---

## Disclaimer

This tool is for educational and illustrative purposes only. It is **not tax advice**. Tax loss harvesting rules are complex, vary by jurisdiction, and interact with your complete tax situation. Consult a qualified tax professional or CPA before making harvesting decisions.
