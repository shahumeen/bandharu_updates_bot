"""Island coordinates for the map.

Matches FollowMe port names to the judiciary's island list
(webapp/geodata/islands.csv, from github.com/judiciarymv/dhivehi-data, MIT),
with manual overrides in webapp/geodata/overrides.csv.

Run ``python -m webapp.geo`` from the bot folder to see which ports matched
and which still need a row in overrides.csv.
"""

import csv
import difflib
import math
import re
import threading
import unicodedata
from pathlib import Path

GEO_DIR = Path(__file__).parent / "geodata"
FUZZY_CUTOFF = 0.88


# -------------------------
# Name normalisation
# -------------------------
def _ascii_lower(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip()


def normalize(name: str) -> str:
    """Comparable key: letters only, repeated letters collapsed ('Maale' -> 'male')."""
    s = re.sub(r"[^a-z]", "", _ascii_lower(name))
    return re.sub(r"(.)\1+", r"\1", s)


def split_atoll(name: str, atoll_codes: dict) -> tuple[str | None, str]:
    """Pull an atoll code out of names like 'K. Maafushi' or 'Maafushi (K)'.

    ``atoll_codes`` maps lowercase code -> canonical code. Returns (atoll, rest).
    """
    s = (name or "").strip()
    m = re.match(r"^([A-Za-z]{1,3})\s*[.\s]\s*(.+)$", s)
    if m and m.group(1).lower() in atoll_codes:
        return atoll_codes[m.group(1).lower()], m.group(2)
    m = re.match(r"^(.+?)\s*\(\s*([A-Za-z]{1,3})\.?\s*\)$", s)
    if m and m.group(2).lower() in atoll_codes:
        return atoll_codes[m.group(2).lower()], m.group(1)
    return None, s


# -------------------------
# Reference data
# -------------------------
def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = csv.DictReader(line for line in f if not line.lstrip().startswith("#"))
        return [{k.strip(): (v or "").strip() for k, v in r.items() if k} for r in rows]


class Gazetteer:
    """Island list + overrides, with name matching."""

    def __init__(self, geo_dir: Path = GEO_DIR):
        self.atoll_names = {r["letter_en"]: r["name_en"] for r in _read_csv(geo_dir / "atolls.csv")}
        self.atoll_codes = {code.lower(): code for code in self.atoll_names}
        self.islands = [
            {
                "name": r["name_en"],
                "atoll": r["atoll"],
                "lat": float(r["latitude"]),
                "lon": float(r["longitude"]),
            }
            for r in _read_csv(geo_dir / "islands.csv")
            if r.get("latitude") and r.get("longitude")
        ]
        self.by_key: dict[str, list[dict]] = {}
        for isl in self.islands:
            self.by_key.setdefault(normalize(isl["name"]), []).append(isl)
        self.overrides = {
            normalize(r["followme_name"]): r
            for r in _read_csv(geo_dir / "overrides.csv")
            if r.get("followme_name")
        }

    def _place(self, isl: dict, how: str) -> dict:
        return {
            "lat": isl["lat"],
            "lon": isl["lon"],
            "atoll": isl.get("atoll") or None,
            "atoll_name": self.atoll_names.get(isl.get("atoll") or ""),
            "island": isl.get("name"),
            "how": how,
        }

    def _pick(self, candidates: list[dict], atoll: str | None) -> dict | None:
        if atoll:
            candidates = [c for c in candidates if c["atoll"] == atoll]
        return candidates[0] if len(candidates) == 1 else None

    def match(self, port_name: str) -> dict:
        """Return a place dict, or {"how": "ambiguous"|"unmatched", ...}."""
        atoll, bare = split_atoll(port_name, self.atoll_codes)

        # 1) Manual override (by full name, then without the atoll prefix)
        ov = self.overrides.get(normalize(port_name)) or self.overrides.get(normalize(bare))
        if ov:
            if ov.get("latitude") and ov.get("longitude"):
                return self._place(
                    {
                        "name": ov.get("match_name") or port_name,
                        "atoll": ov.get("atoll") or atoll,
                        "lat": float(ov["latitude"]),
                        "lon": float(ov["longitude"]),
                    },
                    "override",
                )
            target = self._pick(
                self.by_key.get(normalize(ov.get("match_name", "")), []), ov.get("atoll") or atoll
            )
            if target:
                return self._place(target, "override")

        # 2) Exact (normalised) name
        key = normalize(bare)
        candidates = self.by_key.get(key, [])
        if candidates:
            target = self._pick(candidates, atoll)
            if target:
                return self._place(target, "exact")
            if atoll is None:
                return {
                    "how": "ambiguous",
                    "options": [f"{c['atoll']}. {c['name']}" for c in candidates],
                    "candidates": candidates,
                }

        # 3) Close spelling, only when it points at one island
        close = difflib.get_close_matches(key, list(self.by_key), n=2, cutoff=FUZZY_CUTOFF)
        if len(close) == 1:
            target = self._pick(self.by_key[close[0]], atoll)
            if target:
                return self._place(target, "fuzzy")
        return {"how": "unmatched"}


# -------------------------
# Ambiguous names: pick the candidate near where the same vessels sail
# -------------------------
def _distance_km(a: dict, b: dict) -> float:
    lat = math.radians((a["lat"] + b["lat"]) / 2)
    dx = (a["lon"] - b["lon"]) * 111.32 * math.cos(lat)
    dy = (a["lat"] - b["lat"]) * 110.57
    return math.hypot(dx, dy)


def _neighbours() -> dict[int, dict[int, int]]:
    """port_id -> {other port_id: times a vessel went directly between them}."""
    from models import PortLog

    adj: dict[int, dict[int, int]] = {}
    last_vessel = last_port = None
    for vessel_id, port_id in (
        PortLog.select(PortLog.vessel, PortLog.port)
        .where(PortLog.event == "arrival")
        .order_by(PortLog.vessel, PortLog.timestamp, PortLog.id)
        .tuples()
    ):
        if vessel_id == last_vessel and last_port is not None and last_port != port_id:
            for a, b in ((last_port, port_id), (port_id, last_port)):
                adj.setdefault(a, {})
                adj[a][b] = adj[a].get(b, 0) + 1
        last_vessel, last_port = vessel_id, port_id
    return adj


def resolve_by_neighbours(candidates: list[dict], neighbours: dict[int, int], coords: dict) -> dict | None:
    """Choose the candidate closest (trip-weighted) to the port's mapped neighbours.

    Only decides when the best candidate is clearly closer (half the distance of the next).
    """
    known = [(coords[pid], n) for pid, n in neighbours.items() if pid in coords]
    if not known or len(candidates) < 2:
        return None
    total = sum(n for _c, n in known)
    scored = sorted(
        (sum(_distance_km(c, place) * n for place, n in known) / total, i)
        for i, c in enumerate(candidates)
    )
    (best, bi), (second, _si) = scored[0], scored[1]
    return candidates[bi] if best <= 0.5 * second else None


# -------------------------
# Port -> coordinates (cached)
# -------------------------
_lock = threading.Lock()
_cache: dict = {"port_count": None, "coords": {}, "gazetteer": None}


def gazetteer() -> Gazetteer:
    with _lock:
        if _cache["gazetteer"] is None:
            _cache["gazetteer"] = Gazetteer()
        return _cache["gazetteer"]


def port_coords() -> dict[int, dict]:
    """{port_id: place} for every port that could be placed on the map.

    Rebuilt when the number of ports changes (FollowMe reported a new port).
    """
    from models import Port

    count = Port.select().count()
    with _lock:
        if _cache["port_count"] == count:
            return _cache["coords"]
    coords = resolve_all()[0]
    with _lock:
        _cache.update(port_count=count, coords=coords)
    return coords


def resolve_all() -> tuple[dict[int, dict], list[tuple]]:
    """Match every port. Returns ({port_id: place}, [(port, result), ...])."""
    from models import Port

    gaz = gazetteer()
    coords, results = {}, []
    for p in Port.select(Port.id, Port.name).order_by(Port.name):
        place = gaz.match(p.name)
        results.append((p, place))
        if "lat" in place:
            coords[p.id] = place

    ambiguous = [(p, r) for p, r in results if r["how"] == "ambiguous"]
    if ambiguous:
        adj = _neighbours()
        for i, (p, r) in enumerate(results):
            if r["how"] != "ambiguous":
                continue
            pick = resolve_by_neighbours(r["candidates"], adj.get(p.id, {}), coords)
            if pick:
                place = gaz._place(pick, "nearby")
                coords[p.id] = place
                results[i] = (p, place)
    return coords, results


def reset_cache() -> None:
    with _lock:
        _cache.update(port_count=None, coords={}, gazetteer=None)


# -------------------------
# Report: python -m webapp.geo
# -------------------------
def report() -> None:
    from peewee import fn
    from models import Port, PortLog

    activity = dict(
        PortLog.select(PortLog.port, fn.COUNT(PortLog.id)).group_by(PortLog.port).tuples()
    )
    groups: dict[str, list] = {
        "exact": [], "override": [], "fuzzy": [], "nearby": [], "ambiguous": [], "unmatched": []
    }
    coords, results = resolve_all()
    for p, m in results:
        groups[m["how"]].append((p, m, activity.get(p.id, 0)))

    total = len(results)
    print(f"{len(coords)} of {total} ports are on the map.\n")

    if groups["fuzzy"]:
        print("Matched by similar spelling (check these):")
        for p, m, n in groups["fuzzy"]:
            print(f"  {p.name!r:32} -> {m['atoll']}. {m['island']}   ({n} events)")
        print()
    if groups["nearby"]:
        print("Name exists in several atolls; picked the one near where its vessels sail (check these):")
        for p, m, n in groups["nearby"]:
            print(f"  {p.name!r:32} -> {m['atoll']}. {m['island']}   ({n} events)")
        print()
    if groups["ambiguous"]:
        print("Same name in several atolls (add a row with the atoll):")
        for p, m, n in sorted(groups["ambiguous"], key=lambda x: -x[2]):
            print(f"  {p.name!r:32} options: {', '.join(m['options'])}   ({n} events)")
        print()
    if groups["unmatched"]:
        print("Not found (busiest first). Add rows to webapp/geodata/overrides.csv:")
        for p, _m, n in sorted(groups["unmatched"], key=lambda x: -x[2]):
            print(f"  {p.name!r:32} ({n} events)")
        print("\nExample rows:")
        print("  followme_name,match_name,atoll,latitude,longitude")
        print("  Some Resort,,K,4.2500,73.5000        <- coordinates directly")
        print("  Mafushi,Maafushi,K,,                 <- point at an island in islands.csv")


if __name__ == "__main__":
    report()
