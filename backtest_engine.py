"""Compatibility wrapper for the signal-only backtest package."""

from backtest import engine as _engine

globals().update(
    {
        name: getattr(_engine, name)
        for name in dir(_engine)
        if not name.startswith("__")
    }
)


if __name__ == "__main__":
    _engine.main()
