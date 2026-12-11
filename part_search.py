"""Parametric part search: our requirements, not a vendor's shortlist.

WHAT IT DOES
  Reads a criteria file (TOML), pulls every matching DigiKey product (v4 keyword search, paged), applies the
  requirements to each product's parametric table, and ranks what passes by price at the build quantity, stock and
  lifecycle. Writes a Markdown table and a CSV next to the criteria file.
  "Parametric table" = the list of specs DigiKey keeps per product (supply voltage, package, memory size, ...).
  "Lifecycle" = whether the part is still active, or discontinued / end-of-life (those are rejected).

HOW TO RUN (from the project root)
  python tools/part_search.py hardware/<BOARD>/parts/boot_flash.toml [--env PATH] [--have parts.csv] [--pages 10]
  python tools/part_search.py <folder> --all     run every *.toml in the folder and write SUMMARY.md
  python tools/part_search.py <criteria.toml> --params   print the parameter names/sample values found, then stop
  --pages  max 50-result pages per keyword (default 6; DigiKey caps at 6, i.e. 300 results per search)
  --mouser N     also look up the top N passing MPNs on Mouser (stock, price at qty, Mouser P/N); default 0 = off
  python tools/part_search.py --mouser-lookup MPN [MPN ...]   Mouser stock / price for parts DigiKey doesn't list
  python tools/part_search.py --nexar-lookup MPN [MPN ...]    every authorized distributor's stock / price / lead time
         (Nexar = Octopart API). Quota-guarded: 1 matched part per MPN, results cached per day outside the repo
         (~/.cache/part_search/nexar.json), a local usage counter, and a hard stop at --nexar-budget (default 80).
  python tools/part_search.py --nexar-check   log in only (no parts matched, no quota used)
  python tools/part_search.py --element14-lookup MPN [MPN ...]  element14 / Newark / Farnell stock and price
         (ELEMENT14_API_KEY; store from ELEMENT14_STORE, default www.newark.com; basic key = 2 calls/s, 1,000/day)

  python tools/part_search.py --future-lookup MPN [MPN ...]     Future Electronics stock / price / lead time / MOQ
         (FUTURE_API_KEY, sent as x-orbweaver-licensekey; batch exact match, up to 300 MPNs per call;
         Future says API pricing is not an official quote)

  Credentials: DIGIKEY_CLIENT_ID / DIGIKEY_CLIENT_SECRET (and MOUSER_API_KEY for the Mouser options) from the
  environment, else from a .env file (--env, or $DIGIKEY_ENV_FILE). Values are never printed. Standard library only.
  Mouser's API has little parametric data, so Mouser is a stock / price cross-check, not a second parametric search.
  (Never paste the .env contents anywhere; error messages from DigiKey have the ID/secret redacted.)

PSEUDOCODE
  1. Load credentials; get an OAuth access token from DigiKey (a short-lived pass for the API calls).
  2. For each keyword: fetch up to --pages pages of 50 products (asking for in-stock only; if DigiKey rejects that
     filter, retry without it); drop duplicate MPNs (manufacturer part numbers).
  3. For each product, reject on the first failing check: not active, wrong category, a [must] rule,
     no stocked packaging buyable at qty. Count rejections by reason.
  4. Score the rest by [prefer] rules; sort: have-list first, then score, then unit price, then stock.
  5. Write <stem>_results.csv and <stem>_results.md (top 40 rows + the hand-check notes).
  6. With --all: run step 2-5 for every criteria file and write a SUMMARY.md with the top 3 of each.
  7. With --mouser N: batch the top N MPNs (10 per call, ~2 s apart: Mouser allows 30 calls / min) through Mouser's
     part-number search and add mouser_stock / mouser_price / mouser_pn columns.

Criteria file (see hardware/<BOARD>/parts/*.toml):
    keywords = "SPI NOR flash"          # DigiKey keyword search (broad on purpose; the rules below narrow it)
    category = "Memory"                 # optional: substring of the DigiKey category path
    qty = 25                            # build quantity: price break and stock check
    [must]                              # every rule must pass (unknown parameter = fail)
    "Voltage - Supply" = { covers = [3.0, 3.6] }       # the part's range must contain this range
    "Memory Size" = { max = "128Mbit" }                # numeric with units (k/M/G, bit/byte)
    "Package / Case" = { not_contains = ["BGA"] }
    "Memory Interface" = { contains = "SPI" }
    [prefer]                            # points added when a rule passes (ranking only)
    "Package / Case" = { contains = "8-SOIC", points = 2 }
    [notes]                             # requirements the parametric table can't express: checked by hand on the top rows
    reset_pin = "Dedicated RESET# pin (datasheet pinout)"

--have: a CSV with an MPN column (carry-over parts from earlier boards, later an InvenTree export). Matches rank
first.

Copied from Series-Infra tools/part_search.py (7e154ee) and generalized for the template (2026-11-24): credentials path from DIGIKEY_ENV_FILE.
"""
import argparse, csv, json, os, pathlib, re, sys, time, tomllib, urllib.error, urllib.parse, urllib.request

