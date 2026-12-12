"""組Telegram訊息並送出。"""
from __future__ import annotations

import html
import logging
from datetime import date

import requests

from .alerts import Deal
from .api import aviasales_url, google_flights_url
from .config import Config

log = logging.getLogger(__name__)

WEEKDAYS = "一二三四五六日"
CACHE_NOTE = "價格來自其他旅客近7天內搜尋留下的快取，不是即時票價，訂票前請到航空公司官網再確認一次。"
MAX_LEN = 3800  # Telegram上限4096字

AIRLINES = {
    "IT": "台灣虎航", "CI": "中華航空", "BR": "長榮航空", "JX": "星宇航空", "AE": "華信航空",
    "MM": "樂桃航空", "GK": "捷星日本", "JL": "日本航空", "NH": "全日空", "NU": "日本越洋航空",
    "7G": "星悅航空", "BC": "天馬航空", "ZG": "ZIPAIR", "TR": "酷航", "CX": "國泰航空",
    "7C": "濟州航空", "LJ": "真航空", "ZE": "易斯達航空", "BX": "釜山航空", "KE": "大韓航空",
    "OZ": "韓亞航空", "TW": "德威航空", "RF": "Aero K", "YP": "Air Premia",
    "TG": "泰國航空", "FD": "泰國亞洲航空", "SL": "泰國獅子航空", "VZ": "泰越捷航空",
    "VJ": "越捷航空", "VN": "越南航空", "VU": "越旅航空", "9G": "Sun PhuQuoc Airways",
    "5J": "宿霧太平洋航空", "PR": "菲律賓航空", "Z2": "菲律賓亞洲航空",
    "D7": "亞洲航空X", "AK": "亞洲航空", "KL": "荷蘭航空", "UO": "香港快運", "HX": "香港航空",
}


def airline_name(code: str) -> str:
    if not code:
        return "未知"
    name = AIRLINES.get(code.upper())
    return f"{name}（{code}）" if name else code


def fmt_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%Y/%m/%d}（{WEEKDAYS[d.weekday()]}）"


def stops_text(transfers: int | None, return_transfers: int | None) -> str:
    if transfers is None and return_transfers is None:
        return ""
    t1, t2 = transfers or 0, return_transfers or 0
    if t1 == 0 and t2 == 0:
        return "來回直飛"
    parts = []
    parts.append("去程直飛" if t1 == 0 else f"去程轉機{t1}次")
    parts.append("回程直飛" if t2 == 0 else f"回程轉機{t2}次")
    return "，".join(parts)


def format_deal(deal: Deal, config: Config) -> str:
    o = deal.offer
    e = html.escape
    days = o.trip_days
    lines = [
        f"<b>{e(config.name_of(o.origin))} {o.origin} → {e(config.name_of(o.destination))} {o.destination}</b>",
        f"{fmt_date(o.depart_date)}去，{fmt_date(o.return_date)}回，{days}天{days - 1}夜",
        f"<b>NT${o.price:,}</b> 含稅來回",
    ]
    airline = f"航空：{e(airline_name(o.airline))}"
    stops = stops_text(o.transfers, o.return_transfers)
    if stops:
        airline += f"，{stops}"
    lines.append(airline)
    lines.append("原因：" + e("；".join(deal.reasons)))
    lines.append(
        f'<a href="{e(aviasales_url(o), quote=True)}">Aviasales查看</a>｜'
        f'<a href="{e(google_flights_url(o), quote=True)}">Google Flights比價</a>'
    )
    return "\n".join(lines)


def build_messages(deals: list[Deal], config: Config) -> list[str]:
    if not deals:
        return []
    header = f"<b>便宜機票通知</b>（共{len(deals)}筆）"
    footer = html.escape(CACHE_NOTE)
    messages: list[str] = []
    current = header
    for deal in deals:
        block = format_deal(deal, config)
        if len(current) + len(block) + len(footer) + 4 > MAX_LEN:
            messages.append(current + "\n\n" + footer)
            current = "<b>便宜機票通知（續）</b>"
        current += "\n\n" + block
    messages.append(current + "\n\n" + footer)
    return messages


def send_message(token: str, chat_id: str, text: str, session: requests.Session | None = None) -> None:
    s = session or requests.Session()
    resp = s.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        },
        timeout=30,
    )
    try:
        payload = resp.json()
    except ValueError:
        payload = {}
    if resp.status_code != 200 or not payload.get("ok"):
        desc = payload.get("description") or f"HTTP {resp.status_code}"
        raise RuntimeError(f"Telegram傳送失敗：{desc}")
