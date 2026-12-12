import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from tracker.alerts import find_deals, mark_notified
from tracker.api import ApiError, AuthError, Offer, TravelpayoutsClient, aviasales_url, parse_offers
from tracker.config import load_config
from tracker.main import add_months, fetch_offers, run
from tracker.storage import prune_notified, route_average, update_history
from tracker.telegram import build_messages, format_deal, stops_text

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Asia/Taipei")
TODAY = date(2026, 12, 12)


class FakeResponse:
    def __init__(self, status=200, payload=None, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    """依照查詢參數回傳假資料。handler(params) -> FakeResponse"""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(dict(params or {}))
        return self.handler(params or {})


def item(origin_airport, dest, dep, ret, price, airline="IT", transfers=0, rt=0, currency="twd"):
    return {
        "origin": "TPE", "destination": dest, "origin_airport": origin_airport,
        "destination_airport": dest, "price": price, "airline": airline, "flight_number": "200",
        "departure_at": f"{dep}T07:00:00+08:00", "return_at": f"{ret}T21:00:00+09:00",
        "transfers": transfers, "return_transfers": rt, "link": f"/search/TPE{dest}?t=abc",
        "currency": currency,
    }


def make_client(handler):
    session = FakeSession(handler)
    client = TravelpayoutsClient("tok", session=session, min_interval=0, sleep=lambda s: None)
    return client, session


def small_config(tmp: Path, extra: str = "") -> Path:
    text = (ROOT / "config.yaml").read_text(encoding="utf-8")
    head = text.split("destinations:")[0]
    text = head + "destinations:\n  日本:\n    NRT: 東京成田\n    HND: 東京羽田\n  泰國:\n    BKK: 曼谷蘇凡納布\n" + extra
    (tmp / "config.yaml").write_text(text, encoding="utf-8")
    return tmp


class ConfigTest(unittest.TestCase):
    def test_real_config_loads(self):
        c = load_config(ROOT / "config.yaml")
        self.assertEqual(c.origin_city, "TPE")
        self.assertEqual(c.cap_for("NRT"), 6000)
        self.assertEqual(c.cap_for("ICN"), 6000)
        self.assertEqual(c.cap_for("BKK"), 5000)
        self.assertEqual(c.cap_for("CEB"), 5000)
        self.assertEqual(c.name_of("TSA"), "松山")
        self.assertGreater(len(c.destinations), 40)
        for code in c.destinations:
            self.assertRegex(code, r"^[A-Z]{3}$")


class ApiTest(unittest.TestCase):
    def test_parse_and_trip_days(self):
        offers = parse_offers({"data": [item("TPE", "NRT", "2027-01-10", "2027-01-14", 4999.6)]})
        self.assertEqual(len(offers), 1)
        o = offers[0]
        self.assertEqual(o.price, 5000)
        self.assertEqual(o.trip_days, 5)
        self.assertEqual(o.route, "TPE-NRT")
        self.assertEqual(aviasales_url(o), "https://www.aviasales.com/search/TPENRT?t=abc")

    def test_parse_with_rate(self):
        offers = parse_offers({"data": [item("TPE", "NRT", "2027-01-10", "2027-01-14", 150)]}, rate=32.5)
        self.assertEqual(offers[0].price, 4875)

    def test_auth_error(self):
        client, _ = make_client(lambda p: FakeResponse(401, {"success": False, "error": "unauthorized"}))
        with self.assertRaises(AuthError):
            client.prices_for_dates("TPE", "NRT", "2027-01", "2027-01", "twd")

    def test_retry_on_429(self):
        responses = [FakeResponse(429, None, {"X-Rate-Limit-Reset": "3"}), FakeResponse(200, {"success": True, "data": []})]
        slept = []
        session = FakeSession(lambda p: responses.pop(0))
        client = TravelpayoutsClient("tok", session=session, min_interval=0, sleep=slept.append)
        payload = client.prices_for_dates("TPE", "NRT", "2027-01", "2027-01", "twd")
        self.assertTrue(payload["success"])
        self.assertIn(4.0, slept)

    def test_api_error(self):
        client, _ = make_client(lambda p: FakeResponse(200, {"success": False, "error": "bad"}))
        with self.assertRaises(ApiError):
            client.prices_for_dates("TPE", "NRT", "2027-01", "2027-01", "twd")


class StorageTest(unittest.TestCase):
    def test_history_min_per_day(self):
        h = {}
        update_history(h, {"TPE-NRT": 7000}, TODAY)
        update_history(h, {"TPE-NRT": 6500}, TODAY)
        update_history(h, {"TPE-NRT": 8000}, TODAY)
        self.assertEqual(h["TPE-NRT"][TODAY.isoformat()], 6500)

    def test_average_needs_30_days(self):
        days = {(TODAY - timedelta(days=i)).isoformat(): 8000 for i in range(1, 20)}
        self.assertIsNone(route_average(days, TODAY))
        days = {(TODAY - timedelta(days=i)).isoformat(): 8000 + i for i in range(1, 31)}
        avg = route_average(days, TODAY)
        self.assertAlmostEqual(avg, 8000 + 15.5)

    def test_average_excludes_today(self):
        days = {(TODAY - timedelta(days=i)).isoformat(): 8000 for i in range(1, 31)}
        days[TODAY.isoformat()] = 1000
        self.assertEqual(route_average(days, TODAY), 8000)

    def test_prune_notified(self):
        n = {"TPE-NRT|2026-12-01|2026-12-05": {"price": 1}, "TPE-NRT|2027-01-01|2027-01-05": {"price": 1}}
        prune_notified(n, TODAY)
        self.assertEqual(list(n), ["TPE-NRT|2027-01-01|2027-01-05"])


class AlertTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.yaml")

    def offer(self, price, dest="NRT", dep="2027-01-10", ret="2027-01-14", origin="TPE"):
        return Offer(origin, dest, dep, ret, price, "IT")

    def test_fixed_cap(self):
        by_route = {"TPE-NRT": [self.offer(5999), self.offer(6000, dep="2027-01-11", ret="2027-01-15")]}
        deals = find_deals(by_route, {}, {}, self.config, TODAY)
        self.assertEqual([d.offer.price for d in deals], [5999])
        self.assertIn("低於日本門檻6,000元", deals[0].reasons)

    def test_sea_cap_is_5000(self):
        by_route = {"TPE-BKK": [self.offer(5500, dest="BKK"), self.offer(4900, dest="BKK", dep="2027-02-01", ret="2027-02-05")]}
        deals = find_deals(by_route, {}, {}, self.config, TODAY)
        self.assertEqual([d.offer.price for d in deals], [4900])

    def test_below_average(self):
        history = {"TPE-NRT": {(TODAY - timedelta(days=i)).isoformat(): 10000 for i in range(1, 31)}}
        by_route = {"TPE-NRT": [self.offer(8000), self.offer(8100, dep="2027-01-12", ret="2027-01-16")]}
        deals = find_deals(by_route, history, {}, self.config, TODAY)
        self.assertEqual([d.offer.price for d in deals], [8000])
        self.assertIn("比近30天均價10,000元低20%", deals[0].reasons)

    def test_average_not_used_before_30_days(self):
        history = {"TPE-NRT": {(TODAY - timedelta(days=i)).isoformat(): 10000 for i in range(1, 10)}}
        deals = find_deals({"TPE-NRT": [self.offer(7000)]}, history, {}, self.config, TODAY)
        self.assertEqual(deals, [])

    def test_notify_once_then_only_if_cheaper(self):
        notified = {}
        by_route = {"TPE-NRT": [self.offer(5000)]}
        deals = find_deals(by_route, {}, notified, self.config, TODAY)
        mark_notified(notified, deals, TODAY)
        self.assertEqual(find_deals(by_route, {}, notified, self.config, TODAY), [])
        by_route = {"TPE-NRT": [self.offer(4800)]}
        deals = find_deals(by_route, {}, notified, self.config, TODAY)
        self.assertEqual(len(deals), 1)
        self.assertIn("比上次通知的5,000元再降200元", deals[0].reasons)

    def test_limits(self):
        offers = [self.offer(4000 + i, dep=f"2027-01-{10 + i:02d}", ret=f"2027-01-{14 + i:02d}") for i in range(10)]
        deals = find_deals({"TPE-NRT": offers}, {}, {}, self.config, TODAY)
        self.assertEqual(len(deals), self.config.max_per_route)
        self.assertEqual(deals[0].offer.price, 4000)


class TelegramTest(unittest.TestCase):
    def test_format(self):
        config = load_config(ROOT / "config.yaml")
        o = Offer("TSA", "HND", "2027-01-08", "2027-01-11", 5800, "BR", "190", 0, 0, "/search/x")
        deals = find_deals({"TSA-HND": [o]}, {}, {}, config, TODAY)
        text = format_deal(deals[0], config)
        self.assertIn("松山 TSA → 東京羽田 HND", text)
        self.assertIn("2027/01/08（五）去，2027/01/11（一）回，4天3夜", text)
        self.assertIn("NT$5,800", text)
        self.assertIn("長榮航空（BR）", text)
        self.assertIn("來回直飛", text)
        self.assertIn("https://www.aviasales.com/search/x", text)
        msgs = build_messages(deals, config)
        self.assertEqual(len(msgs), 1)
        self.assertIn("快取", msgs[0])

    def test_split_long(self):
        config = load_config(ROOT / "config.yaml")
        offers = [Offer("TPE", "NRT", f"2027-01-{d:02d}", f"2027-01-{d + 4:02d}", 3000 + d, "IT") for d in range(1, 25)]
        config.max_per_route = 50
        config.max_per_run = 50
        deals = find_deals({"TPE-NRT": offers}, {}, {}, config, TODAY)
        msgs = build_messages(deals, config)
        self.assertGreater(len(msgs), 1)
        for m in msgs:
            self.assertLess(len(m), 4096)
            self.assertIn("快取", m)

    def test_stops(self):
        self.assertEqual(stops_text(1, 0), "去程轉機1次，回程直飛")
        self.assertEqual(stops_text(None, None), "")


class FetchAndRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        small_config(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def handler(self, params, currency="twd"):
        dest = params["destination"]
        if params["departure_at"] != "2027-01" or params["return_at"] != "2027-01":
            return FakeResponse(200, {"success": True, "data": [], "currency": currency})
        data = {
            "NRT": [
                item("TPE", "NRT", "2027-01-10", "2027-01-14", 5500 if currency == "twd" else 170, currency=currency),
                item("TPE", "NRT", "2027-01-10", "2027-01-11", 3000, currency=currency),  # 2天，太短
                item("TPE", "NRT", "2027-01-10", "2027-01-20", 3000, currency=currency),  # 11天，太長
            ],
            "HND": [item("TSA", "HND", "2027-01-15", "2027-01-18", 7000, "BR", currency=currency)],
            "BKK": [item("TPE", "BKK", "2027-01-05", "2027-01-09", 4800, "VZ", 1, 0, currency=currency)],
        }[dest]
        return FakeResponse(200, {"success": True, "data": data, "currency": currency})

    def test_fetch_filters_and_months(self):
        config = load_config(self.tmp / "config.yaml")
        client, session = make_client(self.handler)
        by_route, currency, failures = fetch_offers(client, config, TODAY, rate_fn=lambda f: f)
        self.assertEqual(currency, "twd")
        self.assertEqual(failures, 0)
        self.assertEqual(set(by_route), {"TPE-NRT", "TSA-HND", "TPE-BKK"})
        self.assertEqual([o.trip_days for o in by_route["TPE-NRT"]], [5])
        months = sorted({c["departure_at"] for c in session.calls})
        self.assertEqual(months[0], "2026-12")
        self.assertEqual(months[-1], "2027-06")
        # 3個目的地 × 7個月 × 2個回程月 + 1次幣別確認
        self.assertEqual(len(session.calls), 3 * 7 * 2 + 1)

    def test_currency_fallback(self):
        config = load_config(self.tmp / "config.yaml")

        def handler(params):
            return self.handler(params, currency="rub" if params["currency"] == "twd" else "usd")

        client, session = make_client(handler)
        by_route, currency, _ = fetch_offers(client, config, TODAY, rate_fn=lambda f: 32.0)
        self.assertEqual(currency, "usd")
        self.assertEqual(by_route["TPE-NRT"][0].price, 170 * 32)

    def test_run_end_to_end(self):
        client, _ = make_client(self.handler)
        sent = []
        now = datetime(2026, 12, 12, 8, 0, tzinfo=TZ)
        run(self.tmp, now=now, client=client, sender=sent.append, rate_fn=lambda f: f)
        self.assertEqual(len(sent), 1)
        self.assertIn("東京成田", sent[0])
        self.assertIn("曼谷蘇凡納布", sent[0])
        self.assertNotIn("東京羽田", sent[0])  # 7000超過日本門檻

        data = self.tmp / "docs" / "data"
        latest = json.loads((data / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest["routes"][0]["route"], "TPE-BKK")
        self.assertEqual(latest["routes"][0]["cheapest"][0]["price"], 4800)
        history = json.loads((data / "history.json").read_text(encoding="utf-8"))
        self.assertEqual(history["TSA-HND"]["2026-12-12"], 7000)

        # 第二次跑：同樣的票不再通知
        client, _ = make_client(self.handler)
        sent.clear()
        run(self.tmp, now=now.replace(hour=20), client=client, sender=sent.append, rate_fn=lambda f: f)
        self.assertEqual(sent, [])

    def test_send_failure_does_not_mark(self):
        client, _ = make_client(self.handler)

        def boom(text):
            raise RuntimeError("Telegram傳送失敗")

        run(self.tmp, now=datetime(2026, 12, 12, 8, 0, tzinfo=TZ), client=client, sender=boom, rate_fn=lambda f: f)
        notified = json.loads((self.tmp / "docs" / "data" / "notified.json").read_text(encoding="utf-8"))
        self.assertEqual(notified, {})

    def test_add_months(self):
        self.assertEqual(add_months(date(2026, 8, 31), 6), date(2027, 2, 28))


if __name__ == "__main__":
    unittest.main()
