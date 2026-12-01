# -*- coding: utf-8 -*-
"""
nadlan_downloader.py - downloads Israel Tax Authority real-estate deals (as published on GovMap)
for chosen cities or for every settlement, and writes CSV files ready to import into the
"סקר שוק נדל"ן" app.

Python 3.9+ standard library only. Run through run.bat on Windows.

How it works, per city:
  1. GovMap autocomplete -> the city's centre point (EPSG:3857 metres).
  2. A grid of radius queries around the centre -> building polygons that have deals.
  3. For each polygon not yet covered: its neighbourhood's deals (and, with --deep, its street's).
  4. Deals are de-duplicated by deal id, filtered by date, and saved as CSV.
Progress is cached per city, so an interrupted run continues where it stopped.
"""
import argparse, csv, json, math, os, random, re, shutil, ssl, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import date, datetime, timedelta

BASE = "https://www.govmap.gov.il/api"
PLANS = "https://ags.iplan.gov.il/arcgisiplan/rest/services/PlanningPublic/xplan_without_77_78/MapServer/1/query"
REGISTRY = ("https://data.gov.il/api/3/action/datastore_search?"
            "resource_id=5c78e9fa-c2e2-4771-93ff-7f400a12f7ba&limit=5000")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")

# Large cities get a wider search area (km from centre). Everything else: --radius-km (default 2).
BIG = {"ירושלים": 9, "תל אביב - יפו": 7, "תל אביב יפו": 7, "תל אביב": 7, "חיפה": 8, "ראשון לציון": 6,
       "פתח תקווה": 6, "אשדוד": 6, "נתניה": 6, "באר שבע": 7, "חולון": 4.5, "בני ברק": 3.5, "רמת גן": 4.5,
       "אשקלון": 5.5, "רחובות": 5, "בת ים": 3.5, "בית שמש": 5, "כפר סבא": 4, "הרצליה": 5, "חדרה": 6,
       "מודיעין-מכבים-רעות": 5, "מודיעין": 5, "לוד": 4, "רמלה": 4, "רעננה": 4, "נצרת": 4.5, "קריית גת": 4,
       "עפולה": 4.5, "נהריה": 3.5, "אילת": 5, "הוד השרון": 4, "ראש העין": 4, "רהט": 4, "קריית אתא": 4,
       "יבנה": 3.5, "גבעתיים": 2.5, "נס ציונה": 3.5, "אור יהודה": 2.5, "קריית ביאליק": 3, "טבריה": 4.5,
       "צפת": 4, "כרמיאל": 4, "דימונה": 4, "אופקים": 3, "שדרות": 3, "קריית שמונה": 3, "נתיבות": 3,
       "אור עקיבא": 3, "יקנעם עילית": 3.5, "קריית מוצקין": 2.5, "קריית ים": 2.5, "טירת כרמל": 3,
       "מעלות-תרשיחא": 3, "עכו": 3.5, "אלעד": 2.5, "ביתר עילית": 3, "מודיעין עילית": 3, "אריאל": 3,
       "מעלה אדומים": 4, "גבעת שמואל": 2, "קריית אונו": 2.5, "יהוד-מונוסון": 2.5, "באר יעקב": 3,
       "גדרה": 3, "קריית מלאכי": 3, "שוהם": 3, "זכרון יעקב": 3.5, "פרדס חנה-כרכור": 4.5,
       "כפר יונה": 3, "טייבה": 3, "אום אל-פחם": 3.5, "שפרעם": 3.5, "סח'נין": 3.5, "נוף הגליל": 4.5}

CSV_HEADER = ["מזהה עסקה", "יום מכירה", "עיר", "שכונה", "רחוב", "מס' בית", "גוש/חלקה", "סוג נכס",
              "חדרים", "קומה", "שטח", "מחיר מוצהר", "מחיר למ\"ר", "שנת בנייה", "מקור", "קו רוחב", "קו אורך"]


HOOK = None          # optional callback(dict) used by the graphical interface
STOP = {"flag": False}


class Stopped(Exception):
    pass


def emit(**ev):
    if HOOK:
        try:
            HOOK(ev)
        except Exception:
            pass
    if STOP["flag"]:
        raise Stopped()


