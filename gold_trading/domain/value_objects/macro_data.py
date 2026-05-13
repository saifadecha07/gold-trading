"""MacroData value object."""
from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class MacroData:
    dxy: float | str = "N/A"
    vix: float | str = "N/A"
    us_10y_yield: float | str = "N/A"
    usd_thb: float | str = "N/A"
    roc_dxy: float | str = "N/A"
    roc_usd_thb: float | str = "N/A"

    @classmethod
    def from_dict(cls, d: dict) -> "MacroData":
        return cls(
            dxy=d.get("DXY", "N/A"),
            vix=d.get("VIX", "N/A"),
            us_10y_yield=d.get("US_10Y_Yield", "N/A"),
            usd_thb=d.get("USD_THB", "N/A"),
            roc_dxy=d.get("ROC_DXY", "N/A"),
            roc_usd_thb=d.get("ROC_USD_THB", "N/A"),
        )
