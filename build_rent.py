#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rent_db.json -> docs/index.html, reusing the buy report's template (build.TPL)."""
import json, os, re
from datetime import datetime

import build
from scan_rent import DB, HERE, JST, SOURCES

DIRS = {"南": "South", "南東": "South-East", "南西": "South-West", "東": "East",
        "西": "West", "北": "North", "北東": "North-East", "北西": "North-West"}


def load():
    groups = {}
    for r in json.load(open(DB, encoding="utf-8")).values():
        if r.get("gone"):
            continue
        # the same room reposted by several agents or portals
        groups.setdefault((r["ward"], r["area"], r["floor"], r["rent"] + r["mgmt"]), []).append(r)
    rows = []
    for g in groups.values():
        g.sort(key=lambda r: (not r.get("detail_ok"), -r["score"]))
        r = g[0]
        rows.append({
            **{k: r.get(k) for k in ("id", "url", "name", "ward", "address", "area", "layout",
                                     "floor", "year", "walk", "score", "verdict", "kill",
                                     "warn", "plus", "source", "rent", "mgmt", "deposit",
                                     "keymoney")},
            "wardJp": build.WARD_JP.get(r["ward"], ""), "price": r["total"],
            "extras": r.get("extras", 0), "extrasText": r.get("extras_text", ""),
            "ppm": round(r["total"] / r["area"]),
            "dirLabel": DIRS.get(r.get("direction"), ""),
            "station": f"{build.en_station(r['station'], False)} · {r['walk']} min walk",
            "stationJp": r["station"], "blurb": r.get("conditions", ""),
            "first": min(x["first_seen"] for x in g)[:10],
            "agents": len(g), "sources": sorted({x["source"] for x in g}),
        })
    return sorted(rows, key=lambda r: -r["score"])


FACTS = r"""  if (d.area)   facts.push(`<span class="f"><b>${d.area}</b> m²</span>`);
  if (d.layout) facts.push(`<span class="f">${esc(d.layout)}</span>`);
  if (d.floor)  facts.push(`<span class="f">${d.floor}F</span>`);
  if (d.dirLabel) facts.push(`<span class="f">${d.dirLabel} facing</span>`);
  if (d.year)   facts.push(`<span class="f">Built ${d.year}</span>`);
  facts.push(`<span class="f">Rent ¥${d.rent.toLocaleString()} + fees ¥${(d.mgmt + d.extras).toLocaleString()}</span>`);
  facts.push(`<span class="f">Deposit ${esc(d.deposit)} · Key money ${esc(d.keymoney)}</span>`);
  if (d.extrasText) facts.push(`<span class="f" title="${esc(d.extrasText).replace(/"/g,'&quot;')}">Other fees (hover)</span>`);
  if (d.agents > 1) facts.push(`<span class="f">${d.agents} listings of this room</span>`);
"""


def template():
    t = build.TPL

    def sub(old, new):
        nonlocal t
        assert old in t, f"template changed: {old[:60]}"
        t = t.replace(old, new)

    a, b = t.index("  if (d.area)   facts.push"), t.index("  const fl = [...d.plus")
    t = t[:a] + FACTS + "\n" + t[b:]
    sub("Tokyo Apartment Watch", "Tokyo Rental Watch")
    sub("Buy · budget ¥40,000,000 · Sumida &amp; Koto first",
        "Rent · ¥130,000/month all in · 30 m²+ · Sumida, Koto &amp; central first")
    sub(">Near-misses<", ">Elevator not listed<")
    sub(">Near-miss<", ">Elevator not listed<")
    sub(">Clean matches<", ">With elevator<")
    sub('<button data-v="all" class="on">All</button>', '<button data-v="all" class="on">With elevator</button>')
    sub('<button data-v="match">Matches</button>', "")
    sub("return d.verdict !== 'reject' || s === 1;", "return d.verdict === 'match' || s === 1;")
    sub("'apt-flags-v1'", "'rent-flags-v1'")
    sub("'apt-prefs-v1'", "'rent-prefs-v1'")
    sub("n == null ? '\u2014' : '¥' + (n * 10000).toLocaleString()",
        "n == null ? '\u2014' : '¥' + n.toLocaleString()")
    sub("d.price >= pmin * 100", "d.price >= pmin * 1000")
    sub("d.price <= pmax * 100", "d.price <= pmax * 1000")
    sub("Array.from({length: 21}, (_, i) => 10 + i * 2).map(m => `<option value=\"${m}\">¥${m}M</option>`)",
        "Array.from({length: 9}, (_, i) => 50 + i * 10).map(m => `<option value=\"${m}\">¥${m}k</option>`)")
    t = re.sub(r"<footer>.*?</footer>", lambda m: "<footer>\n  Sources: " + ", ".join(SOURCES) +
               ". Price = rent + management fee + fixed monthly fees found on the listing page."
               " Deposit and key money are not counted. Check foreigner and child conditions with the agent."
               "\n</footer>", t, flags=re.S)
    return t


def main():
    rows = load()
    data = json.dumps(rows, ensure_ascii=False).replace("</", "<\\/")
    out = (template().replace("__DATA__", data).replace("__SEED__", "{}")
           .replace("__TS__", datetime.now(JST).strftime("%Y-%m-%d %H:%M")))
    open(os.path.join(HERE, "docs", "index.html"), "w", encoding="utf-8").write(out)
    print(f"docs/index.html written - {len(rows)} live rentals")


if __name__ == "__main__":
    main()
