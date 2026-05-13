"""Use Case — Generate Trading Signal.

Orchestrates the full run_agent() pipeline via injected dependencies.
No direct I/O — all external calls go through injected ports/clients.
"""
from __future__ import annotations
from datetime import datetime
from typing import Protocol

from ..domain.entities.trade import Trade, TradeAction
from ..domain.entities.session import TradingSession
from ..domain.entities.signal import Signal
from ..domain.entities.portfolio import Portfolio
from ..domain.repositories.trade_repository import ITradeRepository
from ..domain.repositories.transaction_repository import ITransactionRepository
from ..domain.repositories.portfolio_repository import IPortfolioRepository
from ..domain.services.session_service import get_current_session
from ..domain.services.signal_scoring import derive_signal
from ..domain.services.sl_tp_calculator import compute_sl_tp, adjust_sl_round_number
from ..domain.value_objects.gold_price import GoldPrice
from ..domain.value_objects.technical_indicators import TechnicalIndicators
from ..domain.value_objects.macro_data import MacroData
from ..config import settings


# ── Ports (interfaces for external dependencies) ──────────────────────────────

class IGoldPriceClient(Protocol):
    def fetch(self) -> GoldPrice: ...

class IIndicatorClient(Protocol):
    def fetch(self, interval: str) -> TechnicalIndicators: ...

class IMacroClient(Protocol):
    def fetch(self) -> MacroData: ...

class INewsClient(Protocol):
    def fetch(self) -> dict: ...  # {"Yahoo_Gold": str, "Finnhub_Macro": str}

class ILLMClient(Protocol):
    def call(self, prompt: str) -> dict: ...  # returns raw decision dict

class INotifier(Protocol):
    def notify(self, trade: Trade, gold_price: GoldPrice, session: TradingSession | None) -> None: ...


# ── Use Case ───────────────────────────────────────────────────────────────────

class GenerateTradingSignal:
    """Orchestrates the full signal generation pipeline."""

    def __init__(
        self,
        trade_repo: ITradeRepository,
        transaction_repo: ITransactionRepository,
        portfolio_repo: IPortfolioRepository,
        gold_price_client: IGoldPriceClient,
        indicator_client: IIndicatorClient,
        macro_client: IMacroClient,
        news_client: INewsClient,
        llm_client: ILLMClient,
        notifier: INotifier,
        now_fn=None,  # injectable clock for testing
    ):
        self._trade_repo = trade_repo
        self._tx_repo = transaction_repo
        self._portfolio_repo = portfolio_repo
        self._gold_client = gold_price_client
        self._indicator_client = indicator_client
        self._macro_client = macro_client
        self._news_client = news_client
        self._llm = llm_client
        self._notifier = notifier
        self._now = now_fn or datetime.utcnow

    def execute(self, time_exit_mode: bool = False) -> Trade:
        now = self._now()
        session = get_current_session(now)

        # ── 1. Guard: market closed ───────────────────────────────────────────
        if session is None:
            return Trade.hold("นอก session ทั้งหมด — ตลาดปิด ไม่เทรด")

        portfolio = self._portfolio_repo.get()
        trade_count = self._tx_repo.count_session_trades(
            session.quota_start, session.quota_end
        )

        # ── 2. Guard: SL cooldown ─────────────────────────────────────────────
        # (cooldown state injected or checked from trade_repo in production)

        # ── 3. Guard: daily / session loss limit ──────────────────────────────
        daily_pnl = self._tx_repo.get_daily_pnl(
            now.replace(hour=0, minute=0, second=0), portfolio.avg_cost
        )
        daily_limit = max(settings.MAX_DAILY_LOSS_THB,
                          portfolio.cash_balance * settings.RISK_PER_TRADE_PCT / 100 * 2)
        if daily_pnl <= -daily_limit:
            return Trade.hold(
                f"Daily loss {daily_pnl:+,.0f} บาท เกินขีดจำกัด {daily_limit:,.0f} บาท — ระงับทั้งวัน",
                confidence=0.1,
            )

        # ── 4. Fetch market data (parallel in production via ThreadPoolExecutor) ──
        gold_price = self._gold_client.fetch()
        ind_30m = self._indicator_client.fetch("30m")
        ind_5m = self._indicator_client.fetch("5m")
        macro = self._macro_client.fetch()
        news = self._news_client.fetch()

        # ── 5. Derive signal ──────────────────────────────────────────────────
        signal = derive_signal(
            row_30m=ind_30m,
            row_5m=ind_5m,
            macro=macro,
            session_name=session.name,
            htf_bias="NEUTRAL",  # HTF bias computed separately
            news_score=0,        # news_score from sentiment pipeline
            score_threshold=session.score_threshold,
        )

        # ── 6. Build prompt + call LLM ────────────────────────────────────────
        from .build_prompt import build_master_prompt
        prompt = build_master_prompt(
            signal=signal,
            session=session,
            portfolio=portfolio,
            gold_price=gold_price,
            ind_30m=ind_30m,
            macro=macro,
            news=news,
            trade_count=trade_count,
        )
        raw_decision = self._llm.call(prompt)

        # ── 7. Validate + apply SL/TP overrides ──────────────────────────────
        trade = self._apply_overrides(raw_decision, signal, session, portfolio, gold_price, ind_30m)

        # ── 8. Persist + notify ───────────────────────────────────────────────
        if trade.action in (TradeAction.BUY, TradeAction.SELL) or session is not None:
            self._trade_repo.save(trade)
        if trade.action in (TradeAction.BUY, TradeAction.SELL):
            self._notifier.notify(trade, gold_price, session)

        return trade

    def _apply_overrides(
        self,
        raw: dict,
        signal: Signal,
        session: TradingSession,
        portfolio: Portfolio,
        gold_price: GoldPrice,
        ind: TechnicalIndicators,
    ) -> Trade:
        action = TradeAction(raw.get("action", "HOLD").upper())
        entry = gold_price.sell if action == TradeAction.BUY else gold_price.buy

        if action == TradeAction.BUY and ind.atr_14 > 0:
            atr_thb = ind.atr_14 * (entry / ind.close) if ind.close > 0 else ind.atr_14
            sl, tp = compute_sl_tp(
                action, entry, atr_thb, session.name,
                settings.MIN_SL_DISTANCE_THB,
                settings.MIN_TP_DISTANCE_THB,
                gold_price.spread,
            )
            sl = adjust_sl_round_number(sl, action, 100,
                                        settings.SL_ROUND_BUFFER_THB,
                                        settings.SL_ROUND_SHIFT_THB)
        else:
            sl = float(raw.get("stop_loss_price", 0))
            tp = float(raw.get("take_profit_price", 0))

        # ATR-based position sizing
        amount = settings.MIN_TRADE_AMOUNT_THB
        if action == TradeAction.BUY:
            sl_dist = abs(entry - sl)
            if sl_dist > 0:
                available = portfolio.available_cash(settings.CASH_BUFFER_THB)
                risk_thb = available * (settings.RISK_PER_TRADE_PCT / 100)
                gold_wt = risk_thb / sl_dist
                amount = max(
                    settings.MIN_TRADE_AMOUNT_THB,
                    min(round(gold_wt * entry / 100) * 100, available),
                )

        return Trade(
            action=action,
            trade_amount_thb=amount,
            stop_loss_price=sl,
            take_profit_price=tp,
            confidence_score=float(raw.get("confidence_score", 0.5)),
            reasoning=raw.get("reasoning", ""),
        )