TOKEN_URL = "https://api.digikey.com/v1/oauth2/token"
SEARCH_URL = "https://api.digikey.com/products/v4/search/keyword"
# AGENT: where the DigiKey app credentials (.env with DIGIKEY_CLIENT_ID / DIGIKEY_CLIENT_SECRET) live on this
#   machine. Set DIGIKEY_ENV_FILE (or pass --env); the fallback is the KiCad MCP server's .env, where they were on
#   the Series-M machine (2026-11-16). Only the path is configured here: never put credential values in this file.
DEFAULT_ENV = pathlib.Path(os.environ.get("DIGIKEY_ENV_FILE")
                           or pathlib.Path.home() / "mcp-servers" / "KiCAD-MCP-Server" / ".env")


# Step 1: credentials and HTTP
# ---------------------------------------------------------------- credentials and HTTP
def load_env(path):
    # already set in the environment: nothing to read
    if os.environ.get("DIGIKEY_CLIENT_ID") and os.environ.get("DIGIKEY_CLIENT_SECRET") and os.environ.get("MOUSER_API_KEY") \
            and os.environ.get("NEXAR_CLIENT_ID") and os.environ.get("ELEMENT14_API_KEY") and os.environ.get("FUTURE_API_KEY"):
        return
    p = pathlib.Path(path)
    if not p.exists():
        if os.environ.get("DIGIKEY_CLIENT_ID") and os.environ.get("DIGIKEY_CLIENT_SECRET"):
            return   # DigiKey set in the environment, no .env for the optional Mouser key: fine
        sys.exit(f"No DigiKey credentials: set DIGIKEY_CLIENT_ID/SECRET or point --env at a .env ({p} not found)")
    for line in p.read_text(encoding="utf-8").splitlines():
        # only DIGIKEY_* / MOUSER_* / NEXAR_* / ELEMENT14_* / FUTURE_* lines are taken; other secrets in the same .env are never loaded
        # QOL: a missing ID or SECRET in the .env only shows up later as a KeyError in DigiKey(); check here
        m = re.match(r"\s*((?:DIGIKEY|MOUSER|NEXAR|ELEMENT14|FUTURE)_[A-Z_]+)\s*=\s*(.*?)\s*$", line)
        if m and m.group(1) not in os.environ:
            os.environ[m.group(1)] = m.group(2).strip().strip('"').strip("'")


# POST to DigiKey, JSON in/out (form-encoded for the token request); retries twice on 429 = rate limited
def http(url, data=None, headers=None, form=False, vendor="DigiKey", method="POST"):
    body = urllib.parse.urlencode(data).encode() if form else (json.dumps(data).encode() if data is not None else None)
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                time.sleep(float(e.headers.get("Retry-After") or 5))
                continue
            msg = e.read().decode("utf-8", "replace")[:300]
            # never let the credentials reach the screen or a log through an error message
            for k in ("DIGIKEY_CLIENT_ID", "DIGIKEY_CLIENT_SECRET", "MOUSER_API_KEY", "NEXAR_CLIENT_ID", "NEXAR_CLIENT_SECRET",
                      "ELEMENT14_API_KEY", "FUTURE_API_KEY"):
                if os.environ.get(k):
                    msg = msg.replace(os.environ[k], "<redacted>")
            raise RuntimeError(f"{vendor} HTTP {e.code}: {msg}")


# one logged-in API session: gets the token once, then counts the search calls (DigiKey has a daily quota)
class DigiKey:
    def __init__(self):
        self.cid = os.environ["DIGIKEY_CLIENT_ID"]
        # OAuth client-credentials: trade the app's ID + secret for a bearer token used on every search
        tok = http(TOKEN_URL, {"client_id": self.cid, "client_secret": os.environ["DIGIKEY_CLIENT_SECRET"],
                               "grant_type": "client_credentials"}, {"Content-Type": "application/x-www-form-urlencoded"},
                   form=True)
        self.headers = {"Authorization": f"Bearer {tok['access_token']}", "X-DIGIKEY-Client-Id": self.cid,
                        "Content-Type": "application/json", "Accept": "application/json",
                        "X-DIGIKEY-Locale-Site": os.environ.get("DIGIKEY_LOCALE_SITE", "US"),
                        "X-DIGIKEY-Locale-Language": os.environ.get("DIGIKEY_LOCALE_LANGUAGE", "en"),
                        "X-DIGIKEY-Locale-Currency": os.environ.get("DIGIKEY_LOCALE_CURRENCY", "USD")}
        self.calls = 0

    def search(self, keywords, offset, in_stock):
        body = {"Keywords": keywords, "Limit": 50, "Offset": offset}
        if in_stock:   # server-side narrowing; falls back to client-side filtering if DigiKey rejects it
            body["FilterOptionsRequest"] = {"SearchOptions": ["InStock"], "MarketPlaceFilter": "ExcludeMarketPlace"}
        self.calls += 1
        return http(SEARCH_URL, body, self.headers)

    # Step 2: every page of one keyword search
    def all_products(self, keywords, pages):
        out, in_stock, total = [], True, None
        for page in range(min(pages, 6)):   # DigiKey: Offset + Limit <= 300 per search; widen with more keywords
            try:
                r = self.search(keywords, page * 50, in_stock)
            except RuntimeError as e:
                # HTTP 400 on the first page = DigiKey refused the in-stock filter: retry unfiltered (stock is checked in step 3)
                if in_stock and page == 0 and "400" in str(e):
                    in_stock = False
                    r = self.search(keywords, 0, False)
                else:
                    raise
            total = r.get("ProductsCount", 0)
            out += r.get("Products", [])
            if (page + 1) * 50 >= total:
                break
        return out, total, in_stock


