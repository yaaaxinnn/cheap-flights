"""Travelpayouts（Aviasales）Data API。

使用 /aviasales/v3/prices_for_dates，資料是Aviasales使用者近期搜尋留下的快取，
不是即時票價。官方說明：https://support.travelpayouts.com/hc/en-us/articles/203956163
這個端點的限制是每分鐘600次：https://support.travelpayouts.com/hc/en-us/articles/4402565416594
"""
from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any, Callable

import requests

API_URL = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
AVIASALES_BASE = "https://www.aviasales.com"

log = logging.getLogger(__name__)


class ApiError(Exception):
    """API回傳錯誤。"""


class AuthError(ApiError):
    """token無效或沒有權限。"""


@dataclass
class Offer:
    origin: str           # 出發機場，例如TPE或TSA
    destination: str      # 目的地機場
    depart_date: str      # YYYY-MM-DD（當地日期）
    return_date: str      # YYYY-MM-DD
    price: int            # 新台幣，含稅來回
    airline: str = ""
    flight_number: str = ""
    transfers: int | None = None
    return_transfers: int | None = None
    link: str = ""        # Aviasales搜尋連結

    @property
    def route(self) -> str:
        return f"{self.origin}-{self.destination}"

    @property
    def key(self) -> str:
        return f"{self.route}|{self.depart_date}|{self.return_date}"

    @property
    def trip_days(self) -> int:
        """含出發和回程當天的天數，3天2夜回傳3。"""
        d1 = date.fromisoformat(self.depart_date)
        d2 = date.fromisoformat(self.return_date)
        return (d2 - d1).days + 1

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["trip_days"] = self.trip_days
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Offer":
        fields = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**fields)


class TravelpayoutsClient:
    def __init__(
        self,
        token: str,
        session: requests.Session | None = None,
        min_interval: float = 0.15,
        max_retries: int = 4,
        timeout: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not token:
            raise AuthError("沒有設定TRAVELPAYOUTS_TOKEN")
        self.token = token
        self.session = session or requests.Session()
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.timeout = timeout
        self._sleep = sleep
        self._clock = clock
        self._last_call = -1e9
        self.calls = 0

    def _throttle(self) -> None:
        wait = self.min_interval - (self._clock() - self._last_call)
        if wait > 0:
            self._sleep(wait)
        self._last_call = self._clock()

    def prices_for_dates(
        self,
        origin: str,
        destination: str,
        departure_at: str,
        return_at: str,
        currency: str,
        limit: int = 1000,
    ) -> dict[str, Any]:
        """回傳API的原始JSON（含success、data、currency）。"""
        params = {
            "origin": origin,
            "destination": destination,
            "departure_at": departure_at,
            "return_at": return_at,
            "one_way": "false",
            "direct": "false",
            "sorting": "price",
            "unique": "false",
            "currency": currency,
            "limit": limit,
            "page": 1,
        }
        headers = {"X-Access-Token": self.token, "Accept-Encoding": "gzip, deflate"}
        last_error: Exception | None = None
        for attempt in range(self.max_retries):
            self._throttle()
            self.calls += 1
            try:
                resp = self.session.get(API_URL, params=params, headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                last_error = exc
                self._sleep(2 ** attempt)
                continue
            if resp.status_code in (401, 403):
                raise AuthError(f"Travelpayouts拒絕存取（HTTP {resp.status_code}），請檢查TRAVELPAYOUTS_TOKEN")
            if resp.status_code == 429:
                reset = resp.headers.get("X-Rate-Limit-Reset")
                try:
                    wait = float(reset) + 1 if reset else 60.0
                except ValueError:
                    wait = 60.0
                log.warning("超過查詢次數限制，等待%.0f秒", wait)
                self._sleep(wait)
                last_error = ApiError("HTTP 429")
                continue
            if resp.status_code >= 500:
                last_error = ApiError(f"HTTP {resp.status_code}")
                self._sleep(2 ** attempt)
                continue
            try:
                payload = resp.json()
            except ValueError as exc:
                raise ApiError(f"回應不是JSON（HTTP {resp.status_code}）") from exc
            if resp.status_code >= 400 or not payload.get("success", False):
                raise ApiError(str(payload.get("error") or f"HTTP {resp.status_code}"))
            return payload
        raise ApiError(f"重試{self.max_retries}次仍失敗：{last_error}")


def response_currency(payload: dict[str, Any]) -> str | None:
    cur = payload.get("currency")
    if not cur:
        for item in payload.get("data") or []:
            if item.get("currency"):
                cur = item["currency"]
                break
    return str(cur).lower() if cur else None


def parse_offers(payload: dict[str, Any], rate: float = 1.0) -> list[Offer]:
    """把API回應轉成Offer。rate是乘到價格上的匯率（新台幣查詢時為1）。"""
    offers: list[Offer] = []
    for item in payload.get("data") or []:
        dep = str(item.get("departure_at") or "")[:10]
        ret = str(item.get("return_at") or "")[:10]
        price = item.get("price")
        if not dep or not ret or price is None:
            continue
        try:
            date.fromisoformat(dep)
            date.fromisoformat(ret)
            value = int(round(float(price) * rate))
        except (ValueError, TypeError):
            continue
        offers.append(
            Offer(
                origin=str(item.get("origin_airport") or item.get("origin") or "").upper(),
                destination=str(item.get("destination_airport") or item.get("destination") or "").upper(),
                depart_date=dep,
                return_date=ret,
                price=value,
                airline=str(item.get("airline") or ""),
                flight_number=str(item.get("flight_number") or ""),
                transfers=item.get("transfers"),
                return_transfers=item.get("return_transfers"),
                link=str(item.get("link") or ""),
            )
        )
    return offers


def aviasales_url(offer: Offer) -> str:
    if offer.link.startswith(AVIASALES_BASE + "/"):
        return offer.link
    if offer.link.startswith("/"):
        return AVIASALES_BASE + offer.link
    d1 = date.fromisoformat(offer.depart_date)
    d2 = date.fromisoformat(offer.return_date)
    return f"{AVIASALES_BASE}/search/{offer.origin}{d1:%d%m}{offer.destination}{d2:%d%m}1"


def google_flights_url(offer: Offer) -> str:
    q = (
        f"Flights to {offer.destination} from {offer.origin} "
        f"on {offer.depart_date} through {offer.return_date}"
    )
    return "https://www.google.com/travel/flights?" + requests.compat.urlencode(
        {"q": q, "curr": "TWD", "hl": "zh-TW"}
    )
