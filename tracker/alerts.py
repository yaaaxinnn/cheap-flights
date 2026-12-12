"""判斷哪些票要通知。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .api import Offer
from .config import Config
from .storage import route_average


@dataclass
class Deal:
    offer: Offer
    reasons: list[str] = field(default_factory=list)
    average: float | None = None
    cap: int | None = None
    previous_price: int | None = None
    score: float = 0.0  # 越大越划算，用來排序


def find_deals(
    offers_by_route: dict[str, list[Offer]],
    history: dict[str, dict[str, int]],
    notified: dict[str, dict[str, Any]],
    config: Config,
    today: date,
) -> list[Deal]:
    deals: list[Deal] = []
    for route, offers in offers_by_route.items():
        if not offers:
            continue
        dest = offers[0].destination
        cap = config.cap_for(dest)
        avg = route_average(history.get(route), today, 30, config.min_history_days)
        route_deals: list[Deal] = []
        for offer in sorted(offers, key=lambda o: (o.price, o.depart_date)):
            reasons: list[str] = []
            score = 0.0
            if cap is not None and offer.price < cap:
                reasons.append(f"低於{config.country_of(dest)}門檻{cap:,}元")
                score = max(score, (cap - offer.price) / cap)
            if avg is not None and offer.price <= avg * (1 - config.below_average_ratio):
                pct = round((avg - offer.price) / avg * 100)
                reasons.append(f"比近30天均價{round(avg):,}元低{pct}%")
                score = max(score, (avg - offer.price) / avg)
            if not reasons:
                continue
            prev = notified.get(offer.key)
            prev_price = int(prev["price"]) if prev else None
            if prev_price is not None and offer.price >= prev_price:
                continue  # 已經通知過，而且沒有更便宜
            if prev_price is not None:
                reasons.append(f"比上次通知的{prev_price:,}元再降{prev_price - offer.price:,}元")
            route_deals.append(Deal(offer, reasons, avg, cap, prev_price, score))
            if len(route_deals) >= config.max_per_route:
                break
        deals.extend(route_deals)
    deals.sort(key=lambda d: (-d.score, d.offer.price))
    return deals[: config.max_per_run]


def mark_notified(notified: dict[str, dict[str, Any]], deals: list[Deal], today: date) -> None:
    for deal in deals:
        notified[deal.offer.key] = {"price": deal.offer.price, "at": today.isoformat()}