# Step 7: Mouser stock / price cross-check (part-number search, 10 MPNs per call)
MOUSER_URL = "https://api.mouser.com/api/v1/search/partnumber"


class Mouser:
    def __init__(self):
        key = os.environ.get("MOUSER_API_KEY")
        if not key:
            sys.exit("No MOUSER_API_KEY: add it to the .env (see --env) or the environment")
        self.url = MOUSER_URL + "?" + urllib.parse.urlencode({"apiKey": key})
        self.calls, self.last = 0, 0.0

    def lookup(self, mpns):
        """{MPN upper: best exact match part dict} for up to 10 MPNs per call."""
        out = {}
        for i in range(0, len(mpns), 10):
            batch = mpns[i:i + 10]
            wait = 2.1 - (time.time() - self.last)   # Mouser: 30 calls / minute
            if wait > 0:
                time.sleep(wait)
            body = {"SearchByPartRequest": {"mouserPartNumber": "|".join(batch), "partSearchOptions": "Exact"}}
            r = http(self.url, body, {"Content-Type": "application/json", "Accept": "application/json"}, vendor="Mouser")
            self.last, self.calls = time.time(), self.calls + 1
            if r.get("Errors"):
                raise RuntimeError(f"Mouser: {r['Errors'][:2]}")
            for part in (r.get("SearchResults") or {}).get("Parts") or []:
                k = (part.get("ManufacturerPartNumber") or "").upper()
                # several Mouser listings per MPN (reel / cut tape): keep the one with most stock
                if k in [m.upper() for m in batch] and mouser_stock(part) >= mouser_stock(out.get(k, {})):
                    out[k] = part
        return out


def mouser_stock(part):
    txt = str(part.get("AvailabilityInStock") or part.get("Availability") or "0")
    m = re.search(r"[\d,]+", txt)
    return int(m.group(0).replace(",", "")) if m else 0


def mouser_price(part, qty):
    """Price at qty from Mouser's breaks (largest break <= qty); None if no break fits."""
    best = None
    for b in part.get("PriceBreaks") or []:
        try:
            q, pr = int(b["Quantity"]), float(re.sub(r"[^\d.]", "", b["Price"]))
        except (KeyError, ValueError):
            continue
        if q <= qty and (best is None or q > best[0]):
            best = (q, pr)
    return best[1] if best else None


def mouser_columns(rows, ms, qty, n):
    hits = ms.lookup([r["MPN"] for r in rows[:n]])
    for r in rows[:n]:
        part = hits.get(r["MPN"].upper())
        r["mouser_stock"] = mouser_stock(part) if part else ""
        pr = mouser_price(part, qty) if part else None
        r["mouser_price"] = f"{pr:.2f}" if pr is not None else ""
        r["mouser_pn"] = (part or {}).get("MouserPartNumber", "")
    for r in rows[n:]:
        r.update(mouser_stock="", mouser_price="", mouser_pn="")


def mouser_lookup_cli(mpns, qty):
    ms = Mouser()
    hits = ms.lookup(mpns)
    print(f"Mouser part-number lookup {time.strftime('%Y-%m-%d')}, price at qty {qty}:")
    print("| MPN | Manufacturer | Mouser P/N | stock | $ @qty | lifecycle | datasheet |")
    print("|---|---|---|---|---|---|---|")
    for m in mpns:
        p = hits.get(m.upper())
        if not p:
            print(f"| {m} | -- | not found | | | | |")
            continue
        pr = mouser_price(p, qty)
        print(f"| {m} | {p.get('Manufacturer', '')} | {p.get('MouserPartNumber', '')} | {mouser_stock(p)} | "
              f"{'' if pr is None else f'{pr:.2f}'} | {p.get('LifecycleStatus') or ''} | {p.get('DataSheetUrl', '')} |")


