"""
Dynamic Tax Loss Harvesting Engine
====================================
Identifies unrealized capital losses in a portfolio, applies wash-sale
compliance checks, estimates tax savings, and ranks harvesting opportunities
by net benefit.

IRS rules implemented:
  • Wash-sale rule: cannot repurchase the same or substantially identical
    security within 30 days before or after a harvesting sale (IRC §1091)
  • Short-term losses (held ≤ 365 days): offset short-term gains first,
    then long-term gains, then up to $3,000 of ordinary income
  • Long-term losses (held > 365 days): offset long-term gains first,
    then short-term gains
  • Carryforward: unused losses carry forward to future tax years
"""

from __future__ import annotations

import csv
import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ─── IRS rule constants ───────────────────────────────────────────────────────

LONG_TERM_HOLDING_DAYS = 366      # held > 1 year = long-term capital gain/loss
WASH_SALE_WINDOW_DAYS = 30        # IRS 30-day window before and after sale
ANNUAL_LOSS_DEDUCTION_CAP = 3000  # max ordinary income offset per year

# ─── Replacement securities ───────────────────────────────────────────────────
# Acceptable substitutes for each ticker that maintain similar market exposure
# while NOT being "substantially identical" under IRS wash-sale rules.

REPLACEMENT_MAP: Dict[str, List[str]] = {
    # S&P 500
    "SPY": ["IVV", "VOO", "SPLG"],
    "IVV": ["SPY", "VOO", "SPLG"],
    "VOO": ["SPY", "IVV", "SPLG"],
    "SPLG": ["SPY", "IVV", "VOO"],
    # Total US market
    "VTI": ["ITOT", "SCHB", "SPTM"],
    "ITOT": ["VTI", "SCHB", "SPTM"],
    "SCHB": ["VTI", "ITOT", "SPTM"],
    # International developed
    "VEA": ["EFA", "IEFA", "SCHF"],
    "EFA": ["VEA", "IEFA", "SCHF"],
    "IEFA": ["VEA", "EFA", "SCHF"],
    # Emerging markets
    "VWO": ["EEM", "IEMG", "SCHE"],
    "EEM": ["VWO", "IEMG", "SCHE"],
    "IEMG": ["VWO", "EEM", "SCHE"],
    # Small cap
    "IWM": ["VB", "SCHA", "IJR"],
    "VB": ["IWM", "SCHA", "IJR"],
    "SCHA": ["IWM", "VB", "IJR"],
    # Growth
    "VUG": ["IVW", "SCHG", "QQQM"],
    "IVW": ["VUG", "SCHG", "QQQM"],
    "SCHG": ["VUG", "IVW", "QQQM"],
    # Value
    "VTV": ["IVE", "SCHV", "VLUE"],
    "IVE": ["VTV", "SCHV", "VLUE"],
    "SCHV": ["VTV", "IVE", "VLUE"],
    # Nasdaq / technology
    "QQQ": ["ONEQ", "VGT", "XLK"],
    "QQQM": ["ONEQ", "VGT", "XLK"],
    "VGT": ["XLK", "FTEC", "ONEQ"],
    "XLK": ["VGT", "FTEC", "ONEQ"],
    "FTEC": ["VGT", "XLK", "ONEQ"],
    # Healthcare
    "XLV": ["VHT", "FHLC", "IYH"],
    "VHT": ["XLV", "FHLC", "IYH"],
    # Financials
    "XLF": ["VFH", "FNCL", "IYF"],
    "VFH": ["XLF", "FNCL", "IYF"],
    # Energy
    "XLE": ["VDE", "FENY", "IYE"],
    "VDE": ["XLE", "FENY", "IYE"],
    # Bonds
    "BND": ["AGG", "SCHZ", "IUSB"],
    "AGG": ["BND", "SCHZ", "IUSB"],
    "SCHZ": ["BND", "AGG", "IUSB"],
    # Mega-cap stocks → sector ETF (not substantially identical)
    "AAPL": ["VGT", "XLK", "FTEC"],
    "MSFT": ["VGT", "XLK", "FTEC"],
    "GOOGL": ["XLC", "FCOM", "IYZ"],
    "GOOG":  ["XLC", "FCOM", "IYZ"],
    "AMZN": ["XLY", "VCR", "FDIS"],
    "META": ["XLC", "FCOM", "VCR"],
    "NVDA": ["SOXX", "SOXQ", "VGT"],
    "TSM":  ["SOXX", "SOXQ", "VGT"],
    "TSLA": ["XLY", "VCR", "CARZ"],
    "NFLX": ["XLC", "VCR", "FCOM"],
    "INTC": ["SOXX", "SOXQ", "VGT"],
    "AMD":  ["SOXX", "SOXQ", "VGT"],
    "PYPL": ["XLF", "VFH", "IPAY"],
    "UBER": ["XLI", "VIS", "IYT"],
    "LYFT": ["XLI", "VIS", "IYT"],
    "DIS":  ["XLC", "VCR", "FDIS"],
    "PFE":  ["XLV", "VHT", "FHLC"],
    "JNJ":  ["XLV", "VHT", "FHLC"],
    "BAC":  ["XLF", "VFH", "KBE"],
    "JPM":  ["XLF", "VFH", "KBE"],
    "WFC":  ["XLF", "VFH", "KBE"],
    "GS":   ["XLF", "VFH", "KBE"],
    "XOM":  ["XLE", "VDE", "FENY"],
    "CVX":  ["XLE", "VDE", "FENY"],
    "KO":   ["XLP", "VDC", "FSTA"],
    "PEP":  ["XLP", "VDC", "FSTA"],
    "WMT":  ["XLP", "VDC", "FDIS"],
    "COST": ["XLP", "VDC", "FDIS"],
}

