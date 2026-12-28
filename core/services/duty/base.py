from __future__ import annotations

from abc import ABC, abstractmethod

from core.models import Team


class DutyProvider(ABC):
    """Look up the current on-call person for a given team."""

    @abstractmethod
    def get_current_duty(self, team: Team, calendar_id: str | None = None, *, role: str = "default") -> str | None: ...


class NullDutyProvider(DutyProvider):
    """Fallback for installations without a calendar provider."""

    def get_current_duty(self, team: Team, calendar_id: str | None = None, *, role: str = "default") -> str | None:
        return None
