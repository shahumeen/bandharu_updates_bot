"""Synchronous data access for the Mini App API.

All functions here hit the database through peewee and are meant to be called
via ``asyncio.to_thread`` from the aiohttp handlers, so they never block the
bot's event loop.
"""

import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from peewee import JOIN, fn

from models import (
    Port,
    PortLog,
    PortSubscription,
    User,
    Vessel,
    VesselSubscription,
)
from model_helpers import (
    create_user,
    subscribe_user_to_port,
    subscribe_user_to_vessel,
    unsubscribe_user_from_port,
    unsubscribe_user_from_vessel,
)
from stats_calculator import get_daily_port_stats, get_vessel_stats

MV_TZ = ZoneInfo("Indian/Maldives")
MAX_SUBSCRIPTIONS = 20  # mirrors the limit enforced in model_helpers
STALE_AFTER = timedelta(days=3)  # last event older than this -> "inactive"


# -------------------------
# Small helpers
# -------------------------
def to_dt(ts) -> datetime | None:
    """Parse DB timestamps (datetime or ISO-ish string) into aware UTC datetimes."""
    if ts is None:
        return None
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(ts, datetime):
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def iso(ts) -> str | None:
    dt = to_dt(ts)
    return dt.isoformat().replace("+00:00", "Z") if dt else None


def mv_today_start_utc() -> datetime:
    now_mv = datetime.now(timezone.utc).astimezone(MV_TZ)
    start_mv = now_mv.replace(hour=0, minute=0, second=0, microsecond=0)
    return start_mv.astimezone(timezone.utc)


def port_dict(port: Port | None) -> dict | None:
    if port is None or getattr(port, "id", None) is None:
        return None
    return {"id": port.id, "name": port.name}


def vessel_brief(v: Vessel) -> dict:
    return {
        "id": v.id,
        "name": v.name,
        "type": v.vessel_type,
        "contact": v.contact,
    }


def event_dict(log: PortLog) -> dict:
    return {
        "id": log.id,
        "event": log.event,
        "time": iso(log.timestamp),
        "vessel": {"id": log.vessel.id, "name": log.vessel.name, "type": log.vessel.vessel_type},
        "port": {"id": log.port.id, "name": log.port.name},
    }


def _status_from_log(log: PortLog | None, fallback_port: Port | None = None) -> dict:
    """Derive a vessel's current state from its most recent port log."""
    if log is None or getattr(log, "id", None) is None:
        return {"state": "unknown", "port": port_dict(fallback_port), "since": None}
    since = to_dt(log.timestamp)
    state = "in_port" if log.event == "arrival" else "at_sea"
    if since and datetime.now(timezone.utc) - since > STALE_AFTER:
        state = "inactive"
    return {"state": state, "port": port_dict(log.port), "since": iso(since)}


def _vessels_with_status(where=None) -> list[tuple[Vessel, dict]]:
    """Return (vessel, status) for vessels, joining their last log in one query."""
    LastPort = Port.alias()
    query = (
        Vessel.select(Vessel, PortLog, LastPort)
        .join(
            PortLog,
            JOIN.LEFT_OUTER,
            on=(PortLog.id == Vessel.last_port_log_id),
            attr="last_log",
        )
        .join(LastPort, JOIN.LEFT_OUTER, on=(PortLog.port == LastPort.id), attr="port")
    )
    if where is not None:
        query = query.where(where)
    out = []
    for v in query:
        log = getattr(v, "last_log", None)
        if log is not None and getattr(log, "id", None) is None:
            log = None
        out.append((v, _status_from_log(log)))
    return out


def _recent_events(where=None, since: datetime | None = None, limit: int = 30) -> list[dict]:
    query = (
        PortLog.select(PortLog, Vessel, Port)
        .join(Vessel)
        .switch(PortLog)
        .join(Port)
    )
    conds = []
    if where is not None:
        conds.append(where)
    if since is not None:
        conds.append(PortLog.timestamp >= since)
    for c in conds:
        query = query.where(c)
    query = query.order_by(PortLog.timestamp.desc(), PortLog.id.desc()).limit(limit)
    return [event_dict(log) for log in query]


# -------------------------
# Users / settings
# -------------------------
def ensure_user(tg_user: dict) -> User:
    """Get or create the private-chat User row for a Telegram user."""
    user, _created = create_user(
        telegram_id=int(tg_user["id"]),
        chat_type="private",
        username=tg_user.get("username"),
        first_name=tg_user.get("first_name") or "",
        last_name=tg_user.get("last_name"),
    )
    return user


