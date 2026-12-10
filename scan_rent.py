#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tokyo rental scanner -> rent_db.json  (SUUMO, CHINTAI, ABLE, Livable, Century21)

`python scan_rent.py` runs a scan; `python scan_rent.py test` runs the self-check.
"""
import html, json, os, re, sys, time, random
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

import requests

from build import WARD_JP

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "rent_db.json")
JST = timezone(timedelta(hours=9))

BUDGET = 130_000          # rent + 管理費/共益費 + other monthly fees
MIN_AREA, MIN_AREA_1DK = 30.0, 35.0
MAX_WALK = 15
PURGE_DAYS = 7
SUUMO_MINUTES = 30        # its five-minute block waits must not stall a whole cycle
SUUMO_UNTIL = float("inf")
# the cloud kills a command at 90 minutes, so a cycle must end and save well before
LIST_MINUTES, DETAIL_MINUTES = 40, 60
LIST_UNTIL = DETAIL_UNTIL = float("inf")

# code -> (english, tier, suumo slug).  Tier 3 wards only count near a big station.
WARDS = {
    "13107": ("Sumida", 1, "sumida"), "13108": ("Koto", 1, "koto"),
    "13101": ("Chiyoda", 2, "chiyoda"), "13102": ("Chuo", 2, "chuo"),
    "13103": ("Minato", 2, "minato"), "13104": ("Shinjuku", 2, "shinjuku"),
    "13105": ("Bunkyo", 2, "bunkyo"), "13106": ("Taito", 2, "taito"),
    "13113": ("Shibuya", 2, "shibuya"),
    "13109": ("Shinagawa", 3, "shinagawa"), "13110": ("Meguro", 3, "meguro"),
    "13111": ("Ota", 3, "ota"), "13114": ("Nakano", 3, "nakano"),
    "13116": ("Toshima", 3, "toshima"), "13117": ("Kita", 3, "kita"),
    "13118": ("Arakawa", 3, "arakawa"), "13121": ("Adachi", 3, "adachi"),
    "13122": ("Katsushika", 3, "katsushika"), "13123": ("Edogawa", 3, "edogawa"),
}
HUBS = ("北千住 日暮里 西日暮里 赤羽 王子 田端 駒込 巣鴨 大塚 池袋 中野 目黒 恵比寿 五反田 大崎 品川 大井町 蒲田 "
        "南千住 町屋 綾瀬 西新井 金町 亀有 青砥 京成高砂 新小岩 小岩 平井 船堀 西葛西 葛西 一之江 瑞江").split()

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "ja,en;q=0.8"})
    return s


def get(s, url, tries=3):
    if "suumo.jp" in url:
        tries = 2
        if time.time() > SUUMO_UNTIL:
            raise IOError("SUUMO time budget used up")
    for i in range(tries):
        try:
            r = s.get(url, timeout=45)
            if r.status_code == 200:
                r.encoding = "utf-8"
                time.sleep(random.uniform(0.8, 1.4))
                return r.text
            err = f"HTTP {r.status_code}"
            if r.status_code == 404:
                break  # retrying a missing page is pointless
        except requests.RequestException as e:
            err = type(e).__name__
        if i + 1 < tries:
            # SUUMO's block lifts only after about five quiet minutes
            time.sleep(300 if "suumo.jp" in url else 4 * (i + 1))
    raise IOError(f"{err} {url}")


class Partial(IOError):
    """A page failed after some were read: keep those rows, but delist nothing."""

    def __init__(self, rows, why):
        super().__init__(why)
        self.rows = rows


# ------------------------------------------------------------- small parsers --
def txt(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def one(pat, s):
    m = re.search(pat, s, re.S)
    return txt(m.group(1)) if m else ""


def yen(s):
    """'9.3万円' / '15,000円' / '7万' -> int yen; '-' / 'なし' -> 0"""
    s = re.sub(r"[,\s]", "", s or "")
    m = re.search(r"([\d.]+)万", s)
    if m:
        return int(round(float(m.group(1)) * 10000))
    m = re.search(r"(\d+)円", s)
    return int(m.group(1)) if m else 0


def num(pat, s):
    m = re.search(pat, s or "")
    return float(m.group(1)) if m else None


def floor_of(s):
    if not s or "地下" in s or re.match(r"\s*B", s):
        return 0 if s else None
    m = re.search(r"(\d+)\s*階(?!建)", s)
    return int(m.group(1)) if m else None


def year_of(s):
    m = re.search(r"(\d{4})年", s or "")
    if m:
        return int(m.group(1))
    if "新築" in (s or "") or "年未満" in (s or ""):
        return datetime.now(JST).year
    m = re.search(r"築\s*(\d+)\s*年", s or "")
    return datetime.now(JST).year - int(m.group(1)) if m else None


def walk_of(stations):
    """Shortest walk from a station; bus legs do not count."""
    ws = [(int(m.group(1)), s) for s in stations if "バス" not in s and "車" not in s
          for m in [re.search(r"歩\s*(\d+)\s*分", s)] if m]
    return min(ws) if ws else (None, "")


def norm_layout(s):
    s = txt(s).translate(str.maketrans("１２３４５ＲＫＤＬＳ", "12345RKDLS"))
    return "1R" if "ワンルーム" in s else s


def rec(source, ward, rid, url, name, address, stations, rent, mgmt, deposit,
        keymoney, layout, area, floor, year, **extra):
    walk, line = walk_of(stations)
    hub = next((h for s in stations if (walk_of([s])[0] or 99) <= 8
                for h in HUBS if re.search(rf"[「/ ]?{h}(駅|」|\s|$)", s)
                and not re.search(rf"[一-龠]{h}", s)), "")
    # the user wants Kachidoki: any station line, not only the nearest one
    kachidoki = "勝どき" in address or any("勝どき" in s and (walk_of([s])[0] or 99) <= MAX_WALK
                                          for s in stations)
    return {"kachidoki": kachidoki, "id": f"{source}_{rid}", "source": source, "ward_code": ward,
            "ward": WARDS[ward][0], "url": url, "name": name, "address": address,
            "station": line, "walk": walk, "hub": hub, "rent": rent, "mgmt": mgmt,
            "deposit": deposit or "-", "keymoney": keymoney or "-",
            "layout": norm_layout(layout), "area": area, "floor": floor,
            "year": year, **extra}


def in_scope(r):
    """Cheap filters on list data; anything failing here is never stored."""
    lay = r["layout"]
    return bool(r["rent"] and r["area"]
                and r["rent"] + r["mgmt"] <= BUDGET
                and r["area"] >= (MIN_AREA_1DK if re.fullmatch(r"1S?DK(\+S)?", lay) else MIN_AREA)
                and not re.fullmatch(r"1R|1S?K(\+S)?", lay)
                and r["walk"] is not None and r["walk"] <= MAX_WALK
                and (WARDS[r["ward_code"]][1] < 3 or r["hub"]))


# ---------------------------------------------------------------- sources -----
# Each returns every listing it can see in one ward and raises on a failed page.
def suumo(s, w):
    base = f"https://suumo.jp/chintai/tokyo/sc_{WARDS[w][2]}/?ct=13.0&mb=30&et=15&pc=50"
    out, seen = [], set()
    for page in range(1, 80):
        time.sleep(6)  # SUUMO answers 503 to anything faster
        try:
            h = get(s, f"{base}&page={page}")
        except IOError as e:
            raise Partial(out, e) if out else e
        rows = parse_suumo(h, w)
        new = [r for r in rows if r["id"] not in seen]
        if not new:
            if page == 1 and "cassetteitem" not in h:
                raise IOError("no listings in page 1 (layout changed or blocked)")
            return out
        seen.update(r["id"] for r in new)
        out += new
    return out


def parse_suumo(h, w):
    out = []
    for b in h.split('<div class="cassetteitem">')[1:]:
        name = one(r'cassetteitem_content-title">(.*?)<', b)
        address = one(r'cassetteitem_detail-col1">(.*?)</li>', b)
        stations = [txt(x) for x in re.findall(r'cassetteitem_detail-text"[^>]*>(.*?)</div>', b, re.S)]
        age = one(r'cassetteitem_detail-col3">(.*?)</li>', b)
        for row in re.findall(r"<tbody>(.*?)</tbody>", b, re.S):
            m = re.search(r'href="(/chintai/(j?n?c?_?\d+)/[^"]*)"', row)
            if not m:
                continue
            cells = [txt(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            out.append(rec(
                "SUUMO", w, m.group(2), "https://suumo.jp" + html.unescape(m.group(1)),
                name, address, stations,
                yen(one(r'price--rent">(.*?)</span></span>|price--rent">(.*?)</span>', row)
                    or one(r'price--rent">(.*?)</span>', row)),
                yen(one(r'price--administration">(.*?)</span>', row)),
                one(r'price--deposit">(.*?)</span>', row),
                one(r'price--gratuity">(.*?)</span>', row),
                one(r'cassetteitem_madori">(.*?)</span>', row),
                num(r"([\d.]+)\s*m", one(r'cassetteitem_menseki">(.*?)</span>', row)),
                floor_of(next((c for c in cells if re.fullmatch(r"[B\d\-]+階", c)), "")),
                year_of(age)))
    return out


def chintai(s, w):
    out, seen = [], set()
    for page in range(1, 80):
        h = get(s, f"https://www.chintai.net/list/area/tokyo/{w}/?ct=130&sf=30&p={page}")
        new = [r for r in parse_chintai(h, w) if r["id"] not in seen]
        if not new:
            if page == 1 and "p-property-list__count" not in h:
                raise IOError("no result count (layout changed or blocked)")
            return out
        seen.update(r["id"] for r in new)
        out += new
        if 'rel="next"' not in h:
            return out
    return out


def parse_chintai(h, w):
    out = []
    for b in h.split('<section class="c-building">')[1:]:
        name = one(r'c-building__name">(.*?)</h2>', b)
        address = one(r'meta-icon--area"[^>]*></span>\s*<p class="c-building__meta-text">(.*?)</p>', b)
        stations = [txt(a) + " " + txt(c) for a, c in re.findall(
            r'meta-station">(.*?)</span>\s*<span class="c-building__meta-walk">(.*?)</span>', b, re.S)]
        age = one(r'meta-row--corporate">(.*?)</p>', b)
        for a in re.findall(r'<article class="c-cassette-list">(.*?)</article>', b, re.S):
            m = re.search(r'href="/detail/bk/(\w+)/"', a)
            if not m:
                continue
            dep = [txt(x) for x in re.findall(r'deposit-text[^>]*>(.*?)</span>\s*</div>', a, re.S)]
            out.append(rec(
                "CHINTAI", w, m.group(1), f"https://www.chintai.net/detail/bk/{m.group(1)}/",
                name, address, stations,
                yen(one(r'price-num">(.*?)</span>', a) + "万"),
                yen(one(r'price-sub">(.*?)</p>', a)),
                *(dep + ["", ""])[:2],
                one(r'c-cassette-list__spec">\s*<span>(.*?)</span>', a),
                num(r"([\d.]+)", one(r'area-num">(.*?)</span>', a)),
                floor_of(one(r'c-cassette-list__room">(.*?)</div>', a)),
                year_of(age), **({"elevator": True} if "#エレベーター<" in a else {})))
    return out


def able(s, w):
    base = f"https://www.able.co.jp/tokyo/area/{w}/list/"
    out, seen = [], set()
    # /foreigner/ and /elevator/ are ABLE's own filters: they tag rows of the full list
    for path, tag in ((base + "?p=3&o=&i={}", None), (base + "foreigner/?p=3&o=&i={}", "foreign_ok"),
                      (base + "elevator/?p=3&o=&i={}", "elevator")):
        for page in range(1, 120):
            try:
                h = get(s, path.format(page))
            except IOError as e:
                if "HTTP 404" in str(e) and page > 1:
                    break  # ABLE answers 404 past the last page
                raise
            rows = parse_able(h, w)
            if tag:
                ids = {r["id"] for r in rows}
                for r in out:
                    if r["id"] in ids:
                        r[tag] = True
                new = [i for i in ids if (tag, i) not in seen]
                seen.update((tag, i) for i in new)
            else:
                new = [r for r in rows if r["id"] not in seen]
                seen.update(r["id"] for r in new)
                out += new
            if not new:
                break
        if not tag and not out and "m-list_cassette" not in h:
            raise IOError("no listings (layout changed or blocked)")
    return out


def parse_able(h, w):
    out = []
    for b in re.split(r'<(?:div|section) class="m-list_cassette', h)[1:]:
        name = one(r'js-detailLinkUrl"[^>]*>(.*?)</a>', b)
        address = one(r"<th>住所</th>\s*<td>(.*?)<p", b) or one(r"<th>住所</th>\s*<td>(.*?)</td>", b)
        stations = [txt(x) for x in re.findall(r"<li>((?:(?!</li>).)*?徒歩(?:(?!</li>).)*)</li>", b, re.S)]
        age = one(r"<th>築年</th>\s*<td>(.*?)</td>", b)
        for row in re.split(r'<tr class="detail-inner">', b)[1:]:
            m = re.search(r'data-bkKey="(\d+)"', row)
            if not m:
                continue
            tds = re.findall(r'<td class="(?:floar|price|layout)[^"]*">(.*?)</td>', row, re.S)
            if len(tds) < 4:
                continue
            fl, money, dep, lay = tds[:4]
            money, dep, lay = ([txt(x) for x in re.split(r"<br\s*/?>", t)] + [""]
                               for t in (money, dep, lay))
            out.append(rec(
                "ABLE", w, m.group(1),
                f"https://www.able.co.jp/detail/Detail.do?bk={m.group(1)}&prefkey=tokyo",
                name, address, stations, yen(money[0].replace(" ", "")), yen(money[1]),
                dep[0], dep[1], lay[0], num(r"([\d.]+)", lay[1]), floor_of(txt(fl)), year_of(age)))
    return out


def livable(s, w):
    out, seen = [], set()
    for page in range(1, 80):
        h = get(s, f"https://www.livable.co.jp/chintai/tokyo/a{w}/?page={page}")
        m = re.search(r'id="__NEXT_DATA__"[^>]*>(.*?)</script>', h, re.S)
        if not m:
            raise IOError("no __NEXT_DATA__ (layout changed or blocked)")
        new = [o for o in json.loads(m.group(1))["props"]["pageProps"].get("propertyList", [])
               if o["propertyCd"] not in seen]
        if not new:
            return out
        for o in new:
            seen.add(o["propertyCd"])
            det = [txt(x).replace("m 2", "m2") for x in o.get("propertyDetail", [])]
            find = lambda pat: next((x for x in det if re.search(pat, x)), "")
            dep = re.search(r"敷金\s*(\S+)\s*礼金\s*(\S+)", find("礼金"))
            area = num(r"([\d.]+)\s*(?:m|㎡)", find(r"^[\d.]+\s*(m|㎡)"))
            fl = re.search(r"の(.*?)部分", find("部分"))
            pm = o.get("priceModel", {})
            out.append(rec(
                "Livable", w, o["propertyCd"],
                "https://www.livable.co.jp/chintai/" + o["propertyCd"] + "/",
                o.get("propertyName", ""), o.get("address", ""), o.get("access", []),
                pm.get("rent") or 0, pm.get("manageCost") or 0,
                dep.group(1) if dep else "", dep.group(2) if dep else "",
                find(r"^(ワンルーム|\d\S*[KR])$"), area,
                floor_of(fl.group(1)) if fl else None, year_of(find("築"))))
    return out


def century21(s, w):
    # ponytail: first page only (the working pagination parameter is unknown;
    # wards show under ten rentals here).  Revisit if a page ever comes back full.
    h = get(s, f"https://www.century21.jp/rent/tokyo/a_{w}")
    out = []
    for b in h.split('card--property-detail--name-link"')[1:]:
        m = re.search(r"/rent/tokyo/\d+/detail/([\w-]+)", b) or re.search(r"/detail/([\w-]+)", b)
        if not m:
            continue
        f = lambda k: one(rf"<dt[^>]*>\s*{k}\s*</dt>\s*<dd[^>]*>(.*?)</dd>", b)
        dep = (f("敷金/礼金") + "/").split("/")
        out.append(rec(
            "Century21", w, m.group(1), f"https://www.century21.jp/rent/tokyo/{w}/detail/{m.group(1)}",
            one(r"^[^>]*>(.*?)</a>", b), f("所在地"),
            [txt(x) for x in re.split(r"<br\s*/?>", (re.search(r"最寄り駅\s*</dt>\s*<dd[^>]*>(.*?)</dd>", b, re.S) or [None, ""])[1])],
            yen(one(r'card--property--price"><b>(.*?)</b>', b)),
            yen(one(r'price--management">（管理費(.*?)）', b)),
            dep[0], dep[1], f("間取り"), num(r"([\d.]+)", f("建物/専有面積")),
            floor_of((f("階数").split("/")[0] + "階") if f("階数") else ""), year_of(f("築年月"))))
    return out


UR_API = "https://chintai.r6.ur-net.go.jp/chintai/api/"
UR_CACHE = []


def ur_post(s, path, data):
    r = s.post(UR_API + path, data=data, timeout=45, headers={"Referer": "https://www.ur-net.go.jp/"})
    r.raise_for_status()
    time.sleep(random.uniform(0.5, 1.0))
    return r.json() or []


def ur(s, w):
    """UR public housing: no key money or agent fee, open to foreign residents."""
    if not UR_CACHE:
        for area in ("01", "02", "03", "04", "05"):
            UR_CACHE.extend(ur_post(s, "bukken/search/list_bukken/",
                                    {"mode": "area", "tdfk": "13", "area": area, "pageIndex": "0"}))
        if not UR_CACHE:
            raise IOError("empty building list")
    out = []
    for b in UR_CACHE:
        if b["skcs"] != build_ward_jp(w) or not b.get("roomCount"):
            continue
        shisya, rest = b["id"].split("_")
        stations = [txt(x).replace("｢", "「").replace("｣", "」")
                    for x in re.findall(r"<li>(.*?)</li>", b.get("access", ""), re.S)]
        for page in range(10):
            rooms = ur_post(s, "bukken/detail/detail_bukken_room/",
                            {"shisya": shisya, "danchi": rest[:3], "shikibetu": rest[3:],
                             "orderByField": "0", "orderBySort": "0", "pageIndex": str(page)})
            for o in rooms:
                out.append(rec(
                    "UR", w, b["id"] + "_" + o["id"],
                    "https://www.ur-net.go.jp" + o["roomDetailLink"], f"{b['name']} {o['name']}",
                    "東京都" + b["skcs"] + " " + b["name"], stations, yen(o["rent"]), yen(o["commonfee"]),
                    o.get("shikikin", ""), "なし", o["type"],
                    num(r"([\d.]+)", html.unescape(o["floorspace"])), floor_of(o["floor"]), None,
                    foreign_ok=True, detail_ok=True))
            if not rooms or len(out) >= int(rooms[0].get("allCount") or 0):
                break
    return out


def build_ward_jp(w):
    return WARD_JP[WARDS[w][0]]


SOURCES = {"UR": ur, "SUUMO": suumo, "CHINTAI": chintai, "ABLE": able,
           "Livable": livable, "Century21": century21}


# ----------------------------------------------------------------- details ----
def fields(h):
    f = {}
    h = re.sub(r"<(script|style|nav|header|footer)\b.*?</\1>", " ", h, flags=re.S)
    for pat in (r"<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>",
                r"<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>",
                r'cell-label[^"]*"[^>]*>(.*?)</\w+>\s*<\w+ class="[^"]*cell-value[^"]*"[^>]*>(.*?)</\w+>'):
        for k, v in re.findall(pat, h, re.S):
            k, v = txt(k)[:20], txt(v)[:3000]
            if k and v and k not in f:
                f[k] = v
    # SUUMO lists equipment outside any table; bounded by the next heading so sidebars cannot match
    m = re.search(r"部屋の特徴・設備(?:\s*</\w+>)*?\s*</h\d>(.*?)<h\d", h, re.S)
    if m:
        f["部屋の特徴・設備"] = txt(m.group(1))[:3000]
    return f


def monthly_extras(s):
    """Fixed monthly charges written next to rent: '月額880円', '1,100円/月'."""
    s = re.sub(r"[,\s]", "", s)
    return sum(int(a or b) for a, b in re.findall(r"月額(\d{3,5})円|(\d{3,5})円[/／]月", s))


def apply_detail(r, f):
    pick = lambda *keys: " ".join(v for k, v in f.items() if any(x in k for x in keys))
    d = re.search(r"(南東|南西|北東|北西|南|北|東|西)", pick("向き", "方位"))
    r["direction"] = d.group(1) if d else ""
    contract = pick("契約", "借家")
    r["fixed_term"] = "定期" in contract
    cond = pick("条件", "備考", "特記")
    r["conditions"] = cond[:300]
    extras = pick("諸費用", "その他費用", "ほか", "月額費用")
    r["extras_text"] = extras[:300]
    r["extras"] = monthly_extras(extras)
    everything = " ".join(f.values())
    if re.search(r"エレベータ[ーｰ]?\s*[:：]?\s*(なし|無)", everything):
        r["no_elevator"] = True
    elif "エレベータ" in everything:
        r["elevator"] = True
    r["detail_ok"] = True


def fetch_details(rows):
    s = session()
    fails = 0
    for r in rows:
        if time.time() > DETAIL_UNTIL:
            return  # the rest are picked up by the next cycle
        if r["source"] == "SUUMO":
            time.sleep(6)
        try:
            apply_detail(r, fields(get(s, r["url"], tries=2)))
            fails = 0
        except IOError as e:
            fails += 1
            if fails >= 5:
                print(f"  {r['source']} details: giving up after 5 failures ({e})", flush=True)
                return


# ----------------------------------------------------------------- scoring ----
DIR_BONUS = {"南": 8, "南東": 6, "南西": 5, "東": 2, "西": 1}


def evaluate(r):
    kill, warn, plus = [], [], []
    total = r["rent"] + r["mgmt"] + r.get("extras", 0)
    r["total"] = total
    cond = r.get("conditions", "")
    if r.get("no_elevator"):
        kill.append("No elevator")
    elif r.get("elevator"):
        plus.append("Elevator")
    else:
        warn.append("Elevator not listed - ask before visiting")
    if total > BUDGET:
        kill.append(f"¥{total:,}/mo with extra fees")
    for pat, label in ((r"外国(人|籍)[^、。\s]{0,6}(不可|お断り)|日本(人|国籍)(のみ|限定)", "No foreigners"),
                       (r"(子供|子ども|小児|幼児)[^、。\s]{0,4}不可", "No children"),
                       (r"単身(者)?(限定|のみ|専用)", "Singles only"),
                       (r"(二人|2人|２人)入居[^、。\s]{0,2}不可", "One occupant only"),
                       (r"(女性|男性|学生|高齢者|法人)(限定|専用)|シェアハウス", "Restricted tenants")):
        if re.search(pat, cond):
            kill.append(label)
    if r.get("year") and r["year"] <= 2006:
        warn.append(f"Asbestos risk: built {r['year']} - ask for the survey")
    if not r.get("year"):
        warn.append("Build year unknown - ask about asbestos")
    if r.get("fixed_term"):
        warn.append("Fixed-term lease (定期借家)")
    if not r.get("detail_ok"):
        warn.append("Details not checked yet")
    if r.get("foreign_ok") or re.search(r"外国(人|籍)[^、。\s]{0,4}(可|相談|歓迎)", cond):
        plus.append("Foreigners accepted")
        r["foreign_ok"] = True
    if DIR_BONUS.get(r.get("direction"), 0) >= 5:
        plus.append("Sunny side")
    if r.get("kachidoki"):
        plus.insert(0, "NEAR KACHIDOKI")
    if r.get("hub"):
        plus.append(f"Near {r['hub']} station")
    if r["walk"] <= 5:
        plus.append(f"{r['walk']} min to station")
    if r["keymoney"] in ("-", "なし", "0"):
        plus.append("No key money")

    score = (50 + {1: 15, 2: 12, 3: 0}[WARDS[r["ward_code"]][1]]
             + min(14, (BUDGET - total) / 2500)
             + min(14, (r["area"] - 35) * 0.7)
             + (10 - r["walk"])
             + (5 if r.get("hub") else 0)
             + DIR_BONUS.get(r.get("direction"), 0)
             + (12 if r.get("foreign_ok") else 0)
             + (3 if "No key money" in plus else 0)
             - (6 if r.get("fixed_term") else 0)
             - (3 if r.get("year") and r["year"] <= 2006 else 0)
             + (25 if r.get("kachidoki") else 0)
             - 40 * len(kill))
    r.update(kill=kill, warn=warn, plus=plus, score=round(max(0, min(120, score)), 1),
             verdict="reject" if kill else "match" if r.get("elevator") else "watch")
    return r


# -------------------------------------------------------------------- main ----
def scan_source(name):
    s = session()
    rows, done, fails = [], set(), 0
    for w in WARDS:
        if time.time() > LIST_UNTIL:
            print(f"  {name} INCOMPLETE: out of time before {WARDS[w][0]}", flush=True)
            break
        try:
            got = [r for r in SOURCES[name](s, w) if in_scope(r)]
        except Partial as e:
            rows += [r for r in e.rows if in_scope(r)]
            print(f"  {name}/{WARDS[w][0]} INCOMPLETE: {e}", flush=True)
            fails = 0
            continue
        except Exception as e:  # one bad ward or site must not lose the others
            print(f"  {name}/{WARDS[w][0]} INCOMPLETE: {e}", flush=True)
            fails += 1
            if fails >= 3:
                print(f"  {name} INCOMPLETE: site unavailable, skipped", flush=True)
                break
            continue
        fails = 0
        rows += got
        done.add(w)
        print(f"  {name}/{WARDS[w][0]}: {len(got)}", flush=True)
    return name, rows, done


def merge(db, results, now):
    for name, rows, done in results:
        live = {r["id"] for r in rows}
        for r in rows:
            old = db.get(r["id"], {})
            db[r["id"]] = {**old, **r, "first_seen": old.get("first_seen", now),
                           "last_seen": now, "gone": False, "misses": 0}
        # a listing is gone only after two clean scans of its source+ward miss it
        for k, v in db.items():
            if v["source"] == name and v["ward_code"] in done and k not in live:
                v["misses"] = v.get("misses", 0) + 1
                v["gone"] = v["misses"] >= 2
    cutoff = (datetime.fromisoformat(now) - timedelta(days=PURGE_DAYS)).isoformat()
    for k in [k for k, v in db.items() if v["last_seen"] < cutoff]:
        del db[k]
    return db


def main():
    global SUUMO_UNTIL, LIST_UNTIL, DETAIL_UNTIL
    start = time.time()
    SUUMO_UNTIL = start + SUUMO_MINUTES * 60
    LIST_UNTIL, DETAIL_UNTIL = start + LIST_MINUTES * 60, start + DETAIL_MINUTES * 60
    args = sys.argv[1:]
    names = [n for n in SOURCES if n in args] or list(SOURCES)
    db = json.load(open(DB, encoding="utf-8")) if os.path.exists(DB) else {}
    now = datetime.now(JST).isoformat(timespec="seconds")
    with ThreadPoolExecutor(len(SOURCES)) as ex:
        merge(db, list(ex.map(scan_source, names)), now)

    todo = {}
    # best first: SUUMO only gets through some of its backlog each cycle
    for v in sorted(db.values(), key=lambda v: -evaluate(v)["score"]):
        if not v.get("gone") and not v.get("detail_ok") and "--no-details" not in args:
            todo.setdefault(v["source"], []).append(v)
    print(f"details to fetch: { {k: len(v) for k, v in todo.items()} }", flush=True)
    with ThreadPoolExecutor(len(SOURCES)) as ex:
        list(ex.map(fetch_details, todo.values()))

    for v in db.values():
        evaluate(v)
    tmp = DB + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)
    os.replace(tmp, DB)
    print(f"rent_db.json: {len(db)} total, {sum(not v['gone'] for v in db.values())} live")


def test():
    assert yen("9.3万円") == 93000 and yen("（15,000円）") == 15000 and yen("-") == 0
    assert floor_of("2階") == 2 and floor_of("12階建") is None and floor_of("地下1階") == 0
    assert walk_of(["A線 バス5分 歩2分", "B線/菊川駅 徒歩7分"])[0] == 7
    assert monthly_extras("町会費 月額200円、サポート1,100円/月、鍵交換22,000円") == 1300
    r = rec("t", "13123", "1", "u", "n", "a", ["JR総武線/小岩駅 徒歩4分"], 100000, 5000,
            "", "", "２ＤＫ", 40.0, 2, 1990)
    assert r["hub"] == "小岩" and in_scope(r), r
    assert rec("t", "13123", "1", "u", "n", "a", ["JR総武線/新小岩駅 徒歩4分"], 1, 0, "", "", "2K", 40, 1, 2000)["hub"] == "新小岩"
    assert not in_scope({**r, "layout": "1K"}) and not in_scope({**r, "layout": "1DK", "area": 34})
    assert not in_scope({**r, "rent": 128000})
    apply_detail(r, {"条件": "外国人不可", "契約期間": "定期借家 2年", "向き": "南"})
    evaluate(r)
    assert r["verdict"] == "reject" and r["fixed_term"] and r["direction"] == "南"
    db = merge({}, [("t", [r], {"13123"})], "2026-01-01T00:00:00+09:00")
    for day in ("02", "03"):
        merge(db, [("t", [], {"13123"})], f"2026-01-{day}T00:00:00+09:00")
    assert db["t_1"]["gone"]
    assert not merge(db, [], "2026-01-20T00:00:00+09:00")
    k = rec("t", "13102", "2", "u", "n", "東京都中央区晴海", ["A線/月島駅 徒歩12分", "大江戸線/勝どき駅 徒歩14分"],
            100000, 0, "", "", "1LDK", 40, 3, 2010)
    assert k["kachidoki"] and "NEAR KACHIDOKI" in evaluate(k)["plus"]
    e = {**r, "elevator": False}
    apply_detail(e, {"設備": "オートロック、エレベーター"})
    page = '<h2><span>部屋の特徴・設備</span></h2><ul><li>エレベーター</li></ul><h2>x</h2>'
    assert fields(page)["部屋の特徴・設備"] == "エレベーター"
    assert not fields("<h2>部屋の特徴・設備</h2><p>a</p><h2>近隣</h2>エレベーター")["部屋の特徴・設備"].count("エレベ")
    assert e["elevator"] and evaluate({**e, "conditions": ""})["verdict"] == "match"
    assert evaluate({**e, "elevator": False, "conditions": ""})["verdict"] == "watch"
    page = ('<section class="c-building"><article class="c-cassette-list">'
            '<a href="/detail/bk/X1/"></a></article></section>')
    row = parse_chintai(page, "13107")[0]
    old = {**row, "elevator": True, "detail_ok": True, "last_seen": "2026-01-01T00:00:00+09:00"}
    kept = merge({row["id"]: old}, [("CHINTAI", [row], set())], "2026-01-02T00:00:00+09:00")
    assert kept[row["id"]]["elevator"], "rescan erased the elevator"
    global SUUMO_UNTIL
    SUUMO_UNTIL = 0
    try:
        get(None, "https://suumo.jp/x")
        raise AssertionError("budget ignored")
    except IOError:
        pass
    global LIST_UNTIL
    LIST_UNTIL = 0
    assert scan_source("Century21")[1:] == ([], set()), "a late scan must not delist"
    print("ok")


if __name__ == "__main__":
    test() if "test" in sys.argv else main()