def log(msg):
    stamp = datetime.now().strftime("%H:%M:%S")
    try:
        print(f"[{stamp}] {msg}", flush=True)
        if HOOK:
            HOOK({"type": "log", "msg": msg, "time": stamp})
    except UnicodeEncodeError:
        print(f"[{stamp}] {msg}".encode("ascii", "replace").decode(), flush=True)


class Blocked(Exception):
    pass


class Api:
    def __init__(self, base, rps, verbose=False):
        self.base = base.rstrip("/")
        self.min_gap = 1.0 / max(rps, 0.2)
        self.last = 0.0
        self.calls = 0
        self.verbose = verbose

    def _req(self, method, path, body=None, tries=5):
        url = path if path.startswith("http") else self.base + path
        data = json.dumps(body).encode("utf-8") if body is not None else None
        for attempt in range(tries):
            gap = self.min_gap - (time.time() - self.last)
            if gap > 0:
                time.sleep(gap)
            self.last = time.time()
            self.calls += 1
            req = urllib.request.Request(url, data=data, method=method, headers={
                "User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json",
                "Referer": "https://www.govmap.gov.il/", "Origin": "https://www.govmap.gov.il"})
            try:
                with urllib.request.urlopen(req, timeout=40) as r:
                    text = r.read().decode("utf-8-sig", "replace")
                if text.lstrip().startswith("<"):
                    raise Blocked("server returned an HTML page instead of data (likely blocked)")
                return json.loads(text) if text.strip() else None
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 451):
                    raise Blocked(f"HTTP {e.code} - access refused")
                if e.code == 404:
                    return None
                if e.code == 400 or (e.code == 500 and attempt >= 1):
                    if self.verbose:
                        log(f"  skip {path[:80]} -> HTTP {e.code}")
                    return None
                wait = min(60, 2 ** attempt + random.random() * 2)
                log(f"  HTTP {e.code}, waiting {wait:.0f}s and retrying...")
                time.sleep(wait)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                wait = min(60, 2 ** attempt + random.random() * 2)
                log(f"  network problem ({e}), waiting {wait:.0f}s...")
                time.sleep(wait)
        raise Blocked(f"giving up on {path[:80]} after {tries} attempts")

    def geocode(self, text):
        d = self._req("POST", "/search-service/autocomplete",
                      {"searchText": text, "language": "he", "isAccurate": False, "maxResults": 10})
        for want in ("settlement", "city", None):
            for r in (d or {}).get("results", []) or []:
                shape = r.get("shape") or ""
                m = re.match(r"POINT\(([-\d.]+)\s+([-\d.]+)\)", shape)
                if m and (want is None or want in str(r.get("type", "")).lower()):
                    return float(m.group(1)), float(m.group(2)), r.get("text", text)
        return None

    def polygons(self, x, y, radius):
        d = self._req("GET", f"/real-estate/deals/{x:.2f},{y:.2f}/{int(radius)}")
        out = []
        for p in d if isinstance(d, list) else []:
            pid = p.get("polygon_id", p.get("polygonId"))
            if pid is not None:
                out.append((str(pid), int(p.get("dealscount") or 0), p.get("settlementNameHeb") or ""))
        return out

    def deals(self, scope, pid):
        d = self._req("GET", f"/real-estate/{scope}-deals/{urllib.parse.quote(str(pid))}")
        if isinstance(d, dict):
            d = d.get("data")
        return d if isinstance(d, list) else []


def merc_to_wgs(x, y):
    lng = x / 6378137.0 * 180 / math.pi
    lat = (2 * math.atan(math.exp(y / 6378137.0)) - math.pi / 2) * 180 / math.pi
    return round(lat, 6), round(lng, 6)


def wkt_centroid(wkt):
    """Rough centroid of a WKT point/polygon in EPSG:3857 -> (lat, lng)."""
    if not wkt or not isinstance(wkt, str):
        return None, None
    nums = re.findall(r"(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)", wkt)
    if not nums:
        return None, None
    xs = [float(a) for a, _ in nums]; ys = [float(b) for _, b in nums]
    x, y = sum(xs) / len(xs), sum(ys) / len(ys)
    if abs(x) <= 180 and abs(y) <= 90:          # already lon/lat
        return round(y, 6), round(x, 6)
    if 100000 < x < 300000 and 300000 < y < 900000:  # Israeli grid (ITM) - leave empty rather than guess
        return None, None
    return merc_to_wgs(x, y)


