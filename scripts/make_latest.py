"""Build data/od/latest.json: the most recent deals across all cities, for the home page feed."""
import json, os, sys
base = sys.argv[1] if len(sys.argv) > 1 else "data/od"
idx = json.load(open(os.path.join(base, "index.json"), encoding="utf-8"))
out = []
for c in idx["cities"]:
    j = json.load(open(os.path.join(base, c["f"] + ".json"), encoding="utf-8"))
    for x in j["rows"][:40]:  # rows are sorted newest first
        out.append([x[0], j["city"], j["streets"][x[6]], x[1], x[2], x[3], j["types"][x[8]]])
out.sort(key=lambda r: -r[0])
out = out[:400]
json.dump({"cols": ["d", "city", "street", "price", "area", "floor", "pt"], "rows": out}, open(os.path.join(base, "latest.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
print(len(out), out[0][:3], out[-1][:3])
