# -*- coding: utf-8 -*-
"""
sync.py - keeps the Supabase database up to date with Israel Tax Authority deals (via GovMap)
and XPLAN plans. Python standard library only.

Environment:
  SUPABASE_URL          https://<project>.supabase.co
  SUPABASE_SERVICE_KEY  the project's service_role key (secret - never put it in the app)

Examples:
  python worker/sync.py --cities "חדרה,נתניה"          # specific cities now
  python worker/sync.py --rotate --max-minutes 50       # nightly: next cities in the national rotation
  python worker/sync.py --all                           # initial load of everything (hours; resumable)
"""
import argparse, json, os, re, sys, threading, time, urllib.error, urllib.request
from datetime import date, datetime, timezone
NOW = lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nadlan_downloader as nd  # noqa: E402

ORD = {"מרתף": -1, "קרקע": 0, "ראשונה": 1, "שנייה": 2, "שניה": 2, "שלישית": 3, "רביעית": 4, "חמישית": 5, "שישית": 6,
       "שביעית": 7, "שמינית": 8, "תשיעית": 9, "עשירית": 10, "אחת עשרה": 11, "שתים עשרה": 12, "שלוש עשרה": 13,
       "ארבע עשרה": 14, "חמש עשרה": 15}


def floor_num(v):
    if v in (None, ""):
        return None
    s = str(v).replace("‎", "").replace("‏", "")
    for k in sorted(ORD, key=len, reverse=True):
        if k in s:
            return ORD[k]
    m = re.search(r"-?\d+", s)
    return int(m.group()) if m and abs(int(m.group())) < 200 else None


def num(v, cast=float):
    try:
        return cast(float(v)) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


class Supabase:
    def __init__(self, url, key, dry=False):
        self.url, self.key, self.dry = url.rstrip("/"), key, dry

    def _req(self, method, path, body=None, prefer="return=minimal"):
        if self.dry:
            return None
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.url + "/rest/v1/" + path, data=data, method=method, headers={
            "apikey": self.key, "Authorization": "Bearer " + self.key,
            "Content-Type": "application/json", "Prefer": prefer})
        for attempt in range(5):
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    t = r.read().decode("utf-8")
                    return json.loads(t) if t.strip() else None
            except urllib.error.HTTPError as e:
                msg = e.read().decode("utf-8", "replace")[:400]
                if e.code in (500, 502, 503, 504, 429) and attempt < 4:
                    time.sleep(2 ** attempt * 3); continue
                raise RuntimeError(f"Supabase {method} {path.split('?')[0]} -> HTTP {e.code}: {msg}")
            except urllib.error.URLError as e:
                if attempt < 4:
                    time.sleep(2 ** attempt * 3); continue
                raise RuntimeError(f"Supabase unreachable: {e}")

    def upsert(self, table, rows, batch=500):
        n = 0
        for i in range(0, len(rows), batch):
            self._req("POST", f"{table}?on_conflict=id", rows[i:i + batch], "resolution=merge-duplicates,return=minimal")
            n += len(rows[i:i + batch])
        return n

    def start_run(self, cities):
        r = self._req("POST", "sync_runs", {"cities": cities[:200]}, "return=representation")
        return r[0]["id"] if r else None

    def finish_run(self, run_id, deals, plans, ok, msg):
        if run_id:
            self._req("PATCH", f"sync_runs?id=eq.{run_id}", {"finished_at": NOW(), "deals_upserted": deals,
                      "plans_upserted": plans, "ok": ok, "message": msg[:2000]})


def deal_row(r, city):
    return {"id": r["id"], "deal_date": r["date"].isoformat() if isinstance(r["date"], date) else str(r["date"])[:10],
            "price": int(r["price"]), "area": num(r.get("area")), "rooms": num(r.get("rooms")),
            "floor": floor_num(r.get("floor")), "floors": None, "year_built": num(r.get("year"), int),
            "city": r.get("city") or city, "hood": r.get("hood") or None, "street": r.get("street") or None,
            "house_no": r.get("house") or None, "gush": r.get("gp") or None, "prop_type": r.get("type") or None,
            "lat": r.get("lat"), "lng": r.get("lng"), "source": "govmap", "updated_at": NOW()}


