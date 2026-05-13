"""TradingSession entity — encapsulates time-window, phase, and emergency state."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class SessionPhase(str, Enum):
    ALPHA = "alpha"    # Phase 1: 60% first — high score required
    QUOTA = "quota"    # Phase 2: 40% last — fill minimum trades


class EmergencyLevel(str, Enum):
    NONE = "none"
    SOFT = "soft"      # 30-60 min left in window
    HARD = "hard"      # 10-30 min left
    FINAL = "final"    # < 10 min left


@dataclass(frozen=True)
class TradingSession:
    name: str                  # "Asia" | "Europe" | "US" | "Saturday" | "Sunday"
    style: str
    start: datetime
    end: datetime
    quota_start: datetime
    quota_end: datetime
    quota_group: str
    is_weekend: bool
    phase: SessionPhase
    score_threshold: int
    progress_pct: float
    elapsed_min: float
    remaining_min: float
    emergency_level: EmergencyLevel
    front_loaded_emergency: bool

    @property
    def is_emergency(self) -> bool:
        return self.emergency_level != EmergencyLevel.NONE

    @property
    def is_soft_emergency(self) -> bool:
        return self.emergency_level == EmergencyLevel.SOFT

    @property
    def is_hard_emergency(self) -> bool:
        return self.emergency_level == EmergencyLevel.HARD

    @property
    def is_final_emergency(self) -> bool:
        return self.emergency_level == EmergencyLevel.FINAL

    def is_gap_session(self) -> bool:
        """Sessions followed by a long gap (overnight/weekend)."""
        return self.name in ("US", "Saturday", "Sunday")
