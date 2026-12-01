"""Split the open 'nadlan' CSV (odata.org.il, CC BY) into small per-city JSON files for the web app.

Usage: python scripts/build_odata.py part-1.csv data/od
Keeps residential deals only. Room counts are not in the source file, so they are estimated from area (flag 'e').
"""
import csv, json, os, re, sys, unicodedata
from collections import defaultdict

RESID = re.compile(r"דירה|קוטג|בית בודד|וילה|פנטהאוז|דופלקס|מגורים$|^מגורים|דירת גן|דירת גג")
EXCL = re.compile(r"קרקע|נופש|דיור מוגן|מסחרי|משרד|קבוצת רכישה")
ORD = {"מרתף": -1, "קרקע": 0, "ראשונה": 1, "שניה": 2, "שנייה": 2, "שלישית": 3, "רביעית": 4, "חמישית": 5, "שישית": 6, "שביעית": 7,
       "שמינית": 8, "תשיעית": 9, "עשירית": 10, "אחת עשרה": 11, "שתים עשרה": 12, "שתיים עשרה": 12, "שלוש עשרה": 13, "ארבע עשרה": 14,
       "חמש עשרה": 15, "שש עשרה": 16, "שבע עשרה": 17, "שמונה עשרה": 18, "תשע עשרה": 19, "עשרים": 20}
LET = {"א": 1, "ב": 2, "ג": 3, "ד": 4, "ה": 5, "ו": 6, "ז": 7, "ח": 8, "ט": 9}

def floor_of(t):
    if not t: return None
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Cf").strip()
    m = re.search(r"-?\d+", t)
    if m: return int(m.group())
    if t in LET: return LET[t]
    best = None
    for w in sorted(ORD, key=len, reverse=True):
        i = t.find(w)
        if i >= 0 and (best is None or i < best[0]): best = (i, ORD[w])
    return best[1] if best else None

def rooms_est(a):
    return 2 if a < 55 else 3 if a < 85 else 4 if a < 115 else 5 if a < 148 else 6

def num(x):
    try: return float(str(x).replace(",", "").strip())
    except Exception: return None

def main(src, out):
    os.makedirs(out, exist_ok=True)
    by = defaultdict(list)
    with open(src, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            pt = (r.get("dealnaturedescription") or "").strip()
            if not pt or not RESID.search(pt) or EXCL.search(pt): continue
            price, area = num(r.get("dealamount")), num(r.get("dealnature"))
            if not price or price < 100000 or not area or not (15 <= area <= 1500): continue
            d = (r.get("dealdatetime") or "")[:10].replace("-", "")
            if not d.isdigit(): continue
            yb = num(r.get("buildingyear")) or num(r.get("yearbuilt"))
            fl = num(r.get("buildingfloors"))
            by[r["city_name"].strip()].append([int(d), int(price), round(area, 1), floor_of(r.get("floorno")),
                int(fl) if fl and fl < 100 else None, int(yb) if yb and 1850 < yb < 2035 else None,
                (r.get("street") or "").strip(), (r.get("gush") or "").strip(), pt, 1 if r.get("type") == "2" else 0])
    index = []
    for i, (city, rows) in enumerate(sorted(by.items(), key=lambda kv: -len(kv[1]))):
        rows.sort(key=lambda x: -x[0])
        streets = sorted({x[6] for x in rows}); types = sorted({x[8] for x in rows})
        si = {s: k for k, s in enumerate(streets)}; ti = {s: k for k, s in enumerate(types)}
        packed = [[x[0], x[1], x[2], x[3], x[4], x[5], si[x[6]], x[7], ti[x[8]], x[9]] for x in rows]
        fid = f"c{i:03d}"
        with open(os.path.join(out, fid + ".json"), "w", encoding="utf-8") as g:
            json.dump({"city": city, "cols": ["d", "price", "area", "floor", "floors", "year", "st", "gush", "pt", "t2"],
                       "streets": streets, "types": types, "rows": packed}, g, ensure_ascii=False, separators=(",", ":"))
        index.append({"c": city, "f": fid, "n": len(rows), "from": rows[-1][0], "to": rows[0][0]})
    with open(os.path.join(out, "index.json"), "w", encoding="utf-8") as g:
        json.dump({"source": "מאגר עסקאות הנדל\"ן (odata.org.il, nadlan, part 1)", "license": "CC BY",
                   "url": "https://www.odata.org.il/dataset/nadlan", "rooms": "estimated from area", "cities": index},
                  g, ensure_ascii=False, separators=(",", ":"))
    print(len(index), "cities,", sum(c["n"] for c in index), "deals")

if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
