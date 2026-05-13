"""Use Case — Validate LLM decision against risk rules."""
from __future__ import annotations
from dataclasses import dataclass

from ..domain.entities.trade import TradeAction
from ..domain.entities.portfolio import Portfolio
from ..domain.entities.session import TradingSession
from ..domain.value_objects.gold_price import GoldPrice
from ..config import settings


class LLMValidationError(Exception):
    pass


@dataclass
class ValidationResult:
    is_valid: bool
    errors: list[str]
    warnings: list[str]
    forced_hold: bool = False


def validate_trade_decision(
    decision: dict,
    portfolio: Portfolio,
    session: TradingSession | None,
    gold_price: GoldPrice | None,
    signal_score: int,
    is_emergency: bool,
    current_price: float,
) -> ValidationResult:
    """Pure validation — raises LLMValidationError on schema fail, else returns result."""
    errors, warnings = [], []

    # ── Schema ────────────────────────────────────────────────────────────────
    required = {
        "action": str,
        "trade_amount_thb": (int, float),
        "stop_loss_price": (int, float),
        "take_profit_price": (int, float),
        "confidence_score": (int, float),
        "reasoning": str,
    }
    for field, typ in required.items():
        if field not in decision:
            errors.append(f"Missing field: '{field}'")
            continue
        if not isinstance(decision[field], typ):
            try:
                decision[field] = float(decision[field])
            except Exception:
                errors.append(f"'{field}' type error: {decision[field]!r}")
    if errors:
        raise LLMValidationError("Schema: " + ", ".join(errors))

    action = TradeAction(str(decision["action"]).upper())
    conf = float(decision["confidence_score"])
    total_gold = portfolio.total_gold
    cash = portfolio.cash_balance
    avg_cost = portfolio.avg_cost
    available = portfolio.available_cash(settings.CASH_BUFFER_THB)

    # ── Spread check ──────────────────────────────────────────────────────────
    if gold_price and action in (TradeAction.BUY, TradeAction.SELL):
        if not gold_price.is_spread_acceptable(settings.SPREAD_LIMIT_THB):
            spread = gold_price.spread
            if is_emergency:
                warnings.append(f"Spread กว้าง ({spread:.0f} บาท) แต่อยู่ใน EMERGENCY — ยืนยันเทรดต่อ")
            else:
                errors.append(f"Spread กว้างผิดปกติ ({spread:.0f} > {settings.SPREAD_LIMIT_THB}) — ระงับเทรด")

    # ── No SELL without position ───────────────────────────────────────────────
    if action == TradeAction.SELL and total_gold <= 0:
        errors.append("ห้าม SELL: ไม่มีทองที่ถืออยู่ (total_gold = 0) — บังคับ HOLD")

    # ── Double-BUY guard ──────────────────────────────────────────────────────
    if action == TradeAction.BUY and total_gold > 0:
        if available < settings.MIN_TRADE_AMOUNT_THB:
            errors.append(
                f"ห้าม BUY เพิ่ม: cash ไม่พอ (available={available:,.0f} < {settings.MIN_TRADE_AMOUNT_THB:,} บาท)"
            )
        if conf < 0.8:
            errors.append(f"ห้าม double BUY: confidence {conf:.0%} < 80%")
        if avg_cost > 0 and current_price < avg_cost:
            loss_pct = (avg_cost - current_price) / avg_cost * 100
            if loss_pct > 0.3:
                errors.append(f"ห้าม double BUY: position ขาดทุน {loss_pct:.2f}% — ห้าม average down")

    # ── Trade amount ──────────────────────────────────────────────────────────
    trade_amt = float(decision.get("trade_amount_thb", 0))
    if action == TradeAction.BUY:
        if trade_amt < settings.MIN_TRADE_AMOUNT_THB:
            errors.append(f"trade_amount ({trade_amt:,.0f}) ต่ำกว่าขั้นต่ำ ({settings.MIN_TRADE_AMOUNT_THB:,})")
        if trade_amt > available:
            errors.append(f"trade_amount ({trade_amt:,.0f}) เกิน available ({available:,.0f})")

    is_valid = len(errors) == 0
    return ValidationResult(is_valid=is_valid, errors=errors, warnings=warnings)