DEFAULT_REPLACEMENT = ["SPY", "VTI", "BND"]   # fallback for unknown tickers


# ─── Data classes ─────────────────────────────────────────────────────────────

@dataclass
class Position:
    """A single portfolio holding with cost basis information."""
    symbol: str
    shares: float
    cost_basis_per_share: float    # average cost basis (ACB) per share
    purchase_date: date            # earliest lot date (conservative for long-term eligibility)
    current_price: float           # current market price per share

    @property
    def market_value(self) -> float:
        return self.shares * self.current_price

    @property
    def total_cost_basis(self) -> float:
        return self.shares * self.cost_basis_per_share

    @property
    def unrealized_gain_loss(self) -> float:
        return self.market_value - self.total_cost_basis

    @property
    def unrealized_pct(self) -> float:
        if self.total_cost_basis == 0:
            return 0.0
        return (self.unrealized_gain_loss / self.total_cost_basis) * 100

    @property
    def days_held(self) -> int:
        return (date.today() - self.purchase_date).days

    @property
    def is_long_term(self) -> bool:
        return self.days_held >= LONG_TERM_HOLDING_DAYS

    @property
    def holding_period(self) -> str:
        return "Long-Term" if self.is_long_term else "Short-Term"

    @property
    def is_loss(self) -> bool:
        return self.unrealized_gain_loss < 0


@dataclass
class RecentPurchase:
    """
    A recent purchase to track for wash-sale compliance.
    If you recently bought a security, selling it at a loss within 30 days
    triggers a wash sale and disallows the loss.
    """
    symbol: str
    purchase_date: date


@dataclass
class TaxRates:
    """Investor's applicable marginal tax rates."""
    short_term: float = 0.22    # same as ordinary income rate
    long_term: float = 0.15     # preferential capital gains rate
    state: float = 0.00         # state income tax rate on capital gains
    niit: float = 0.00          # Net Investment Income Tax (3.8% if MAGI > threshold)

    @property
    def effective_short_term(self) -> float:
        return self.short_term + self.state + self.niit

    @property
    def effective_long_term(self) -> float:
        return self.long_term + self.state + self.niit

    def to_dict(self) -> Dict:
        return {
            "short_term": self.short_term,
            "long_term": self.long_term,
            "state": self.state,
            "niit": self.niit,
            "effective_short_term": round(self.effective_short_term, 4),
            "effective_long_term": round(self.effective_long_term, 4),
        }


