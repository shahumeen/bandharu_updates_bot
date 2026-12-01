"""Tests for the Telegram Mini App API (auth + endpoints).

Models are bound to a throwaway SQLite file so the real vessels_bot.db is never
touched. (A file, not :memory:, because API handlers query from worker threads.)
"""

import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone

from aiohttp.test_utils import AioHTTPTestCase
from peewee import SqliteDatabase

from models import (
    Port,
    PortLog,
    PortLogNotification,
    PortSubscription,
    User,
    Vessel,
    VesselSubscription,
)
from webapp import data, geo
from webapp.auth import InitDataError, sign_init_data, validate_init_data
from webapp.server import INIT_DATA_HEADER, create_app

TOKEN = "123456:TEST-TOKEN"
MODELS = [User, Port, Vessel, PortSubscription, VesselSubscription, PortLog, PortLogNotification]
TG_USER = {"id": 1001, "first_name": "Aisha", "username": "aisha"}


def signed(user=TG_USER, token=TOKEN, auth_date=None):
    return sign_init_data(
        {"auth_date": int(auth_date or time.time()), "query_id": "q1", "user": user}, token
    )


class AuthTests(unittest.TestCase):
    def test_valid(self):
        fields = validate_init_data(signed(), TOKEN)
        self.assertEqual(fields["user"]["id"], 1001)

    def test_wrong_token(self):
        with self.assertRaises(InitDataError):
            validate_init_data(signed(token="999:OTHER"), TOKEN)

    def test_tampered(self):
        tampered = signed().replace("Aisha", "Mallory")
        with self.assertRaises(InitDataError):
            validate_init_data(tampered, TOKEN)

    def test_expired(self):
        with self.assertRaises(InitDataError):
            validate_init_data(signed(auth_date=time.time() - 3 * 86400), TOKEN)

    def test_missing(self):
        with self.assertRaises(InitDataError):
            validate_init_data("", TOKEN)


class GeoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gaz = geo.Gazetteer()

    def test_normalize(self):
        self.assertEqual(geo.normalize("Maale"), geo.normalize("Malé"))
        self.assertEqual(geo.normalize("Male'"), "male")

    def test_exact_and_prefix(self):
        self.assertEqual(self.gaz.match("Male")["island"], "Maale")
        m = self.gaz.match("K. Maafushi")
        self.assertEqual((m["how"], m["atoll"], m["island"]), ("exact", "K", "Maafushi"))
        self.assertEqual(self.gaz.match("Maafushi (K)")["atoll"], "K")

    def test_ambiguous_needs_atoll(self):
        self.assertEqual(self.gaz.match("Thinadhoo")["how"], "ambiguous")
        self.assertEqual(self.gaz.match("GDh. Thinadhoo")["atoll"], "GDh")

    def test_override_and_fuzzy(self):
        self.assertEqual(self.gaz.match("Hulhumalé")["how"], "override")
        m = self.gaz.match("Kulhudufushi")
        self.assertEqual((m["how"], m["island"]), ("fuzzy", "Kulhudhuffushi"))
        self.assertEqual(self.gaz.match("Some Resort")["how"], "unmatched")

    def test_ambiguous_resolved_by_neighbours(self):
        candidates = self.gaz.match("Guraidhoo")["candidates"]  # K. and Th. Guraidhoo
        maafushi = self.gaz.match("Maafushi")  # Kaafu atoll, next door to K. Guraidhoo
        pick = geo.resolve_by_neighbours(candidates, {10: 5}, {10: maafushi})
        self.assertEqual(pick["atoll"], "K")
        self.assertIsNone(geo.resolve_by_neighbours(candidates, {}, {}))