def get_me(tg_user: dict) -> dict:
    user = ensure_user(tg_user)
    port_ids = [
        ps.port_id
        for ps in PortSubscription.select(PortSubscription.port).where(PortSubscription.user == user)
    ]
    vessel_ids = [
        vs.vessel_id
        for vs in VesselSubscription.select(VesselSubscription.vessel).where(
            VesselSubscription.user == user
        )
    ]

    ports = []
    if port_ids:
        today = mv_today_start_utc()
        arrivals_today = dict(
            PortLog.select(PortLog.port, fn.COUNT(PortLog.id))
            .where(
                (PortLog.port.in_(port_ids))
                & (PortLog.event == "arrival")
                & (PortLog.timestamp >= today)
            )
            .group_by(PortLog.port)
            .tuples()
        )
        in_port = Counter(
            st["port"]["id"]
            for _v, st in _vessels_with_status(Vessel.last_port.in_(port_ids))
            if st["state"] == "in_port" and st["port"]
        )
        for p in Port.select().where(Port.id.in_(port_ids)).order_by(Port.name):
            ports.append(
                {
                    "id": p.id,
                    "name": p.name,
                    "arrivals_today": arrivals_today.get(p.id, 0),
                    "vessels_in_port": in_port.get(p.id, 0),
                }
            )

    vessels = []
    if vessel_ids:
        for v, st in sorted(
            _vessels_with_status(Vessel.id.in_(vessel_ids)), key=lambda x: x[0].name.lower()
        ):
            vessels.append({**vessel_brief(v), "status": st})

    return {
        "user": {
            "id": user.chat_id,
            "first_name": user.first_name,
            "username": user.username,
            "date_joined": iso(user.date_joined),
        },
        "settings": {"notify_on_departure": bool(user.notify_on_departure)},
        "limits": {"ports": MAX_SUBSCRIPTIONS, "vessels": MAX_SUBSCRIPTIONS},
        "ports": ports,
        "vessels": vessels,
    }


def update_settings(tg_user: dict, payload: dict) -> dict:
    user = ensure_user(tg_user)
    if "notify_on_departure" in payload:
        user.notify_on_departure = bool(payload["notify_on_departure"])
        user.save()
    return {"notify_on_departure": bool(user.notify_on_departure)}


def subscribe(tg_user: dict, kind: str, obj_id: int) -> dict:
    user = ensure_user(tg_user)
    if kind == "port":
        _sub, created, err = subscribe_user_to_port(user.chat_id, obj_id)
    elif kind == "vessel":
        _sub, created, err = subscribe_user_to_vessel(user.chat_id, obj_id)
    else:
        return {"ok": False, "error": "bad_type"}
    if err:
        return {"ok": False, "error": err}
    return {"ok": True, "created": bool(created)}


def unsubscribe(tg_user: dict, kind: str, obj_id: int) -> dict:
    user = ensure_user(tg_user)
    if kind == "port":
        removed = unsubscribe_user_from_port(user.chat_id, obj_id)
    elif kind == "vessel":
        removed = unsubscribe_user_from_vessel(user.chat_id, obj_id)
    else:
        return {"ok": False, "error": "bad_type"}
    return {"ok": True, "removed": bool(removed)}


# -------------------------
# Overview / feed
# -------------------------
_overview_cache: dict = {"at": 0.0, "data": None}
_overview_lock = threading.Lock()
OVERVIEW_TTL = 30  # seconds; the API updater only refreshes every ~60s


def get_overview() -> dict:
    with _overview_lock:
        if _overview_cache["data"] is not None and time.time() - _overview_cache["at"] < OVERVIEW_TTL:
            return _overview_cache["data"]

    statuses = _vessels_with_status()
    counts = Counter(st["state"] for _v, st in statuses)
    at_sea_by_type = Counter(
        (v.vessel_type or "Unknown") for v, st in statuses if st["state"] == "at_sea"
    )
    fleet_by_type = Counter((v.vessel_type or "Unknown") for v, _st in statuses)

    today = mv_today_start_utc()
    today_logs = list(
        PortLog.select(PortLog.event, PortLog.timestamp, PortLog.vessel, PortLog.port)
        .where(PortLog.timestamp >= today)
    )
    arrivals_by_port: Counter = Counter()
    hourly = [0] * 24
    active_vessels = set()
    arrivals = departures = 0
    for log in today_logs:
        active_vessels.add(log.vessel_id)
        if log.event == "arrival":
            arrivals += 1
            arrivals_by_port[log.port_id] += 1
            dt = to_dt(log.timestamp)
            if dt:
                hourly[dt.astimezone(MV_TZ).hour] += 1
        else:
            departures += 1

    top_port_ids = [pid for pid, _c in arrivals_by_port.most_common(8)]
    names = {p.id: p.name for p in Port.select().where(Port.id.in_(top_port_ids))} if top_port_ids else {}
    busiest = [
        {"id": pid, "name": names.get(pid, "?"), "arrivals": arrivals_by_port[pid]}
        for pid in top_port_ids
    ]

    data = {
        "generated_at": iso(datetime.now(timezone.utc)),
        "fleet": {
            "total": len(statuses),
            "at_sea": counts.get("at_sea", 0),
            "in_port": counts.get("in_port", 0),
            "inactive": counts.get("inactive", 0) + counts.get("unknown", 0),
            "at_sea_by_type": dict(at_sea_by_type.most_common()),
            "by_type": dict(fleet_by_type.most_common()),
        },
        "today": {
            "arrivals": arrivals,
            "departures": departures,
            "active_vessels": len(active_vessels),
            "hourly_arrivals": hourly,
            "busiest_ports": busiest,
        },
        "ports_total": Port.select().count(),
        "recent": _recent_events(limit=15),
    }
    with _overview_lock:
        _overview_cache.update(at=time.time(), data=data)
    return data


