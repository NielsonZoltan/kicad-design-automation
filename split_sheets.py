"""Split a one-page schematic with titled boxes into nested hierarchical sheets: the inverse of flatten_sheets.py.

WHAT IT DOES
  A flat schematic groups its circuit into titled rectangles: solid frames (one per sub-system, e.g. "Power") with
  dashed boxes inside (one per block, e.g. "+3V3 buck"). This tool turns every titled rectangle into a hierarchical
  sheet, nested the way the rectangles nest, so each block becomes a reusable sheet file:
    - the rectangle's contents move rigidly (1.27 mm grid) into its own .kicad_sch, top-left at the page margin;
    - the rectangle is replaced, in its parent, by a sheet symbol named after the box title;
    - every net name that leaves the box becomes a hierarchical label inside it and a sheet pin on its symbol, with a
      label at the pin in the parent. That pin label is what you reassign when the block is reused on another board;
    - a net name used only inside one box becomes a local label (it no longer leaks to the rest of the board).
  Labels at the root stay global, so root-level net names (and the PCB's names for them) do not change; local nets
  inside a sheet get KiCad's hierarchical names (/Sheet/Block/NAME). Power symbols stay global by nature.
  Symbols keep their UUIDs and references; their instance paths gain the sheet path. Groups go with their members.
  Requires: no wire crosses a rectangle edge (checked; the tool stops if one does), nets cross boxes by label only.

HOW TO RUN (from the project root)
  python tools/split_sheets.py --board hardware/<BOARD> [--dir sheets] [--spread 1.6] [--dry-run]
  --dir      folder (under the board) for the sheet files
  --spread   factor that spreads sibling sheet symbols apart in their parent, to make room for pin labels
  Close KiCad first; commit before and after. Then: kicad-cli sch upgrade --force (KiCad's own file layout),
  tools/netlist_diff.py (connectivity must not move), ERC, and re-link the PCB (relink_pcb_paths in this file,
  run with KiCad's Python: footprint paths gain the sheet path, local nets are renamed).

PSEUDOCODE
  1. Read the root; find rectangles (solid = frame, dashed = box) and the text just above each top-left = its title.
  2. Assign every item (symbol, wire, label, junction, no-connect, text) to the smallest rectangle holding it.
  3. For every global label name, the set of rectangles using it; a name is an interface of rectangle R if it is
     used both inside and outside R's subtree.
  4. Build each sheet bottom-up: its own items (labels retyped: hierarchical if interface, else local) + one sheet
     symbol per child rectangle (pins for the child's interfaces, a label at each pin), shifted to the page margin.
  5. Root = leftover items (legend, staging boxes) + the top-level sheet symbols, labels global.
  6. Write the sheet files, the root, the .kicad_pro sheet list, and a JSON map (symbol uuid -> sheet path) for the
     PCB re-link.

New 2026-12-18 (reference board: a 7-frame, 45-box one-page schematic split into reusable blocks).
"""
import argparse, json, math, re, uuid as uuidlib
from collections import defaultdict, Counter
from pathlib import Path

GRID = 1.27
PITCH = 2.54
MARGIN = 25.4
TOK = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()]+')
COORD_KEYS = {"at", "xy", "start", "end", "center", "mid"}


# ----------------------------------------------------------------------------------------------- s-expressions
def parse(text):
    stack = [[]]
    for t in TOK.findall(text):
        if t == "(":
            stack.append([])
        elif t == ")":
            n = stack.pop(); stack[-1].append(n)
        else:
            stack[-1].append(t)
    return stack[0][0]


def dump(n, ind=0):
    if not isinstance(n, list):
        return n
    simple = all(not isinstance(c, list) for c in n)
    if simple:
        return "(" + " ".join(n) + ")"
    head = [c for c in n if not isinstance(c, list)]
    out = "(" + " ".join(head)
    for c in n:
        if isinstance(c, list):
            out += "\n" + "\t" * (ind + 1) + dump(c, ind + 1)
    return out + "\n" + "\t" * ind + ")"