# Nexar (Octopart) lookup: GraphQL, quota-guarded (free evaluation apps have a small lifetime part limit)
NEXAR_TOKEN_URL = "https://identity.nexar.com/connect/token"
NEXAR_URL = "https://api.nexar.com/graphql"
NEXAR_CACHE = pathlib.Path(os.environ.get("PART_SEARCH_CACHE") or pathlib.Path.home() / ".cache" / "part_search") / "nexar.json"
NEXAR_QUERY = """query ($q: String!) {
  supSearchMpn(q: $q, country: "US", limit: 1) {
    results { part { mpn manufacturer { name } totalAvail
      sellers(authorizedOnly: true) { company { name }
        offers { sku inventoryLevel moq factoryLeadDays prices { quantity price currency } } } } } } }"""


class Nexar:
    def __init__(self):
        cid, sec = os.environ.get("NEXAR_CLIENT_ID"), os.environ.get("NEXAR_CLIENT_SECRET")
        if not (cid and sec):
            sys.exit("No NEXAR_CLIENT_ID / NEXAR_CLIENT_SECRET: add them to the .env (see --env)")
        tok = http(NEXAR_TOKEN_URL, {"grant_type": "client_credentials", "client_id": cid, "client_secret": sec,
                                     "scope": "supply.domain"},
                   {"Content-Type": "application/x-www-form-urlencoded"}, form=True, vendor="Nexar")
        self.headers = {"Authorization": f"Bearer {tok['access_token']}", "Content-Type": "application/json"}

    def query(self, mpn):
        r = http(NEXAR_URL, {"query": NEXAR_QUERY, "variables": {"q": mpn}}, self.headers, vendor="Nexar")
        if r.get("errors"):
            raise RuntimeError(f"Nexar: {[e.get('message') for e in r['errors']][:2]}")
        res = ((r.get("data") or {}).get("supSearchMpn") or {}).get("results") or []
        return res[0]["part"] if res else None


def nexar_lookup_cli(mpns, qty, budget):
    cache = json.loads(NEXAR_CACHE.read_text(encoding="utf-8")) if NEXAR_CACHE.exists() else {"used": 0, "parts": {}}
    today = time.strftime("%Y-%m-%d")
    todo = [m for m in mpns if cache["parts"].get(m.upper(), {}).get("date") != today]
    if cache["used"] + len(todo) > budget:
        sys.exit(f"Nexar budget: {cache['used']} used + {len(todo)} new > --nexar-budget {budget}. Nothing queried.")
    nx = Nexar() if todo else None
    for m in todo:
        part = nx.query(m)
        cache["used"] += 1   # counted as one matched part, found or not (conservative)
        cache["parts"][m.upper()] = {"date": today, "part": part}
        NEXAR_CACHE.parent.mkdir(parents=True, exist_ok=True)
        NEXAR_CACHE.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    print(f"Nexar lookup {today} (authorized sellers, price at qty {qty}); quota used so far: {cache['used']} "
          f"(local count; {len(todo)} new this run, {len(mpns) - len(todo)} from today's cache)")
    print("| MPN | seller | SKU | stock | MOQ | $ @qty | factory lead (days) |")
    print("|---|---|---|---|---|---|---|")
    for m in mpns:
        part = cache["parts"][m.upper()]["part"]
        if not part:
            print(f"| {m} | not found | | | | | |")
            continue
        rows = []
        for sl in part.get("sellers") or []:
            for o in sl.get("offers") or []:
                brk = [b for b in o.get("prices") or [] if b.get("quantity", 0) <= qty and b.get("currency") == "USD"]
                pr = max(brk, key=lambda b: b["quantity"])["price"] if brk else None
                rows.append((-(o.get("inventoryLevel") or 0), sl["company"]["name"], o.get("sku") or "",
                             o.get("inventoryLevel") or 0, o.get("moq") or "", "" if pr is None else f"{pr:.2f}",
                             o.get("factoryLeadDays") or ""))
        for r in sorted(rows)[:8]:
            print(f"| {part['mpn']} | " + " | ".join(str(x) for x in r[1:]) + " |")
        if not rows:
            print(f"| {part['mpn']} | no authorized offers | | | | | |")


# element14 / Newark / Farnell Product Search API (REST, GET, key in the query string)
E14_URL = "https://api.element14.com/catalog/products"