def get_feed(tg_user: dict, scope: str = "mine", limit: int = 50) -> dict:
    limit = max(1, min(limit, 100))
    since = datetime.now(timezone.utc) - timedelta(days=2)
    if scope != "mine":
        return {"scope": "all", "events": _recent_events(since=since, limit=limit)}

    user = ensure_user(tg_user)
    port_ids = [ps.port_id for ps in PortSubscription.select().where(PortSubscription.user == user)]
    vessel_ids = [vs.vessel_id for vs in VesselSubscription.select().where(VesselSubscription.user == user)]
    if not port_ids and not vessel_ids:
        return {"scope": "mine", "events": [], "empty_reason": "no_subscriptions"}

    cond = None
    if vessel_ids:
        cond = PortLog.vessel.in_(vessel_ids)
    if port_ids:
        pc = PortLog.port.in_(port_ids)
        cond = pc if cond is None else (cond | pc)
    if not user.notify_on_departure:
        cond = cond & (PortLog.event == "arrival")
    return {"scope": "mine", "events": _recent_events(where=cond, since=since, limit=limit)}


# -------------------------
# Search / detail pages
# -------------------------
def search(q: str, limit: int = 15) -> dict:
    q = (q or "").strip()
    if len(q) < 2:
        return {"ports": [], "vessels": []}
    like = f"%{q}%"
    # Prefer prefix matches, then alphabetical
    ports = (
        Port.select()
        .where(Port.name ** like)
        .order_by((~(Port.name ** f"{q}%")).asc(), Port.name)
        .limit(limit)
    )
    vessels = _vessels_with_status(Vessel.name ** like)
    vessels.sort(key=lambda x: (not x[0].name.lower().startswith(q.lower()), x[0].name.lower()))
    return {
        "ports": [{"id": p.id, "name": p.name} for p in ports],
        "vessels": [{**vessel_brief(v), "status": st} for v, st in vessels[:limit]],
    }


def get_vessel(tg_user: dict, vessel_id: int) -> dict | None:
    rows = _vessels_with_status(Vessel.id == vessel_id)
    if not rows:
        return None
    v, st = rows[0]
    user = ensure_user(tg_user)
    subscribed = (
        VesselSubscription.select()
        .where((VesselSubscription.user == user) & (VesselSubscription.vessel == v))
        .exists()
    )
    followers = VesselSubscription.select().where(VesselSubscription.vessel == v).count()
    return {
        **vessel_brief(v),
        "status": st,
        "subscribed": subscribed,
        "followers": followers,
        "recent": _recent_events(where=(PortLog.vessel == v.id), limit=20),
    }


def get_port(tg_user: dict, port_id: int) -> dict | None:
    port = Port.get_or_none(Port.id == port_id)
    if port is None:
        return None
    user = ensure_user(tg_user)
    subscribed = (
        PortSubscription.select()
        .where((PortSubscription.user == user) & (PortSubscription.port == port))
        .exists()
    )
    followers = PortSubscription.select().where(PortSubscription.port == port).count()

    in_port = [
        {**vessel_brief(v), "status": st}
        for v, st in _vessels_with_status(Vessel.last_port == port.id)
        if st["state"] == "in_port" and st["port"] and st["port"]["id"] == port.id
    ]
    in_port.sort(key=lambda x: x["status"]["since"] or "", reverse=True)

    today = mv_today_start_utc()
    today_counts = dict(
        PortLog.select(PortLog.event, fn.COUNT(PortLog.id))
        .where((PortLog.port == port.id) & (PortLog.timestamp >= today))
        .group_by(PortLog.event)
        .tuples()
    )

    channel = port.channel
    return {
        "id": port.id,
        "name": port.name,
        "subscribed": subscribed,
        "followers": followers,
        "channel": (
            {"username": channel.username, "title": channel.first_name}
            if channel and channel.username
            else None
        ),
        "today": {
            "arrivals": today_counts.get("arrival", 0),
            "departures": today_counts.get("departure", 0),
        },
        "in_port": in_port,
        "recent": _recent_events(where=(PortLog.port == port.id), limit=20),
    }


def vessel_stats(vessel_id: int) -> dict | None:
    if not Vessel.select().where(Vessel.id == vessel_id).exists():
        return None
    return get_vessel_stats(vessel_id)


def port_stats(port_id: int) -> dict | None:
    if not Port.select().where(Port.id == port_id).exists():
        return None
    return get_daily_port_stats(port_id)


def list_channels() -> list[dict]:
    rows = (
        User.select(User, Port)
        .join(Port, on=(User.main_port == Port.id))
        .where((User.chat_type == "channel") & (User.username.is_null(False)))
        .order_by(Port.name)
    )
    return [
        {"port": {"id": u.main_port.id, "name": u.main_port.name}, "username": u.username, "title": u.first_name}
        for u in rows
    ]