def g(n, k):
    for c in n:
        if isinstance(c, list) and c and c[0] == k:
            return c


def ga(n, k):
    return [c for c in n if isinstance(c, list) and c and c[0] == k]


def q(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def uq(s):
    return s[1:-1].replace('\\"', '"').replace("\\\\", "\\") if s.startswith('"') else s


def fmt(v):
    v = round(v, 4)
    return ("%.4f" % v).rstrip("0").rstrip(".") if v != int(v) else str(int(v))


def snap(v):
    return round(v / GRID) * GRID


def shift(n, dx, dy):
    """Move every coordinate inside node n (not inside lib_symbols)."""
    if not isinstance(n, list):
        return
    if n and n[0] in COORD_KEYS and len(n) >= 3:
        try:
            n[1] = fmt(float(n[1]) + dx); n[2] = fmt(float(n[2]) + dy)
        except ValueError:
            pass
    for c in n:
        if isinstance(c, list):
            shift(c, dx, dy)


def newid():
    return q(str(uuidlib.uuid4()))


# ------------------------------------------------------------------------------------------------ geometry
def pts_of(n):
    if n[0] == "wire":
        return [(float(p[1]), float(p[2])) for p in ga(g(n, "pts"), "xy")]
    a = g(n, "at")
    return [(float(a[1]), float(a[2]))]


class Rect:
    def __init__(self, node):
        a, b = g(node, "start"), g(node, "end")
        self.x0, self.x1 = sorted([float(a[1]), float(b[1])])
        self.y0, self.y1 = sorted([float(a[2]), float(b[2])])
        self.node = node
        self.dash = g(g(node, "stroke"), "type")[1] == "dash"
        self.title, self.title_node = None, None
        self.parent, self.children, self.items = None, [], []
        self.sheet_uuid = str(uuidlib.uuid4())
        self.file_uuid = str(uuidlib.uuid4())

    def area(self):
        return (self.x1 - self.x0) * (self.y1 - self.y0)

    def holds(self, x, y, e=0.01):
        return self.x0 - e <= x <= self.x1 + e and self.y0 - e <= y <= self.y1 + e


def slug(s):
    s = re.sub(r"\(.*?\)", "", s).strip()
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").lower()
    return s or "block"


def sheet_name(title):
    # AGENT: KiCad refuses "/" in sheet names (it separates sheet paths)
    # short name (net names inside the sheet carry it): drop "(...)" layout notes, they stay in the title block
    short = re.sub(r"\s*\(.*?\)", "", title).replace("/", "-").strip()
    return short or title.replace("/", "-").strip()


# ------------------------------------------------------------------------------------------------ main work
LABEL_KINDS = ("global_label", "label", "hierarchical_label")


def retype(lbl, kind):
    """global_label node -> label / hierarchical_label / global_label node, same place, same font colour."""
    name, at, eff, uid = lbl[1], g(lbl, "at"), g(lbl, "effects"), g(lbl, "uuid")
    shape = g(lbl, "shape")
    out = [kind, name]
    if kind != "label" and shape:
        out.append(shape)
    out += [at, eff, uid]
    if kind == "global_label":
        out = lbl
    return out


def build(root_path, sheet_dir, spread, project, titles=None, keep=("NEW PARTS",)):
    text = root_path.read_text(encoding="utf-8")
    root = parse(text)
    root_uuid = uq(g(root, "uuid")[1])
    lib_syms = {uq(s[1]): s for s in ga(g(root, "lib_symbols"), "symbol")}

    rects = [Rect(n) for n in ga(root, "rectangle")]
    texts = ga(root, "text")
    for R in rects:
        for t in texts:
            a = g(t, "at")
            if abs(float(a[1]) - R.x0) < 3 and -3.5 < R.y0 - float(a[2]) < 3:
                R.title, R.title_node = uq(t[1]), t
    for R in rects:
        for (tx, ty), name in (titles or {}).items():
            if not R.title and abs(R.x0 - tx) < 0.1 and abs(R.y0 - ty) < 0.1:
                R.title = name
    # AGENT: staging boxes (e.g. sync_sheet's "NEW PARTS") stay on the root as they are
    kept = [R for R in rects if R.title and any(R.title.startswith(k) for k in keep)]
    rects = [R for R in rects if R not in kept]
    untitled = [R for R in rects if not R.title]
    if untitled:
        raise SystemExit("untitled rectangles at " + ", ".join(f"({R.x0},{R.y0})" for R in untitled))
    for R in rects:
        outer = [P for P in rects if P is not R and P.holds(R.x0, R.y0) and P.holds(R.x1, R.y1)]
        R.parent = min(outer, key=Rect.area) if outer else None
        if R.parent:
            R.parent.children.append(R)

    def owner(x, y):
        c = [R for R in rects if R.holds(x, y)]
        return min(c, key=Rect.area) if c else None

    top_items, crossing = [], []
    title_nodes = {id(R.title_node) for R in rects}
    top_items += [R.node for R in kept]
    for n in root:
        if not isinstance(n, list) or n[0] not in ("symbol", "wire", "junction", "no_connect", "text", "bus",
                                                    "bus_entry", "polyline", "circle", "arc", "text_box",
                                                    "image") + LABEL_KINDS:
            continue
        if id(n) in title_nodes:
            continue
        if n[0] in ("polyline",):
            ps = [(float(p[1]), float(p[2])) for p in ga(g(n, "pts"), "xy")]
        elif n[0] in ("circle", "arc"):
            k = g(n, "center") or g(n, "mid"); ps = [(float(k[1]), float(k[2]))]
        elif n[0] == "text_box":
            k = g(n, "at") or g(n, "start"); ps = [(float(k[1]), float(k[2]))]
        else:
            ps = pts_of(n)
        owners = {id(owner(x, y)) for x, y in ps}
        if len(owners) > 1:
            crossing.append((n[0], ps))
            continue
        R = owner(*ps[0])
        (R.items if R else top_items).append(n)
    if crossing:
        raise SystemExit(f"{len(crossing)} items cross a rectangle edge, e.g. {crossing[:3]}")

    # label usage: which rectangles (and root) use each global label name
    def chain(R):
        out = []
        while R:
            out.append(R); R = R.parent
        return out

    users = defaultdict(set)          # name -> set of leaf owners (Rect or None for root)
    for R in rects:
        for n in R.items:
            if n[0] == "global_label":
                users[uq(n[1])].add(R)
    for n in top_items:
        if n[0] == "global_label":
            users[uq(n[1])].add(None)

    def subtree_uses(R, name):
        return any(U is not None and R in chain(U) for U in users[name])

    def outside_uses(R, name):
        return any(U is None or R not in chain(U) for U in users[name])

    def iface(R):
        return sorted(nm for nm in users if subtree_uses(R, nm) and outside_uses(R, nm))

    # label shape + colour per name (for the pin labels in the parent)
    style = {}
    for R in rects:
        for n in R.items:
            if n[0] == "global_label":
                style.setdefault(uq(n[1]), (g(n, "shape"), g(n, "effects")))

    sym_path = {}                      # symbol uuid -> list of sheet uuids (root excluded)
    pages = [0]
    files = []

    def sheet_symbol(R, parent_iface, at_root, ox, oy):
        """The sheet symbol for child R placed with top-left (ox, oy), plus the labels at its pins."""
        pins_names = iface(R)
        w, h = snap(R.x1 - R.x0), snap(R.y1 - R.y0)
        left = [nm for nm in pins_names if style[nm][0] and style[nm][0][1] == "input"]
        right = [nm for nm in pins_names if style[nm][0] and style[nm][0][1] == "output"]
        for nm in pins_names:
            if nm not in left and nm not in right:
                (left if len(left) <= len(right) else right).append(nm)
        rows = max(len(left), len(right))
        h = max(h, snap((rows + 1) * PITCH))
        pins, labels = [], []
        for side, names in (("L", left), ("R", right)):
            for i, nm in enumerate(names):
                y = oy + PITCH * (i + 1)
                x = ox if side == "L" else ox + w
                rot = "180" if side == "L" else "0"
                shape = style[nm][0] or ["shape", "passive"]
                pins.append(["pin", q(nm), shape[1], ["at", fmt(x), fmt(y), rot], ["uuid", newid()],
                             ["effects", ["font", ["size", "1.27", "1.27"]],
                              ["justify", "left" if side == "L" else "right"]]])
                eff = json.loads(json.dumps(style[nm][1])) if style[nm][1] else ["effects", ["font", ["size", "1.27", "1.27"]]]
                eff = [c for c in eff if not (isinstance(c, list) and c[0] == "justify")]
                eff.append(["justify", "right" if side == "L" else "left"])
                kind = "global_label" if at_root else ("hierarchical_label" if nm in parent_iface else "label")
                lab = [kind, q(nm)]
                if kind != "label":
                    lab.append(shape)
                lab += [["at", fmt(x), fmt(y), "180" if side == "L" else "0"], eff, ["uuid", newid()]]
                if kind == "global_label":
                    lab.append(["property", '"Intersheetrefs"', '"${INTERSHEET_REFS}"', ["at", fmt(x), fmt(y), "0"],
                                ["hide", "yes"], ["effects", ["font", ["size", "1.27", "1.27"]]]])
                labels.append(lab)
        return pins, labels, w, h

    def make(R, path_uuids):
        """Write R's sheet file (recursively its children first). Returns nothing; fills files/sym_path."""
        my_iface = set(iface(R))
        items = []
        for n in R.items:
            if n[0] == "global_label":
                n = retype(n, "hierarchical_label" if uq(n[1]) in my_iface else "label")
            items.append(n)
        # children as sheet symbols in place (spread out from R's own top-left)
        for C in sorted(R.children, key=lambda C: (C.y0, C.x0)):
            ox = snap(R.x0 + (C.x0 - R.x0) * spread)
            oy = snap(R.y0 + (C.y0 - R.y0) * spread)
            pins, labels, w, h = sheet_symbol(C, my_iface, False, ox, oy)
            items.append(sheet_node(C, ox, oy, w, h, pins, path_uuids))
            items += labels
            make(C, path_uuids + [C.sheet_uuid])
        place_and_write(R, items, path_uuids)

    def sheet_node(C, ox, oy, w, h, pins, path_uuids):
        pages[0] += 1
        # AGENT: KiCad resolves a sheet file relative to the file holding the sheet symbol
        fname = f"{sheet_dir}/{C.file}" if not path_uuids else C.file
        node = ["sheet", ["at", fmt(ox), fmt(oy)], ["size", fmt(w), fmt(h)],
                ["exclude_from_sim", "no"], ["in_bom", "yes"], ["on_board", "yes"], ["dnp", "no"],
                ["fields_autoplaced", "yes"],
                ["stroke", ["width", "0.1524"], ["type", "solid"]], ["fill", ["color", "0", "0", "0", "0.0000"]],
                ["uuid", q(C.sheet_uuid)],
                ["property", '"Sheetname"', q(sheet_name(C.title)), ["at", fmt(ox), fmt(oy - 0.7116), "0"],
                 ["effects", ["font", ["size", "1.27", "1.27"]], ["justify", "left", "bottom"]]],
                ["property", '"Sheetfile"', q(fname), ["at", fmt(ox), fmt(oy + h + 0.5884), "0"],
                 ["effects", ["font", ["size", "1.27", "1.27"]], ["justify", "left", "top"], ["hide", "yes"]]]]
        node += pins
        node.append(["instances", ["project", q(project),
                                   ["path", q("/" + "/".join([root_uuid] + path_uuids)), ["page", q(str(pages[0] + 1))]]]])
        return node

    def place_and_write(R, items, path_uuids):
        # rigid shift so the sheet's content starts at the margin
        xs, ys = [], []
        for n in items:
            for k in walk_coords(n):
                xs.append(k[0]); ys.append(k[1])
        dx, dy = snap(MARGIN - min(xs)), snap(MARGIN - min(ys))
        for n in items:
            shift(n, dx, dy)
        wmax = max(xs) + dx + MARGIN; hmax = max(ys) + dy + MARGIN
        for n in items:
            if n[0] == "symbol":
                sym_path[uq(g(n, "uuid")[1])] = path_uuids
                for inst in ga(g(n, "instances"), "project"):
                    for p in ga(inst, "path"):
                        p[1] = q("/" + "/".join([root_uuid] + path_uuids))
        used = {uq((g(n, "lib_name") or g(n, "lib_id"))[1]) for n in items if n[0] == "symbol"}
        paper = pick_paper(wmax, hmax)
        groups = []
        doc = ["kicad_sch", g(root, "version"), g(root, "generator"), g(root, "generator_version"),
               ["uuid", q(R.file_uuid)], paper,
               ["title_block", ["title", q(R.title)], g(g(root, "title_block"), "date") or ["date", '""'],
                g(g(root, "title_block"), "rev") or ["rev", '""'],
                g(g(root, "title_block"), "company") or ["company", '""']],
               ["lib_symbols"] + [lib_syms[u] for u in sorted(used) if u in lib_syms]]
        doc += items
        doc += route_groups(items)
        files.append((R, doc))

    def walk_coords(n):
        if isinstance(n, list):
            if n and n[0] in COORD_KEYS and len(n) >= 3:
                try:
                    yield float(n[1]), float(n[2])
                except ValueError:
                    pass
            if n and n[0] == "lib_symbols":
                return
            for c in n:
                yield from walk_coords(c)

    all_groups = ga(root, "group")

    def route_groups(items):
        ids = set()
        def collect(n):
            u = g(n, "uuid")
            if u:
                ids.add(u[1])
        for n in items:
            collect(n)
        out = []
        for G in all_groups:
            mem = g(G, "members")
            keep = [m for m in mem[1:] if m in ids]
            if keep and len(keep) * 2 >= len(mem) - 1:
                G2 = [c for c in G if not (isinstance(c, list) and c[0] == "members")] + [["members"] + keep]
                out.append(G2)
        return out

    # file names: <frame>/<box>.kicad_sch style, flat folder with prefixes
    for R in rects:
        chainp = [slug(P.title) for P in reversed(chain(R))]
        R.file = "__".join(chainp) + ".kicad_sch"

    frames = sorted([R for R in rects if R.parent is None], key=lambda R: (R.y0, R.x0))
    root_items = list(top_items)
    def walk_root(n):
        if isinstance(n, list):
            if n and n[0] in COORD_KEYS and len(n) >= 3:
                try:
                    yield float(n[1]), float(n[2])
                except ValueError:
                    pass
            for c in n:
                yield from walk_root(c)
    fx0, fy0 = min(F.x0 for F in frames), min(F.y0 for F in frames)
    right = 0
    for F in frames:                   # spread the frames too, with room for the pin labels left of the first column
        ox, oy = snap(2 * MARGIN + (F.x0 - fx0) * spread), snap(2 * MARGIN + (F.y0 - fy0) * spread)
        pins, labels, w, h = sheet_symbol(F, set(), True, ox, oy)
        root_items.append(sheet_node(F, ox, oy, w, h, pins, []))
        root_items += labels
        right = max(right, ox + w + MARGIN)
        make(F, [F.sheet_uuid])
    if top_items:                      # label key, staging boxes: one rigid shift to the right of the blocks
        xs = [c[0] for n in top_items for c in walk_root(n)]
        ys = [c[1] for n in top_items for c in walk_root(n)]
        dx, dy = snap(right + MARGIN - min(xs)), snap(2 * MARGIN - min(ys))
        for n in top_items:
            shift(n, dx, dy)
    for n in top_items:                 # root labels stay global
        pass
    for n in root_items:
        if n[0] == "symbol":
            sym_path[uq(g(n, "uuid")[1])] = []
    keep_heads = ("version", "generator", "generator_version", "uuid", "paper", "title_block", "lib_symbols")
    new_root = ["kicad_sch"] + [c for c in root if isinstance(c, list) and c[0] in keep_heads]
    used = {uq((g(n, "lib_name") or g(n, "lib_id"))[1]) for n in root_items if n[0] == "symbol"}
    lsi = new_root.index(g(new_root, "lib_symbols"))
    new_root[lsi] = ["lib_symbols"] + [lib_syms[u] for u in sorted(used) if u in lib_syms]
    new_root += root_items
    ext = [c for n in root_items for c in walk_root(n)]
    pi = new_root.index(g(new_root, "paper"))
    new_root[pi] = pick_paper(max(x for x, _ in ext) + 4 * MARGIN, max(y for _, y in ext) + MARGIN)
    new_root += route_groups(root_items)
    new_root.append(["sheet_instances", ["path", '"/"', ["page", '"1"']]])
    new_root += [c for c in root if isinstance(c, list) and c[0] == "embedded_fonts"]
    return new_root, files, sym_path, rects, frames, iface


def pick_paper(w, h):
    for name, (pw, ph) in (("A4", (297, 210)), ("A3", (420, 297)), ("A2", (594, 420)), ("A1", (841, 594))):
        if w <= pw and h <= ph:
            return ["paper", q(name)]
    return ["paper", '"User"', fmt(math.ceil(w / 25.4) * 25.4), fmt(math.ceil(h / 25.4) * 25.4)]


def main():
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from hwboard import load, assert_closed
    board, rest = load()
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="sheets")
    ap.add_argument("--spread", type=float, default=1.6)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--title", action="append", default=[], help='name an untitled rectangle: "x0,y0=Name"')
    a = ap.parse_args(rest)
    sch = Path(board.sch)
    assert_closed(sch)
    project = sch.stem
    new_root, files, sym_path, rects, frames, iface = build(sch, a.dir, a.spread, project,
                                                       {tuple(map(float, t.split("=", 1)[0].split(","))): t.split("=", 1)[1]
                                                        for t in a.title})
    for R in sorted(rects, key=lambda R: R.file):
        depth = 0; P = R
        while P.parent:
            depth += 1; P = P.parent
        print(f"{'  ' * depth}{R.title}  ->  {a.dir}/{R.file}  ({len(iface(R))} pins)")
    if a.dry_run:
        return
    out_dir = sch.parent / a.dir
    out_dir.mkdir(exist_ok=True)
    for R, doc in files:
        (out_dir / R.file).write_text(dump(doc) + "\n", encoding="utf-8")
    sch.write_text(dump(new_root) + "\n", encoding="utf-8")
    pro = sch.with_suffix(".kicad_pro")
    p = json.loads(pro.read_text(encoding="utf-8"))
    root_uuid = uq(g(new_root, "uuid")[1])
    p["sheets"] = [[root_uuid, "Root"]] + [[R.sheet_uuid, sheet_name(R.title)] for R, _ in files]
    pro.write_text(json.dumps(p, indent=2) + "\n", encoding="utf-8")
    (sch.parent / "outputs").mkdir(exist_ok=True)
    (sch.parent / "outputs" / "split_sheets_map.json").write_text(json.dumps(
        {"sym_path": sym_path, "sheets": {R.sheet_uuid: [sheet_name(R.title), f"{a.dir}/{R.file}"] for R in rects}},
        indent=1), encoding="utf-8")
    print(f"wrote {len(files)} sheet files to {out_dir}; map in outputs/split_sheets_map.json")


if __name__ == "__main__":
    main()