def element14_lookup_cli(mpns, qty):
    key = os.environ.get("ELEMENT14_API_KEY")
    if not key:
        sys.exit("No ELEMENT14_API_KEY: add it to the .env (see --env)")
    store = os.environ.get("ELEMENT14_STORE") or "www.newark.com"
    print(f"element14 lookup {time.strftime('%Y-%m-%d')} ({store}), price at qty {qty}:")
    print("| MPN | Manufacturer | SKU | stock | $ @qty | datasheet |")
    print("|---|---|---|---|---|---|")
    for i, m in enumerate(mpns):
        if i:
            time.sleep(0.6)   # basic key: 2 calls / second
        q = {"term": f"manuPartNum:{m}", "storeInfo.id": store, "resultsSettings.offset": 0,
             "resultsSettings.numberOfResults": 5, "resultsSettings.responseGroup": "large",
             "callInfo.responseDataFormat": "json", "callInfo.apiKey": key}
        r = http(E14_URL + "?" + urllib.parse.urlencode(q), None, {"Accept": "application/json"},
                 vendor="element14", method="GET")
        prods = (r.get("manufacturerPartNumberSearchReturn") or {}).get("products") or []
        hits = [p for p in prods if (p.get("translatedManufacturerPartNumber") or "").upper() == m.upper()] or prods[:1]
        if not hits:
            print(f"| {m} | -- | not found | | | |")
            continue
        for p in hits[:3]:
            stock = (p.get("stock") or {}).get("level", p.get("inv", ""))
            brk = [b for b in p.get("prices") or [] if (b.get("from") or 0) <= qty]
            pr = max(brk, key=lambda b: b.get("from") or 0)["cost"] if brk else None
            ds = ((p.get("datasheets") or [{}])[0]).get("url", "")
            print(f"| {p.get('translatedManufacturerPartNumber', m)} | {p.get('brandName') or p.get('vendorName') or ''} | "
                  f"{p.get('sku', '')} | {stock} | {'' if pr is None else f'{pr:.2f}'} | {ds} |")


# Future Electronics Product Information API (Orbweaver): batch exact-match lookup, key in a header
FUTURE_URL = "https://api.futureelectronics.com/api/v1/pim-future/batch/lookup"


def future_lookup_cli(mpns, qty):
    key = os.environ.get("FUTURE_API_KEY")
    if not key:
        sys.exit("No FUTURE_API_KEY: add it to the .env (see --env)")
    print(f"Future Electronics lookup {time.strftime('%Y-%m-%d')}, price at qty {qty} (API price, not a quote):")
    print("| MPN | Manufacturer | Future P/N | stock | MOQ / mult | $ @qty | factory lead | datasheet |")
    print("|---|---|---|---|---|---|---|---|")
    hdr = {"x-orbweaver-licensekey": key, "Content-Type": "application/json", "Accept": "application/json"}
    for i in range(0, len(mpns), 300):
        r = http(FUTURE_URL, {"parts": mpns[i:i + 300]}, hdr, vendor="Future")
        for e in r.get("lookup_parts") or []:
            offers = e.get("offers") or []
            if not offers:
                print(f"| {e.get('part_number', '')} | -- | not found | | | | | |")
            for o in offers[:3]:
                pid, q = o.get("part_id") or {}, o.get("quantities") or {}
                attrs = {a.get("name"): a.get("value") for a in o.get("part_attributes") or []}
                brk = [b for b in o.get("pricing") or [] if (b.get("quantity_from") or 0) <= max(qty, 1)]
                pr = max(brk, key=lambda b: b.get("quantity_from") or 0)["unit_price"] if brk else None
                if pr is None and o.get("pricing"):   # qty below the first break: show that break
                    b0 = min(o["pricing"], key=lambda b: b.get("quantity_from") or 0)
                    pr = f"{b0['unit_price']} (@{b0.get('quantity_from')})"
                ds = next((d.get("url", "") for d in o.get("documents") or [] if d.get("type") == "Datasheet"), "")
                lead = f"{q.get('factory_leadtime') or ''} {q.get('factory_leadtime_units') or ''}".strip()
                print(f"| {pid.get('mpn', e.get('part_number', ''))} | {attrs.get('manufacturerName', '')} | "
                      f"{pid.get('seller_part_number', '')} | {q.get('quantity_available', '')} | "
                      f"{q.get('quantity_minimum', '')} / {q.get('order_mult_qty', '')} | "
                      f"{pr if isinstance(pr, str) or pr is None else f'{pr:.4g}'} | {lead} | {ds} |".replace("| None |", "|  |"))


# Step 3 helpers: parametric rules
# ---------------------------------------------------------------- parametric rules
# SI prefix letter -> multiplier
SI = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}


def numbers(text):
    """All numbers in a DigiKey value, scaled by SI prefix; bytes -> bits so memory sizes compare."""
    vals = []
    for m in re.finditer(r"(-?\d+(?:\.\d+)?)\s*([pnuµmkKMG]?)(bit|b|byte|B|V|A|Hz|°C|F|H|Ω|W|s)?", text):
        v = float(m.group(1)) * SI.get(m.group(2), 1)
        if m.group(3) in ("byte", "B"):
            v *= 8
        vals.append(v)
    return vals


