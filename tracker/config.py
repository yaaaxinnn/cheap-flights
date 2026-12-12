"""讀取config.yaml。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class Config:
    origin_city: str
    months_ahead: int
    min_trip_days: int
    max_trip_days: int
    currency: str
    fallback_currency: str
    fallback_rate: float
    below_average_ratio: float
    min_history_days: int
    max_per_route: int
    max_per_run: int
    price_caps: dict[str, int]
    # 機場代碼 -> (國家, 中文名稱)
    destinations: dict[str, tuple[str, str]] = field(default_factory=dict)

    def country_of(self, airport: str) -> str | None:
        info = self.destinations.get(airport)
        return info[0] if info else None

    def name_of(self, airport: str) -> str:
        info = self.destinations.get(airport)
        if info:
            return info[1]
        return ORIGIN_NAMES.get(airport, airport)

    def cap_for(self, airport: str) -> int | None:
        country = self.country_of(airport)
        if country is None:
            return None
        return self.price_caps.get(country)


ORIGIN_NAMES = {"TPE": "桃園", "TSA": "松山"}


def load_config(path: str | Path) -> Config:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    alert = raw.get("alert", {})
    destinations: dict[str, tuple[str, str]] = {}
    for country, airports in (raw.get("destinations") or {}).items():
        for code, name in (airports or {}).items():
            destinations[str(code).upper()] = (country, str(name))
    if not destinations:
        raise ValueError("config.yaml裡沒有任何目的地")
    return Config(
        origin_city=str(raw.get("origin_city", "TPE")).upper(),
        months_ahead=int(raw.get("months_ahead", 6)),
        min_trip_days=int(raw.get("min_trip_days", 3)),
        max_trip_days=int(raw.get("max_trip_days", 7)),
        currency=str(raw.get("currency", "twd")).lower(),
        fallback_currency=str(raw.get("fallback_currency", "usd")).lower(),
        fallback_rate=float(raw.get("fallback_rate", 32.0)),
        below_average_ratio=float(alert.get("below_average_ratio", 0.2)),
        min_history_days=int(alert.get("min_history_days", 30)),
        max_per_route=int(alert.get("max_per_route", 3)),
        max_per_run=int(alert.get("max_per_run", 20)),
        price_caps={str(k): int(v) for k, v in (raw.get("price_caps") or {}).items()},
        destinations=destinations,
    )
