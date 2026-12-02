"""Check a board's MPN list against DigiKey: stock for the build, lifecycle, price, and package vs footprint.

WHAT IT DOES
  The MPN list (manufacturer part numbers: the exact orderable parts) is one row per distinct part, with the refs it
  covers (Ref column, space-separated, e.g. "C101 C102") and its KiCad footprint. For every row this script looks the
  MPN up on DigiKey (exact match on the manufacturer part number) and fills in:
    Stock (qty), Stock checked (today), DigiKey PN, Lifecycle (Active / Not For New Designs / Obsolete ...),
    unit price at the build quantity, packaging, DigiKey's "Package / Case" + "Supplier Device Package",
    Dielectric/Grade, Voltage, Temp range (when DigiKey lists them and the cell is empty), and
    Package check: OK, or MISMATCH when the package words DigiKey gives don't match the footprint name.
  It also fills ref_regex / manufacturer / mpn (the columns tools/apply_mpn.py reads) when they are empty,
  so the same CSV can be pointed at by board.toml [mpn] csv. Writes <stem>_checked.csv next to the input
  (or --out) plus a raw JSON of what DigiKey returned, and prints the problem rows.
  It never orders anything: read-only DigiKey searches.

HOW TO RUN (stdlib only; imports part_search.py from this tools folder for the credentials and DigiKey client)
  python tools/bom_check.py hardware/<BOARD>/docs/<board>_mpn.csv --boards 10 [--tools DIR] [--env PATH] [--out checked.csv]
  Credentials: as part_search.py (DIGIKEY_CLIENT_ID/SECRET from the environment, else the .env). Never printed.
  pkg_expect column (optional): words that must appear in DigiKey's package text, separated by "|" (any one
  matches); use it where the footprint name alone can't say (connectors, oscillators, custom project footprints).

  DigiKey list upload (no DigiKey calls; reads a *_checked.csv written by the run above):
  python tools/bom_check.py hardware/<BOARD>/docs/<board>_mpn_checked.csv --digikey-list OUT.csv
         [--dnp R111 ...] [--attrition 20] [--passives C,R,L,FB] [--attrition-by 0402=30 ...]
  Writes DigiKey's list columns: Digi-Key Part Number, Manufacturer Part Number, Manufacturer, Quantity (per
  assembly: set "Assemblies" in the DigiKey list), Attrition % (--attrition on refs starting with --passives,
  0 otherwise; --attrition-by FOOTPRINT_TEXT=PCT overrides it for passives whose footprint contains that text, first
  match wins, e.g. 0402=30: 0402 parts get knocked out of the tape), Reference Designator, Customer Reference (value + footprint; DigiKey cuts that field at ~50 chars).
  DNP refs are left out; a row with only DNP refs is dropped.

PSEUDOCODE
  1. Read the CSV; per row: refs = Ref split on spaces/commas, qty = len(refs) * boards.
  2. Load DigiKey credentials and log in via part_search.load_env / part_search.DigiKey.
  3. Per row: keyword-search the MPN; keep the product whose ManufacturerProductNumber equals the MPN (the row's
     Manufacturer first when several makers share it)
     (ignoring case, and a Murata "=P2"-style suffix both ways); none -> "NOT FOUND".
  4. Price = part_search.unit_price at qty (best stocked packaging with MOQ <= qty; cut tape / tube / tray before
     Digi-Reel, which adds a reeling fee); lifecycle from ProductStatus.
  5. Package check: expected words = pkg_expect, else derived from the footprint name (imperial/metric chip code,
     family name such as SOT-583 / SOIC-16 / SOD-323 / WSON-6, pin count). MISMATCH if none appears in
     Package / Case + Supplier Device Package + Size / Dimension + Outline + Mounting Type.
  6. Flags: OUT OF STOCK, SHORT (stock < qty), not Active, MISMATCH, NOT FOUND. Write CSV + JSON, print the flags.

Copied from Series-Infra tools/bom_check.py (7e154ee) and generalized for the template (2026-11-24): --infra -> --tools.
"""
import argparse, csv, datetime, json, pathlib, re, sys

HERE = pathlib.Path(__file__).resolve().parent
EXTRA = ["Qty/board", "DigiKey PN", "Lifecycle", "Unit price @qty", "Packaging", "DigiKey package",
         "Package check", "Flags"]


