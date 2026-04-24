"""Compatibility wrapper for the backtest prompt module."""

from backtest import prompts as _prompts

globals().update(
    {
        name: getattr(_prompts, name)
        for name in dir(_prompts)
        if not name.startswith("__")
    }
)