class ApiTests(AioHTTPTestCase):
    async def get_application(self):
        return create_app(TOKEN)

    def setUp(self):
        fd, self._db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.test_db = SqliteDatabase(self._db_path, pragmas={"foreign_keys": 1})
        self._bind = self.test_db.bind_ctx(MODELS)
        self._bind.__enter__()
        self.test_db.create_tables(MODELS)
        data._overview_cache.update(at=0.0, data=None)
        data._route_cache.update(at=0.0, data=None)
        data._map_cache.clear()
        geo.reset_cache()

        now = datetime.now(timezone.utc)
        self.male = Port.create(name="Male")
        self.hulhu = Port.create(name="Hulhumale")
        self.ferry = Vessel.create(id=1, name="Sea Star", vessel_type="Ferry")
        self.speed = Vessel.create(id=2, name="Speedy", vessel_type="Speed Launch")
        # Ferry: arrived Male, departed, arrived Hulhumale -> in port at Hulhumale
        for ts, port, ev in [
            (now - timedelta(minutes=50), self.male, "arrival"),
            (now - timedelta(minutes=40), self.male, "departure"),
            (now - timedelta(minutes=10), self.hulhu, "arrival"),
        ]:
            log = PortLog.create(vessel=self.ferry, port=port, event=ev, timestamp=ts)
        self.ferry.last_port, self.ferry.last_port_log_id = self.hulhu, log.id
        self.ferry.save()
        # Speed launch: departed Male -> at sea
        log = PortLog.create(vessel=self.speed, port=self.male, event="departure", timestamp=now - timedelta(minutes=5))
        self.speed.last_port, self.speed.last_port_log_id = self.male, log.id
        self.speed.save()
        super().setUp()

    def tearDown(self):
        super().tearDown()
        self._bind.__exit__(None, None, None)
        self.test_db.close()
        os.remove(self._db_path)

    async def req(self, method, path, **kw):
        headers = {INIT_DATA_HEADER: kw.pop("init", signed())}
        resp = await self.client.request(method, path, headers=headers, **kw)
        return resp.status, await resp.json()

    async def test_requires_auth(self):
        resp = await self.client.get("/api/me")
        self.assertEqual(resp.status, 401)
        status, _ = await self.req("GET", "/api/me", init=signed(token="1:BAD"))
        self.assertEqual(status, 401)

    async def test_index_and_health(self):
        resp = await self.client.get("/")
        self.assertEqual(resp.status, 200)
        self.assertIn("telegram-web-app.js", await resp.text())
        resp = await self.client.get("/healthz")
        self.assertEqual(resp.status, 200)

    async def test_me_creates_user(self):
        status, body = await self.req("GET", "/api/me")
        self.assertEqual(status, 200)
        self.assertEqual(body["user"]["id"], 1001)
        self.assertTrue(body["settings"]["notify_on_departure"])
        self.assertEqual(User.get_by_id(1001).chat_type, "private")

    async def test_subscribe_flow(self):
        status, body = await self.req("POST", "/api/subscriptions", json={"type": "vessel", "id": 2})
        self.assertEqual((status, body["ok"]), (200, True))
        status, body = await self.req("POST", "/api/subscriptions", json={"type": "port", "id": self.male.id})
        self.assertEqual(status, 200)

        _, me = await self.req("GET", "/api/me")
        self.assertEqual([v["name"] for v in me["vessels"]], ["Speedy"])
        self.assertEqual(me["vessels"][0]["status"]["state"], "at_sea")
        self.assertEqual(me["ports"][0]["name"], "Male")

        status, body = await self.req("DELETE", "/api/subscriptions/vessel/2")
        self.assertEqual((status, body["removed"]), (200, True))
        _, me = await self.req("GET", "/api/me")
        self.assertEqual(me["vessels"], [])

    async def test_subscribe_unknown(self):
        status, body = await self.req("POST", "/api/subscriptions", json={"type": "vessel", "id": 999})
        self.assertEqual((status, body["error"]), (400, "no_vessel"))

    async def test_map(self):
        Port.create(name="Some Resort")  # no coordinates
        PortLog.create(vessel=self.speed, port=Port.get(Port.name == "Some Resort"), event="arrival",
                       timestamp=datetime.now(timezone.utc) - timedelta(minutes=1))
        status, m = await self.req("GET", "/api/map?range=today")
        self.assertEqual(status, 200)
        by_name = {p["name"]: p for p in m["points"]}
        self.assertEqual(set(by_name), {"Male", "Hulhumale"})
        self.assertEqual(by_name["Hulhumale"]["trips"], 1)
        self.assertEqual(len(by_name["Male"]["hourly"]), 24)
        self.assertEqual(m["unmapped"], 1)
        self.assertEqual(m["unmapped_names"], ["Some Resort"])
        self.assertEqual([(r["from"]["name"], r["to"]["name"]) for r in m["routes"]], [("Male", "Hulhumale")])
        self.assertIn("lat", m["routes"][0]["from"])

        status, m7 = await self.req("GET", "/api/map?range=7d")
        self.assertEqual((status, m7["range"]), (200, "7d"))
        self.assertNotIn("hourly", m7["points"][0])

    async def test_vessel_track(self):
        _, v = await self.req("GET", "/api/vessels/1")
        self.assertEqual([t["port"]["name"] for t in v["track"]], ["Male", "Hulhumale"])
        self.assertTrue(all(t["lat"] is not None for t in v["track"]))

    async def test_popular(self):
        await self.req("POST", "/api/subscriptions", json={"type": "vessel", "id": 2})
        await self.req("POST", "/api/subscriptions", json={"type": "port", "id": self.male.id})
        status, pop = await self.req("GET", "/api/popular")
        self.assertEqual(status, 200)
        self.assertEqual([(v["name"], v["followers"]) for v in pop["vessels"]], [("Speedy", 1)])
        self.assertEqual([(p["name"], p["followers"]) for p in pop["ports"]], [("Male", 1)])

    async def test_settings_toggle(self):
        status, body = await self.req("POST", "/api/me/settings", json={"notify_on_departure": False})
        self.assertEqual((status, body["notify_on_departure"]), (200, False))
        self.assertFalse(User.get_by_id(1001).notify_on_departure)

    async def test_overview(self):
        status, ov = await self.req("GET", "/api/overview")
        self.assertEqual(status, 200)
        self.assertEqual(ov["fleet"]["total"], 2)
        self.assertEqual(ov["fleet"]["at_sea"], 1)
        self.assertEqual(ov["fleet"]["in_port"], 1)
        self.assertEqual(len(ov["today"]["hourly_arrivals"]), 24)
        self.assertEqual(len(ov["recent"]), 4)
        # Trips = arrivals. Today: Sea Star arrived twice (Male, Hulhumale)
        self.assertEqual(ov["today"]["trips"], 2)
        self.assertEqual(
            [(v["name"], v["trips"]) for v in ov["today"]["most_active_vessels"]], [("Sea Star", 2)]
        )
        # One paired trip: Sea Star departed Male -> arrived Hulhumale, 30 minutes
        self.assertEqual(len(ov["today"]["routes"]), 1)
        route = ov["today"]["routes"][0]
        self.assertEqual((route["from"]["name"], route["to"]["name"], route["trips"]), ("Male", "Hulhumale", 1))
        self.assertEqual(route["typical"], "30m")
        self.assertEqual(ov["compare"]["today"], {"trips": 2, "vessels": 2})
        self.assertEqual(ov["compare"]["last_week"], {"trips": 0, "vessels": 0})

    async def test_feed_mine(self):
        _, feed = await self.req("GET", "/api/feed?scope=mine")
        self.assertEqual(feed["empty_reason"], "no_subscriptions")
        await self.req("POST", "/api/subscriptions", json={"type": "port", "id": self.hulhu.id})
        _, feed = await self.req("GET", "/api/feed?scope=mine")
        self.assertEqual([e["vessel"]["name"] for e in feed["events"]], ["Sea Star"])

    async def test_search_and_details(self):
        _, res = await self.req("GET", "/api/search?q=spe")
        self.assertEqual([v["name"] for v in res["vessels"]], ["Speedy"])
        _, res = await self.req("GET", "/api/search?q=hul")
        self.assertEqual([p["name"] for p in res["ports"]], ["Hulhumale"])

        status, v = await self.req("GET", "/api/vessels/1")
        self.assertEqual(status, 200)
        self.assertEqual(v["status"]["state"], "in_port")
        self.assertEqual(len(v["recent"]), 3)

        status, p = await self.req("GET", f"/api/ports/{self.hulhu.id}")
        self.assertEqual(status, 200)
        self.assertEqual([x["name"] for x in p["in_port"]], ["Sea Star"])
        self.assertEqual([r["from"]["name"] for r in p["routes"]], ["Male"])

        status, _ = await self.req("GET", "/api/vessels/1/stats")
        self.assertEqual(status, 200)
        status, _ = await self.req("GET", f"/api/ports/{self.male.id}/stats")
        self.assertEqual(status, 200)
        status, _ = await self.req("GET", "/api/vessels/404")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