def check(value, rule):
    """value: DigiKey ValueText (or None). rule: str (exact/substring) or dict."""
    if value is None:
        return False
    if isinstance(rule, str):
        return rule.lower() in value.lower()
    v = value.lower()
    if "contains" in rule:
        alts = rule["contains"] if isinstance(rule["contains"], list) else [rule["contains"]]
        if not any(a.lower() in v for a in alts):
            return False
    if "not_contains" in rule and any(a.lower() in v for a in rule["not_contains"]):
        return False
    nums = numbers(value)
    if "covers" in rule:            # part's range [min, max] must contain the required range
        if len(nums) < 2 or not (min(nums) <= rule["covers"][0] and max(nums) >= rule["covers"][1]):
            return False
    if "min" in rule or "max" in rule:
        if not nums:
            return False
        lo = numbers(str(rule["min"]))[0] if "min" in rule else None
        hi = numbers(str(rule["max"]))[0] if "max" in rule else None
        # QOL: a value like "2.7V ~ 3.6V" checked with min/max only uses its first number; covers= is the range test
        x = nums[0]   # a single-valued parameter (size, current, ...): its first number
        if (lo is not None and x < lo) or (hi is not None and x > hi):
            return False
    return True


# {parameter name: value text} for one product, plus Category (full path) and Manufacturer
def params(p):
    d = {q.get("ParameterText"): q.get("ValueText") for q in p.get("Parameters", [])}
    d["Category"] = " / ".join(walk_category(p.get("Category") or {}))
    d["Manufacturer"] = (p.get("Manufacturer") or {}).get("Name", "")
    return d


# DigiKey nests categories (top -> child -> ...); flatten to a list of names
def walk_category(c):
    names = [c.get("Name", "")]
    for ch in c.get("ChildCategories") or []:
        names += walk_category(ch)
    return [n for n in names if n]


def unit_price(p, qty):
    """Best price at qty over packagings a prototype run can buy (MOQ <= qty, no marketplace)."""
    best = None
    for v in p.get("ProductVariations", []):
        if v.get("MarketPlace") or (v.get("MinimumOrderQuantity") or 1) > qty:
            continue
        brks = [b for b in v.get("StandardPricing", []) if b["BreakQuantity"] <= qty]
        if brks and (v.get("QuantityAvailableforPackageType") or 0) >= qty:
            # the largest price break not above qty is the price actually paid at qty
            price = min(brks, key=lambda b: -b["BreakQuantity"])["UnitPrice"]
            if best is None or price < best[0]:
                best = (price, v.get("DigiKeyProductNumber"), (v.get("PackageType") or {}).get("Name"))
    return best


# Steps 4-6: run one criteria file, or all of them
# ---------------------------------------------------------------- main
def load_have(path):
    if not path:
        return set()
    # QOL: file opened without closing; a CSV with no MPN column silently gives an empty have-list
    return {r.get("MPN", "").strip().upper() for r in csv.DictReader(open(path, newline="", encoding="utf-8"))}


def cache_params(prods):
    """--params: print parameter names + samples and cache them per DigiKey leaf category (no upkeep)."""
    from collections import Counter, defaultdict
    names, samples = Counter(), defaultdict(set)
    for p in prods:
        for k, v in params(p).items():
            names[k] += 1
            if len(samples[k]) < 4:
                samples[k].add(v)
    for k, n in names.most_common():
        print(f"{n:4d}  {k}: {' | '.join(sorted(map(str, samples[k])))[:150]}")
    # cache: <leaf category>.json, up to 12 sample values per parameter, merged with what is already there.
    # $DIGIKEY_PARAMS_CACHE points every repo at one shared folder; unset -> <repo>/lib/digikey_params
    cache = params_cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    by_cat = defaultdict(lambda: defaultdict(set))
    for p in prods:
        leaf = (walk_category(p.get("Category") or {}) or ["unknown"])[-1]
        for k, v in params(p).items():
            if k not in ("Category", "Manufacturer"):
                by_cat[leaf][k].add(str(v))
    # $DIGIKEY_PARAMS_MIRROR: extra folders (os.pathsep-separated, e.g. OneDrive) that get the same merge
    mirrors = [pathlib.Path(m) for m in os.environ.get("DIGIKEY_PARAMS_MIRROR", "").split(os.pathsep) if m.strip()]
    for leaf, d in by_cat.items():
        name = re.sub(r"[^A-Za-z0-9]+", "_", leaf).strip("_") + ".json"
        for folder in [cache, *mirrors]:
            try:
                folder.mkdir(parents=True, exist_ok=True)
                merge_params_file(folder / name, leaf, d)
            except OSError as e:
                print(f"  param cache write failed in {folder}: {e}", file=sys.stderr)
    print(f"cached {len(by_cat)} categories -> {cache}" + (f" (+{len(mirrors)} mirror)" if mirrors else ""))


def params_cache_dir():
    env = os.environ.get("DIGIKEY_PARAMS_CACHE")
    return pathlib.Path(env) if env else pathlib.Path(__file__).resolve().parents[1] / "lib" / "digikey_params"


