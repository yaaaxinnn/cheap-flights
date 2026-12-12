"""主程式：查價、存紀錄、找便宜票、推Telegram。

用法：
  python -m tracker.main               正常執行
  python -m tracker.main --no-send     只查價和存紀錄，不推Telegram
  python -m tracker.main --test-telegram  只送一則測試訊息，確認bot設定
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

import requests

from .alerts import find_deals, mark_notified
from .api import ApiError, AuthError, Offer, TravelpayoutsClient, parse_offers, response_currency
from .config import Config, load_config
from .storage import load_json, prune_notified, save_json, update_history
from .telegram import build_messages, send_message

TZ = ZoneInfo("Asia/Taipei")
ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("tracker")


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    year, month = d.year + y, m + 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    raise ValueError(d)


def month_str(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def usd_to_twd_rate(fallback: float, session: requests.Session | None = None) -> float:
    try:
        resp = (session or requests).get("https://open.er-api.com/v6/latest/USD", timeout=20)
        rate = float(resp.json()["rates"]["TWD"])
        if 10 < rate < 100:
            return rate
    except Exception as exc:  # noqa: BLE001
        log.warning("抓不到匯率，用設定檔的%.2f：%s", fallback, exc)
    return fallback


def fetch_offers(
    client: TravelpayoutsClient,
    config: Config,
    today: date,
    rate_fn: Callable[[float], float] = usd_to_twd_rate,
) -> tuple[dict[str, list[Offer]], str, int]:
    """查所有目的地，回傳 (航線 -> 票價清單, 實際用的幣別, 失敗次數)。"""
    end = add_months(today, config.months_ahead)
    months = []
    m = date(today.year, today.month, 1)
    while m <= end:
        months.append(m)
        m = add_months(m, 1)

    currency, rate = _pick_currency(client, config, months[0], rate_fn)
    failures = 0
    successes = 0
    best: dict[str, dict[tuple[str, str], Offer]] = {}

    for dest in config.destinations:
        for dep_month in months:
            for ret_month in (dep_month, add_months(dep_month, 1)):
                try:
                    payload = client.prices_for_dates(
                        config.origin_city, dest, month_str(dep_month), month_str(ret_month), currency
                    )
                except AuthError:
                    raise
                except ApiError as exc:
                    failures += 1
                    log.warning("%s %s出發 查詢失敗：%s", dest, month_str(dep_month), exc)
                    continue
                successes += 1
                for offer in parse_offers(payload, rate):
                    if not _keep(offer, config, today, end):
                        continue
                    slot = best.setdefault(offer.route, {})
                    k = (offer.depart_date, offer.return_date)
                    if k not in slot or offer.price < slot[k].price:
                        slot[k] = offer

    if successes == 0:
        raise ApiError(f"所有查詢都失敗（{failures}次），請看上面的錯誤訊息")
    by_route = {r: sorted(v.values(), key=lambda o: (o.price, o.depart_date)) for r, v in best.items()}
    return by_route, currency, failures


def _pick_currency(
    client: TravelpayoutsClient, config: Config, month: date, rate_fn: Callable[[float], float]
) -> tuple[str, float]:
    """先用設定的幣別查一次。API不支援或回傳別的幣別時，改用備用幣別並換算成新台幣。"""
    first = next(iter(config.destinations))
    try:
        payload = client.prices_for_dates(
            config.origin_city, first, month_str(month), month_str(add_months(month, 1)), config.currency
        )
        got = response_currency(payload)
        if got is None or got == config.currency:
            return config.currency, 1.0
        log.warning("要求%s但API回傳%s", config.currency, got)
    except AuthError:
        raise
    except ApiError as exc:
        if "currenc" not in str(exc).lower():
            return config.currency, 1.0
        log.warning("API不支援%s：%s", config.currency, exc)
    rate = rate_fn(config.fallback_rate)
    log.warning("改用%s查價，以1:%.2f換算成新台幣", config.fallback_currency, rate)
    return config.fallback_currency, rate


def _keep(offer: Offer, config: Config, today: date, end: date) -> bool:
    if offer.destination not in config.destinations or not offer.origin:
        return False
    try:
        dep = date.fromisoformat(offer.depart_date)
    except ValueError:
        return False
    if dep < today or dep > end:
        return False
    return config.min_trip_days <= offer.trip_days <= config.max_trip_days and offer.price > 0


def build_latest(
    by_route: dict[str, list[Offer]],
    history: dict[str, dict[str, int]],
    config: Config,
    now: datetime,
) -> dict:
    from .storage import route_average

    today = now.date()
    routes = []
    seen_dest = set()
    for route, offers in by_route.items():
        o = offers[0]
        seen_dest.add(o.destination)
        routes.append(_route_entry(route, o.origin, o.destination, offers, history, config, today, route_average))
    for dest in config.destinations:
        if dest not in seen_dest:
            route = f"{config.origin_city}-{dest}"
            routes.append(_route_entry(route, config.origin_city, dest, [], history, config, today, route_average))
    routes.sort(key=lambda r: (r["cheapest"][0]["price"] if r["cheapest"] else 10**9, r["route"]))
    return {
        "updated_at": now.isoformat(timespec="minutes"),
        "currency": "TWD",
        "min_trip_days": config.min_trip_days,
        "max_trip_days": config.max_trip_days,
        "routes": routes,
    }


def _route_entry(route, origin, dest, offers, history, config, today, route_average):
    avg = route_average(history.get(route), today, 30, config.min_history_days)
    return {
        "route": route,
        "origin": origin,
        "origin_name": config.name_of(origin),
        "destination": dest,
        "destination_name": config.name_of(dest),
        "country": config.country_of(dest),
        "cap": config.cap_for(dest),
        "average_30d": round(avg) if avg else None,
        "cheapest": [o.to_dict() for o in offers[:5]],
    }


def run(
    root: Path = ROOT,
    now: datetime | None = None,
    client: TravelpayoutsClient | None = None,
    sender: Callable[[str], None] | None = None,
    send: bool = True,
    rate_fn: Callable[[float], float] = usd_to_twd_rate,
) -> int:
    now = now or datetime.now(TZ)
    today = now.date()
    config = load_config(root / "config.yaml")
    data_dir = root / "docs" / "data"
    history = load_json(data_dir / "history.json", {})
    notified = load_json(data_dir / "notified.json", {})

    client = client or TravelpayoutsClient(os.environ.get("TRAVELPAYOUTS_TOKEN", "").strip())
    by_route, currency, failures = fetch_offers(client, config, today, rate_fn)
    log.info("查詢%d次，%d條航線有資料，失敗%d次，幣別%s", client.calls, len(by_route), failures, currency)

    # 先算通知再更新歷史，平均價才不會包含今天
    prune_notified(notified, today)
    deals = find_deals(by_route, history, notified, config, today)
    update_history(history, {r: offers[0].price for r, offers in by_route.items() if offers}, today)
    log.info("符合通知條件%d筆", len(deals))

    if deals and send:
        if sender is None:
            token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
            chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
            if token and chat_id:
                sender = lambda text: send_message(token, chat_id, text)  # noqa: E731
            else:
                log.warning("沒有設定TELEGRAM_BOT_TOKEN或TELEGRAM_CHAT_ID，這次不推通知")
        if sender is not None:
            sent: list = []
            messages = build_messages(deals, config)
            try:
                for text in messages:
                    sender(text)
                sent = deals
            except Exception as exc:  # noqa: BLE001
                log.error("%s", exc)
            mark_notified(notified, sent, today)

    save_json(data_dir / "history.json", history)
    save_json(data_dir / "notified.json", notified)
    save_json(data_dir / "latest.json", build_latest(by_route, history, config, now))
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="便宜機票追蹤")
    parser.add_argument("--no-send", action="store_true", help="不推Telegram")
    parser.add_argument("--test-telegram", action="store_true", help="只送一則測試訊息")
    args = parser.parse_args(argv)

    if args.test_telegram:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if not token or not chat_id:
            log.error("請先在repo的Secrets設定TELEGRAM_BOT_TOKEN和TELEGRAM_CHAT_ID")
            return 1
        send_message(token, chat_id, "便宜機票追蹤的測試訊息：Telegram設定成功。")
        log.info("測試訊息已送出")
        return 0

    try:
        return run(send=not args.no_send)
    except AuthError as exc:
        log.error("%s", exc)
        return 2
    except ApiError as exc:
        log.error("%s", exc)
        return 3


if __name__ == "__main__":
    sys.exit(main())
