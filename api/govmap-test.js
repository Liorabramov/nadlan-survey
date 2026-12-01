// Diagnostic: can Vercel's servers reach GovMap's open real-estate API?
// Open in a browser:  /api/govmap-test            (default: חדרה)
//                     /api/govmap-test?q=הרצל 10 חדרה&r=300
// Read-only. No keys, no database, no personal data.
const BASE = process.env.GOVMAP_BASE || 'https://www.govmap.gov.il/api';
const HDR = {
  'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
  'Accept': 'application/json', 'Content-Type': 'application/json',
  'Referer': 'https://www.govmap.gov.il/', 'Origin': 'https://www.govmap.gov.il'
};

async function call(steps, name, url, opts = {}) {
  const t0 = Date.now(), ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), 9000);
  const step = { step: name, url: url.replace(BASE, 'govmap') };
  try {
    const r = await fetch(url, { ...opts, headers: HDR, signal: ctl.signal });
    const text = (await r.text()).replace(/^﻿/, '');
    step.http = r.status; step.ms = Date.now() - t0;
    if (text.trimStart().startsWith('<')) { step.ok = false; step.problem = 'התקבל דף HTML במקום נתונים – כנראה חסימה'; step.preview = text.slice(0, 200); steps.push(step); return null; }
    step.ok = r.ok; if (!r.ok) step.preview = text.slice(0, 200);
    steps.push(step);
    return r.ok && text.trim() ? JSON.parse(text) : null;
  } catch (e) {
    step.ok = false; step.ms = Date.now() - t0;
    step.problem = e.name === 'AbortError' ? 'אין תשובה תוך 9 שניות' : String(e.cause?.code || e.message);
    steps.push(step); return null;
  } finally { clearTimeout(timer); }
}

module.exports = async (req, res) => {
  const u = new URL(req.url, 'http://x');
  const q = (u.searchParams.get('q') || 'חדרה').slice(0, 80);
  const radius = Math.min(1000, Math.max(50, +u.searchParams.get('r') || 300));
  const steps = [];
  const out = { query: q, radius_m: radius, vercel_region: process.env.VERCEL_REGION || 'local', time: new Date().toISOString(), steps };

  const ac = await call(steps, '1. איתור כתובת', BASE + '/search-service/autocomplete',
    { method: 'POST', body: JSON.stringify({ searchText: q, language: 'he', isAccurate: false, maxResults: 10 }) });
  let pt = null;
  for (const r of (ac && ac.results) || []) {
    const m = String(r.shape || '').match(/POINT\(([-\d.]+)\s+([-\d.]+)\)/);
    if (m) { pt = { x: +m[1], y: +m[2], found: r.text }; break; }
  }
  if (pt) {
    out.found = pt.found;
    const polys = await call(steps, '2. אזורי עסקאות סביב הנקודה', `${BASE}/real-estate/deals/${pt.x.toFixed(2)},${pt.y.toFixed(2)}/${radius}`);
    const list = (Array.isArray(polys) ? polys : []).map(p => ({ id: p.polygon_id ?? p.polygonId, n: +(p.dealscount || 0) })).filter(p => p.id != null).sort((a, b) => b.n - a.n);
    if (list.length) {
      let d = await call(steps, '3. עסקאות בשכונה', `${BASE}/real-estate/neighborhood-deals/${encodeURIComponent(list[0].id)}`);
      if (d && !Array.isArray(d)) d = d.data;
      if (Array.isArray(d)) {
        out.deals_found = d.length;
        out.sample = d.slice(0, 5).map(x => ({ date: x.dealDate, price: x.dealAmount, area: x.assetArea, rooms: x.assetRoomNum, floor: x.floorNo, street: x.streetNameHeb, house: x.houseNum, hood: x.neighborhood, city: x.settlementNameHeb }));
      }
    }
  }
  out.verdict = out.deals_found > 0 ? 'עובד: השרתים של Vercel מקבלים עסקאות מ-GovMap'
    : steps.some(s => s.ok === false) ? 'לא עובד מכאן: ראה את השלב שנכשל ב-steps'
    : 'GovMap ענה, אבל לא נמצאו עסקאות לחיפוש הזה – נסה כתובת אחרת';
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  res.setHeader('Cache-Control', 'no-store');
  res.statusCode = 200;
  res.end(JSON.stringify(out, null, 2));
};
