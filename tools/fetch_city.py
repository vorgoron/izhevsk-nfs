#!/usr/bin/env python3
"""Скачивает OSM и рельеф для центра Ижевска и собирает public/city.json.

Источники:
  - OSM: основной API (api/0.6/map), тайлами — Overpass часто лежит.
  - Рельеф: тайлы высот Terrarium (AWS Terrain Tiles, источник — SRTM и др.).
Сырые ответы кешируются в data/raw/, повторный запуск ничего не качает.

Запуск: python3 tools/fetch_city.py
"""
import collections
import json
import math
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "data", "raw")
OUT = os.path.join(ROOT, "public", "city.json")

# Область: AREA=city (по умолчанию) — застроенный Ижевск, AREA=center — только центр (быстро,
# для отладки). Сетка тайлов OSM привязана к одной точке, так что кеш центра годится и для города.
AREAS = {
    "center": (56.835, 56.862, 53.175, 53.235),  # пруд, плотина, Центральная площадь, Пушкинская
    "city": (56.7756, 56.9268, 53.075, 53.335),  # ~16 × 17 км
}
AREA = os.environ.get("AREA", "city")
SOUTH, NORTH, WEST, EAST = AREAS[AREA]
LAT0, LON0 = 56.8495, 53.2045  # ~ Центральная площадь
TILE_LON, TILE_LAT = 0.01, 0.0054
DEM_STEP = 30.0  # метров между точками сетки рельефа (тайлы Terrarium ~10 м/пиксель, данные SRTM ~30 м)

UA = "izhevsk-nfs-prototype/0.1 (personal hobby project)"

M_PER_DEG_LAT = 111132.0
M_PER_DEG_LON = 111320.0 * math.cos(math.radians(LAT0))


def project(lat, lon):
    """lat/lon -> локальные метры: x на восток, z на юг (как в three.js)."""
    return (round((lon - LON0) * M_PER_DEG_LON, 2), round(-(lat - LAT0) * M_PER_DEG_LAT, 2))


def unproject(x, z):
    return (LAT0 - z / M_PER_DEG_LAT, LON0 + x / M_PER_DEG_LON)


def fetch(url, cache_name, data=None, pause=0.5):
    path = os.path.join(RAW, cache_name)
    if os.path.exists(path):
        with open(path, "rb") as f:
            return f.read()
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, data=data, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=90) as r:
                body = r.read()
            with open(path, "wb") as f:
                f.write(body)
            time.sleep(pause)
            return body
        except Exception as e:  # noqa: BLE001 — сетевые ошибки любые, просто ретраим
            print(f"  ! {e}, retry {attempt + 1}", file=sys.stderr)
            time.sleep(20 * (attempt + 1))
    raise RuntimeError(f"failed to fetch {url}")


# ---------------------------------------------------------------- OSM

nodes = {}      # id -> (lat, lon)
node_tags = {}  # id -> tags (только для узлов с тегами)
ways = {}       # id -> (node_ids, tags)
relations = {}  # id -> (members[(type, ref, role)], tags)


def parse_osm(xml_bytes):
    root = ET.fromstring(xml_bytes)
    for el in root:
        if el.tag == "node":
            nid = int(el.get("id"))
            nodes[nid] = (float(el.get("lat")), float(el.get("lon")))
            tags = {t.get("k"): t.get("v") for t in el.findall("tag")}
            if tags:
                node_tags[nid] = tags
        elif el.tag == "way":
            wid = int(el.get("id"))
            nds = [int(n.get("ref")) for n in el.findall("nd")]
            tags = {t.get("k"): t.get("v") for t in el.findall("tag")}
            ways[wid] = (nds, tags)
        elif el.tag == "relation":
            rid = int(el.get("id"))
            members = [(m.get("type"), int(m.get("ref")), m.get("role")) for m in el.findall("member")]
            tags = {t.get("k"): t.get("v") for t in el.findall("tag")}
            relations[rid] = (members, tags)


def download_osm():
    nx = math.ceil((EAST - WEST) / TILE_LON - 1e-9)
    ny = math.ceil((NORTH - SOUTH) / TILE_LAT - 1e-9)
    total = nx * ny
    k = 0
    for i in range(nx):
        for j in range(ny):
            k += 1
            w = WEST + i * TILE_LON
            s = SOUTH + j * TILE_LAT
            e = min(EAST, w + TILE_LON)
            n = min(NORTH, s + TILE_LAT)
            bbox = f"{w:.4f},{s:.4f},{e:.4f},{n:.4f}"
            print(f"OSM tile {k}/{total} {bbox}")
            body = fetch(f"https://api.openstreetmap.org/api/0.6/map?bbox={bbox}", f"osm_{bbox}.xml")
            parse_osm(body)

    # Мультиполигоны (пруд, парки) часто выходят за bbox — докачиваем целиком.
    for rid, (members, tags) in list(relations.items()):
        if tags.get("type") != "multipolygon" or not area_kind(tags):
            continue
        if any(t == "way" and ref not in ways for t, ref, _ in members):
            print(f"OSM relation {rid} full ({tags.get('name', '')})")
            parse_osm(fetch(f"https://api.openstreetmap.org/api/0.6/relation/{rid}/full", f"rel_{rid}.xml"))


# ---------------------------------------------------------------- классификация

ROAD_WIDTH = {
    "motorway": 16, "trunk": 14, "primary": 13, "secondary": 11, "tertiary": 9,
    "unclassified": 6.5, "residential": 6.5, "living_street": 5.5, "service": 4.5,
    "motorway_link": 7, "trunk_link": 7, "primary_link": 7, "secondary_link": 6.5, "tertiary_link": 6,
    "pedestrian": 6, "road": 6,
}
PATHS = {"footway", "path", "steps", "cycleway", "track", "bridleway", "corridor"}
# Особые пешеходные мосты: level — точка в сторону, где земля поднимается до настила
# (мост выходит на площадь вровень), stairs — лестница вниз с противоположного конца.
FOOTBRIDGE_STYLE = {
    106782602: {"level": [0, 0], "stairs": 1},  # с Центральной площади над Карла Маркса к Максима Горького
}
PATH_KIND = {"footway": "f", "cycleway": "c", "steps": "s"}  # иначе "t" — тропа
PATH_W = {"footway": 2.2, "cycleway": 2.5, "steps": 2.2, "path": 1.6, "track": 3.0, "bridleway": 1.6}


def path_width(hw, tags):
    """Ширина дорожки, м: width из OSM (в разумных пределах), иначе по виду."""
    try:
        w = float(tags.get("width", "").replace(",", ".").rstrip(" m"))
        if 0.8 <= w <= 12:
            return round(w, 1)
    except ValueError:
        pass
    return PATH_W.get(hw, 2.0)


FOOTBRIDGE_W = {"footway": 3.0, "path": 2.5, "steps": 2.5, "cycleway": 3.0, "track": 3.5, "pedestrian": 6.0}


def osm_name(tags):
    """Название: name, а если его нет — name:ru (так размечена, например, часть Советской)."""
    return tags.get("name") or tags.get("name:ru") or ""


def road_width(tags):
    hw = tags["highway"]
    w = ROAD_WIDTH.get(hw, 6)
    try:
        lanes = float(tags.get("lanes", "").split(";")[0])
        w = max(w * 0.6, lanes * 3.3 + 1.0)
    except ValueError:
        pass
    if tags.get("oneway") == "yes" and "lanes" not in tags and hw not in ("service",):
        w *= 0.65
    return round(w, 1)


SHORT_TUNNEL = 60  # м: короче — проезд под пешеходным мостом/настилом, а не тоннель в земле


def is_tunnel(tags, pts):
    """Настоящий тоннель — под землёй. building_passage и tunnel без layer<0 в центре —
    арки и проезды под домами: это обычная дорога, арку прорежем в доме. Короткий тоннель —
    проезд под мостом (рельеф мы не вырезаем, так что это тоже обычная дорога)."""
    t = tags.get("tunnel")
    if t in (None, "no", "building_passage"):
        return False
    if sum(math.dist(pts[i - 1], pts[i]) for i in range(1, len(pts))) < SHORT_TUNNEL:
        return False
    return (parse_num(tags.get("layer")) or 0) < 0 and tags.get("covered") != "yes"


def is_forest(tags):
    """Лес (в браузере — в основном ели), а не парк/сквер."""
    return tags.get("landuse") == "forest" or tags.get("natural") == "wood"


# Ошибки OSM, которых на месте нет: way → почему. 1462405149 — «natural=water» 26 × 10 м во дворе у Удмуртской
# (x 1290, z −75), через него идёт проезд; по отзыву воды там нет.
SKIP_AREAS = {1462405149: "вода во дворе у Удмуртской"}


def area_kind(tags):
    if tags.get("natural") == "water" or tags.get("waterway") == "riverbank" or tags.get("landuse") in ("reservoir", "basin"):
        return "water"
    if tags.get("leisure") in ("park", "garden") or tags.get("landuse") in ("forest", "recreation_ground", "village_green", "cemetery") \
            or tags.get("natural") in ("wood", "scrub"):
        return "park"
    if tags.get("leisure") == "track" and tags.get("sport", "running") in ("running", "athletics"):
        return "track"  # беговая дорожка — красная
    if tags.get("landuse") in ("grass", "meadow") or tags.get("natural") in ("grassland", "heath") \
            or tags.get("leisure") in ("pitch", "stadium"):
        return "grass"
    if tags.get("natural") in ("sand", "beach") or tags.get("leisure") == "playground":
        return "sand"
    if tags.get("landuse") in ("industrial", "railway", "garages", "construction") \
            or tags.get("power") in ("substation", "plant"):
        return "industrial"
    if tags.get("place") == "square" or (tags.get("highway") == "pedestrian" and tags.get("area") == "yes") \
            or tags.get("amenity") in ("parking", "fuel"):
        return "paved"
    return None


DEFAULT_LEVELS = {
    "apartments": 9, "residential": 5, "house": 1.5, "detached": 1.5, "dormitory": 5,
    "commercial": 3, "retail": 2, "office": 5, "industrial": 3, "warehouse": 2,
    "garage": 1, "garages": 1, "shed": 1, "roof": 1, "kiosk": 1, "service": 1,
    "stadium": 4, "grandstand": 3, "sports_hall": 3,
    "church": 2, "chapel": 1.5, "cathedral": 6, "school": 3, "kindergarten": 2, "university": 5,
    "hospital": 5, "public": 4, "civic": 4, "hotel": 8, "train_station": 3,
}


def parse_num(s):
    try:
        return float(s.replace(",", ".").replace("m", "").strip().split(";")[0])
    except (ValueError, AttributeError):
        return None


# Ограничение скорости из maxspeed, км/ч: число, «60 mph» или зона «RU:urban» (ПДД: город 60, вне — 90,
# жилая зона 20, автомагистраль 110). Непонятное — None (в игре — 60 км/ч).
MAXSPEED_ZONES = {"urban": 60, "rural": 90, "living_street": 20, "motorway": 110}


def maxspeed_kmh(tags):
    v = (tags.get("maxspeed") or "").strip()
    if not v:
        return None
    if ":" in v:
        return MAXSPEED_ZONES.get(v.split(":", 1)[1])
    n = parse_num(v.replace("mph", ""))
    if not n:
        return None
    return int(round(n * 1.609)) if "mph" in v else int(n)


# Достопримечательности: в браузере у них своя модель (replace), своя окраска
# и надстройка поверх обычной коробки (recolor) или отдельный объект рядом (add).
LANDMARKS = {
    "mikhailovsky": ("way", 28988606, "Свято-Михайловский собор", "replace"),
    "nevsky": ("way", 151492280, "Александро-Невский собор", "replace"),
    "troitsky": ("way", 453556944, "Свято-Троицкий собор", "replace"),
    "udsu_bridge": ("way", 686276875, "Переход УдГУ", "replace"),
    "kazansky": ("way", 63069081, "Храм Казанской иконы Божией Матери", "replace"),
    "ddn": ("way", 56631030, "Дом дружбы народов", "replace"),
    "residence": ("way", 63071824, "Резиденция Главы Удмуртской Республики", "replace"),
    "friendship": ("way", 442350429, "Монумент «Навеки с Россией»", "replace"),
    "rotunda": ("way", 446870127, "Ротонда", "replace"),
    "mosque": ("way", 146942052, "Центральная мечеть", "replace"),
    "circus": ("way", 54951726, "Государственный цирк", "replace"),
    "column": ("node", 2348003718, "Михайловская колонна", "replace"),
    "plant_tower": ("node", 5294741728, "Башня оружейного завода", "add"),
    "flame": ("node", 1259897102, "Вечный огонь", "add"),
    "wheel": ("node", 4891749969, "Колесо обозрения в Летнем саду", "add"),
    "arsenal": ("relation", 389556, "Арсенал — Национальный музей", "replace"),
    "government": ("way", 63071820, "Дом правительства", "recolor"),
    "opera": ("way", 152841852, "Театр оперы и балета", "replace"),
    "kalashnikov": ("way", 29032752, "Музей Калашникова", "replace"),
    "drama": ("way", 53845854, "Русский драматический театр", "replace"),
    "national": ("way", 53845841, "Национальный театр Удмуртии", "replace"),
    "plant": ("way", 90895162, "Главный корпус оружейного завода", "replace"),
    "izhavto": ("way", 546836739, "Ижевский автомобильный завод", "replace"),
    "izhavto_wing": ("way", 397652265, "Ижевский автомобильный завод", "replace"),
    "water_tower": ("way", 94987736, "Водонапорная башня 1915 года", "replace"),
    "stadium": ("relation", 9095830, "Центральный республиканский стадион", "replace"),
    "station": ("way", 48500412, "Железнодорожный вокзал", "replace"),
    "suburban": ("way", 48500411, "Пригородный вокзал", "replace"),
    "general": ("way", 168292306, "Генеральский дом", "replace"),
    "puppets": ("way", 48560212, "Театр кукол", "replace"),
    "sobmech": ("way", 106413354, "Соборная мечеть", "replace"),
    "izo": ("way", 59195140, "Музей изобразительных искусств", "replace"),
    "armenian": ("way", 588383916, "Армянская церковь Святого Григория Просветителя", "replace"),
    "gunsmiths": ("node", 2348003715, "Памятник ижевским оружейникам", "add"),
    "kirov": ("node", 970533211, "Памятник С. М. Кирову", "add"),
    "gagarin": ("node", 4207906448, "Памятник Ю. А. Гагарину", "add"),
    "locomotive": ("node", 3957116836, "Паровоз Эр 796-28", "add"),
    "deryabin": ("node", 2398192092, "Памятник А. Ф. Дерябину", "add"),
    "gerd": ("node", 4087269117, "Памятник Кузебаю Герду", "add"),
    # ЖК «Республика» (Карла Маркса, 259): две башни-цилиндра с зеркальным стеклом на общем стилобате; «Республика 2»
    # (Карла Маркса, 233) — две квадратные башни и кирпичный корпус, ещё строятся. Метка на карте — по одной на очередь.
    "respublika": ("way", 622813471, "ЖК «Республика»", "replace"),
    "respublika_b": ("way", 622813472, "ЖК «Республика»", "replace"),
    "respublika_base": ("relation", 10947216, "ЖК «Республика»", "replace"),  # стилобат, в дыре — башня _b
    "respublika2": ("way", 1530413336, "ЖК «Республика 2» (стройка)", "replace"),
    "respublika2_b": ("way", 1230603502, "ЖК «Республика 2» (стройка)", "replace"),
    "respublika2_brick": ("way", 1230603501, "ЖК «Республика 2» (стройка)", "replace"),
}
LANDMARK_BY_ELEMENT = {(t, i): key for key, (t, i, _, _) in LANDMARKS.items()}


