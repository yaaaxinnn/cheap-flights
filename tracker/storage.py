"""價格紀錄和已通知紀錄，存成JSON放在docs/data，網頁也直接讀這些檔案。"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

HISTORY_KEEP_DAYS = 400


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    text = path.read_text(encoding="utf-8").strip()
    return json.loads(text) if text else default


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def update_history(history: dict[str, dict[str, int]], route_min: dict[str, int], today: date) -> None:
    """記下每條航線今天看到的最低價（同一天跑兩次取較低的）。"""
    day = today.isoformat()
    for route, price in route_min.items():
        days = history.setdefault(route, {})
        old = days.get(day)
        days[day] = price if old is None else min(old, price)
    cutoff = (today - timedelta(days=HISTORY_KEEP_DAYS)).isoformat()
    for route in list(history):
        history[route] = {d: p for d, p in history[route].items() if d >= cutoff}
        if not history[route]:
            del history[route]


def route_average(
    days: dict[str, int] | None,
    today: date,
    window: int = 30,
    min_history_days: int = 30,
) -> float | None:
    """近window天（不含今天）每日最低價的平均。紀錄累積不到min_history_days天時回傳None。"""
    if not days:
        return None
    first = min(date.fromisoformat(d) for d in days)
    if (today - first).days < min_history_days:
        return None
    start = (today - timedelta(days=window)).isoformat()
    end = today.isoformat()
    values = [p for d, p in days.items() if start <= d < end]
    # 中間漏跑太多天就不算，避免幾筆資料就當成平均
    if len(values) < max(1, window // 2):
        return None
    return sum(values) / len(values)


def prune_notified(notified: dict[str, dict[str, Any]], today: date) -> None:
    """出發日已過的通知紀錄刪掉。key格式：TPE-NRT|出發日|回程日"""
    for key in list(notified):
        parts = key.split("|")
        if len(parts) < 2 or parts[1] < today.isoformat():
            del notified[key]
