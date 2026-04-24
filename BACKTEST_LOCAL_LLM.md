# Signal-Only Backtest Docs Moved

Backtest files are now grouped under [`backtest/`](C:/Users/saifa/Desktop/gold/backtest).

- Engine: [`backtest/engine.py`](C:/Users/saifa/Desktop/gold/backtest/engine.py)
- Prompts: [`backtest/prompts.py`](C:/Users/saifa/Desktop/gold/backtest/prompts.py)
- Docs: [`backtest/BACKTEST_LOCAL_LLM.md`](C:/Users/saifa/Desktop/gold/backtest/BACKTEST_LOCAL_LLM.md)

This command still works:

```powershell
python backtest_engine.py
```

Current mode summary:

- Uses `indicator_macro.db` and `new_history.db` only
- Uses local Ollama by default
- Runs signal-only paired-trade backtest
- No portfolio simulation or transaction ledger in the active run path