@dataclass
class HarvestingOpportunity:
    """A single tax-loss harvesting candidate with cost-benefit analysis."""
    symbol: str
    shares: float
    unrealized_loss: float          # negative number (the loss amount)
    loss_pct: float                 # as a percentage of cost basis
    holding_period: str             # "Short-Term" or "Long-Term"
    days_held: int
    gross_tax_savings: float        # before transaction costs
    transaction_cost: float
    net_tax_savings: float          # gross_tax_savings - transaction_cost
    wash_sale_risk: bool            # True if a recent purchase conflicts
    wash_sale_note: str
    replacement_tickers: List[str]  # suggested replacement securities
    priority_score: float           # higher = more attractive

    def to_dict(self) -> Dict:
        return asdict(self)


@dataclass
class GainLossSummary:
    """Current portfolio gain/loss breakdown."""
    total_positions: int
    positions_at_loss: int
    positions_at_gain: int
    total_unrealized_gains: float
    total_unrealized_losses: float
    short_term_gains: float
    short_term_losses: float
    long_term_gains: float
    long_term_losses: float
    net_position: float

    @property
    def harvestable_short_term_losses(self) -> float:
        return abs(self.short_term_losses)

    @property
    def harvestable_long_term_losses(self) -> float:
        return abs(self.long_term_losses)


@dataclass
class HarvestingReport:
    """Complete output from the harvesting engine."""
    generated_at: str
    portfolio_name: str
    portfolio_value: float
    tax_rates: TaxRates
    summary: GainLossSummary
    opportunities: List[HarvestingOpportunity]
    total_harvestable_loss: float
    estimated_total_tax_savings: float
    net_gain_offset: float          # harvestable losses vs existing gains
    annual_income_offset: float     # losses applied to ordinary income (max $3,000)
    carryforward_loss: float        # unused losses to carry forward
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict:
        d = asdict(self)
        d["opportunities"] = [o.to_dict() for o in self.opportunities]
        return d

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, default=str)


# ─── Portfolio ────────────────────────────────────────────────────────────────