def plan_rows(path, city):
    if not os.path.exists(path):
        return []
    out, seen = [], set()
    for f in json.load(open(path, encoding="utf-8")).get("features", []):
        p, g = f.get("properties", {}), f.get("geometry") or {}
        pid = str(p.get("pl_number") or "").strip()
        if not pid or pid in seen:
            continue
        seen.add(pid)
        xs = [c[0] for ring in g.get("coordinates", []) for c in ring]
        ys = [c[1] for ring in g.get("coordinates", []) for c in ring]
        if not xs:
            continue
        out.append({"id": pid, "name": p.get("pl_name"), "status": p.get("status"), "plan_type": p.get("type"),
                    "units": num(p.get("units")), "area_dunam": num(p.get("area_dunam")), "url": p.get("url") or None,
                    "city": p.get("city") or city, "min_lng": min(xs), "min_lat": min(ys), "max_lng": max(xs), "max_lat": max(ys),
                    "geom": g, "updated_at": NOW()})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cities")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--rotate", action="store_true", help="continue the national rotation where the last run stopped")
    ap.add_argument("--max-minutes", type=float, default=0, help="stop cleanly after this many minutes (0 = no limit)")
    ap.add_argument("--years", type=float, default=5)
    ap.add_argument("--rps", type=float, default=3)
    ap.add_argument("--work", default=os.path.join(HERE, "..", ".sync"), help="working folder (kept between runs)")
    ap.add_argument("--no-plans", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="download but do not write to Supabase")
    ap.add_argument("--base-url", default=nd.BASE, help=argparse.SUPPRESS)
    ap.add_argument("--plans-base", default=nd.PLANS, help=argparse.SUPPRESS)
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    url, key = os.environ.get("SUPABASE_URL", ""), os.environ.get("SUPABASE_SERVICE_KEY", "")
    if not a.dry_run and not (url and key):
        sys.exit("Missing SUPABASE_URL / SUPABASE_SERVICE_KEY environment variables.")
    sb = Supabase(url, key, a.dry_run)
    os.makedirs(os.path.join(a.work, ".state"), exist_ok=True)
    os.makedirs(os.path.join(a.work, "plans"), exist_ok=True)
    api = nd.Api(a.base_url, a.rps)

    rot_path = os.path.join(a.work, ".state", "rotation.json")
    if a.cities:
        cities = [c.strip() for c in re.split(r"[,;\n]", a.cities) if c.strip()]
    else:
        names = nd.load_settlements(api)
        cities = [c for c in names if c in nd.BIG] + [c for c in names if c not in nd.BIG]
        order = {c: i for i, c in enumerate(cities)}
        if a.rotate and os.path.exists(rot_path):
            start = json.load(open(rot_path)).get("next", 0) % max(1, len(cities))
            cities = cities[start:] + cities[:start]
    if not (a.cities or a.all or a.rotate):
        sys.exit("choose --cities, --all or --rotate")

    if a.max_minutes:
        tm = threading.Timer(a.max_minutes * 60, lambda: nd.STOP.__setitem__("flag", True))
        tm.daemon = True
        tm.start()
    run_id = sb.start_run(cities if a.cities else ["rotation" if a.rotate else "all"])
    t0, total_d, total_p, done, msg, ok = time.time(), 0, 0, 0, "", True
    try:
        for city in cities:
            exists = os.path.exists(os.path.join(a.work, nd.safe_name(city) + ".csv"))
            args = nd.build_parser().parse_args(["--out", a.work, "--years", str(a.years), "--rps", str(a.rps),
                                                 "--cities", city, "--base-url", a.base_url, "--plans-base", a.plans_base]
                                                + (["--update"] if exists else []) + (["--no-plans"] if a.no_plans else []))
            nd.log(f"=== {city} ({'update' if exists else 'first download'})")
            _, rows = nd.do_city(api, city, args, a.work)
            if rows is None:
                continue
            d = sb.upsert("deals", [deal_row(r, city) for r in rows])
            p = 0 if a.no_plans else sb.upsert("plans", plan_rows(os.path.join(a.work, "plans", nd.safe_name(city) + ".geojson"), city))
            total_d += d; total_p += p; done += 1
            nd.log(f"{city}: {d} deals and {p} plans written to the database")
            if a.rotate and not a.cities:
                json.dump({"next": order[city] + 1, "city": city, "at": time.strftime("%Y-%m-%d %H:%M")}, open(rot_path, "w"), ensure_ascii=False)
    except nd.Stopped:
        msg = "time budget reached - will continue next run. "
    except nd.Blocked as e:
        ok, msg = False, f"GovMap refused: {e}. "
    except Exception as e:  # report and fail the job so it shows red in GitHub
        ok, msg = False, f"{type(e).__name__}: {e}. "
    finally:
        nd.STOP["flag"] = True  # stop the timer thread's effect for any late call
        msg += f"{done} cities, {total_d} deals, {total_p} plans in {round((time.time() - t0) / 60, 1)} min"
        nd.log(msg)
        try:
            sb.finish_run(run_id, total_d, total_p, ok, msg)
        except Exception as e:
            nd.log(f"could not write the run log: {e}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