def merge_params_file(f, leaf, new, cap=12):
    """Union new {param: values} into cache file f; existing samples kept first, then new ones up to cap."""
    old = {}
    if f.exists():
        try:
            old = json.loads(f.read_text(encoding="utf-8")).get("parameters", {})
        except (ValueError, OSError):
            old = {}
    out = {}
    for k in sorted(set(old) | set(new)):
        vals = list(dict.fromkeys(map(str, old.get(k, []))))
        for v in sorted(new.get(k, ())):
            if len(vals) >= cap:
                break
            if v not in vals:
                vals.append(v)
        out[k] = sorted(vals)
    f.write_text(json.dumps({"category": leaf, "updated": time.strftime("%Y-%m-%d"), "parameters": out},
                            indent=1), encoding="utf-8")


# OPTIMIZE: --all re-runs identical keyword searches across criteria files; cache responses per keyword per run
def run(crit_path, dk, have, pages, show_params=False, quiet=False, ms=None, mouser_n=0):
    """One criteria file -> <stem>_results.csv/.md. Returns (title, rows, n_rejected, notes) for the batch summary."""
    C = tomllib.loads(crit_path.read_text(encoding="utf-8"))
    qty = int(C.get("qty", 10))
    kws = C["keywords"] if isinstance(C["keywords"], list) else [C["keywords"]]
    calls0 = dk.calls
    seen, prods, totals = set(), [], []
    # Step 2: search every keyword; the same MPN found twice is kept once
    for kw in kws:
        got, total, server_stock = dk.all_products(kw, pages)
        totals.append((kw, total, len(got), server_stock))
        for p in got:
            if p["ManufacturerProductNumber"] not in seen:
                seen.add(p["ManufacturerProductNumber"])
                prods.append(p)
    if show_params:
        cache_params(prods)
        return None
    # Step 3: first failing check names the rejection reason
    rows, rejected = [], {}
    for p in prods:
        P = params(p)
        why = None
        # ProductStatus Id 0 = active
        if p.get("ProductStatus", {}).get("Id", 0) != 0 or p.get("Discontinued") or p.get("EndOfLife"):
            why = "not active"
        elif C.get("category") and C["category"].lower() not in P["Category"].lower():
            why = "category"
        else:
            for k, rule in C.get("must", {}).items():
                if not check(P.get(k), rule):
                    why = k
                    break
        price = unit_price(p, qty) if not why and (p.get("QuantityAvailable") or 0) >= qty else None
        if not why and price is None:
            why = f"no stocked packaging for {qty} pcs"
        if why:
            rejected[why] = rejected.get(why, 0) + 1
            continue
        # Step 4: preference points (default 1 per passing [prefer] rule)
        score = sum(r.get("points", 1) for k, r in C.get("prefer", {}).items() if check(P.get(k), r))
        mpn = p["ManufacturerProductNumber"]
        rows.append({"MPN": mpn, "Manufacturer": P["Manufacturer"], "have": mpn.upper() in have, "score": score,
                     "unit_price": price[0], "dk_pn": price[1], "packaging": price[2],
                     "stock": p.get("QuantityAvailable", 0), "lead_wk": p.get("ManufacturerLeadWeeks", ""),
                     "package": P.get("Package / Case", ""),
                     "description": (p.get("Description") or {}).get("ProductDescription", ""),
                     **{k: P.get(k, "") for k in C.get("show", [])}, "datasheet": p.get("DatasheetUrl", "")})
    # have-list first, then highest score, cheapest, most stock
    rows.sort(key=lambda r: (not r["have"], -r["score"], r["unit_price"], -r["stock"]))
    # Step 7: Mouser cross-check on the top rows
    if ms and mouser_n and rows:
        mouser_columns(rows, ms, qty, mouser_n)

    # Step 5: results next to the criteria file
    stem = crit_path.with_suffix("")
    with open(f"{stem}_results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["MPN"])
        w.writeheader()
        w.writerows(rows)
    cols = ["MPN", "Manufacturer", "unit_price", "stock"] + (["mouser_price", "mouser_stock"] if ms and mouser_n else []) \
        + ["score", "package"] + C.get("show", [])
    md = [f"# {C.get('title', crit_path.stem)}: DigiKey search {time.strftime('%Y-%m-%d')}", "",
          f"Build qty {qty}. Searched: " + "; ".join(f"\"{k}\" ({n} pulled of {t}{', in-stock filter' if s else ''})"
                                                    for k, t, n, s in totals) + f". API calls: {dk.calls - calls0}"
          + (f"; Mouser cross-check on the top {mouser_n} (price at qty {qty})" if ms and mouser_n else "") + ".", "",
          f"**{len(rows)} pass** every must-rule; rejected by first failing rule: "
          + ", ".join(f"{k} {v}" for k, v in sorted(rejected.items(), key=lambda x: -x[1])), "",
          "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    # QOL: the 40-row cap on the .md is fixed; the CSV has every row
    for r in rows[:40]:
        md.append("| " + " | ".join(("**" + r["MPN"] + "** (have)" if c == "MPN" and r["have"] else
                                     f"${r[c]:.2f}" if c == "unit_price" else str(r.get(c, ""))) for c in cols) + " |")
    if C.get("notes"):
        md += ["", "**Check by hand on the top rows** (not in DigiKey's parametric table):"]
        md += [f"- {v}" for v in C["notes"].values()]
    pathlib.Path(f"{stem}_results.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    if not quiet:
        print("\n".join(md[:2 + 4 + min(len(rows), 15) + 2]))
    return C.get("title", crit_path.stem), rows, sum(rejected.values()), list((C.get("notes") or {}).values())


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("criteria", nargs="?", help="a criteria .toml, or with --all a folder of them")
    ap.add_argument("--all", action="store_true", help="run every *.toml in the folder and write SUMMARY.md")
    ap.add_argument("--env", default=os.environ.get("DIGIKEY_ENV_FILE", str(DEFAULT_ENV)))
    ap.add_argument("--have", help="CSV with an MPN column (default: series_have.csv next to the criteria, if present)")
    ap.add_argument("--pages", type=int, default=6, help="max 50-result pages per keyword (DigiKey caps at 6)")
    ap.add_argument("--params", action="store_true", help="print the parameter names and sample values found, then stop")
    ap.add_argument("--mouser", type=int, default=0, metavar="N", help="Mouser stock / price for the top N passing MPNs")
    ap.add_argument("--mouser-lookup", nargs="+", metavar="MPN", help="Mouser stock / price for these MPNs, then stop")
    ap.add_argument("--qty", type=int, default=10, help="price quantity for --mouser-lookup / --nexar-lookup (default 10)")
    ap.add_argument("--nexar-lookup", nargs="+", metavar="MPN", help="all authorized sellers via Nexar (quota-guarded)")
    ap.add_argument("--nexar-budget", type=int, default=80, help="stop before the local Nexar usage count passes this")
    ap.add_argument("--nexar-check", action="store_true", help="Nexar login test only (uses no part quota)")
    ap.add_argument("--future-lookup", nargs="+", metavar="MPN", help="Future Electronics stock, price, lead time, MOQ")
    ap.add_argument("--element14-lookup", nargs="+", metavar="MPN", help="element14 / Newark / Farnell stock and price")
    a = ap.parse_args()
    # Step 1
    load_env(a.env)
    if a.future_lookup:
        future_lookup_cli(a.future_lookup, a.qty)
        return
    if a.element14_lookup:
        element14_lookup_cli(a.element14_lookup, a.qty)
        return
    if a.nexar_check:
        Nexar()
        print("Nexar login OK (token issued; no parts queried, no quota used)")
        return
    if a.nexar_lookup:
        nexar_lookup_cli(a.nexar_lookup, a.qty, a.nexar_budget)
        return
    if a.mouser_lookup:
        mouser_lookup_cli(a.mouser_lookup, a.qty)
        return
    if not a.criteria:
        ap.error("criteria file (or folder with --all) is required unless a --*-lookup / --nexar-check is given")
    ms = Mouser() if a.mouser else None
    dk = DigiKey()
    target = pathlib.Path(a.criteria)
    folder = target if a.all else target.parent
    default_have = folder / "series_have.csv"
    have = load_have(a.have or (default_have if default_have.exists() else None))
    # one file: steps 2-5 and done
    if not a.all:
        run(target, dk, have, a.pages, a.params, ms=ms, mouser_n=a.mouser)
        return
    # Step 6: --all, every *.toml in the folder
    md = [f"# Part searches: summary {time.strftime('%Y-%m-%d')}", "",
          "Every `*.toml` in this folder, run by `tools/part_search.py --all`. Top 3 per search (have-list first, then "
          "preference score, price at build qty, stock). Full tables in each `<name>_results.md`.", ""]
    for crit in sorted(folder.glob("*.toml")):
        print(f"... {crit.name}", flush=True)
        try:
            title, rows, nrej, notes = run(crit, dk, have, a.pages, quiet=True, ms=ms, mouser_n=a.mouser)
        except Exception as e:   # one bad criteria file must not stop the batch
            md += [f"## {crit.stem}", "", f"**Failed:** {e}", ""]
            continue
        md += [f"## {title}", "", f"`{crit.name}`: **{len(rows)} pass**, {nrej} rejected.", ""]
        if rows:
            md += ["| MPN | Manufacturer | $ | stock | score |", "|---|---|---|---|---|"]
            md += [f"| {'**' + r['MPN'] + '** (have)' if r['have'] else r['MPN']} | {r['Manufacturer']} | "
                   f"{r['unit_price']:.2f} | {r['stock']} | {r['score']} |" for r in rows[:3]]
        if notes:
            md += ["", "Hand-check: " + "; ".join(notes)]
        md.append("")
    md.append(f"API calls: {dk.calls}.")
    (folder / "SUMMARY.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"{folder / 'SUMMARY.md'} written, {dk.calls} API calls")


if __name__ == "__main__":
    main()
