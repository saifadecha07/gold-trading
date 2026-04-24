# Signal-Only Backtest with Local LLM

Core files are under `backtest/`. The root `backtest_engine.py` and `backtest_prompts.py` are compatibility wrappers.

## What This Backtest Does

- Runs a walk-forward backtest for 2025 train and 2026 test
- Uses LLM decisions on each candle
- Uses local DB data only: `indicator_macro.db` and `new_history.db`
- Uses `gold_agent` logic for score, regime, prompt assembly, validator, and SL/TP logic
- Runs in signal-only mode: open a trade, close it on TP/SL or opposite signal, then compute price-difference PnL
- Lets the LLM choose `BUY`, `SELL`, or `HOLD`

## Required Files

Place these files in the project root:

- `indicator_macro.db`
- `new_history.db`

The engine reads:

- `indicator_macro.db` table `ohlcv_30m`
- `new_history.db` table `news`

## Python Requirements

Install dependencies:

```bash
pip install -r requirements.txt
```

For Ollama-only usage, `requests` is the minimum extra package the engine needs. `requirements.txt` already includes it.

## Ollama Setup

Install Ollama, then pull a model such as:

```bash
ollama pull qwen2.5:14b
```

Run the server:

```bash
ollama serve
```

## Run

PowerShell:

```powershell
$env:LLM_BACKEND="ollama"
$env:OLLAMA_MODEL="qwen2.5:14b"
python backtest_engine.py
```

Optional environment variables:

```powershell
$env:BACKTEST_LLM_RETRIES="2"
$env:BACKTEST_VERBOSE_LOG="true"
```

## Outputs

- `backtest_trades_temp0.0.csv`
- `backtest_trades_temp0.4.csv`
- `backtest_summary.csv`

`backtest_trades_*.csv` contains closed trade records:

- entry timestamp
- exit timestamp
- direction
- entry price
- exit price
- stop loss
- take profit
- score
- confidence
- result
- pnl
- decision source
- LLM reasoning

## Notes

- The active run path no longer uses portfolio simulation.
- `BACKTEST_INITIAL_CASH` is no longer meaningful for the active signal-only mode.
- PnL is based on entry/exit price difference per closed trade.
- Walk-forward self-labeling by month is intentional and remains the active design.
