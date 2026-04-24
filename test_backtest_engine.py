import unittest

import backtest_engine as be


class BacktestEngineTests(unittest.TestCase):
    def test_lookup_news_uses_only_previous_days(self):
        dates = ["2026-01-01", "2026-01-02", "2026-01-03"]
        scores = [1.0, -1.0, 2.0]

        self.assertEqual(be._lookup_news("2026-01-01 09:00:00", dates, scores), 0)
        self.assertEqual(be._lookup_news("2026-01-02 09:00:00", dates, scores), 1)
        self.assertEqual(be._lookup_news("2026-01-03 09:00:00", dates, scores), 0)

    def test_rule_action_respects_regime_threshold(self):
        self.assertEqual(be._rule_action(2, "TRENDING"), "BUY")
        self.assertEqual(be._rule_action(3, "RANGING"), "BUY")
        self.assertEqual(be._rule_action(-2, "RANGING"), "SELL")

    def test_check_exit_carries_reasoning_and_costs(self):
        candle = {
            "timestamp": "2026-01-02 00:00:00",
            "Close": 100.0,
            "High": 102.0,
            "Low": 99.5,
            "ATR_14": 1.0,
            "Spread": 2.5,
            "Avg_Spread": 2.0,
        }
        trade = be._open_trade(
            candle=candle,
            direction="BUY",
            score=3,
            confidence=0.8,
            reasoning="test reasoning",
            source="fallback",
            sl_mult=1.0,
            tp_mult=1.0,
        )
        exit_candle = {
            "timestamp": "2026-01-02 00:30:00",
            "High": 105.0,
            "Low": 100.0,
            "Spread": 2.0,
            "Avg_Spread": 2.0,
        }

        result = be._check_exit(trade, exit_candle)

        self.assertIsNotNone(result)
        self.assertEqual(result.result, "WIN")
        self.assertEqual(result.decision_source, "fallback")
        self.assertEqual(result.llm_reasoning, "test reasoning")
        self.assertGreaterEqual(result.entry_slippage, 0.0)
        self.assertGreaterEqual(result.exit_slippage, 0.0)

    def test_build_test_prompt_includes_context_sections(self):
        prompt = be.build_test_prompt(
            t_index=1,
            close=100.0,
            ema14=101.0,
            ema30=99.0,
            macd_hist=0.5,
            rsi=45.0,
            bb_upper=103.0,
            bb_lower=97.0,
            atr=1.2,
            regime="TRENDING",
            dxy_roc=-0.2,
            usdthb_roc=0.1,
            vix=18.0,
            news_score=1,
            derived_score=3,
            portfolio_state="cash_balance_usd=1000",
            recent_transactions="2026-01-01 BUY units=1",
            blind_mode=True,
        )

        self.assertIn("Portfolio:", prompt)
        self.assertIn("cash_balance_usd=1000", prompt)
        self.assertIn("Recent transactions:", prompt)
        self.assertIn("trade_amount_usd", prompt)



if __name__ == "__main__":
    unittest.main()