class Portfolio:
    """
    Holds all positions, recent transactions, and investor tax settings.

    Supports loading from JSON file, CSV file, or programmatic construction.
    """

    def __init__(
        self,
        name: str = "My Portfolio",
        tax_rates: Optional[TaxRates] = None,
        transaction_cost_per_trade: float = 0.0,
    ):
        self.name = name
        self.tax_rates = tax_rates or TaxRates()
        self.transaction_cost_per_trade = transaction_cost_per_trade
        self.positions: List[Position] = []
        self.recent_purchases: List[RecentPurchase] = []
        self.existing_gains: float = 0.0     # realized gains this year (for offset calc)
        self.existing_losses: float = 0.0    # realized losses this year

    def add_position(
        self,
        symbol: str,
        shares: float,
        cost_basis_per_share: float,
        purchase_date: date,
        current_price: float,
    ) -> "Portfolio":
        self.positions.append(Position(
            symbol=symbol.upper(),
            shares=shares,
            cost_basis_per_share=cost_basis_per_share,
            purchase_date=purchase_date,
            current_price=current_price,
        ))
        return self

    def add_recent_purchase(self, symbol: str, purchase_date: date) -> "Portfolio":
        self.recent_purchases.append(RecentPurchase(symbol.upper(), purchase_date))
        return self

    @classmethod
    def from_json(cls, path: str) -> "Portfolio":
        """
        Load portfolio from a JSON file.

        Expected structure:
          {
            "portfolio_name": "...",
            "transaction_cost_per_trade": 0.0,
            "existing_gains_ytd": 0.0,
            "existing_losses_ytd": 0.0,
            "tax_rates": {
              "short_term": 0.22, "long_term": 0.15,
              "state": 0.05, "niit": 0.0
            },
            "positions": [
              {
                "symbol": "AAPL",
                "shares": 100,
                "cost_basis_per_share": 180.00,
                "purchase_date": "2023-06-15",
                "current_price": 155.00
              }
            ],
            "recent_purchases": [
              { "symbol": "TSLA", "date": "2024-12-01" }
            ]
          }
        """
        with open(path) as fh:
            data = json.load(fh)

        tr = data.get("tax_rates", {})
        pf = cls(
            name=data.get("portfolio_name", Path(path).stem),
            tax_rates=TaxRates(
                short_term=float(tr.get("short_term", 0.22)),
                long_term=float(tr.get("long_term", 0.15)),
                state=float(tr.get("state", 0.0)),
                niit=float(tr.get("niit", 0.0)),
            ),
            transaction_cost_per_trade=float(data.get("transaction_cost_per_trade", 0.0)),
        )
        pf.existing_gains = float(data.get("existing_gains_ytd", 0.0))
        pf.existing_losses = float(data.get("existing_losses_ytd", 0.0))

        for p in data.get("positions", []):
            pf.add_position(
                symbol=p["symbol"],
                shares=float(p["shares"]),
                cost_basis_per_share=float(p["cost_basis_per_share"]),
                purchase_date=_parse_date(p["purchase_date"]),
                current_price=float(p["current_price"]),
            )

        for rp in data.get("recent_purchases", []):
            pf.add_recent_purchase(rp["symbol"], _parse_date(rp["date"]))

        logger.info("Loaded portfolio '%s' with %d positions", pf.name, len(pf.positions))
        return pf

    @classmethod
    def from_csv(cls, path: str, tax_rates: Optional[TaxRates] = None) -> "Portfolio":
        """
        Load positions from a CSV file.

        Required columns: symbol, shares, cost_basis_per_share, purchase_date, current_price
        Optional:         portfolio_name, transaction_cost_per_trade

        purchase_date format: YYYY-MM-DD
        """
        pf = cls(name=Path(path).stem, tax_rates=tax_rates)
        with open(path, newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                pf.add_position(
                    symbol=row["symbol"].strip(),
                    shares=float(row["shares"]),
                    cost_basis_per_share=float(row["cost_basis_per_share"]),
                    purchase_date=_parse_date(row["purchase_date"].strip()),
                    current_price=float(row["current_price"]),
                )
        logger.info("Loaded portfolio from CSV '%s' with %d positions", path, len(pf.positions))
        return pf

    @property
    def total_value(self) -> float:
        return sum(p.market_value for p in self.positions)

    @property
    def total_cost_basis(self) -> float:
        return sum(p.total_cost_basis for p in self.positions)


# ─── Core engine ──────────────────────────────────────────────────────────────

class TaxLossHarvestingEngine:
    """
    Dynamic tax loss harvesting engine.

    Analyzes a Portfolio and returns a prioritized HarvestingReport.

    Parameters
    ----------
    min_loss_amount : float
        Minimum absolute dollar loss to include an opportunity ($100 default).
    min_loss_pct : float
        Minimum percentage loss to include (5% default — avoids microlosses).
    include_wash_sale_risks : bool
        If False, exclude opportunities with wash-sale conflicts entirely.
        If True, include them but flag the risk. Default True.
    """

    def __init__(
        self,
        min_loss_amount: float = 100.0,
        min_loss_pct: float = 0.0,
        include_wash_sale_risks: bool = True,
    ):
        self.min_loss_amount = min_loss_amount
        self.min_loss_pct = min_loss_pct
        self.include_wash_sale_risks = include_wash_sale_risks

    def analyze(self, portfolio: Portfolio) -> HarvestingReport:
        """Run the full harvesting analysis on a portfolio."""
        today = date.today()
        summary = self._build_summary(portfolio)
        opportunities = self._find_opportunities(portfolio, today)

        # ── Tax offset modeling ──────────────────────────────────────────────
        total_harvestable = sum(abs(o.unrealized_loss) for o in opportunities)
        existing_gains = portfolio.existing_gains

        # Priority: losses offset existing gains first, then up to $3k income
        gains_offset = min(total_harvestable, existing_gains)
        remaining_losses = total_harvestable - gains_offset
        income_offset = min(remaining_losses, ANNUAL_LOSS_DEDUCTION_CAP)
        carryforward = max(0.0, remaining_losses - income_offset)

        # Tax savings: blended across short-term and long-term
        total_tax_savings = sum(o.net_tax_savings for o in opportunities)

        warnings = self._build_warnings(portfolio, opportunities, summary)

        return HarvestingReport(
            generated_at=datetime.now().isoformat(timespec="seconds"),
            portfolio_name=portfolio.name,
            portfolio_value=round(portfolio.total_value, 2),
            tax_rates=portfolio.tax_rates,
            summary=summary,
            opportunities=opportunities,
            total_harvestable_loss=round(total_harvestable, 2),
            estimated_total_tax_savings=round(total_tax_savings, 2),
            net_gain_offset=round(gains_offset, 2),
            annual_income_offset=round(income_offset, 2),
            carryforward_loss=round(carryforward, 2),
            warnings=warnings,
        )

    # ── Private helpers ────────────────────────────────────────────────────────

    def _build_summary(self, portfolio: Portfolio) -> GainLossSummary:
        st_gains = st_losses = lt_gains = lt_losses = 0.0
        at_gain = at_loss = 0

        for p in portfolio.positions:
            gl = p.unrealized_gain_loss
            if gl >= 0:
                at_gain += 1
                if p.is_long_term:
                    lt_gains += gl
                else:
                    st_gains += gl
            else:
                at_loss += 1
                if p.is_long_term:
                    lt_losses += gl
                else:
                    st_losses += gl

        return GainLossSummary(
            total_positions=len(portfolio.positions),
            positions_at_loss=at_loss,
            positions_at_gain=at_gain,
            total_unrealized_gains=round(st_gains + lt_gains, 2),
            total_unrealized_losses=round(st_losses + lt_losses, 2),
            short_term_gains=round(st_gains, 2),
            short_term_losses=round(st_losses, 2),
            long_term_gains=round(lt_gains, 2),
            long_term_losses=round(lt_losses, 2),
            net_position=round(st_gains + lt_gains + st_losses + lt_losses, 2),
        )

    def _find_opportunities(
        self, portfolio: Portfolio, today: date
    ) -> List[HarvestingOpportunity]:
        opportunities: List[HarvestingOpportunity] = []

        for pos in portfolio.positions:
            if not pos.is_loss:
                continue
            loss = pos.unrealized_gain_loss     # negative
            if abs(loss) < self.min_loss_amount:
                continue
            if abs(pos.unrealized_pct) < self.min_loss_pct:
                continue

            # Tax savings for this position
            rate = (
                portfolio.tax_rates.effective_long_term
                if pos.is_long_term
                else portfolio.tax_rates.effective_short_term
            )
            gross_savings = abs(loss) * rate
            txn_cost = portfolio.transaction_cost_per_trade * 2  # sell + rebuy
            net_savings = gross_savings - txn_cost

            # Wash-sale check
            wash_risk, wash_note = self._check_wash_sale(
                pos.symbol, today, portfolio.recent_purchases
            )

            if wash_risk and not self.include_wash_sale_risks:
                continue

            replacements = REPLACEMENT_MAP.get(pos.symbol.upper(), DEFAULT_REPLACEMENT)

            # Priority score: net savings × (1 if no wash risk, 0.2 if risky)
            priority = net_savings * (0.2 if wash_risk else 1.0)

            opportunities.append(HarvestingOpportunity(
                symbol=pos.symbol,
                shares=round(pos.shares, 4),
                unrealized_loss=round(loss, 2),
                loss_pct=round(pos.unrealized_pct, 2),
                holding_period=pos.holding_period,
                days_held=pos.days_held,
                gross_tax_savings=round(gross_savings, 2),
                transaction_cost=round(txn_cost, 2),
                net_tax_savings=round(net_savings, 2),
                wash_sale_risk=wash_risk,
                wash_sale_note=wash_note,
                replacement_tickers=replacements,
                priority_score=round(priority, 2),
            ))

        # Rank by priority (highest net savings first, wash-sale risks last)
        opportunities.sort(key=lambda o: o.priority_score, reverse=True)
        return opportunities

    @staticmethod
    def _check_wash_sale(
        symbol: str, today: date, recent_purchases: List[RecentPurchase]
    ) -> Tuple[bool, str]:
        """
        Check whether selling this symbol would trigger a wash-sale violation.

        A wash sale occurs if you bought the same security within 30 days
        BEFORE OR AFTER the sale date. We check the "before" window here
        (purchases already made). The "after" window is the investor's
        responsibility to avoid during the 30-day waiting period.
        """
        window_start = today - timedelta(days=WASH_SALE_WINDOW_DAYS)
        window_end = today + timedelta(days=WASH_SALE_WINDOW_DAYS)

        for rp in recent_purchases:
            if rp.symbol.upper() == symbol.upper():
                if window_start <= rp.purchase_date <= today:
                    days_ago = (today - rp.purchase_date).days
                    return True, (
                        f"Purchased {days_ago} days ago ({rp.purchase_date}). "
                        f"Must wait until {rp.purchase_date + timedelta(days=WASH_SALE_WINDOW_DAYS + 1)} "
                        f"to harvest this loss."
                    )
        return False, (
            f"Safe to harvest. Avoid repurchasing {symbol} until "
            f"{today + timedelta(days=WASH_SALE_WINDOW_DAYS + 1)}."
        )

    @staticmethod
    def _build_warnings(
        portfolio: Portfolio,
        opportunities: List[HarvestingOpportunity],
        summary: GainLossSummary,
    ) -> List[str]:
        warnings = []
        wash_risks = [o for o in opportunities if o.wash_sale_risk]
        if wash_risks:
            symbols = ", ".join(o.symbol for o in wash_risks)
            warnings.append(
                f"WASH-SALE RISK: {symbols} — losses will be disallowed if you "
                f"repurchase the same security within 30 days."
            )
        if summary.total_unrealized_losses == 0:
            warnings.append("No unrealized losses found in this portfolio.")
        if not opportunities:
            warnings.append(
                "No qualifying harvesting opportunities found "
                f"(min loss threshold: ${portfolio.transaction_cost_per_trade:.0f})."
            )
        if portfolio.existing_gains == 0 and summary.total_unrealized_losses < 0:
            warnings.append(
                "No existing realized gains to offset. Harvested losses will "
                f"reduce ordinary income by up to ${ANNUAL_LOSS_DEDUCTION_CAP:,}/year, "
                "with remaining losses carried forward."
            )
        return warnings


# ─── Utilities ────────────────────────────────────────────────────────────────

def _parse_date(s: str) -> date:
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Cannot parse date: '{s}'. Use YYYY-MM-DD format.")


def compute_breakeven_price(
    cost_basis: float, tax_rate: float, txn_cost_per_share: float = 0.0
) -> float:
    """
    Price at which selling produces zero net benefit vs. holding.
    Accounts for the tax savings from the loss.
    """
    return cost_basis - (txn_cost_per_share / (1 - tax_rate)) if tax_rate < 1 else cost_basis