def landmark_entries():
    out = []
    for key, (etype, eid, name, mode) in LANDMARKS.items():
        pts = None
        if etype == "node":
            if eid not in nodes:
                print(f"  ! landmark {key}: node {eid} not found", file=sys.stderr)
                continue
            x, z = project(*nodes[eid])
        else:
            if etype == "way" and eid in ways:
                pts = ring_xy(ways[eid][0])
            elif etype == "relation" and eid in relations:
                outer = [ways[r][0] for t, r, role in relations[eid][0] if t == "way" and r in ways and role == "outer"]
                rings = stitch(outer)
                pts = ring_xy(rings[0]) if rings else None
            if not pts:
                print(f"  ! landmark {key}: {etype} {eid} not found", file=sys.stderr)
                continue
            x = sum(p[0] for p in pts) / len(pts)
            z = sum(p[1] for p in pts) / len(pts)
        tags = (node_tags.get(eid) if etype == "node" else ways.get(eid, (0, {}))[1] if etype == "way"
                else relations.get(eid, (0, {}))[1]) or {}
        out.append({"key": key, "name": name, "mode": mode, "x": round(x, 2), "z": round(z, 2),
                    **({"p": pts} if pts else {}), **({"h": parse_num(tags["height"])} if "height" in tags else {}),
                    **({"lv": int(parse_num(tags["building:levels"]))} if parse_num(tags.get("building:levels")) else {})})
    return out


# Без этажности в тегах: маленький по площади дом — киоск/магазин/пристрой, не многоэтажка.
AREA_MAX_LEVELS = ((80, 1), (200, 2), (400, 3))


def building_height(tags, wid, area):
    h = parse_num(tags.get("height"))
    if h:
        return h
    lv = parse_num(tags.get("building:levels"))
    if lv:
        return lv * 3.1 + 1.0 + (2.0 if tags.get("roof:shape") not in (None, "flat") else 0)
    lv = DEFAULT_LEVELS.get(tags.get("building"), 4 + (wid % 3))
    for max_area, max_lv in AREA_MAX_LEVELS:
        if area < max_area:
            lv = min(lv, max_lv)
            break
    return lv * 3.1 + 1.0


def building_base(tags, h):
    """Высота низа: навесы, переходы и консоли над землёй (min_height, layer над дорогой)."""
    mh = parse_num(tags.get("min_height"))
    if mh is None:
        lv = parse_num(tags.get("building:min_level"))
        mh = lv * 3.1 if lv else 0.0
    if tags.get("building") == "roof":  # навес: тонкая плита на столбах
        mh = max(mh, h - 0.8)
    return round(mh, 1) if mh >= 1.5 and mh < h - 0.5 else 0.0


def is_raised(tags):
    """Дом целиком над землёй: переход между корпусами, дом-мост."""
    layer = parse_num(tags.get("layer")) or 0
    return tags.get("building") in ("bridge", "roof") or layer >= 1


PUBLIC_TAGS = {"commercial", "retail", "office", "school", "university", "college", "kindergarten", "hospital",
               "public", "civic", "government", "supermarket", "train_station", "hotel"}


def building_style(tags, wid, h, pts):
    """Серия фасада (в браузере — своя полоса текстуры и палитра):
    0 — панельная пятиэтажка, 1 — кирпичная хрущёвка, 2 — штукатурка (сталинка, старый центр), 3 — бетон/пром,
    4 — храм, 5 — глухой бетон (трибуны, навесы), 6 — частный дом (ставит mark_village_houses),
    7 — панельная девятиэтажка с лоджиями, 8 — кирпичный многоэтажный, 9 — новостройка, 10 — общественное здание,
    11 — малоэтажный послевоенный (2–3 этажа, штукатурка розовая/зелёная/горчичная, скатная крыша).
    Данных о фасадах в OSM почти нет: серия угадывается по этажности, форме контура и году, материал — если указан."""
    b = tags.get("building")
    if b in ("stadium", "grandstand"):
        return 5
    mat = tags.get("building:material", "")
    if tags.get("amenity") == "place_of_worship" and tags.get("religion", "christian") == "christian":
        return 4
    if b in ("church", "cathedral", "chapel"):
        return 2  # постройки при храме без отметки «храм» — обычный оштукатуренный дом
    if b in ("industrial", "warehouse", "garage", "garages", "shed", "service", "roof"):
        return 3
    n = round((h - 1) / 3.1)
    year = int(parse_num(tags.get("start_date", "")[:4]) or 0)
    w, L = obb_size(pts)
    r = wid % 100 / 100  # без данных — выбор по хешу, но детерминированно
    if b in PUBLIC_TAGS or tags.get("amenity") in ("school", "kindergarten", "hospital", "university", "college"):
        return 9 if n >= 8 or year >= 2000 else 10
    if year >= 1995 or n >= 17:
        return 9
    if mat in ("plaster", "wood"):
        return 2
    if n >= 12:
        return 9 if r < 0.5 else 7
    if n >= 8:
        if mat == "brick":
            return 8
        return 7 if mat in ("panel", "concrete") or r < 0.65 else 8
    if n >= 5 and L > 2 * w:
        # Хрущёвки и брежневки: длинные, 10–15 м шириной.
        if mat == "brick":
            return 1
        return 0 if mat in ("panel", "concrete") or r < 0.45 else 1
    # Двух-четырёхэтажные многоквартирные — в Ижевске в основном послевоенные (Орджоникидзе, соцгорода),
    # с четырёхскатной крышей.
    if 2 <= n <= 4 and w >= 8 and b in ("apartments", "residential", "dormitory"):
        return 11
    if n >= 3 and w > 9 and b in ("apartments", "residential", "yes", "dormitory"):
        return 2 if r < 0.6 else 1
    return 2 if wid % 3 else 1


# ---------------------------------------------------------------- геометрия

def stitch(way_lists):
    """Склеивает куски внешних колец мультиполигона по концам."""
    segs = [list(w) for w in way_lists if len(w) >= 2]
    rings = []
    while segs:
        ring = segs.pop(0)
        changed = True
        while ring[0] != ring[-1] and changed:
            changed = False
            for i, s in enumerate(segs):
                if s[0] == ring[-1]:
                    ring += s[1:]
                elif s[-1] == ring[-1]:
                    ring += s[-2::-1]
                elif s[-1] == ring[0]:
                    ring = s[:-1] + ring
                elif s[0] == ring[0]:
                    ring = s[::-1][:-1] + ring
                else:
                    continue
                segs.pop(i)
                changed = True
                break
        if ring[0] == ring[-1] and len(ring) >= 4:
            rings.append(ring)
    return rings


def ring_xy(ids):
    pts = [project(*nodes[i]) for i in ids if i in nodes]
    if len(pts) >= 2 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return pts


def poly_area_signed(pts):
    """Площадь со знаком: > 0 — обход, у которого наружная нормаль ребра (dz, -dx), как в браузере."""
    a = 0.0
    for i in range(len(pts)):
        x1, z1 = pts[i]
        x2, z2 = pts[(i + 1) % len(pts)]
        a += x1 * z2 - x2 * z1
    return a / 2


def poly_area(pts):
    return abs(poly_area_signed(pts))


COLOUR = re.compile(r"^(#[0-9a-fA-F]{6}|#[0-9a-fA-F]{3}|[a-z]+)$")


def osm_colour(v):
    v = (v or "").strip().lower()
    return v if COLOUR.match(v) else None


def building_entry(pts, tags, eid, lm, holes=()):
    area = poly_area(pts) - sum(poly_area(h) for h in holes)
    h = round(building_height(tags, eid, area), 1)
    mh = building_base(tags, h)
    return {
        "p": pts, "h": h, "s": building_style(tags, eid, h, pts),
        **({"holes": [[(round(x, 2), round(z, 2)) for x, z in hole] for hole in holes]} if holes else {}),
        **({"mh": mh} if mh else {}),
        **({"name": osm_name(tags)} if osm_name(tags) else {}),
        **({"a": tags["addr:housenumber"]} if tags.get("addr:housenumber") else {}),  # номер дома — на карте
        **({"st": tags["addr:street"]} if tags.get("addr:housenumber") and tags.get("addr:street") else {}),  # улица адреса
        **({"lm": lm} if lm else {}),
        # Цвет стен и крыши, если размечен (building:colour, roof:colour): #rrggbb или имя цвета CSS.
        **({"bc": c} if (c := osm_colour(tags.get("building:colour"))) else {}),
        **({"rc": c} if (c := osm_colour(tags.get("roof:colour"))) else {}),
        # Православный/христианский храм без своей модели — в браузере главка на крыше.
        **({"pw": 1} if not lm and tags.get("amenity") == "place_of_worship"
           and tags.get("religion", "christian") == "christian" else {}),
        "_raised": is_raised(tags),
        "_auto_h": not (tags.get("height") or tags.get("building:levels")),  # высота выдумана, не из тегов
        "_btag": tags.get("building"),
        "_levels": parse_num(tags.get("building:levels")),
        "_area": poly_area(pts),
        "_tags": tags,
        "_id": eid,
    }


# ---------------------------------------------------------------- проезды под домами

DRIVE = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
         "living_street", "service", "road", "motorway_link", "trunk_link", "primary_link",
         "secondary_link", "tertiary_link"}
PASSAGE_H = 4.5  # высота арки / низ перехода над дорогой


def point_in(x, z, poly):
    ins = False
    for i in range(len(poly)):
        ax, az = poly[i]
        bx, bz = poly[i - 1]
        if (az > z) != (bz > z) and x < (bx - ax) * (z - az) / (bz - az) + ax:
            ins = not ins
    return ins