# Step 5 helper: words we expect to see in DigiKey's package text, from the KiCad footprint name
def expected_words(fp):
    name = fp.split(":")[-1]
    words = []
    m = re.search(r"_(\d{4})_(\d{4})Metric", name)            # C_0402_1005Metric -> 0402, 1005
    if m:
        words += [m.group(1), m.group(2)]
    for pat, w in [(r"SOT-583-(\d+)", "SOT-583"), (r"SOT-23-(\d+)", "SOT-23-{0}"), (r"SOD-323", "SOD-323"),
                   (r"SOIC-(\d+)W", "{0}-SOIC"), (r"SOIC-(\d+)", "{0}-SOIC"), (r"WSON-(\d+)", "{0}-WDFN"),
                   (r"WSON-(\d+)", "{0}-WSON"), (r"VFBGA(\d+)", "{0}-VFBGA"), (r"VFBGA(\d+)", "{0}-TFBGA")]:
        mm = re.search(pat, name)
        if mm:
            words.append(w.format(*mm.groups()))
    return words


def norm(mpn):
    return re.sub(r"=P\d$", "", re.sub(r"\s+", "", mpn.upper()))


def find_exact(dk, mpn, mfr=""):
    r = dk.search(mpn, 0, False)
    if not r.get("Products") and " " in mpn:     # e.g. "PTS810 SJM 250 SMTR LFS": DigiKey indexes it without spaces
        r = dk.search(mpn.replace(" ", ""), 0, False)
    prods = [p for p in (r.get("Products") or []) if norm(p.get("ManufacturerProductNumber", "")) == norm(mpn)]
    # Several makers can share an MPN (USBLC6-2SC6: ST and three clone makers, 2026-11-25): prefer the row's
    # manufacturer (first word, case-insensitive), else the first exact match as before.
    word = (mfr.split() or [""])[0].lower()
    mine = [p for p in prods if word and p.get("Manufacturer", {}).get("Name", "").lower().startswith(word)]
    return (mine or prods or [None])[0]