def pick(d, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", "null"):
            return v
    return None


def norm_deal(d):
    did = pick(d, "dealId", "objectid", "id")
    amount = pick(d, "dealAmount", "price")
    ddate = pick(d, "dealDate", "date")
    if did is None or amount is None or ddate is None:
        return None
    try:
        amount = float(amount)
        dd = datetime.fromisoformat(str(ddate)[:10]).date()
    except ValueError:
        return None
    area = pick(d, "assetArea", "area")
    try:
        area = float(area) if area is not None else None
    except ValueError:
        area = None
    gush, parcel, sub = pick(d, "gushNum", "gush"), pick(d, "parcelNum", "helka"), pick(d, "subParcelNum", "tatHelka")
    gp = "-".join(str(x).split(".")[0] for x in (gush, parcel, sub) if x not in (None, ""))
    house = pick(d, "houseNum", "houseNumber")
    house = re.sub(r"\.0$", "", str(house)) if house is not None else ""
    return {
        "id": str(did), "date": dd, "city": (pick(d, "settlementNameHeb", "city") or "").strip(),
        "hood": (pick(d, "neighborhood", "neighborhoodName") or "").strip(),
        "street": (pick(d, "streetNameHeb", "streetName") or "").strip(), "house": house, "gp": gp,
        "type": pick(d, "dealNatureDescription", "propertyTypeDescription", "assetType") or "",
        "rooms": pick(d, "assetRoomNum", "rooms"), "floor": pick(d, "floorNo", "floor", "floorNumber"),
        "area": area, "price": amount, "pps": round(amount / area) if area else "",
        "year": pick(d, "buildingYear", "yearBuilt", "constructionYear", "buildYear") or "",
        "polygon": str(pick(d, "polygonId", "sourcePolygonId") or ""),
        "lat": None, "lng": None,
    } | dict(zip(("lat", "lng"), wkt_centroid(pick(d, "shape", "geometry"))))


def legacy_get(url, params, timeout=90):
    """GET JSON from servers that need an old TLS handshake (iplan). urllib first, then curl."""
    full = url + "?" + urllib.parse.urlencode(params)
    if url.startswith("http://"):
        with urllib.request.urlopen(full, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    ctx = ssl.create_default_context()
    try:
        ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
    except ssl.SSLError:
        pass
    ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
    try:
        ctx.minimum_version = ssl.TLSVersion.TLSv1
    except (ValueError, AttributeError):
        pass
    try:
        req = urllib.request.Request(full, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except (ssl.SSLError, urllib.error.URLError) as e:
        curl = shutil.which("curl") or shutil.which("curl.exe")
        if not curl:
            raise Blocked(f"planning server TLS problem and no curl available ({e})")
        out = subprocess.run([curl, "-s", "-m", str(timeout), "-A", UA, full], capture_output=True)
        if out.returncode != 0 or not out.stdout:
            out = subprocess.run([curl, "-s", "-m", str(timeout), "--ciphers", "DEFAULT@SECLEVEL=1", "-A", UA, full],
                                 capture_output=True)
        try:
            return json.loads(out.stdout.decode("utf-8", "replace"))
        except ValueError:
            raise Blocked("planning server returned no data")


def fetch_plans(bbox, base, page=500):
    """Plans (XPLAN, online plans) intersecting an EPSG:3857 bbox -> GeoJSON features in WGS84."""
    xmin, ymin, xmax, ymax = bbox
    feats, offset = [], 0
    while True:
        params = {"f": "json", "where": "1=1", "geometry": f"{xmin},{ymin},{xmax},{ymax}",
                  "geometryType": "esriGeometryEnvelope", "inSR": "3857", "spatialRel": "esriSpatialRelIntersects",
                  "outFields": "*", "returnGeometry": "true", "outSR": "4326", "maxAllowableOffset": "0.00004",
                  "resultOffset": str(offset), "resultRecordCount": str(page), "orderByFields": "pl_number"}
        d = legacy_get(base, params)
        if not isinstance(d, dict) or "error" in d:
            raise Blocked(f"planning server error: {(d or {}).get('error') if isinstance(d, dict) else d}")
        batch = d.get("features") or []
        for f in batch:
            a = f.get("attributes") or {}
            rings = (f.get("geometry") or {}).get("rings") or []
            if not rings:
                continue
            units = None
            for k, val in a.items():
                if val not in (None, "") and re.search(r"yechid|units|quantity_delta_120|housing", k, re.I):
                    try:
                        units = float(val); break
                    except (TypeError, ValueError):
                        pass
            url = str(a.get("pl_url") or "")
            feats.append({"type": "Feature",
                          "geometry": {"type": "Polygon", "coordinates": [[[round(x, 6), round(y, 6)] for x, y in r] for r in rings]},
                          "properties": {"pl_number": a.get("pl_number") or a.get("PL_NUMBER") or "",
                                         "pl_name": a.get("pl_name") or "", "status": a.get("station_desc") or a.get("internet_short_status") or "",
                                         "type": a.get("entity_subtype_desc") or "", "area_dunam": a.get("pl_area_dunam"),
                                         "units": units, "city": a.get("plan_county_name") or a.get("jurstiction_area_name") or "",
                                         "url": url if url.startswith("https://") else "",
                                         "date": a.get("pl_date_8") or a.get("last_update_date") or ""}})
        if len(batch) < page and not d.get("exceededTransferLimit"):
            break
        offset += len(batch)
        if not batch or offset > 20000:
            break
    return feats


def grid(cx, cy, radius_km, step_m):
    lat = math.degrees(2 * math.atan(math.exp(cy / 6378137.0)) - math.pi / 2)
    k = 1 / math.cos(math.radians(lat))  # web-mercator metres per real metre
    step, r = step_m * k, radius_km * 1000 * k
    n = int(r // step)
    pts = [(cx + i * step, cy + j * step) for i in range(-n, n + 1) for j in range(-n, n + 1)
           if (i * step) ** 2 + (j * step) ** 2 <= (r + step) ** 2]
    pts.sort(key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)  # centre first
    return pts, step_m * 0.75


def safe_name(s):
    return re.sub(r'[\\/:*?"<>|]+', "_", s).strip() or "city"


def load_settlements(api):
    try:
        d = api._req("GET", REGISTRY)
        names = []
        for r in (d or {}).get("result", {}).get("records", []):
            n = re.sub(r"\s+", " ", str(r.get("שם_ישוב", ""))).strip()
            code = str(r.get("סמל_ישוב", "")).strip()
            if n and code not in ("", "0") and n not in names:
                names.append(n)
        if names:
            return names
    except Blocked as e:
        log(f"settlement list unavailable ({e}); using the built-in city list")
    return sorted(set(BIG))


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        for r in rows:
            w.writerow([r["id"], r["date"].strftime("%d/%m/%Y"), r["city"], r["hood"], r["street"], r["house"],
                        r["gp"], r["type"], r["rooms"] if r["rooms"] is not None else "",
                        r["floor"] if r["floor"] is not None else "", r["area"] if r["area"] else "",
                        int(r["price"]), r["pps"], r["year"], "GovMap / רשות המסים",
                        r.get("lat") or "", r.get("lng") or ""])


def do_city(api, city, args, out_dir):
    target = os.path.join(out_dir, safe_name(city) + ".csv")
    state_path = os.path.join(out_dir, ".state", safe_name(city) + ".json")
    plans_path = os.path.join(out_dir, "plans", safe_name(city) + ".geojson")
    if os.path.exists(target) and not args.refresh and not args.update:
        log(f"{city}: already downloaded, skipping (use --update for new deals, --refresh for everything)")
        return target, None
    state = {"done_points": 0, "polys": {}, "covered": [], "deals": {}}
    if os.path.exists(state_path) and not args.refresh:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
        if args.update and os.path.exists(target):
            state["covered"] = []          # ask every building again; known deal ids are kept
            state["before"] = len(state["deals"])
            log(f"{city}: checking for new deals ({len(state['deals'])} known)")
        else:
            log(f"{city}: resuming ({len(state['deals'])} deals so far)")

    def save_state():
        tmp = state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, state_path)

    g = api.geocode(city)
    if not g:
        log(f"{city}: GovMap did not recognise this name - skipped")
        return None, None
    cx, cy, matched = g
    radius_km = BIG.get(city, args.radius_km)
    pts, qr = grid(cx, cy, radius_km, args.step)
    log(f"{city}: centre found ({matched}); scanning {len(pts)} grid points over ~{radius_km} km")

    # plans for the same area
    if not args.no_plans and (args.refresh or args.update or not os.path.exists(plans_path)):
        k = 1 / math.cos(math.radians(merc_to_wgs(cx, cy)[0]))
        half = (radius_km * 1000 + args.step) * k
        try:
            feats = fetch_plans((cx - half, cy - half, cx + half, cy + half), args.plans_base)
            with open(plans_path, "w", encoding="utf-8") as f:
                json.dump({"type": "FeatureCollection", "name": city, "features": feats}, f, ensure_ascii=False)
            log(f"{city}: {len(feats)} plans saved (XPLAN)")
        except Exception as e:  # plans are a bonus - never stop the deals download
            log(f"{city}: plans not downloaded ({e}); deals continue")

    # 1) polygons
    for i in range(state["done_points"], len(pts)):
        emit(type="phase", phase="grid", done=i, total=len(pts), city=city)
        for pid, cnt, sname in api.polygons(pts[i][0], pts[i][1], qr):
            if cnt > 0:
                state["polys"][pid] = sname
        state["done_points"] = i + 1
        if (i + 1) % 25 == 0 or i + 1 == len(pts):
            save_state()
            log(f"  {city}: grid {i + 1}/{len(pts)} - {len(state['polys'])} buildings with deals")

    # 2) deals
    covered = set(state["covered"])
    cutoff = date.today() - timedelta(days=int(args.years * 365.25)) if args.years else date.min
    todo = [p for p in state["polys"] if p not in covered]
    for n, pid in enumerate(todo, 1):
        emit(type="phase", phase="deals", done=n - 1, total=len(todo), city=city, deals=len(state["deals"]))
        if pid in covered:
            continue
        scopes = ["neighborhood"] + (["street"] if args.deep else [])
        for scope in scopes:
            for raw in api.deals(scope, pid):
                d = norm_deal(raw)
                if not d:
                    continue
                if d["polygon"] and scope == "neighborhood":
                    covered.add(d["polygon"])
                if d["date"] >= cutoff:
                    dd = dict(d, date=d["date"].isoformat())
                    state["deals"][d["id"]] = dd
        covered.add(pid)
        if n % 20 == 0 or n == len(todo):
            state["covered"] = sorted(covered)
            save_state()
            log(f"  {city}: buildings {n}/{len(todo)} - {len(state['deals'])} deals")

    rows = []
    for d in state["deals"].values():
        d = dict(d, date=date.fromisoformat(d["date"]))
        if args.only_city and d["city"] and re.sub(r"\W", "", d["city"]) != re.sub(r"\W", "", city):
            continue
        rows.append(d)
    rows.sort(key=lambda r: r["date"], reverse=True)
    write_csv(target, rows)
    if state.get("before") is not None:
        log(f"{city}: {len(state['deals']) - state['before']} new deals since last run")
        state.pop("before", None); save_state()
    log(f"{city}: saved {len(rows)} deals -> {os.path.basename(target)}")
    return target, rows


def build_parser():
    ap = argparse.ArgumentParser(description="Download Israeli real-estate deals from GovMap into CSV files.")
    ap.add_argument("--cities", help='comma separated, e.g. "חדרה,נתניה"')
    ap.add_argument("--cities-file", help="text file with one city name per line (UTF-8)")
    ap.add_argument("--all", action="store_true", help="every settlement in the national registry")
    ap.add_argument("--years", type=float, default=5, help="keep deals from the last N years (0 = all), default 5")
    ap.add_argument("--radius-km", type=float, default=2.0, help="search radius for cities not in the big-city list")
    ap.add_argument("--step", type=float, default=700, help="grid spacing in metres (smaller = more thorough, slower)")
    ap.add_argument("--deep", action="store_true", help="also fetch street-level deals for every building (much slower, more complete)")
    ap.add_argument("--rps", type=float, default=3, help="max requests per second (be gentle), default 3")
    ap.add_argument("--out", default="nadlan_data", help="output folder")
    ap.add_argument("--refresh", action="store_true", help="download again even if a city file exists")
    ap.add_argument("--update", action="store_true", help="for cities already downloaded: fetch only new deals (and refresh plans)")
    ap.add_argument("--no-plans", action="store_true", help="skip planning (XPLAN) data")
    ap.add_argument("--plans-base", default=PLANS, help=argparse.SUPPRESS)
    ap.add_argument("--keep-neighbours", dest="only_city", action="store_false",
                    help="keep deals of neighbouring settlements found near the city")
    ap.add_argument("--base-url", default=BASE, help=argparse.SUPPRESS)
    ap.add_argument("--verbose", action="store_true")
    return ap


def main():
    ap = build_parser()
    args = ap.parse_args()
    if not (args.cities_file or args.cities or args.all):
        ap.error("choose --cities, --cities-file or --all")
    run(args)


def run(args):

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    os.makedirs(os.path.join(args.out, ".state"), exist_ok=True)
    os.makedirs(os.path.join(args.out, "plans"), exist_ok=True)
    api = Api(args.base_url, args.rps, args.verbose)

    if args.cities_file:
        with open(args.cities_file, encoding="utf-8-sig") as f:
            cities = [c.strip() for c in f.read().splitlines() if c.strip() and not c.strip().startswith("#")]
    elif args.cities:
        cities = [c.strip() for c in re.split(r"[,;\n]", args.cities) if c.strip()]
    elif args.all:
        cities = load_settlements(api)
        big_first = [c for c in cities if c in BIG]
        cities = big_first + [c for c in cities if c not in BIG]
        log(f"{len(cities)} settlements to process (big cities first). This can take many hours; "
            f"you can stop with Ctrl+C and run again later - it resumes.")
    else:
        raise ValueError("no cities chosen")

    started, total = time.time(), 0
    try:
        for i, city in enumerate(cities, 1):
            emit(type="city", i=i, n=len(cities), city=city)
            log(f"=== [{i}/{len(cities)}] {city}")
            try:
                _, rows = do_city(api, city, args, args.out)
                total += len(rows or [])
            except Blocked as e:
                log(f"STOPPED: cannot get data from GovMap - no internet connection, or GovMap is refusing requests ({e}).")
                log("Wait an hour and run again (it resumes), or lower the speed with --rps 1.")
                break
    except (KeyboardInterrupt, Stopped):
        log("Stopped by you. Run again with the same command to continue.")

    # merge every city file into one
    merged = os.path.join(args.out, "כל_הערים.csv")
    files = sorted(f for f in os.listdir(args.out) if f.endswith(".csv") and f != "כל_הערים.csv")
    seen, n = set(), 0
    with open(merged, "w", newline="", encoding="utf-8-sig") as fo:
        w = csv.writer(fo)
        w.writerow(CSV_HEADER)
        for fn in files:
            with open(os.path.join(args.out, fn), encoding="utf-8-sig", newline="") as fi:
                rd = csv.reader(fi)
                next(rd, None)
                for row in rd:
                    if row and row[0] not in seen:
                        seen.add(row[0]); w.writerow(row); n += 1
    pdir, allp, seenp = os.path.join(args.out, "plans"), [], set()
    for fn in sorted(os.listdir(pdir)):
        if fn.endswith(".geojson"):
            with open(os.path.join(pdir, fn), encoding="utf-8") as f:
                for ft in json.load(f).get("features", []):
                    key = ft["properties"].get("pl_number") or json.dumps(ft["geometry"])[:80]
                    if key not in seenp:
                        seenp.add(key); allp.append(ft)
    if allp:
        with open(os.path.join(args.out, "תכניות.geojson"), "w", encoding="utf-8") as f:
            json.dump({"type": "FeatureCollection", "features": allp}, f, ensure_ascii=False)
        log(f"{len(allp)} plans in תכניות.geojson")
    mins = (time.time() - started) / 60
    log(f"Done. {len(files)} city files, {n} unique deals in {merged} ({api.calls} requests, {mins:.0f} min).")
    log("Next: in the app press 'ייבוא' and drag כל_הערים.csv and תכניות.geojson (or the city files).")
    if HOOK:
        HOOK({"type": "done", "deals": n, "files": len(files), "plans": len(allp), "minutes": round(mins, 1)})


if __name__ == "__main__":
    main()