def clip_half(poly, nx, nz, c):
    """Сазерленд — Ходжман: оставляет часть полигона, где nx*x + nz*z >= c."""
    out = []
    for i in range(len(poly)):
        p, q = poly[i - 1], poly[i]
        fp = nx * p[0] + nz * p[1] - c
        fq = nx * q[0] + nz * q[1] - c
        if fq >= 0:
            if fp < 0:
                t = fp / (fp - fq)
                out.append((p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
            out.append(q)
        elif fp >= 0:
            t = fp / (fp - fq)
            out.append((p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
    return out


def clip_region(poly, planes):
    for nx, nz, c in planes:
        if len(poly) < 3:
            return []
        poly = clip_half(poly, nx, nz, c)
    return poly if len(poly) >= 3 else []


def phantom_edges(piece, original):
    """Рёбра, по обе стороны которых нет исходного дома: склейки от отсечения вогнутого контура.
    Стен и коллизий на них быть не должно."""
    out = []
    for i in range(len(piece)):
        (ax, az), (bx, bz) = piece[i], piece[(i + 1) % len(piece)]
        L = math.hypot(bx - ax, bz - az)
        if L < 0.05:
            continue
        mx, mz = (ax + bx) / 2, (az + bz) / 2
        ox, oz = (bz - az) / L * 0.05, -(bx - ax) / L * 0.05
        if not point_in(mx + ox, mz + oz, original) and not point_in(mx - ox, mz - oz, original):
            out.append(i)
    return out


def split_by_road(poly, cross):
    """Режет контур по коридору дороги. Возвращает (боковые куски, кусок над дорогой).
    У вогнутого дома куски могут содержать склейки нулевой ширины — их помечает phantom_edges."""
    (ix, iz), (ox, oz), hw = cross
    dx, dz = ox - ix, oz - iz
    L = math.hypot(dx, dz)
    dx, dz = dx / L, dz / L
    nx, nz = -dz, dx
    c = nx * (ix + ox) / 2 + nz * (iz + oz) / 2
    t0 = dx * ix + dz * iz - 1.0
    t1 = dx * ox + dz * oz + 1.0
    strip = [(nx, nz, c - hw), (-nx, -nz, -c - hw)]
    sides = [
        clip_region(poly, [(nx, nz, c + hw)]),
        clip_region(poly, [(-nx, -nz, -c + hw)]),
        clip_region(poly, strip + [(-dx, -dz, -t0)]),
        clip_region(poly, strip + [(dx, dz, t1)]),
    ]
    over = clip_region(poly, strip + [(dx, dz, t0), (-dx, -dz, -t1)])
    return [s for s in sides if poly_area(s) > 1.0], over


def cut_passages(buildings, roads, road_nodes):
    """Дорога сквозь дом: дом с layer>=1 поднимаем целиком (переход), в остальных — арка."""
    cell = 50.0
    grid = {}
    for bi, b in enumerate(buildings):
        xs = [p[0] for p in b["p"]]
        zs = [p[1] for p in b["p"]]
        b["_bb"] = (min(xs), min(zs), max(xs), max(zs))
        for i in range(int(min(xs) // cell), int(max(xs) // cell) + 1):
            for j in range(int(min(zs) // cell), int(max(zs) // cell) + 1):
                grid.setdefault((i, j), []).append(bi)

    # Для каждой пары (дом, дорога) — точки входа и выхода дороги из контура.
    hits = {}
    for ri, r in enumerate(roads):
        if r["k"] not in DRIVE or r["tu"]:
            continue
        pts = [road_nodes[n] for n in r["n"]]
        for a, b in zip(pts, pts[1:]):
            L = math.hypot(b[0] - a[0], b[1] - a[1])
            steps = max(1, int(L / 0.75))
            for k in range(steps + 1):
                x = a[0] + (b[0] - a[0]) * k / steps
                z = a[1] + (b[1] - a[1]) * k / steps
                for bi in grid.get((int(x // cell), int(z // cell)), ()):
                    bb = buildings[bi]["_bb"]
                    if bb[0] < x < bb[2] and bb[1] < z < bb[3] and point_in(x, z, buildings[bi]["p"]):
                        h = hits.setdefault((bi, ri), [None, None])
                        if h[0] is None:
                            h[0] = (x, z)
                        h[1] = (x, z)

    by_building = {}
    for (bi, ri), (pin, pout) in hits.items():
        if math.hypot(pout[0] - pin[0], pout[1] - pin[1]) < 1.5:
            continue  # дорога лишь царапает угол
        by_building.setdefault(bi, []).append((pin, pout, roads[ri]["w"] / 2 + 1.0))

    out, n_raised, n_arch, n_phantom = [], 0, 0, 0
    for bi, b in enumerate(buildings):
        crosses = by_building.get(bi)
        if crosses and not b.get("mh"):
            if b["_raised"]:
                b["mh"] = PASSAGE_H
                b["h"] = max(b["h"], PASSAGE_H + (0.8 if b.get("_fuel") else 3.0))
                n_raised += 1
            else:
                pieces = [(b["p"], 0.0)]
                for cross in crosses:
                    nxt = []
                    for poly, mh in pieces:
                        if mh:
                            nxt.append((poly, mh))
                            continue
                        sides, over = split_by_road(poly, cross)
                        nxt += [(s, 0.0) for s in sides]
                        # Низкий дом (гараж) — просто проём, высокий — арка с этажами над дорогой.
                        if over and b["h"] >= PASSAGE_H + 3.0:
                            nxt.append((over, PASSAGE_H))
                    pieces = nxt
                n_arch += 1
                for poly, mh in pieces:
                    piece = {k: v for k, v in b.items() if not k.startswith("_")}
                    piece["p"] = [(round(x, 2), round(z, 2)) for x, z in poly]
                    ph = phantom_edges(poly, b["p"])
                    if ph:
                        piece["x"] = ph  # рёбра без стен
                        n_phantom += 1
                    piece["g"] = bi  # куски одного дома: общий уровень крыши в браузере
                    if mh:
                        piece["mh"] = mh
                    out.append(piece)
                continue
        out.append({k: v for k, v in b.items() if not k.startswith("_")})
    print(f"passages: {n_raised} raised, {n_arch} arches ({n_phantom} pieces with phantom edges)")
    return out


# ---------------------------------------------------------------- трамваи

TRACK_HALF = 1.6   # м: половина междупутья (оси путей ~3.2 м)
TRACK_BLEND = 25.0  # м: от узла стыка/стрелки выравнивание нарастает до полного


def _tram_ways():
    return {wid: (nds, tags) for wid, (nds, tags) in ways.items()
            if tags.get("railway") == "tram" and not tags.get("service") and tags.get("tunnel") in (None, "no")}


def align_tram_tracks():
    """Два прохода выравнивания (второй уточняет по уже выровненным соседям), потом сглаживание."""
    tram = _tram_ways()
    # Узлы, общие с другим путём, и концы — стыки, стрелки, съезды на перекрёстках: они остаются
    # где в OSM, иначе соседние куски сдвигались по-разному и рельсы на стыке не сходились.
    # Служебные ветки (депо, кольца) не выравниваются, но их примыкание тоже закрепляем.
    use = collections.Counter(n for nds, tags in ways.values() if tags.get("railway") == "tram" for n in set(nds))
    # Путь, разрезанный в OSM без стыка (у моста, по смене тегов), — один путь: куски выравниваются
    # цепочкой, а не каждый от своих концов (под мостом на Карла Маркса пути расходились на 5 м).
    nds_of = {wid: [n for n in nds if n in nodes] for wid, (nds, _) in tram.items()}
    nds_of = {wid: nds for wid, nds in nds_of.items() if len(nds) >= 2}
    ends = collections.defaultdict(list)
    for wid, nds in nds_of.items():
        if nds[0] == nds[-1]:
            continue
        ends[nds[0]].append(wid)
        ends[nds[-1]].append(wid)
    cont = {n for n, ws in ends.items() if len(ws) == 2 and use[n] == 2}
    chains, seen = [], set()
    for wid in nds_of:
        if wid in seen:
            continue
        # Дойти до начала цепочки, потом собрать её вперёд.
        cur, rev = wid, True
        while True:
            n = nds_of[cur][0 if rev else -1]
            nxt = [w for w in ends[n] if w != cur] if n in cont else []
            if not nxt or nxt[0] == wid:
                break
            cur = nxt[0]
            rev = nds_of[cur][-1] == n
        chain, n = [], nds_of[cur][0 if rev else -1]
        while cur not in seen:
            seen.add(cur)
            fwd = nds_of[cur][0] == n
            chain.append((cur, fwd))
            n = nds_of[cur][-1 if fwd else 0]
            nxt = [w for w in ends[n] if w != cur] if n in cont else []
            if not nxt:
                break
            cur = nxt[0]
        chains.append(chain)
    lines, pins, parts = {}, {}, {}
    for ci, chain in enumerate(chains):
        p, pin, part = [], [], []
        for wid, fwd in chain:
            nds = nds_of[wid] if fwd else nds_of[wid][::-1]
            if not p:
                p.append(project(*nodes[nds[0]]))
                pin.append(True)
            start = len(p) - 1
            for na, nb in zip(nds, nds[1:]):
                a, b = project(*nodes[na]), project(*nodes[nb])
                k = max(1, math.ceil(math.dist(a, b) / 8))
                p += [(a[0] + (b[0] - a[0]) * j / k, a[1] + (b[1] - a[1]) * j / k) for j in range(1, k + 1)]
                pin += [False] * (k - 1) + [nb not in cont and (use[nb] > 1 or nb == nds[-1])]
            part.append((wid, fwd, start, len(p) - 1))
        pin[-1] = True
        lines[ci], pins[ci], parts[ci] = p, pin, part
    out = lines
    for _ in range(2):
        out = _align_pass(lines, out, pins)
    res = {}
    for ci, part in parts.items():
        for wid, fwd, i0, i1 in part:
            q, pin = out[ci][i0:i1 + 1], pins[ci][i0:i1 + 1]
            pin[0] = pin[-1] = True
            q = _smooth_track(q, pin)
            res[wid] = q if fwd else q[::-1]
    print(f"tram tracks aligned: {len(res)} ways in {len(chains)} chains")
    return res


def _align_pass(orig, lines, pins):
    """Пути двухпутной линии в OSM нарисованы независимо и местами сходятся/расходятся.
    Каждую точку пути (через ≤8 м) ставим на ±1.6 м от середины между ним и соседним
    параллельным путём (2–7 м), затем сглаживаем. Где соседа нет (развилки, одиночный
    путь, перекрёстки) — как в OSM. У закреплённых узлов (pins) — как в OSM, сдвиг
    нарастает на TRACK_BLEND. Возвращает {way id: [(x, z)]}."""
    cell = 20.0
    grid = {}
    arc = {}
    for wid, p in lines.items():
        o = orig[wid]
        arc[wid] = acc = [0.0]
        for i in range(1, len(o)):
            acc.append(acc[-1] + math.dist(o[i - 1], o[i]))
        for i in range(1, len(p)):
            a, b = p[i - 1], p[i]
            for gx in range(int(min(a[0], b[0]) // cell) - 1, int(max(a[0], b[0]) // cell) + 2):
                for gz in range(int(min(a[1], b[1]) // cell) - 1, int(max(a[1], b[1]) // cell) + 2):
                    grid.setdefault((gx, gz), []).append((wid, i, a, b))
    out = {}
    for wid, p in lines.items():
        o, pin = orig[wid], pins[wid]
        # Расстояние вдоль пути до ближайшего закреплённого узла — вес сдвига.
        acc = arc[wid]
        near = [math.inf] * len(o)
        last = -math.inf
        for i in range(len(o)):
            if pin[i]:
                last = acc[i]
            near[i] = acc[i] - last
        last = math.inf
        for i in range(len(o) - 1, -1, -1):
            if pin[i]:
                last = acc[i]
            near[i] = min(near[i], last - acc[i])
        q = []
        fixed = []
        for i, P in enumerate(p):
            a, b = p[max(0, i - 1)], p[min(len(p) - 1, i + 1)]
            L = math.dist(a, b) or 1
            dx, dz = (b[0] - a[0]) / L, (b[1] - a[1]) / L
            best = None
            for w2, j, c, d in grid.get((int(P[0] // cell), int(P[1] // cell)), ()):
                # Цепочка может обойти кольцо разворота и вернуться встречным путём — сосед из
                # той же цепочки годится, если он далеко по ней.
                if w2 == wid and abs(acc[j] - acc[i]) < 30:
                    continue
                ex, ez = d[0] - c[0], d[1] - c[1]
                l2 = ex * ex + ez * ez or 1
                if abs(ex * dx + ez * dz) / math.sqrt(l2) < 0.94:
                    continue
                t = max(0, min(1, ((P[0] - c[0]) * ex + (P[1] - c[1]) * ez) / l2))
                Q = (c[0] + ex * t, c[1] + ez * t)
                D = math.dist(P, Q)
                if 1.5 < D < 9 and (best is None or D < best[0]):
                    best = (D, Q)
            wgt = min(1.0, near[i] / TRACK_BLEND)
            if best and wgt > 0:
                Q = best[1]
                mx, mz = (P[0] + Q[0]) / 2, (P[1] + Q[1]) / 2
                side = 1 if (P[0] - Q[0]) * -dz + (P[1] - Q[1]) * dx > 0 else -1
                A = (mx - dz * TRACK_HALF * side, mz + dx * TRACK_HALF * side)
                q.append((o[i][0] + (A[0] - o[i][0]) * wgt, o[i][1] + (A[1] - o[i][1]) * wgt))
                fixed.append(True)
            else:
                q.append(o[i])
                fixed.append(False)
        # Сглаживание (закреплённые узлы на месте).
        for _ in range(3):
            q = [q[i] if pin[i] or i in (0, len(q) - 1) or not (fixed[i - 1] or fixed[i] or fixed[i + 1]) else
                 ((q[i - 1][0] + 2 * q[i][0] + q[i + 1][0]) / 4, (q[i - 1][1] + 2 * q[i][1] + q[i + 1][1]) / 4)
                 for i in range(len(q))]
        out[wid] = q
    return out


def _smooth_track(p, pin):
    """Повороты путей в OSM — ломаные из редких точек. Между закреплёнными узлами срезаем углы
    (Chaikin, 3 раза: дуга вместо ломаной), потом убираем лишние точки на прямых (≤ 3 см)."""
    out = [p[0]]
    start = 0
    for i in range(1, len(p)):
        if not pin[i] and i < len(p) - 1:
            continue
        seg = p[start:i + 1]
        for _ in range(3):
            if len(seg) < 3:
                break
            nxt = [seg[0]]
            for a, b in zip(seg, seg[1:]):
                nxt += [(0.75 * a[0] + 0.25 * b[0], 0.75 * a[1] + 0.25 * b[1]),
                        (0.25 * a[0] + 0.75 * b[0], 0.25 * a[1] + 0.75 * b[1])]
            nxt[1], nxt[-1] = seg[0], seg[-1]  # концы куска на месте
            seg = [nxt[0]] + nxt[2:-1] + [seg[-1]]
        out += _simplify(seg, 0.03)[1:]
        start = i
    return [(round(x, 2), round(z, 2)) for x, z in out]


def _simplify(p, eps):
    """Дуглас — Пекер (без рекурсии: после сглаживания в куске тысячи точек)."""
    keep = [False] * len(p)
    keep[0] = keep[-1] = True
    stack = [(0, len(p) - 1)]
    while stack:
        i0, i1 = stack.pop()
        (ax, az), (bx, bz) = p[i0], p[i1]
        L = math.hypot(bx - ax, bz - az) or 1e-9
        best, bd = None, eps
        for i in range(i0 + 1, i1):
            d = abs((p[i][0] - ax) * (bz - az) - (p[i][1] - az) * (bx - ax)) / L
            if d > bd:
                best, bd = i, d
        if best is not None:
            keep[best] = True
            stack += [(i0, best), (best, i1)]
    return [q for q, k in zip(p, keep) if k]


def tram_routes(aligned):
    """Маршруты трамваев (route=tram): ломаная по путям в порядке участников отношения,
    остановки (роль stop*) — расстоянием вдоль ломаной."""
    out = []
    for rid, (members, tags) in relations.items():
        if tags.get("route") != "tram" or tags.get("type") != "route":
            continue
        chain, pts = [], []
        for t, ref, role in members:
            if t != "way" or ref not in ways or role not in ("", "forward", "backward"):
                continue
            nds = [n for n in ways[ref][0] if n in nodes]
            if len(nds) < 2:
                continue
            geo = list(aligned.get(ref) or [project(*nodes[n]) for n in nds])
            if chain:
                # Развернуть кусок, чтобы он продолжал предыдущий.
                if nds[-1] == chain[-1] or (nds[0] != chain[-1] and math.dist(project(*nodes[nds[-1]]), project(*nodes[chain[-1]]))
                                             < math.dist(project(*nodes[nds[0]]), project(*nodes[chain[-1]]))):
                    nds = nds[::-1]
                    geo = geo[::-1]
                if nds[0] == chain[-1]:
                    nds = nds[1:]
                    geo = geo[1:]
            chain += nds
            pts += geo
        if len(pts) < 2:
            continue
        acc = [0.0]
        for i in range(1, len(pts)):
            acc.append(acc[-1] + math.dist(pts[i - 1], pts[i]))
        stops = []
        for t, ref, role in members:
            if t == "node" and role.startswith("stop") and ref in nodes:
                p = project(*nodes[ref])
                best = min(range(len(pts)), key=lambda i: math.dist(pts[i], p))
                if math.dist(pts[best], p) < 40:
                    stops.append(round(acc[best], 1))
        out.append({"ref": tags.get("ref", ""), "name": tags.get("name", ""),
                    "p": [(round(x, 2), round(z, 2)) for x, z in pts], "stops": sorted(stops)})
    print(f"tram routes: {len(out)}")
    return out


# ---------------------------------------------------------------- остановки

def bus_routes(node_index, kind="bus"):
    """Маршруты автобусов (route=bus) или троллейбусов (kind="trolleybus"): цепочки узлов дорог (индексы в roadNodes)
    в порядке участников отношения — автобусы и троллейбусы трафика ездят по ним, над троллейбусными висят провода.
    Узел не на дороге города (за краем выгрузки) рвёт цепочку на куски."""
    out = []
    for rid, (members, tags) in relations.items():
        if tags.get("route") != kind or tags.get("type") != "route":
            continue
        chain = []
        for t, ref, role in members:
            if t != "way" or ref not in ways or role not in ("", "forward", "backward"):
                continue
            nds = [n for n in ways[ref][0] if n in nodes]
            if len(nds) < 2:
                continue
            if chain:
                # Развернуть кусок, чтобы он продолжал предыдущий.
                if nds[-1] == chain[-1] or (nds[0] != chain[-1] and math.dist(project(*nodes[nds[-1]]), project(*nodes[chain[-1]]))
                                             < math.dist(project(*nodes[nds[0]]), project(*nodes[chain[-1]]))):
                    nds = nds[::-1]
                if nds[0] == chain[-1]:
                    nds = nds[1:]
            chain += nds
        piece = []
        for n in chain + [None]:
            i = node_index.get(n)
            if i is not None:
                piece.append(i)
                continue
            if len(piece) >= 2:
                out.append({"ref": tags.get("ref", ""), "n": piece})
            piece = []
    print(f"{kind} routes: {len(out)} кусков, {sum(len(r['n']) for r in out)} узлов")
    return out


CRANE_GAP = 90       # м: на одной стройке — один кран


PARK_W, PARK_D, PARK_AISLE = 2.6, 5.0, 6.0  # м: ширина и глубина места, проезд между рядами
PARK_MAX = 400                             # мест на одной парковке не больше


def parking_lots(inside, roads, road_nodes, buildings):
    """Открытые парковки (amenity=parking, кроме многоэтажных и подземных): места рядами вдоль длинной стороны
    наименьшего прямоугольника вокруг контура — ряд, проезд PARK_AISLE, ряд, ряд спиной к нему, проезд… Место берём,
    если все его углы внутри контура, не на дороге (и не на проезде парковки из OSM) и не в доме.
    Возвращает [{p: контур, o: [x, z] — угол сетки мест, u: [ux, uz] — ось рядов, r: [[t, сторона, k, n, k, n, …], …]}]:
    ряд на t м от o поперёк оси (машины смотрят по +v при стороне 1, v — u, повёрнутая на 90° от +x к +z), места —
    отрезками: с k-го по счёту вдоль оси n подряд; место k — от k·PARK_W до (k + 1)·PARK_W вдоль оси, PARK_D вглубь."""
    # Дороги и дома — по клеткам CELL м: мест десятки тысяч, перебор всего города на каждое — часы.
    CELL = 50
    seg_grid, house_grid = {}, {}

    def cells(x0, z0, x1, z1):
        for i in range(int(x0 // CELL), int(x1 // CELL) + 1):
            for j in range(int(z0 // CELL), int(z1 // CELL) + 1):
                yield i, j
    for r in roads:
        if r.get("br") or r.get("tu"):
            continue
        for i in range(1, len(r["n"])):
            (ax, az), (bx, bz) = road_nodes[r["n"][i - 1]], road_nodes[r["n"][i]]
            hw = r["w"] / 2 + 1.5
            for c in cells(min(ax, bx) - hw, min(az, bz) - hw, max(ax, bx) + hw, max(az, bz) + hw):
                seg_grid.setdefault(c, []).append((ax, az, bx, bz, r["w"] / 2))
    for b in buildings:
        xs, zs = [x for x, _ in b["p"]], [z for _, z in b["p"]]
        for c in cells(min(xs), min(zs), max(xs), max(zs)):
            house_grid.setdefault(c, []).append(b["p"])

    def on_road(x, z, pad):
        for ax, az, bx, bz, hw in seg_grid.get((int(x // CELL), int(z // CELL)), ()):
            dx, dz = bx - ax, bz - az
            t = max(0.0, min(1.0, ((x - ax) * dx + (z - az) * dz) / (dx * dx + dz * dz or 1)))
            if math.hypot(ax + dx * t - x, az + dz * t - z) < hw + pad:
                return True
        return False

    def in_house(x, z):
        return any(point_in(x, z, p) for p in house_grid.get((int(x // CELL), int(z // CELL)), ()))

    out, total = [], 0
    for wid, (nds, tags) in ways.items():
        if tags.get("amenity") != "parking" or len(nds) < 4 or nds[0] != nds[-1] or wid in SKIP_AREAS:
            continue
        if tags.get("parking", "surface") not in ("surface", "lane", "street_side") or tags.get("building"):
            continue
        pts = ring_xy(nds)
        if len(pts) < 3 or not inside(pts) or poly_area(pts) < 2 * PARK_W * PARK_D:
            continue
        # Ось — длинная сторона наименьшего прямоугольника.
        best = None
        for i in range(len(pts)):
            (x1, z1), (x2, z2) = pts[i - 1], pts[i]
            L = math.hypot(x2 - x1, z2 - z1)
            if L < 0.3:
                continue
            ux, uz = (x2 - x1) / L, (z2 - z1) / L
            ss = [x * ux + z * uz for x, z in pts]
            ts = [-x * uz + z * ux for x, z in pts]
            a, b = max(ss) - min(ss), max(ts) - min(ts)
            if best is None or a * b < best[0]:
                best = (a * b, ux, uz, min(ss), max(ss), min(ts), max(ts), a < b)
        _, ux, uz, s0, s1, t0, t1, flip = best
        if flip:  # длинная сторона — поперёк ребра: оси местами
            ux, uz, s0, s1, t0, t1 = -uz, ux, t0, t1, -s1, -s0
        vx, vz = -uz, ux
        at = lambda s, t: (s * ux + t * vx, s * uz + t * vz)  # noqa: E731
        rows, count = [], 0
        n = int((s1 - s0 - 0.6) // PARK_W)
        start = s0 + (s1 - s0 - n * PARK_W) / 2
        # Ряды поперёк: узор — ряд ↑, проезд, ряд ↓ ряд ↑ спиной к нему, проезд…
        t, face = t0 + 0.3, 1
        while t + PARK_D <= t1 - 0.3 and count < PARK_MAX:
            row = [round(t - t0, 2), face]
            for k in range(n):
                sa = start + k * PARK_W
                corners = [at(sa + 0.1, t + 0.1), at(sa + PARK_W - 0.1, t + 0.1), at(sa + PARK_W - 0.1, t + PARK_D - 0.1), at(sa + 0.1, t + PARK_D - 0.1)]
                cx, cz = at(sa + PARK_W / 2, t + PARK_D / 2)
                if not all(point_in(x, z, pts) for x, z in corners) or on_road(cx, cz, 1.4) or any(in_house(x, z) for x, z in corners):
                    continue
                if len(row) > 2 and row[-2] + row[-1] == k:
                    row[-1] += 1
                else:
                    row += [k, 1]
                count += 1
            if len(row) > 2:
                rows.append(row)
            t += PARK_D + (PARK_AISLE if face == 1 else 0)
            face = -face
        if count < 2:
            continue
        total += count
        ox, oz = at(start, t0)
        out.append({"p": [[round(x, 2), round(z, 2)] for x, z in pts], "o": [round(ox, 2), round(oz, 2)],
                    "u": [round(ux, 5), round(uz, 5)], "r": rows})
    print(f"parkings: {len(out)}, мест {total}")
    return out


def construction_cranes(inside, roads, road_nodes, buildings, landmarks):
    """Башенные краны на стройках: у строящегося дома (building=construction, от 300 м²). Голые площадки
    landuse=construction без дома не берём: в OSM они часто остаются после стройки (у Свято-Троицкого собора — уже
    готовая парковка). Кран — снаружи у угла дома (6 м от стены), не на дороге и не внутри другого дома, стрела — на
    дом. Высота — над домом на 12 м (этажность из тегов или 9 этажей), не ниже 30 м.
    Возвращает [x, z, высота, стрела, угол стрелы от +x к +z]."""
    houses = []
    for wid, (nds, tags) in ways.items():
        if len(nds) < 4 or nds[0] != nds[-1] or tags.get("building") != "construction":
            continue
        pts = ring_xy(nds)
        if len(pts) < 3 or not inside(pts) or (a := poly_area(pts)) < 300:
            continue
        houses.append((pts, a, parse_num(tags.get("building:levels")) or 9))
    road_segs = []
    for r in roads:
        for i in range(1, len(r["n"])):
            (ax, az), (bx, bz) = road_nodes[r["n"][i - 1]], road_nodes[r["n"][i]]
            road_segs.append((min(ax, bx), min(az, bz), max(ax, bx), max(az, bz), ax, az, bx, bz, r["w"] / 2))
    bboxes = [(min(x for x, _ in b["p"]), min(z for _, z in b["p"]), max(x for x, _ in b["p"]), max(z for _, z in b["p"]), b["p"])
              for b in buildings]

    def free(x, z):
        for x0, z0, x1, z1, ax, az, bx, bz, hw in road_segs:
            if x0 - hw - 4 < x < x1 + hw + 4 and z0 - hw - 4 < z < z1 + hw + 4:
                dx, dz = bx - ax, bz - az
                t = max(0.0, min(1.0, ((x - ax) * dx + (z - az) * dz) / (dx * dx + dz * dz or 1)))
                if math.hypot(ax + dx * t - x, az + dz * t - z) < hw + 4:
                    return False
        return not any(x0 - 3 < x < x1 + 3 and z0 - 3 < z < z1 + 3 and point_in(x, z, p) for x0, z0, x1, z1, p in bboxes)

    taken = [(l["x"], l["z"]) for l in landmarks if str(l.get("key", "")).startswith("respublika2")]  # там свой кран
    # Краны, отмеченные в OSM (man_made=crane, рисуются с towers), — рядом своего не ставим.
    osm = [project(*nodes[n]) for n, t in node_tags.items() if t.get("man_made") == "crane" and n in nodes]
    out = []
    centroid = lambda pts: (sum(x for x, _ in pts) / len(pts), sum(z for _, z in pts) / len(pts))  # noqa: E731
    for pts, a, lv in sorted(houses, key=lambda h: -h[1]):
        cx, cz = centroid(pts)
        if any(math.hypot(cx - x, cz - z) < CRANE_GAP for x, z in taken) or any(math.hypot(cx - x, cz - z) < 120 for x, z in osm):
            continue
        spot = None
        for vx, vz in pts:
            d = math.hypot(vx - cx, vz - cz) or 1
            x, z = vx + (vx - cx) / d * 6, vz + (vz - cz) / d * 6
            if free(x, z):
                spot = (x, z)
                break
        if not spot:
            continue
        x, z = spot
        h = max(30.0, lv * 3 + 12)
        jib = max(25.0, min(50.0, math.sqrt(a) * 0.9))
        ang = math.atan2(cz - z, cx - x)
        out.append([round(x, 1), round(z, 1), round(h, 1), round(jib, 1), round(ang, 2)])
        taken.append((cx, cz))
    print(f"cranes: {len(out)} (домов на стройке {len(houses)})")
    return out


def transport_stops(inside):
    """Автобусные и троллейбусные остановки: [x, z, навес (1 — есть, 0 — нет, 2 — не размечен)].
    Точки highway=bus_stop / platform у тротуара; повторы ближе 15 м — одна. Трамвайные пока не берём."""
    out = []
    for nid, t in node_tags.items():
        if t.get("train") == "yes" or t.get("highway") != "bus_stop" and (
                t.get("public_transport") != "platform" or t.get("tram") == "yes"):
            continue
        x, z = project(*nodes[nid])
        if not inside([(x, z)]) or any(math.dist((x, z), o[:2]) < 15 for o in out):
            continue
        out.append([round(x, 1), round(z, 1), {"yes": 1, "no": 0}.get(t.get("shelter"), 2)])
    print(f"stops: {len(out)}")
    return out


def billboards(inside):
    """Рекламные щиты из OSM (advertising=billboard, в Ижевске только точки без размеров и сторон): [x, z].
    Стоят в основном у главных улиц; разворот поперёк улицы — в браузере. Пара ближе 12 м — один щит."""
    out = []
    for nid, t in node_tags.items():
        if t.get("advertising") != "billboard":
            continue
        x, z = project(*nodes[nid])
        if not inside([(x, z)]) or any(math.dist((x, z), o) < 12 for o in out):
            continue
        out.append([round(x, 1), round(z, 1)])
    print(f"billboards: {len(out)}")
    return out


# ---------------------------------------------------------------- вывески

# Вывески на фасадах: магазины, банки, аптеки, кафе, конторы из OSM (точки внутри дома или у стены, реже —
# сам контур дома с shop=*). Вид вывески в браузере — по виду k (цвет), известные сети — своим цветом по названию.
SHOP_KIND = {
    "supermarket": "food", "convenience": "food", "greengrocer": "food", "butcher": "food", "bakery": "food",
    "alcohol": "food", "beverages": "food", "dairy": "food", "confectionery": "food", "seafood": "food",
    "pastry": "food", "farm": "food", "frozen_food": "food", "deli": "food", "tea": "food", "coffee": "food",
    "outpost": "post", "car_repair": "auto", "car": "auto", "car_parts": "auto", "tyres": "auto",
    "hairdresser": "beauty", "beauty": "beauty", "cosmetics": "beauty", "perfumery": "beauty", "chemist": "beauty",
    "money_lender": "bank", "pawnbroker": "bank",
}
AMENITY_KIND = {
    "pharmacy": "pharm", "bank": "bank", "bureau_de_change": "bank", "money_transfer": "bank",
    "cafe": "cafe", "fast_food": "cafe", "restaurant": "cafe", "bar": "cafe", "pub": "cafe", "ice_cream": "cafe",
    "food_court": "cafe", "post_office": "post", "clinic": "med", "dentist": "med", "doctors": "med",
    "veterinary": "med", "car_wash": "auto", "driving_school": "office", "library": "office", "cinema": "cafe",
    "theatre": "office", "nightclub": "cafe",
}
# Без названия — что написано на вывеске.
SHOP_GENERIC = {
    "supermarket": "Продукты", "convenience": "Продукты", "greengrocer": "Овощи-фрукты", "butcher": "Мясо",
    "bakery": "Хлеб", "alcohol": "Напитки", "beverages": "Напитки", "outpost": "Пункт выдачи",
    "car_repair": "Автосервис", "car_parts": "Автозапчасти", "tyres": "Шиномонтаж", "hairdresser": "Парикмахерская",
    "beauty": "Салон красоты", "cosmetics": "Косметика", "clothes": "Одежда", "shoes": "Обувь", "florist": "Цветы",
    "hardware": "Хозтовары", "doityourself": "Стройматериалы", "mobile_phone": "Связь", "electronics": "Электроника",
    "furniture": "Мебель", "kiosk": "Киоск", "pet": "Зоотовары", "books": "Книги", "optician": "Оптика",
    "jewelry": "Ювелирный", "tobacco": "Табак", "variety_store": "Всё по одной цене", "pharmacy": "Аптека",
    "bank": "Банк", "cafe": "Кафе", "fast_food": "Кафе", "restaurant": "Ресторан", "bar": "Бар", "pub": "Пивной бар",
    "post_office": "Почта России", "dentist": "Стоматология", "clinic": "Клиника", "doctors": "Медцентр",
    "car_wash": "Автомойка", "veterinary": "Ветклиника", "money_lender": "Займы", "pawnbroker": "Ломбард",
    "ice_cream": "Мороженое", "travel_agency": "Турагентство", "fitness_centre": "Фитнес", "hotel": "Гостиница",
}
SIGN_GAP = 0.5        # м между вывесками на одной стене
SIGN_REACH = 10.0     # м: точка вне дома — к стене не дальше
SIGN_PER_WALL = 8
SIGN_STREET_W = 2.0   # вес расстояния от стены до улицы при выборе стены (к расстоянию от места до стены)
SIGN_YARD = {"service", "living_street"}  # проезды во дворах — не улица для вывесок


def shop_kind(t):
    """Вид вывески и что на ней написано; None — вывески нет (школы, банкоматы, стоянки…)."""
    if t.get("disused:shop") or t.get("shop") in ("vacant", "no"):
        return None
    if "shop" in t:
        k, key = SHOP_KIND.get(t["shop"], "shop"), t["shop"]
    elif t.get("amenity") in AMENITY_KIND:
        k, key = AMENITY_KIND[t["amenity"]], t["amenity"]
    elif "office" in t or "craft" in t:
        k, key = "office", t.get("office") or t.get("craft")
    elif t.get("leisure") == "fitness_centre" or t.get("tourism") in ("hotel", "hostel"):
        k, key = "office", t.get("leisure") or "hotel"
    else:
        return None
    text = (t.get("name") or t.get("brand") or t.get("name:ru") or SHOP_GENERIC.get(key) or "").strip()
    if not text or k == "office" and not (t.get("name") or t.get("brand")):
        return None  # контора без названия — пустая табличка ни к чему
    return k, text[:40]


def shop_pois():
    """Места с вывеской из OSM: [(x, z, вид, текст)] — точки и центры контуров."""
    pois = []
    for nid, t in node_tags.items():
        if (sk := shop_kind(t)):
            pois.append((*project(*nodes[nid]), *sk))
    for nds, t in ways.values():
        if nds[0] == nds[-1] and (sk := shop_kind(t)):
            pts = [project(*nodes[n]) for n in nds[:-1] if n in nodes]
            if len(pts) >= 3:
                pois.append((sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts), *sk))
    return pois


def shop_signs(buildings, roads, road_nodes, pois=None):
    """Вывески: [x, z, угол лица, ширина, дом, вид, текст]. Точка — на стене;
    угол — atan2(nx, nz) наружной нормали. Стена выбирается ближняя к точке, но с поправкой на улицу
    (SIGN_STREET_W × расстояние до улицы перед стеной): внутри большого дома ближней бывает дворовая.
    Улица — проезжая часть без service/living_street: дворовые проезды тянули вывески во двор.
    Вывески одной стены раздвигаются, не влезли — сужаются. pois — без OSM (tools/shop_walls.py)."""
    if pois is None:
        pois = shop_pois()
    # Одно и то же место точкой и контуром — одна вывеска.
    seen, uniq = {}, []
    for p in pois:
        key = (p[3].lower(), int(p[0] // 40), int(p[1] // 40))
        if key not in seen:
            seen[key] = 1
            uniq.append(p)

    cell = 50.0
    bgrid, rgrid = {}, {}
    for bi, b in enumerate(buildings):
        if b.get("mh") or b["s"] == 5:
            continue  # переходы над дорогой, трибуны и навесы
        xs, zs = [p[0] for p in b["p"]], [p[1] for p in b["p"]]
        for i in range(int((min(xs) - SIGN_REACH) // cell), int((max(xs) + SIGN_REACH) // cell) + 1):
            for j in range(int((min(zs) - SIGN_REACH) // cell), int((max(zs) + SIGN_REACH) // cell) + 1):
                bgrid.setdefault((i, j), []).append(bi)
    for r in roads:
        if r["k"] not in DRIVE or r["k"] in SIGN_YARD or r["br"] or r["tu"]:
            continue
        pts = [road_nodes[n] for n in r["n"]]
        for a, b in zip(pts, pts[1:]):
            for i in range(int(min(a[0], b[0]) // cell), int(max(a[0], b[0]) // cell) + 1):
                for j in range(int(min(a[1], b[1]) // cell), int(max(a[1], b[1]) // cell) + 1):
                    rgrid.setdefault((i, j), []).append((a, b))

    def seg_d(x, z, a, b):
        dx, dz = b[0] - a[0], b[1] - a[1]
        L2 = dx * dx + dz * dz or 1e-9
        t = max(0.0, min(1.0, ((x - a[0]) * dx + (z - a[1]) * dz) / L2))
        return math.hypot(x - a[0] - dx * t, z - a[1] - dz * t), t

    def road_d(x, z):
        ci, cj = int(x // cell), int(z // cell)
        best = 100.0
        for i in range(ci - 2, ci + 3):
            for j in range(cj - 2, cj + 3):
                for a, b in rgrid.get((i, j), ()):
                    best = min(best, seg_d(x, z, a, b)[0])
        return best

    walls = {}  # (дом, ребро) → [(t, ширина, вид, текст)]
    road_cache = {}
    for x, z, k, text in uniq:
        cand = bgrid.get((int(x // cell), int(z // cell)), ())
        home = next((bi for bi in cand if point_in(x, z, buildings[bi]["p"])), None)
        best = None
        for bi in ([home] if home is not None else cand):
            p = buildings[bi]["p"]
            ccw = poly_area_signed(p) > 0
            skip = set(buildings[bi].get("x", ()))
            for i in range(len(p)):
                a, b = p[i], p[(i + 1) % len(p)]
                L = math.dist(a, b)
                if L < 2.6 or i in skip:
                    continue
                d, t = seg_d(x, z, a, b)
                if home is None and d > SIGN_REACH:
                    continue
                if (bi, i) not in road_cache:
                    # Наружная нормаль: у обхода против часовой (x — восток, z — юг) — (dz, -dx).
                    nx, nz = ((b[1] - a[1]) / L, -(b[0] - a[0]) / L) if ccw else (-(b[1] - a[1]) / L, (b[0] - a[0]) / L)
                    mx, mz = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
                    # Стена в щель между домами (в 4 м перед ней другой дом) вывеску не получает.
                    fx, fz = mx + nx * 4, mz + nz * 4
                    shut = any(oi != bi and point_in(fx, fz, buildings[oi]["p"])
                               for oi in bgrid.get((int(fx // cell), int(fz // cell)), ()))
                    road_cache[(bi, i)] = None if shut else road_d(mx + nx * 1.5, mz + nz * 1.5)
                if road_cache[(bi, i)] is None:
                    continue
                d += SIGN_STREET_W * road_cache[(bi, i)]
                if best is None or d < best[0]:
                    best = (d, bi, i, t * L)
        if best:
            w = max(2.0, min(7.5, 0.9 + 0.36 * len(text)))
            walls.setdefault(best[1:3], []).append((best[3], w, k, text))

    out = []
    for (bi, i), signs in walls.items():
        b = buildings[bi]
        p = b["p"]
        a, c = p[i], p[(i + 1) % len(p)]
        L = math.dist(a, c)
        ccw = poly_area_signed(p) > 0
        nx, nz = ((c[1] - a[1]) / L, -(c[0] - a[0]) / L) if ccw else (-(c[1] - a[1]) / L, (c[0] - a[0]) / L)
        span = L - 1.0
        signs = sorted(signs, key=lambda s: s[0])[:SIGN_PER_WALL]
        while signs:
            need = sum(s[1] for s in signs) + SIGN_GAP * (len(signs) - 1)
            f = min(1.0, (span - SIGN_GAP * (len(signs) - 1)) / sum(s[1] for s in signs)) if need > span else 1.0
            if f * min(s[1] for s in signs) >= 1.6:
                break
            signs.remove(max(signs, key=lambda s: s[1]))  # самую длинную — долой, остальным места больше
        # Раздвинуть по стене: слева направо не налезая, затем вернуть за правый край.
        ws = [s[1] * f for s in signs] if signs else []
        cs, right = [], 0.5
        for (t, _, _, _), w in zip(signs, ws):
            cs.append(max(t, right + w / 2))
            right = cs[-1] + w / 2 + SIGN_GAP
        limit = L - 0.5
        for j in range(len(cs) - 1, -1, -1):
            cs[j] = min(cs[j], limit - ws[j] / 2)
            limit = cs[j] - ws[j] / 2 - SIGN_GAP
        for (_, _, k, text), w, cc in zip(signs, ws, cs):
            x = a[0] + (c[0] - a[0]) * cc / L
            z = a[1] + (c[1] - a[1]) * cc / L
            # Дом — индекс в city.buildings: высоту вывески браузер ставит по этажам его фасада.
            out.append([round(x, 2), round(z, 2), round(math.atan2(nx, nz), 3), round(w, 2), bi, k, text])
    print(f"shop signs: {len(out)} of {len(uniq)} places")
    return out


# ---------------------------------------------------------------- заборы

# Вид забора в браузере: bars — металлическая решётка, mesh — сетка-рабица, wood — доски,
# prof — профлист, panel — бетонные плиты, brick — кирпичная стена, hedge — живая изгородь,
# jersey — бетонные блоки у дороги.
FENCE_TYPE = {
    "metal": "bars", "bars": "bars", "railing": "bars", "railings": "bars", "metal_bars": "bars", "steel": "bars",
    "chain_link": "mesh", "wire": "mesh", "wire_mesh": "mesh", "mesh": "mesh", "chain": "mesh", "barbed_wire": "mesh",
    "wood": "wood", "split_rail": "wood", "pickets": "wood", "palisade": "wood", "wooden": "wood",
    "corrugated_metal": "prof", "metal_sheet": "prof",
    "concrete": "panel", "wall": "panel", "brick": "brick", "stone": "brick",
}
FENCE_H = {"bars": 1.6, "mesh": 1.8, "wood": 1.8, "prof": 2.0, "panel": 2.4, "brick": 2.0, "hedge": 1.3, "jersey": 0.8, "stucco": 1.3}
GATE_W = {"gate": 4.0, "lift_gate": 4.0, "swing_gate": 4.0, "sliding_gate": 5.0, "sally_port": 4.0,
          "wicket_gate": 1.2, "kissing_gate": 1.2, "entrance": 1.5, "turnstile": 1.0, "full-height_turnstile": 1.0}


def fence_kind(tags, ctx):
    """ctx — 'industrial' (промзона, гаражи), 'village' (частный сектор) или None."""
    b = tags["barrier"]
    if b == "hedge":
        return "hedge"
    if b == "jersey_barrier":
        return "jersey"
    k = FENCE_TYPE.get(tags.get("fence_type")) or FENCE_TYPE.get(tags.get("material"))
    if k:
        return k
    # Забор, нарисованный по контуру участка, сам говорит, что за ним.
    if tags.get("landuse") in ("industrial", "garages", "railway", "construction") or "man_made" in tags:
        ctx = "industrial"
    elif tags.get("landuse") in ("allotments", "farmyard") or tags.get("place"):
        ctx = "village"
    elif "amenity" in tags or "leisure" in tags:
        ctx = None
    if b == "wall":
        return "panel" if ctx == "industrial" else "brick"
    return {"industrial": "panel", "village": None}.get(ctx, "bars")


# Заборы, которые в OSM размечены не так, как выглядят: way → высота и виды по участкам [(с вершины, вид)]; сплошные,
# без проёмов. 231428834 — стена водосброса заводской плотины у проезда Дерябина: профлист ~3,2 м, сторона вдоль
# проезда (вершины 7–10) расписана удмуртскими звёздами и «IZHEVSK», остальные — серый профлист (по фото, отзыв).
# hug — вершины ближе HUG м к краю дороги ставятся вплотную к нему: стена стоит на разделителе между двумя мостами
# проезда, а в OSM — в 1–6 м от края, и машина падала в щель над оврагом водосброса.
FENCE_OVERRIDE = {231428834: {"h": 3.2, "kinds": [(0, "udmg"), (7, "udm")], "hug": True}}
HUG, HUG_GAP = 8.0, 0.3


def override_fence(wid, pts, roads=None, road_nodes=None):
    """Куски забора по FENCE_OVERRIDE: путь целиком, на каждом участке — свой вид."""
    o = FENCE_OVERRIDE[wid]
    if o.get("hug") and roads:
        xs, zs = [x for x, _ in pts], [z for _, z in pts]
        segs = []
        for r in roads:
            for i in range(1, len(r["n"])):
                (ax, az), (bx, bz) = road_nodes[r["n"][i - 1]], road_nodes[r["n"][i]]
                if min(ax, bx) < max(xs) + 20 and max(ax, bx) > min(xs) - 20 and min(az, bz) < max(zs) + 20 and max(az, bz) > min(zs) - 20:
                    segs.append((ax, az, bx, bz, r["w"] / 2))
        moved = []
        for x, z in pts:
            best = None
            for ax, az, bx, bz, hw in segs:
                dx, dz = bx - ax, bz - az
                t = max(0.0, min(1.0, ((x - ax) * dx + (z - az) * dz) / (dx * dx + dz * dz or 1)))
                px, pz = ax + dx * t, az + dz * t
                d = math.hypot(x - px, z - pz)
                if d - hw < HUG and (best is None or d - hw < best[0]):
                    best = (d - hw, px, pz, d, hw)
            if best:
                _, px, pz, d, hw = best
                k = (hw + HUG_GAP) / (d or 1)
                x, z = px + (x - px) * k, pz + (z - pz) * k
            moved.append((x, z))
        pts = moved
    starts = o["kinds"] + [(len(pts) - 1, None)]
    out = []
    for (i0, kind), (i1, _) in zip(starts, starts[1:]):
        p = [[round(x, 2), round(z, 2)] for x, z in pts[i0:i1 + 1]]
        if len(p) >= 2:
            out.append({"k": kind, "h": o["h"], "p": p})
    return out


def fences(inside, roads, road_nodes, areas, buildings, footbridges):
    """Заборы, стены, изгороди: [{"k": вид, "h": высота, "p": точки}], уже с проёмами — ворота и
    калитки (точки barrier=gate… на линии), тропинки через забор, дороги поперёк и сам забор на полотне.
    Перила пешеходных мостов (в OSM — заборы по краю настила без bridge=*) и заборы с layer ≥ 1 не
    берём: на земле они встали бы поперёк улицы и путей под мостом."""
    # Индекс осей дорог (кроме мостов и тоннелей: под мостом забор остаётся).
    CELL = 50
    rgrid = {}
    for r in roads:
        if r["br"] or r["tu"]:
            continue
        for i in range(1, len(r["n"])):
            (ax, az), (bx, bz) = road_nodes[r["n"][i - 1]], road_nodes[r["n"][i]]
            s = (ax, az, bx, bz, r["w"])
            for gi in range(int(min(ax, bx) // CELL) - 1, int(max(ax, bx) // CELL) + 2):
                for gj in range(int(min(az, bz) // CELL) - 1, int(max(az, bz) // CELL) + 2):
                    rgrid.setdefault((gi, gj), []).append(s)
    near = lambda x, z: rgrid.get((int(x // CELL), int(z // CELL)), ())

    path_nodes = set()
    for nds, tags in ways.values():
        if tags.get("highway") in PATHS:
            path_nodes.update(nds)

    # Окружение: промзона (точка в участке industrial) или частный сектор (рядом частные дома).
    AC = 200
    agrid = {}
    for a in areas:
        if a["k"] != "industrial":
            continue
        xs, zs = [p[0] for p in a["p"]], [p[1] for p in a["p"]]
        for gi in range(int(min(xs) // AC), int(max(xs) // AC) + 1):
            for gj in range(int(min(zs) // AC), int(max(zs) // AC) + 1):
                agrid.setdefault((gi, gj), []).append((min(xs), min(zs), max(xs), max(zs), a["p"]))
    BC = 40
    bgrid = {}
    for b in buildings:
        cx = sum(p[0] for p in b["p"]) / len(b["p"])
        cz = sum(p[1] for p in b["p"]) / len(b["p"])
        bgrid.setdefault((int(cx // BC), int(cz // BC)), []).append(b.get("r") == 1)

    def context(x, z):
        for x0, z0, x1, z1, p in agrid.get((int(x // AC), int(z // AC)), ()):
            if x0 <= x <= x1 and z0 <= z <= z1 and point_in(x, z, p):
                return "industrial"
        houses = [v for i in (-1, 0, 1) for j in (-1, 0, 1) for v in bgrid.get((int(x // BC) + i, int(z // BC) + j), ())]
        return "village" if sum(houses) >= 3 and sum(houses) * 2 >= len(houses) else None

    def seg_dist(x, z, a, b):
        ex, ez = b[0] - a[0], b[1] - a[1]
        q = min(1, max(0, ((x - a[0]) * ex + (z - a[1]) * ez) / (ex * ex + ez * ez or 1)))
        return math.hypot(x - a[0] - ex * q, z - a[1] - ez * q)

    def on_bridge(x, z):
        for fb in footbridges:
            p = fb["p"]
            if fb["a"] and point_in(x, z, p):
                return True
            edges = zip(p, p[1:] + p[:1]) if fb["a"] else zip(p, p[1:])
            if any(seg_dist(x, z, a, b) < (1.5 if fb["a"] else fb["w"] / 2 + 1.5) for a, b in edges):
                return True
        return False

    out, total = [], 0.0
    for wid, (nds, tags) in ways.items():
        if tags.get("barrier") not in ("fence", "wall", "hedge", "jersey_barrier", "city_wall"):
            continue
        if tags.get("bridge") not in (None, "no") or tags.get("tunnel") not in (None, "no"):
            continue
        if (parse_num(tags.get("layer")) or 0) >= 1:
            continue
        nds = [n for n in nds if n in nodes]
        if len(nds) < 2:
            continue
        pts = [project(*nodes[n]) for n in nds]
        if not inside(pts):
            continue
        acc = [0.0]
        for i in range(1, len(pts)):
            acc.append(acc[-1] + math.dist(pts[i - 1], pts[i]))
        L = acc[-1]
        if L < 1:
            continue
        if wid in FENCE_OVERRIDE:
            out += override_fence(wid, pts, roads, road_nodes)
            total += L
            continue
        gaps = []
        for i, n in enumerate(nds):
            t = node_tags.get(n, {})
            w = GATE_W.get(t.get("barrier"))
            if w:
                w = min(max(parse_num(t.get("width")) or w, 0.8), 12)
            elif n in path_nodes:
                w = 1.6
            if w:
                gaps.append((acc[i] - w / 2, acc[i] + w / 2))
        for i in range(1, len(pts)):
            (ax, az), (bx, bz) = pts[i - 1], pts[i]
            seg = acc[i] - acc[i - 1]
            if seg < 1e-6:
                continue
            ux, uz = (bx - ax) / seg, (bz - az) / seg
            cands = {s for k in range(int(seg // CELL) + 2)
                     for s in near(ax + ux * min(k * CELL, seg), az + uz * min(k * CELL, seg))}
            # Дорога поперёк: проём на ширину полотна с запасом, по косой — шире.
            for cx, cz, dx, dz, rw in cands:
                ex, ez = dx - cx, dz - cz
                den = ux * ez - uz * ex
                if abs(den) < 1e-9:
                    continue
                t = ((cx - ax) * ez - (cz - az) * ex) / den
                el = math.hypot(ex, ez)
                v = ((cx - ax) * uz - (cz - az) * ux) / den
                if 0 <= t <= seg and 0 <= v <= 1:
                    half = (rw / 2 + 0.8) / max(abs(den) / el, 0.35)
                    gaps.append((acc[i - 1] + t - half, acc[i - 1] + t + half))
            # Забор на самом полотне (широкая дорога, конец забора у бордюра) — убрать.
            s = 0.0
            while s <= seg:
                x, z = ax + ux * s, az + uz * s
                for cx, cz, dx, dz, rw in cands:
                    ex, ez = dx - cx, dz - cz
                    l2 = ex * ex + ez * ez or 1
                    q = min(1, max(0, ((x - cx) * ex + (z - cz) * ez) / l2))
                    if math.hypot(x - cx - ex * q, z - cz - ez * q) < rw / 2 + 0.2:
                        gaps.append((acc[i - 1] + s - 0.5, acc[i - 1] + s + 0.5))
                        break
                s += 1.0
        # Сплошные куски между проёмами.
        gaps.sort()
        solid, cur = [], 0.0
        for g0, g1 in gaps:
            if g0 > cur:
                solid.append((cur, g0))
            cur = max(cur, g1)
        if cur < L:
            solid.append((cur, L))
        mx, mz = pts[len(pts) // 2]
        kind = fence_kind(tags, context(mx, mz))
        if kind is None:  # частный сектор: доски или профлист, по забору
            kind = "wood" if wid % 3 else "prof"
        h = parse_num(tags.get("height"))
        h = round(min(max(h, 0.5), 4.0), 1) if h else FENCE_H[kind]

        def at(s):
            i = min(max(1, next((k for k in range(1, len(acc)) if acc[k] >= s), len(acc) - 1)), len(acc) - 1)
            f = (s - acc[i - 1]) / ((acc[i] - acc[i - 1]) or 1)
            return [round(pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * f, 2), round(pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * f, 2)]

        for s0, s1 in solid:
            if s1 - s0 < 1:
                continue
            p = [at(s0)] + [[round(x, 2), round(z, 2)] for (x, z), a in zip(pts, acc) if s0 < a < s1] + [at(s1)]
            if on_bridge(*at((s0 + s1) / 2)):
                continue
            out.append({"k": kind, "h": h, "p": p})
            total += s1 - s0
    print(f"fences: {len(out)} pieces, {total / 1000:.0f} km")
    return out


# ---------------------------------------------------------------- заправки-точки

def add_point_fuel_stations(fuel, areas, buildings, roads, road_nodes, inside):
    """АЗС, отмеченные в OSM только точкой: площадка 34×24 м вдоль ближайшей дороги
    и навес над колонками, если на месте нет домов."""
    n = 0
    for nid, tags in node_tags.items():
        if tags.get("amenity") != "fuel":
            continue
        x, z = project(*nodes[nid])
        if not inside([(x, z)]) or any(point_in(x, z, st["p"]) for st in fuel):
            continue
        best = None
        for r in roads:
            if r["k"] not in DRIVE:
                continue
            for i in range(1, len(r["n"])):
                a, b = road_nodes[r["n"][i - 1]], road_nodes[r["n"][i]]
                if abs(a[0] - x) > 200 and abs(b[0] - x) > 200:
                    continue
                dx, dz = b[0] - a[0], b[1] - a[1]
                l2 = dx * dx + dz * dz or 1
                t = max(0, min(1, ((x - a[0]) * dx + (z - a[1]) * dz) / l2))
                d = math.hypot(x - a[0] - dx * t, z - a[1] - dz * t)
                if best is None or d < best[0]:
                    best = (d, dx, dz)
        if not best or best[0] > 120:
            continue
        L = math.hypot(best[1], best[2])
        ux, uz = best[1] / L, best[2] / L

        def rect(cx, cz, hl, hw):
            return [(round(cx + ux * a - uz * b, 2), round(cz + uz * a + ux * b, 2)) for a, b in ((-hl, -hw), (hl, -hw), (hl, hw), (-hl, hw))]

        # Рядом здание без этажности и назначения — это навес/магазин АЗС (часто так и размечено):
        # площадка вокруг него, а само здание станет низким навесом (ниже, «Здания на АЗС»).
        near = [b for b in buildings if b["_auto_h"] and b["_btag"] in ("yes", "roof", "service", "retail") and b["_area"] < 1500
                and (point_in(x, z, b["p"]) or min(math.dist((x, z), p) for p in b["p"]) < 25)]
        if near:
            xs = [p[0] for b in near for p in b["p"]]
            zs = [p[1] for b in near for p in b["p"]]
            m = 10
            site = [(min(xs) - m, min(zs) - m), (max(xs) + m, min(zs) - m), (max(xs) + m, max(zs) + m), (min(xs) - m, max(zs) + m)]
        else:
            site = rect(x, z, 17, 12)
            # На месте другие дома (точка в OSM неточная) — площадку не ставим.
            if any(point_in(*b["p"][0], site) or point_in(x, z, b["p"]) for b in buildings
                   if abs(b["p"][0][0] - x) < 60 and abs(b["p"][0][1] - z) < 60):
                continue
            buildings.append({"p": rect(x, z, 9, 5), "h": 5.3, "mh": 4.5, "s": 5, "_raised": True, "_auto_h": False,
                              "_btag": "roof", "_levels": None, "_area": 180.0, "_fuel": True})
        areas.append({"k": "paved", "p": site})
        fuel.append({"name": tags.get("brand") or osm_name(tags) or "АЗС", "p": site})
        n += 1
    print(f"point fuel stations: {n}")


# ---------------------------------------------------------------- мосты

WATERWAY_W = {"river": 12, "canal": 6, "stream": 3, "ditch": 1.5, "drain": 1.5}


def seg_cross(a, b, c, d):
    """Точка пересечения отрезков ab и cd или None."""
    r = (b[0] - a[0], b[1] - a[1])
    q = (d[0] - c[0], d[1] - c[1])
    den = r[0] * q[1] - r[1] * q[0]
    if abs(den) < 1e-9:
        return None
    t = ((c[0] - a[0]) * q[1] - (c[1] - a[1]) * q[0]) / den
    u = ((c[0] - a[0]) * r[1] - (c[1] - a[1]) * r[0]) / den
    if 0 <= t <= 1 and 0 <= u <= 1:
        return (a[0] + r[0] * t, a[1] + r[1] * t)
    return None


def classify_bridges(roads, road_nodes, waterways, rails):
    """Что пересекает автомобильный мост: водоток (в браузере — овраг под мостом) или дорогу/рельсы
    (нижняя дорога уходит в выемку). cx: [[x, z, "w"|"o"]]."""
    cell = 100.0
    grid = {}

    def put(kind, ref, pts):
        for i in range(1, len(pts)):
            a, b = pts[i - 1], pts[i]
            for gx in range(int(min(a[0], b[0]) // cell), int(max(a[0], b[0]) // cell) + 1):
                for gz in range(int(min(a[1], b[1]) // cell), int(max(a[1], b[1]) // cell) + 1):
                    grid.setdefault((gx, gz), []).append((kind, ref, a, b))

    for w in waterways:
        put("w", w, w["p"])
    for r in rails:
        put("o", r, r["p"])
    for r in roads:
        if not r["br"] and not r["tu"] and r["k"] in DRIVE:
            put("o", r, [road_nodes[n] for n in r["n"]])
    nb = 0
    for r in roads:
        if not r["br"] or r["tu"]:
            continue
        pts = [road_nodes[n] for n in r["n"]]
        own = set(r["n"])
        found = []
        for i in range(1, len(pts)):
            a, b = pts[i - 1], pts[i]
            seen = set()
            for gx in range(int(min(a[0], b[0]) // cell), int(max(a[0], b[0]) // cell) + 1):
                for gz in range(int(min(a[1], b[1]) // cell), int(max(a[1], b[1]) // cell) + 1):
                    for kind, ref, c, d in grid.get((gx, gz), ()):
                        if ref is r or (id(ref), c, d) in seen:
                            continue
                        seen.add((id(ref), c, d))
                        # Примыкание к концам моста — не пересечение.
                        if kind == "o" and isinstance(ref, dict) and "n" in ref and set(ref["n"]) & own:
                            continue
                        p = seg_cross(a, b, c, d)
                        if p and min(math.dist(p, pts[0]), math.dist(p, pts[-1])) > 4:
                            found.append([round(p[0], 1), round(p[1], 1), kind])
        if found:
            r["cx"] = found
            nb += 1
    print(f"bridges over something: {nb} of {sum(1 for r in roads if r['br'])}")


# ---------------------------------------------------------------- частный сектор

# ---------------------------------------------------------------- ГИС ЖКХ

GIS = os.path.join(RAW, "gis_izhevsk.json")  # выжимка tools/gis_extract.py; нет файла — без неё
GIS_K = 0.76  # общая площадь дома / (площадь контура × этажи), подобрано по домам с этажностью в OSM
STREET_TYPES = re.compile(r"\b(ул|улица|пер|переулок|пр-кт|проспект|пр-д|проезд|пл|площадь|тракт|б-р|бульвар|ш|шоссе|им|имени|"
                          r"мкр|микрорайон|наб|набережная|тер|кв-л|квартал|туп|тупик|аллея|линия)\b\.?")


def addr_key(street, num):
    """Адрес для сравнения OSM с ГИС: улица без типа (слова по алфавиту), номер без «д.», корпус — «к»."""
    st = re.sub(r"[^\w]+", " ", STREET_TYPES.sub(" ", street.lower().replace("ё", "е")))
    n = re.sub(r"^д\.?", "", num.lower().replace(" ", ""))
    n = n.replace("корп.", "к").replace("корпус", "к").replace("стр.", "с").replace(",", "")
    return " ".join(sorted(st.split())), n


def gis_levels(est):
    """Этажность из площади: до 6 — как есть (±1 этаж), выше — разброс ±15%, тянем к типовым 9 и 10."""
    if est < 6.5:
        return max(1, round(est))
    if est < 10.5:
        return 9
    if est < 11.5:
        return 10
    return min(30, round(est))


IZHEVSK_REL = 954515  # граница городского округа: в тайлах по рамке карты она неполная — докачивается целиком


def izhevsk_rings():
    """Контуры городского округа Ижевск (локальные метры). Адреса ГИС — только ижевские, а в сёлах внутри
    карты свои «Ленина, 17»: без границы они получали этажность ижевских многоэтажек."""
    root = ET.fromstring(fetch(f"https://api.openstreetmap.org/api/0.6/relation/{IZHEVSK_REL}/full", f"rel_{IZHEVSK_REL}.xml"))
    nd = {int(e.get("id")): (float(e.get("lat")), float(e.get("lon"))) for e in root.iter("node")}
    wy = {int(e.get("id")): [int(n.get("ref")) for n in e.findall("nd")] for e in root.iter("way")}
    rel = next(e for e in root.iter("relation") if int(e.get("id")) == IZHEVSK_REL)
    outer = [wy[int(m.get("ref"))] for m in rel.findall("member")
             if m.get("type") == "way" and m.get("role") in ("outer", "") and int(m.get("ref")) in wy]
    return [[project(*nd[n]) for n in r] for r in stitch(outer)]


def apply_gis(buildings):
    """Сведения ГИС ЖКХ по адресу: многоквартирный дом без этажности в OSM получает этажность по площади
    (площадь контура — сумма всех зданий с этим адресом: корпуса одного дома); частный дом из ГИС —
    признак для mark_village_houses. Серия фасада пересчитывается под новую высоту."""
    if not os.path.exists(GIS):
        print("gis: нет data/raw/gis_izhevsk.json — без ГИС ЖКХ")
        return
    gis = {}
    for h in json.load(open(GIS, encoding="utf-8")):
        k = addr_key(h["s"], h["n"])
        if k not in gis or h["t"] == "mkd":
            gis[k] = h
    city, cells = izhevsk_rings(), {}

    def in_city(x, z):  # с точностью до клетки 50 м: граница по полям и лесу, дома на ней редки
        c = (int(x // 50), int(z // 50))
        if c not in cells:
            cells[c] = any(point_in(c[0] * 50 + 25, c[1] * 50 + 25, r) for r in city)
        return cells[c]

    by_addr = {}
    for b in buildings:
        t = b.get("_tags", {})
        # Храмы, промзона, навесы — не жильё, даже если адрес совпал (храм при частном доме и т. п.).
        if "addr:street" in t and "addr:housenumber" in t and not b.get("lm") and not b.get("pw") and b["s"] not in (3, 4, 5):
            h = gis.get(addr_key(t["addr:street"], t["addr:housenumber"]))
            if h and t.get("addr:city", "Ижевск") == "Ижевск" and in_city(*b["p"][0]):
                by_addr.setdefault(id(h), (h, []))[1].append(b)
    lv_set = houses = 0
    for h, bs in by_addr.values():
        if h.get("st"):  # аварийный или ветхий — в браузере облезлый фасад, тёмные и заколоченные окна
            for b in bs:
                b["ru"] = 1
        if h["t"] != "mkd":
            for b in bs:
                b["_gis"] = "house"
            houses += len(bs)
            continue
        foot = sum(b["_area"] for b in bs)
        for b in bs:
            b["_gis"] = "mkd"
            restyle = lambda: building_style({**b["_tags"], "building": "apartments"}, b["_id"], b["h"], b["p"])
            if not b["_auto_h"] or h["a"] <= 0 or foot <= 30 or b.get("mh"):
                b["s"] = restyle()  # жилой по ГИС, даже если в OSM просто building=yes
                continue
            est = h["a"] / (foot * GIS_K)
            # Маленький контур и много этажей — адрес висит на пристройке (тамбур, подстанция), а сам
            # дом нарисован без адреса: площадь дома делится не на тот контур.
            if est > 5.5 and foot < 250:
                b["s"] = restyle()
                continue
            lv = gis_levels(est)
            b["h"] = round(lv * 3.1 + 1.0, 1)
            b["_levels"] = lv
            b["_auto_h"] = False
            b["s"] = restyle()
            lv_set += 1
    print(f"gis: matched {sum(len(bs) for _, bs in by_addr.values())} buildings, levels {lv_set}, private {houses}")


HOUSE_TAGS = {"house", "detached", "semidetached_house", "bungalow", "cabin", "farm", "terrace"}
SMALL = 220        # м²: «маленький дом»
NEIGHBORS = 8      # столько маленьких домов в радиусе — это посёлок/частный сектор
NEIGHBOR_R = 80


def obb_size(pts):
    """Ширина и длина прямоугольника наименьшей площади вокруг контура."""
    best = None
    for i in range(len(pts)):
        (x1, z1), (x2, z2) = pts[i - 1], pts[i]
        L = math.hypot(x2 - x1, z2 - z1)
        if L < 0.3:
            continue
        ux, uz = (x2 - x1) / L, (z2 - z1) / L
        ss = [x * ux + z * uz for x, z in pts]
        ts = [-x * uz + z * ux for x, z in pts]
        a, b = max(ss) - min(ss), max(ts) - min(ts)
        if best is None or a * b < best[0] * best[1]:
            best = (a, b)
    if not best:
        return 0.0, 0.0
    return min(best), max(best)


def mark_village_houses(buildings):
    """Частный дом — один этаж и двускатная крыша (r=1). Либо помечен как house/detached,
    либо небольшой дом без этажности среди множества таких же (посёлки, частный сектор)."""
    small = [b for b in buildings if b["_area"] < SMALL and not b.get("lm")]
    cell = NEIGHBOR_R
    grid = {}
    for b in small:
        b["_c"] = (sum(p[0] for p in b["p"]) / len(b["p"]), sum(p[1] for p in b["p"]) / len(b["p"]))
        grid.setdefault((int(b["_c"][0] // cell), int(b["_c"][1] // cell)), []).append(b)
    n = 0
    for b in small:
        if b.get("_fuel") or b["_btag"] in ("garage", "garages", "shed", "roof", "kiosk", "service", "industrial", "retail", "commercial"):
            continue
        if b.get("_gis") == "mkd":
            continue
        explicit = b["_btag"] in HOUSE_TAGS or b.get("_gis") == "house"
        # Форма дома: не гаражный бокс (крошечный) и не ряд гаражей/сараев (длинный и узкий).
        w, L = obb_size(b["p"])
        if not explicit and (b["_area"] < 35 or w < 5 or L > 2.6 * w):
            continue
        if not explicit:
            if not b["_auto_h"] or b["_btag"] not in ("yes", "residential", None):
                continue
            cx, cz = b["_c"]
            near = 0
            for i in range(int(cx // cell) - 1, int(cx // cell) + 2):
                for j in range(int(cz // cell) - 1, int(cz // cell) + 2):
                    near += sum(1 for q in grid.get((i, j), ()) if math.dist(q["_c"], b["_c"]) < NEIGHBOR_R)
            if near - 1 < NEIGHBORS:
                continue
        lv = b["_levels"] or 1
        b["h"] = round(lv * 2.9 + 0.3, 1)  # высота стен до карниза; крышу добавит браузер
        b["r"] = 1
        b["s"] = 6
        n += 1
    print(f"village houses: {n}")


GIBDD_CAMS = os.path.join(ROOT, "data", "gibdd_cams.json")


def gibdd_cams(inside):
    """Камеры из перечня Госавтоинспекции (data/gibdd_cams.json, собирает tools/gibdd_cams.py), которые ловят
    скорость или проезд перекрёстка (на красный): [x, z, 0, 1 — на перекрёсток / 0, 0 — без скорости]; пятого
    числа нет — ловит скорость. Предел берётся по улице (cameras.js). Комплексы только на парковку, переезд — не берём."""
    with open(GIBDD_CAMS, encoding="utf-8") as f:
        rows = json.load(f)["cams"]
    out = []
    for c in rows:
        x, z = project(c["lat"], c["lon"])
        speed, cross = "Скорость" in c["kinds"], "Перекресток" in c["kinds"]
        if (speed or cross) and inside(x, z):
            out.append([x, z, 0, int(cross)] + ([] if speed else [0]))
    return out


# ---------------------------------------------------------------- мелочи у дорог и высокие ориентиры

UNPAVED = {"unpaved", "ground", "gravel", "dirt", "compacted", "sand", "grass", "fine_gravel", "pebblestone",
           "clay", "mud", "earth", "grass/trees", "concrete:plates"}  # плиты — тоже не асфальт: тряско
TREE_ROW_STEP = 7  # м между деревьями ряда
# Полосы деревьев, которых нет в OSM, но они видны на снимке и делают место узнаваемым:
# (здание way, сторона фасада, от и до — м от фасада, шаг сетки, узел-проход, полуширина прохода).
# Куски заборов из OSM перед фасадом здания — другого вида: (здание way, сторона фасада, узел-проход,
# полуширина прохода — или None для всего фасада, до скольких м от фасада, вид). У завода весь забор
# перед фасадом и стенки проезда к колоннаде — белые оштукатуренные.
FENCE_WALLS = [
    (90895162, "north", None, None, 40, "stucco"),
]
TREE_BELTS = [
    (90895162, "north", 7, 20, 6.5, 5294741728, 7),  # сквер перед главным корпусом завода, проход к башне; ближе 6 м к достопримечательности деревья не ставятся
]
BUMP_KIND = {"bump": 0, "hump": 1, "cushion": 1, "table": 2}


def facade_edge(wid, side):
    """Самое длинное ребро здания way, обращённое наружу на сторону света side: (L, ax, az, ex, ez, ox, oz)."""
    pts = ring_xy(ways[wid][0])
    cx = sum(p[0] for p in pts) / len(pts)
    cz = sum(p[1] for p in pts) / len(pts)
    want = {"north": (0, -1), "south": (0, 1), "west": (-1, 0), "east": (1, 0)}[side]
    best = None
    for (ax, az), (bx, bz) in zip(pts, pts[1:] + pts[:1]):
        L = math.hypot(bx - ax, bz - az)
        if L < 1e-6:
            continue
        ex, ez = (bx - ax) / L, (bz - az) / L
        ox, oz = ez, -ex
        if ox * ((ax + bx) / 2 - cx) + oz * ((az + bz) / 2 - cz) < 0:
            ox, oz = -ox, -oz  # нормаль — наружу
        if ox * want[0] + oz * want[1] > 0.7 and (not best or L > best[0]):
            best = (L, ax, az, ex, ez, ox, oz)
    return best


def fence_walls(fence_list):
    """Куски заборов перед фасадом из FENCE_WALLS — другим видом (забор режется по границе зоны)."""
    out = []
    zones = []
    for wid, side, gap_node, gap, depth, kind in FENCE_WALLS:
        e = facade_edge(wid, side) if wid in ways else None
        if not e or (gap_node is not None and gap_node not in nodes):
            continue
        L, ax, az, ex, ez, ox, oz = e
        if gap_node is None:
            t0, t1 = 0, L  # весь фасад
        else:
            gx, gz = project(*nodes[gap_node])
            tg = (gx - ax) * ex + (gz - az) * ez
            t0, t1 = tg - gap, tg + gap
        zones.append((ax, az, ex, ez, ox, oz, t0, t1, depth, kind))

    def zone_of(x, z):
        for ax, az, ex, ez, ox, oz, t0, t1, depth, kind in zones:
            t = (x - ax) * ex + (z - az) * ez
            d = (x - ax) * ox + (z - az) * oz
            if t0 < t < t1 and -1 < d < depth:
                return kind
        return None

    changed = 0
    for f in fence_list:
        p = f["p"]
        if zones and any(zone_of(x, z) for x, z in along(p, 4)):
            # Дробим по 4 м, чтобы граница вида совпала с краем зоны, а не с вершиной длинного отрезка.
            q = [p[0]]
            for a, b in zip(p, p[1:]):
                n = max(1, math.ceil(math.hypot(b[0] - a[0], b[1] - a[1]) / 4))
                q += [[round(a[0] + (b[0] - a[0]) * k / n, 2), round(a[1] + (b[1] - a[1]) * k / n, 2)] for k in range(1, n + 1)]
            p = q
        kinds = [zone_of((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in zip(p, p[1:])]
        runs, start = [], 0
        for i in range(1, len(kinds) + 1):
            if i == len(kinds) or kinds[i] != kinds[start]:
                runs.append((kinds[start], p[start:i + 1]))
                start = i
        for k, p in runs:
            if len(p) < 2:
                continue
            if k:
                out.append({"k": k, "h": FENCE_H[k], "p": p})
                changed += 1
            else:
                out.append({**f, "p": p})
    if changed:
        print(f"fence walls: {changed} pieces")
    return out


def tree_belts(trees, roads, road_nodes, buildings):
    """Сетка деревьев перед фасадом здания из TREE_BELTS (с небольшим разбросом), кроме прохода, дорог и домов."""
    for wid, side, d0, d1, step, gap_node, gap in TREE_BELTS:
        if wid not in ways or gap_node not in nodes:
            continue
        best = facade_edge(wid, side)
        if not best:
            continue
        L, ax, az, ex, ez, ox, oz = best
        gx, gz = project(*nodes[gap_node])
        tg = (gx - ax) * ex + (gz - az) * ez
        segs = []
        for r in roads:
            q = [road_nodes[n] for n in r["n"]]
            for (px, pz), (qx, qz) in zip(q, q[1:]):
                if min(px, qx) < max(ax, ax + ex * L) + d1 + 20 and max(px, qx) > min(ax, ax + ex * L) - d1 - 20 \
                        and min(pz, qz) < max(az, az + ez * L) + d1 + 20 and max(pz, qz) > min(az, az + ez * L) - d1 - 20:
                    segs.append((px, pz, qx, qz, r["w"] / 2 + 2))
        near = [b["p"] for b in buildings if abs(b["p"][0][0] - ax - ex * L / 2) < L / 2 + d1 + 60
                and abs(b["p"][0][1] - az - ez * L / 2) < L / 2 + d1 + 60]
        added = 0
        for i in range(int(L // step) + 1):
            for j in range(int((d1 - d0) // step) + 1):
                h = ((i * 73856093) ^ (j * 19349663) ^ wid) & 0xFFFF
                t = i * step + step / 2 + ((h & 0xFF) / 255 - 0.5) * step * 0.5
                d = d0 + j * step + ((h >> 8) / 255 - 0.5) * step * 0.5
                if t < 1 or t > L - 1 or abs(t - tg) < gap:
                    continue
                x, z = ax + ex * t + ox * d, az + ez * t + oz * d
                if any(seg_dist(x, z, *sg[:4]) < sg[4] for sg in segs) or any(point_in(x, z, p) for p in near):
                    continue
                trees.append([round(x, 2), round(z, 2)])
                added += 1
        print(f"tree belt {wid}: {added} trees")


def seg_dist(x, z, ax, az, bx, bz):
    dx, dz = bx - ax, bz - az
    L2 = dx * dx + dz * dz or 1
    t = max(0, min(1, ((x - ax) * dx + (z - az) * dz) / L2))
    return math.hypot(x - ax - t * dx, z - az - t * dz)


def along(pts, step):
    """Точки ломаной через step м (начиная с половины шага)."""
    out, s = [], step / 2
    for i in range(1, len(pts)):
        (ax, az), (bx, bz) = pts[i - 1], pts[i]
        L = math.dist(pts[i - 1], pts[i])
        while s <= L:
            out.append((ax + (bx - ax) * s / L, az + (bz - az) * s / L))
            s += step
        s -= L
    return out


def road_points(road_node_index):
    """Точки на дорогах — индексы в roadNodes (в браузере по ним ищется улица и направление):
    bumps [узел, вид: 0 — лежачий полицейский, 1 — длинная неровность, 2 — приподнятый переход],
    zebras — размеченные пешеходные переходы, signs [узел, 'g' — «Уступи дорогу» / 's' — STOP,
    1 — для едущих по ходу линии, -1 — против, 0 — не размечено], rxings — ж/д переезды, gates — шлагбаумы."""
    out = {"bumps": [], "zebras": [], "signs": [], "rxings": [], "gates": []}
    for nid, t in node_tags.items():
        ri = road_node_index.get(nid)
        if ri is None:
            continue
        tc = t.get("traffic_calming")
        if tc in BUMP_KIND:
            out["bumps"].append([ri, BUMP_KIND[tc]])
        if t.get("highway") == "crossing" and t.get("crossing") not in ("unmarked", "no") \
                and t.get("crossing:markings") != "no" and tc != "table":
            out["zebras"].append(ri)
        if t.get("highway") in ("give_way", "stop"):
            out["signs"].append([ri, "g" if t["highway"] == "give_way" else "s",
                                 {"forward": 1, "backward": -1}.get(t.get("direction"), 0)])
        if t.get("railway") == "level_crossing":
            out["rxings"].append(ri)
        if t.get("barrier") == "lift_gate":
            out["gates"].append(ri)
    for k in out:
        out[k].sort()
    print(", ".join(f"{k} {len(v)}" for k, v in out.items()))
    return out


# Высокое по точкам: [x, z, вид, поворот, высота]. ch — труба, ms — решётчатая башня связи (man_made=tower),
# mm — вышка сотовой связи, труба-монополь (man_made=mast; на крыше дома игра ставит короткую mr), ml — мачта освещения,
# wt — водонапорная башня, tw — башня, cr — башенный кран, pt — опора ЛЭП, pp — столб ЛЭП.
# Высота в OSM почти не размечена — тогда своя по виду (с разбросом по id, чтобы не стояли одинаковые).
TALL_H = {"ch": (35, 70), "ms": (30, 45), "mm": (25, 40), "ml": (20, 28), "wt": (22, 30), "tw": (25, 40), "cr": (35, 50),
          "pt": (24, 30), "pp": (9, 11)}


def tall_kind(t):
    mm, pw = t.get("man_made"), t.get("power")
    if mm == "chimney":
        return "ch"
    if mm == "mast":
        return "ml" if t.get("tower:type") == "lighting" else "mm"
    if mm == "water_tower":
        return "wt"
    if mm == "tower":
        return "ms" if t.get("tower:type") == "communication" else "tw"
    if mm == "crane":
        return "cr"
    if pw in ("tower", "portal"):
        return "pt"
    if pw == "pole":
        return "pp"
    return None


def tall_things(inside):
    """Высокие ориентиры и ЛЭП: towers (см. TALL_H) и power — провода [[точки опор], напряжение кВ]."""
    heading = {}  # опора → направление линии (траверса поперёк)
    power = []
    for nds, t in ways.values():
        if t.get("power") not in ("line", "minor_line"):
            continue
        nds = [n for n in nds if n in nodes]
        pts = [project(*nodes[n]) for n in nds]
        if len(pts) < 2 or not inside(pts):
            continue
        for i, n in enumerate(nds):
            a, b = pts[max(0, i - 1)], pts[min(len(pts) - 1, i + 1)]
            heading[n] = round(math.atan2(b[0] - a[0], b[1] - a[1]), 2)
        kv = int((parse_num(t.get("voltage")) or (10000 if t["power"] == "minor_line" else 110000)) // 1000)
        power.append([[[round(x, 1), round(z, 1)] for x, z in pts], kv])
    towers = []
    for nid, t in node_tags.items():
        k = tall_kind(t)
        if not k:
            continue
        x, z = project(*nodes[nid])
        if not inside([(x, z)]):
            continue
        lo, hi = TALL_H[k]
        h = parse_num(t.get("height")) or lo + (nid * 2654435761 % 1000) / 1000 * (hi - lo)
        a = heading.get(nid, round((nid % 628) / 100, 2))
        towers.append([round(x, 1), round(z, 1), k, a, round(h, 1)])
    # Водонапорные башни и трубы контуром без building=* — домом не стали: ставим по центру.
    for nds, t in ways.values():
        k = tall_kind(t)
        if k not in ("ch", "wt", "tw") or "building" in t or nds[0] != nds[-1]:
            continue
        pts = [project(*nodes[n]) for n in nds[:-1] if n in nodes]
        if len(pts) < 3 or not inside(pts):
            continue
        x, z = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        lo, hi = TALL_H[k]
        towers.append([round(x, 1), round(z, 1), k, 0, parse_num(t.get("height")) or (lo + hi) / 2])
    # Столбики и бетонные блоки (barrier=bollard/block): [x, z, 'b' — столбик / 'k' — блок].
    posts = []
    for nid, t in node_tags.items():
        if t.get("barrier") in ("bollard", "block"):
            x, z = project(*nodes[nid])
            if inside([(x, z)]):
                posts.append([round(x, 2), round(z, 2), "b" if t["barrier"] == "bollard" else "k"])
    print(f"towers {len(towers)}, power lines {len(power)}, posts {len(posts)}")
    return {"towers": towers, "power": power, "posts": posts}


def playgrounds(inside):
    """Детские площадки: [x, z] — центр (контур) или точка; рядом ближе 20 м — одна."""
    out = []
    pts_of = []
    for nds, t in ways.values():
        if t.get("leisure") == "playground" and nds[0] == nds[-1]:
            pts = [project(*nodes[n]) for n in nds[:-1] if n in nodes]
            if len(pts) >= 3:
                pts_of.append((sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)))
    for nid, t in node_tags.items():
        if t.get("leisure") == "playground":
            pts_of.append(project(*nodes[nid]))
    for x, z in pts_of:
        if inside([(x, z)]) and not any(math.dist((x, z), o) < 20 for o in out):
            out.append([round(x, 1), round(z, 1)])
    print(f"playgrounds {len(out)}")
    return out


def place_labels(inside):
    """Подписи на большой карте: [x, z, название, вид] — p парк/сквер, s площадь, w пруд/озеро.
    Точка — центр самого большого кольца (у мультиполигона — внешнего)."""
    def kind(t):
        if t.get("place") == "square" or t.get("highway") == "pedestrian" and t.get("area") == "yes":
            return "s"
        if t.get("leisure") in ("park", "garden") or t.get("landuse") == "cemetery":
            return "p"
        if t.get("natural") == "water" and t.get("water") in (None, "pond", "lake", "reservoir"):
            return "w"
        return None

    best = {}  # название → (площадь, x, z, вид)

    def add(name, k, ring):
        pts = ring_xy(ring)
        if len(pts) < 3 or not inside(pts):
            return
        a = poly_area(pts)
        if (k == "w" and a < 20000) or a < 2000 or best.get(name, (0,))[0] >= a:
            return
        cx, cz = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        best[name] = (a, cx, cz, k)

    for nds, t in ways.values():
        k, name = kind(t), osm_name(t)
        if k and name and nds[0] == nds[-1]:
            add(name, k, [n for n in nds if n in nodes])
    for members, t in relations.values():
        k, name = kind(t), osm_name(t)
        if k and name and t.get("type") == "multipolygon":
            for ring in stitch([ways[ref][0] for typ, ref, role in members if typ == "way" and ref in ways and role in ("outer", "")]):
                add(name, k, ring)
    out = [[round(x, 1), round(z, 1), name, k] for name, (_, x, z, k) in sorted(best.items())]
    print(f"labels {len(out)}")
    return out


def build_city():
    xmin, zmax = project(SOUTH, WEST)
    xmax, zmin = project(NORTH, EAST)
    margin = 300

    def inside(pts):
        return any(xmin - margin < x < xmax + margin and zmin - margin < z < zmax + margin for x, z in pts)

    # Узлы дорог — общий массив, чтобы в браузере собрать граф.
    road_node_index = {}
    road_nodes = []

    def rn(nid):
        if nid not in road_node_index:
            road_node_index[nid] = len(road_nodes)
            road_nodes.append(project(*nodes[nid]))
        return road_node_index[nid]

    roads, paths, rails, buildings, areas, trees, footbridges, fuel, waterways = [], [], [], [], [], [], [], [], []

    for wid, (nds, tags) in ways.items():
        nds = [n for n in nds if n in nodes]
        if len(nds) < 2:
            continue
        hw = tags.get("highway")
        # Пешеходный мост: в браузере — настил с перилами над землёй/дорогой.
        if hw in PATHS | {"pedestrian"} and tags.get("bridge") not in (None, "no"):
            closed = nds[0] == nds[-1] and (tags.get("area") == "yes" or hw == "pedestrian")
            pts = ring_xy(nds) if closed else [project(*nodes[n]) for n in nds]
            length = sum(math.dist(pts[i - 1], pts[i]) for i in range(1, len(pts)))
            if inside(pts) and length >= 4:
                footbridges.append({"p": pts, "a": 1 if closed else 0, "w": FOOTBRIDGE_W.get(hw, 3.0),
                                    **FOOTBRIDGE_STYLE.get(wid, {})})
            continue
        if hw and tags.get("area") != "yes":
            if hw in PATHS:
                # Подземные переходы и коридоры в зданиях на земле не рисуем.
                if tags.get("tunnel") not in (None, "no") or tags.get("indoor") not in (None, "no") or hw == "corridor":
                    continue
                pts = ring_xy(nds) if nds[0] != nds[-1] else [project(*nodes[n]) for n in nds]
                if inside(pts):
                    # k — вид: плитка (footway), велодорожка, лестница, грунтовая тропа (path, track…);
                    # w — ширина; sw — тротуар вдоль улицы (footway=sidewalk); x — переход через дорогу (footway=crossing).
                    paths.append({"p": pts, "k": PATH_KIND.get(hw, "t"), "w": path_width(hw, tags),
                                  **({"sw": 1} if tags.get("footway") == "sidewalk" else {}),
                                  **({"x": 1} if tags.get("footway") == "crossing" else {})})
                continue
            if hw in ("construction", "proposed", "platform", "bus_stop", "raceway", "elevator"):
                continue
            pts = [project(*nodes[n]) for n in nds]
            if not inside(pts):
                continue
            roads.append({
                "n": [rn(n) for n in nds],
                "w": road_width(tags),
                "k": hw,
                "name": osm_name(tags),
                "br": 1 if tags.get("bridge") not in (None, "no") else 0,
                "tu": 1 if is_tunnel(tags, pts) else 0,
                # Полосы из OSM (если размечены): всего, вперёд, назад — для трафика.
                **({"ln": int(parse_num(tags["lanes"]))} if parse_num(tags.get("lanes")) else {}),
                **({"lf": int(parse_num(tags["lanes:forward"]))} if parse_num(tags.get("lanes:forward")) else {}),
                **({"lb": int(parse_num(tags["lanes:backward"]))} if parse_num(tags.get("lanes:backward")) else {}),
                "ow": 1 if tags.get("oneway") == "yes" else 0,
                **({"ms": ms} if (ms := maxspeed_kmh(tags)) else {}),
                **({"sf": 1} if tags.get("surface") in UNPAVED else {}),
            })
            continue
        if tags.get("waterway") in WATERWAY_W and tags.get("tunnel") in (None, "no"):
            pts = [project(*nodes[n]) for n in nds]
            if inside(pts):
                waterways.append({"p": pts, "k": tags["waterway"], "w": WATERWAY_W[tags["waterway"]]})
            continue
        if tags.get("railway") in ("rail", "tram", "light_rail") and tags.get("tunnel") is None:
            pts = [project(*nodes[n]) for n in nds]
            if inside(pts):
                rails.append({"p": pts, "k": tags["railway"], "_w": wid})
            continue
        if nds[0] != nds[-1]:
            continue
        if "building" in tags and tags.get("building") != "no":
            lm = LANDMARK_BY_ELEMENT.get(("way", wid))
            if lm and LANDMARKS[lm][3] == "replace":
                continue
            pts = ring_xy(nds)
            if len(pts) < 3 or not inside(pts) or poly_area(pts) < 6:
                continue
            buildings.append(building_entry(pts, tags, wid, lm))
            continue
        kind = area_kind(tags)
        if kind and wid not in SKIP_AREAS:
            pts = ring_xy(nds)
            if len(pts) >= 3 and inside(pts):
                areas.append({"k": kind, "p": pts, **({"f": 1} if is_forest(tags) else {})})
                if tags.get("amenity") == "fuel":
                    fuel.append({"name": tags.get("brand") or osm_name(tags) or "АЗС", "p": pts})

    for rid, (members, tags) in relations.items():
        if tags.get("type") != "multipolygon":
            continue
        outer = [ways[ref][0] for t, ref, role in members if t == "way" and ref in ways and role in ("outer", "")]
        inner = [ways[ref][0] for t, ref, role in members if t == "way" and ref in ways and role == "inner"]
        is_building = "building" in tags
        kind = area_kind(tags)
        if not is_building and not kind:
            continue
        holes = [ring_xy(r) for r in stitch(inner)]
        for ring in stitch(outer):
            pts = ring_xy(ring)
            if len(pts) < 3 or not inside(pts):
                continue
            if is_building:
                lm = LANDMARK_BY_ELEMENT.get(("relation", rid))
                if lm and LANDMARKS[lm][3] == "replace":
                    continue
                # Дворы и поле стадиона внутри здания-кольца (трибуны) — дыры, а не сплошная коробка.
                own = [h for h in holes if len(h) >= 3 and point_in(*h[0], pts)]
                buildings.append(building_entry(pts, tags, rid, lm, own))
            else:
                areas.append({"k": kind, "p": pts, **({"holes": holes} if holes else {}), **({"f": 1} if is_forest(tags) else {})})

    for nid, tags in node_tags.items():
        if tags.get("natural") == "tree":
            x, z = project(*nodes[nid])
            if xmin < x < xmax and zmin < z < zmax:
                trees.append([x, z])
    # Ряды деревьев (natural=tree_row, аллеи вдоль улиц) — деревья через TREE_ROW_STEP м по линии.
    for nds, tags in ways.values():
        if tags.get("natural") != "tree_row":
            continue
        pts = [project(*nodes[n]) for n in nds if n in nodes]
        for x, z in along(pts, TREE_ROW_STEP):
            if xmin < x < xmax and zmin < z < zmax:
                trees.append([round(x, 2), round(z, 2)])

    tree_belts(trees, roads, road_nodes, buildings)

    add_point_fuel_stations(fuel, areas, buildings, roads, road_nodes, inside)
    # Здания на АЗС без этажности — магазин и навес в один этаж, а не выдуманные 6 этажей.
    # Навес над проездом поднимается целиком (тонкой плитой), а не режется аркой.
    for b in buildings:
        if any(point_in(*b["p"][0], st["p"]) for st in fuel):
            b["_fuel"] = True
            b["_raised"] = True
            if b["_auto_h"]:
                b["h"] = 4.1
    classify_bridges(roads, road_nodes, waterways, rails)
    apply_gis(buildings)
    mark_village_houses(buildings)
    fence_list = fences(inside, roads, road_nodes, areas, buildings, footbridges)
    fence_list = fence_walls(fence_list)
    buildings = cut_passages(buildings, roads, road_nodes)
    aligned = align_tram_tracks()
    for r in rails:
        w = r.pop("_w", None)
        if w in aligned:
            r["p"] = aligned[w]
    # Навесы над колонками: здания-крыши (mh — высота низа) внутри территории АЗС.
    for st in fuel:
        roofs = [b for b in buildings if b.get("mh") and point_in(*b["p"][0], st["p"])]
        for b in roofs:
            b["s"] = 5  # навес — глухой бетон, без окон
        st["roofs"] = [b["p"] for b in roofs]
    # Дорожка по мосту-площади — часть этой площади, отдельным настилом не нужна (было бы мерцание).
    decks = [fb["p"] for fb in footbridges if fb["a"]]
    footbridges = [fb for fb in footbridges if fb["a"] or not any(
        point_in(*fb["p"][len(fb["p"]) // 2], d) or point_in(*fb["p"][0], d) and point_in(*fb["p"][-1], d) for d in decks)]

    # Большие площади (пруд) рисуем первыми, мелкие поверх.
    areas.sort(key=lambda a: -poly_area(a["p"]))
    return {
        "bounds": [xmin, zmin, xmax, zmax],
        "roadNodes": road_nodes,
        "roads": roads,
        "paths": paths,
        "rails": rails,
        "buildings": buildings,
        "areas": areas,
        "trees": trees,
        "footbridges": footbridges,
        "waterways": waterways,
        "fuel": fuel,
        "trams": tram_routes(aligned),
        "buses": bus_routes(road_node_index),
        "trolleys": bus_routes(road_node_index, "trolleybus"),
        "cranes": construction_cranes(inside, roads, road_nodes, buildings, landmark_entries()),
        "parkings": parking_lots(inside, roads, road_nodes, buildings),
        "stops": transport_stops(inside),
        "billboards": billboards(inside),
        "shops": shop_signs(buildings, roads, road_nodes),
        "fences": fence_list,
        "landmarks": landmark_entries(),
        # Светофоры — узлы дорог (индексы в roadNodes); в браузере группируются в перекрёстки.
        "signals": sorted(road_node_index[n] for n, t in node_tags.items()
                          if t.get("highway") == "traffic_signals" and n in road_node_index),
        # Камеры скорости и перекрёстков — из перечня Госавтоинспекции (gibdd_cams), OSM их знает мало.
        "cams": gibdd_cams(lambda x, z: inside([(x, z)])),
        **road_points(road_node_index),
        **tall_things(inside),
        "play": playgrounds(inside),
        "labels": place_labels(inside),
    }


# ---------------------------------------------------------------- рельеф

TERRAIN_Z = 13  # тайлы высот Terrarium: z13 ≈ 10 м на пиксель на широте Ижевска


def terrarium_tile(x, y):
    """Тайл высот Terrarium (AWS Terrain Tiles): PNG, высота = R*256 + G + B/256 - 32768."""
    from PIL import Image
    import io
    body = fetch(f"https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{TERRAIN_Z}/{x}/{y}.png",
                 f"terrarium_{TERRAIN_Z}_{x}_{y}.png", pause=0.2)
    return Image.open(io.BytesIO(body)).convert("RGB").load()


def download_dem(bounds):
    """Сетка высот с шагом DEM_STEP по тайлам Terrarium (билинейно между пикселями)."""
    xmin, zmin, xmax, zmax = bounds
    nx = int((xmax - xmin) / DEM_STEP) + 1
    nz = int((zmax - zmin) / DEM_STEP) + 1
    n = 2 ** TERRAIN_Z
    tiles = {}

    def px_height(gx, gy):
        tx, ty = int(gx // 256), int(gy // 256)
        if (tx, ty) not in tiles:
            print(f"DEM tile {tx},{ty}")
            tiles[(tx, ty)] = terrarium_tile(tx, ty)
        r, g, b = tiles[(tx, ty)][int(gx) % 256, int(gy) % 256]
        return r * 256 + g + b / 256 - 32768

    heights = []
    for j in range(nz):
        for i in range(nx):
            lat, lon = unproject(xmin + i * DEM_STEP, zmin + j * DEM_STEP)
            gx = (lon + 180) / 360 * n * 256 - 0.5
            gy = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n * 256 - 0.5
            fx, fy = math.floor(gx), math.floor(gy)
            u, v = gx - fx, gy - fy
            h = (px_height(fx, fy) * (1 - u) * (1 - v) + px_height(fx + 1, fy) * u * (1 - v)
                 + px_height(fx, fy + 1) * (1 - u) * v + px_height(fx + 1, fy + 1) * u * v)
            heights.append(round(h, 1))
    return {"x0": xmin, "z0": zmin, "step": DEM_STEP, "nx": nx, "nz": nz, "h": heights}


def street_table(city):
    """Улица адреса дома — номером в city["streets"]: одно название на десятки домов."""
    streets = sorted({b["st"] for b in city["buildings"] if "st" in b})
    index = {s: i for i, s in enumerate(streets)}
    for b in city["buildings"]:
        if "st" in b:
            b["st"] = index[b["st"]]
    city["streets"] = streets


def main():
    os.makedirs(RAW, exist_ok=True)
    download_osm()
    print(f"parsed: {len(nodes)} nodes, {len(ways)} ways, {len(relations)} relations")
    city = build_city()
    street_table(city)
    city["dem"] = download_dem(city["bounds"])
    city["origin"] = [LAT0, LON0]
    city["attribution"] = ("© OpenStreetMap contributors (ODbL); рельеф: Terrain Tiles (Mapzen / AWS, SRTM); "
                         "этажность и тип жилых домов: ГИС ЖКХ")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(city, f, ensure_ascii=False, separators=(",", ":"))
    print(f"roads {len(city['roads'])}, buildings {len(city['buildings'])}, areas {len(city['areas'])}, "
          f"trees {len(city['trees'])} -> {OUT} ({os.path.getsize(OUT) // 1024} KB)")


if __name__ == "__main__":
    main()