def digikey_list(a):
    """DigiKey list upload from a *_checked.csv: per-assembly quantity, attrition % on passives, DNP left out."""
    prefixes = tuple(p.strip() for p in a.passives.split(",") if p.strip())
    overrides = [(k, float(v)) for k, v in (s.split("=", 1) for s in a.attrition_by)]
    attr_for = lambda fp: next((pct for key, pct in overrides if key in fp), a.attrition)
    dnp = set(a.dnp)
    out = []
    for row in csv.DictReader(open(a.csv, newline="", encoding="utf-8")):
        refs = [r for r in re.split(r"[\s,]+", row["Ref"]) if r and r not in dnp]
        if not refs:
            continue
        passive = all(re.match(r"^(%s)\d" % "|".join(prefixes), r) for r in refs)
        out.append({"Digi-Key Part Number": row.get("DigiKey PN", ""), "Manufacturer Part Number": row.get("mpn") or row["MPN"],
                    "Manufacturer": row.get("manufacturer") or row["Manufacturer"], "Quantity": len(refs),
                    "Attrition %": f"{attr_for(row['Footprint']):g}" if passive else "0", "Reference Designator": " ".join(refs),
                    "Customer Reference": f'{row["Value"]} {row["Footprint"].split(":")[-1]}'})
    if not all(r["Digi-Key Part Number"] for r in out):
        print("warning: rows without a DigiKey PN (run the stock check first):",
              [r["Manufacturer Part Number"] for r in out if not r["Digi-Key Part Number"]])
    with open(a.digikey_list, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
        w.writeheader()
        w.writerows(out)
    print(f"{len(out)} lines (per assembly), {sum(r['Attrition %'] != '0' for r in out)} with attrition "
          f"({a.attrition:g} %, overrides {a.attrition_by or 'none'}), DNP left out: {sorted(dnp) or 'none'} -> {a.digikey_list}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--boards", type=int, default=10)
    ap.add_argument("--tools", default=str(HERE), help="folder with part_search.py (default: this script's folder)")
    ap.add_argument("--env")
    ap.add_argument("--out")
    ap.add_argument("--digikey-list", metavar="OUT", help="write a DigiKey list upload from a *_checked.csv, then stop")
    ap.add_argument("--dnp", nargs="*", default=[], help="refs not fitted (left out of the list)")
    ap.add_argument("--attrition", type=float, default=20, help="attrition %% for passives (default 20)")
    ap.add_argument("--passives", default="C,R,L,FB", help="ref prefixes that get --attrition (default C,R,L,FB)")
    ap.add_argument("--attrition-by", nargs="*", default=[], metavar="FP=PCT",
                    help="per-footprint override for passives, e.g. 0402=30 (footprint name contains the text)")
    a = ap.parse_args()

    if a.digikey_list:
        return digikey_list(a)

    # Step 2: reuse part_search's credentials loading + DigiKey client (this tools folder)
    sys.path.insert(0, str(pathlib.Path(a.tools)))
    import part_search as ps
    ps.load_env(a.env or __import__("os").environ.get("DIGIKEY_ENV_FILE") or ps.DEFAULT_ENV)
    dk = ps.DigiKey()

    # Step 1: rows
    src = pathlib.Path(a.csv)
    rows = list(csv.DictReader(open(src, newline="", encoding="utf-8")))
    fields = list(rows[0].keys())
    for c in ["ref_regex", "manufacturer", "mpn"] + EXTRA:
        if c not in fields:
            fields.append(c)
    today = datetime.date.today().isoformat()
    raw, problems = {}, []

    for row in rows:
        refs = [r for r in re.split(r"[\s,]+", row["Ref"]) if r]
        per = len(refs)
        qty = per * a.boards
        row["Qty/board"] = per
        row["ref_regex"] = row.get("ref_regex") or "^(%s)$" % "|".join(refs)
        row["manufacturer"] = row.get("manufacturer") or row["Manufacturer"]
        row["mpn"] = row.get("mpn") or row["MPN"]
        flags = []
        # Step 3: exact MPN lookup
        p = find_exact(dk, row["MPN"], row.get("Manufacturer", ""))
        if not p:
            row["Flags"] = "NOT FOUND"
            problems.append(row)
            continue
        raw[row["MPN"]] = p
        prm = ps.params(p)
        stock = p.get("QuantityAvailable") or 0
        life = (p.get("ProductStatus") or {}).get("Status", "")
        # Digi-Reel adds a reeling fee per order: price cut tape / tube / tray first, Digi-Reel only as a fallback
        dr = [v for v in p.get("ProductVariations") or [] if "Digi-Reel" in (v.get("PackageType") or {}).get("Name", "")]
        best = ps.unit_price(dict(p, ProductVariations=[v for v in p.get("ProductVariations") or [] if v not in dr]), qty)             or ps.unit_price(p, qty)
        # fall back to any packaging's price at qty (e.g. stock only on a reel with MOQ > qty) so the cost shows
        vs = p.get("ProductVariations") or []
        dkpn = best[1] if best else (vs[0].get("DigiKeyProductNumber") if vs else "")
        row.update({"Stock (qty)": stock, "Stock checked": today, "DigiKey PN": dkpn, "Lifecycle": life,
                    "Unit price @qty": f"{best[0]:.4f} @{qty}" if best else "",
                    "Packaging": best[2] if best else "; ".join((v.get("PackageType") or {}).get("Name", "") for v in vs)})
        # optional parametric fill where empty
        for col, key in [("Dielectric/Grade", "Temperature Coefficient"), ("Voltage", "Voltage - Rated"),
                         ("Temp range", "Operating Temperature")]:
            if not row.get(col) and prm.get(key):
                row[col] = prm[key]
        # Step 5: package vs footprint
        pkg = " / ".join(x for x in [prm.get("Package / Case", ""), prm.get("Supplier Device Package", ""),
                                     prm.get("Size / Dimension", ""), prm.get("Outline", ""), prm.get("Mounting Type", "")] if x and x != "-")
        row["DigiKey package"] = pkg
        want = [w for w in (row.get("pkg_expect") or "").split("|") if w] or expected_words(row["Footprint"])
        if not want:
            row["Package check"] = "CHECK BY HAND"
        elif any(w.lower() in pkg.lower() for w in want):
            row["Package check"] = "OK"
        else:
            row["Package check"] = "MISMATCH (want %s)" % "/".join(want)
            flags.append("PKG MISMATCH")
        # Step 6: flags
        if stock == 0:
            flags.append("OUT OF STOCK")
        elif stock < qty:
            flags.append(f"SHORT ({stock} < {qty})")
        if life and life.lower() != "active":
            flags.append(life.upper())
        if not best and stock >= qty:
            flags.append("NO PRICE @qty (MOQ?)")
        row["Flags"] = "; ".join(flags)
        if flags:
            problems.append(row)

    out = pathlib.Path(a.out) if a.out else src.with_name(src.stem + "_checked.csv")
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    out.with_suffix(".digikey.json").write_text(json.dumps(raw, indent=1), encoding="utf-8")
    print(f"{len(rows)} parts, {dk.calls} DigiKey calls -> {out}")
    for r in problems:
        print(f"  {r['MPN']:28s} {r['Ref'][:30]:30s} {r['Flags']}  [{r.get('DigiKey package', '')}]")


if __name__ == "__main__":
    main()
