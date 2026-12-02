"""Trace impedance from the cross-section: a small 2D field solver (single-ended and differential, stripline / microstrip).

WHAT IT DOES
  A trace's impedance depends on its width, its copper thickness, how far it is from the ground planes around it and
  the dielectric (the board material, with its relative permittivity Er / Dk) in between. Closed-form formulas
  (IPC-2141) are rough for the thin, asymmetric layers of a 6-layer board, so this solves the electric field in the
  cross-section directly, like the fab's calculators (Polar SI9000 style):
    - the cross-section is a grid; ground planes above and below (or air above, for a top-layer microstrip), grounded
      side walls far away, the trace(s) at a fixed voltage;
    - solve Laplace's equation div(Er grad V) = 0 on the grid (finite differences, one sparse linear solve);
    - capacitance per metre C from the stored field energy; again with every Er = 1 (air) for C0;
    - Z0 = 1 / (c * sqrt(C * C0)), effective Er = C / C0. Differential: the two traces at +1 / -1 V (odd mode),
      Zdiff = 2 * Z_odd. Also reports the even mode and Zcommon = Z_even / 2.
  Prints the answer at two grid sizes; the difference is the discretisation error, so you can see it converged.
  --sweep finds the width for a target impedance (bisection).

HOW TO RUN (any Python 3 with numpy + scipy)
  python tools/impedance.py --w 0.10 --t 0.035 --above 0.0994 4.1 --below 0.55 4.6
  python tools/impedance.py --w 0.09 --s 0.22 --t 0.035 --above 0.0994 4.1 --below 0.55 4.6     # differential
  python tools/impedance.py --t 0.035 --above 0.0994 4.1 --below 0.55 4.6 --target 50            # width for 50 ohm
  python tools/impedance.py --w 0.3 --t 0.045 --below 0.0994 4.1 --microstrip                    # top layer
  python tools/impedance.py --selftest                                                           # vs exact formula
  --above H ER  dielectric from the trace's TOP surface to the upper plane (prepreg that flows around the trace; it
                also fills the trace's own height beside it). Omit with --microstrip (air above, no solder mask).
  --below H ER  dielectric from the trace's BOTTOM surface to the lower plane (the core the trace is etched on)
  --w / --s / --t  trace width, edge-to-edge gap of a pair, copper thickness (mm). 1 oz = 0.035, 0.5 oz = 0.0152
  --cpw G       ground pour on the trace's own layer, G mm from the trace / pair edges (the zone clearance); lowers Z
  --grid G      finest grid step, mm (default: thickness / 8, at most 0.004)

PSEUDOCODE
  1. Build a non-uniform grid with a node on every trace edge and layer boundary (no snapping): step <= --grid near the
     traces, growing to 0.05 mm far out; x across +-(pair width / 2 + side margin), y from the lower plane to the upper
     plane (microstrip: to 10 x the dielectric height of air). Cell permittivity: --below Er under the trace bottom, --above Er from there
     up (air for microstrip).
  2. Fixed nodes: planes and side walls 0 V, trace cells +1 (pair: +1 / -1 odd, +1 / +1 even). Unknown nodes: one row of
     the sparse matrix each, 5-point stencil with the face permittivity = mean of the two cells beside that face.
  3. Solve; energy W = 1/2 sum(eps |E|^2) per cell -> C = 2 W / (sum of V^2 over the conductors' pair voltages).
  4. Same with Er = 1 -> C0. Z0 = 1 / (c sqrt(C C0)). Repeat at half the grid step; print both.
  --selftest: symmetric stripline, very thin trace vs Cohn's exact formula Z0 = 30 pi / sqrt(Er) * K(k) / K(k'),
  k = sech(pi w / 2 b): must agree within 2 %.

RULES / LIMITS
  Rectangular traces (no etch trapezoid; real traces are a little narrower on top -> Z a few % higher), no solder mask
  on microstrip (mask lowers Z ~2-5 ohm), lossless, quasi-static (fine up to a few GHz for these sizes). Planes are
  assumed solid under the whole trace: over a split / pour gap the real Z is higher.
  # TODO: trapezoid etch factor; solder-mask layer on microstrip.
"""
import argparse, math, sys
import numpy as np
import warnings
warnings.filterwarnings("ignore", "Mean of empty slice")
import scipy.sparse as sp
import scipy.sparse.linalg as spla

C_LIGHT = 299792458.0
EPS0 = 8.8541878128e-12


def axis(breaks, fine, h, hmax=0.05, grow=1.2):
    """Node coordinates with a node exactly on every break point. Inside [fine[0], fine[1]] the step is <= h; outside
    it grows by `grow` per step away from that window, up to hmax (the far field changes slowly)."""
    breaks = sorted(set(round(v, 9) for v in breaks))
    out = [breaks[0]]
    for a, b in zip(breaks, breaks[1:]):
        x = a
        while b - x > 1e-9:
            d = max(fine[0] - x, x - fine[1], 0.0)            # distance outside the fine window
            step = min(hmax, h * grow ** (d / max(h, 1e-6) * 0.25)) if d > 0 else h
            n = max(1, int(math.ceil((b - x) / step - 1e-9)))
            x = x + (b - x) / n if n == 1 else x + step
            out.append(min(x, b))
        out[-1] = b
    return np.array(out)


def solve(w, s, t, above, below, microstrip, h, er_override=None, mode="odd", margin=None, cpw=None):
    """Capacitance per metre (F/m) per conductor at its voltage. mode: 'single', 'odd', 'even'.
    Finite volumes on a non-uniform grid with nodes on every trace edge and layer boundary (no snapping)."""
    hb, erb = below
    if microstrip:
        ha, era = 10 * hb, 1.0
    else:
        ha, era = above
    if er_override is not None:
        erb = era = er_override
    pair = mode != "single"
    traces = [(-w / 2, w / 2, 1.0)] if not pair else [(-s / 2 - w, -s / 2, 1.0), (s / 2, s / 2 + w, -1.0 if mode == "odd" else 1.0)]
    span = (2 * w + s) if pair else w
    margin = margin if margin is not None else max(8 * (hb + (0 if microstrip else ha)), 1.5)
    X = span / 2 + margin
    Htot = hb + t + ha
    gx = [] if cpw is None else [-span / 2 - cpw, span / 2 + cpw]
    xs = axis([-X, X] + gx + [e for x0, x1, _ in traces for e in (x0, x1)], (-span / 2 - 3 * t - (cpw or 0), span / 2 + 3 * t + (cpw or 0)), h)
    ys = axis([0, hb, hb + t, Htot], (0, hb + t + (min(ha, 4 * hb) if microstrip else ha)), h, hmax=0.05)
    nx, ny = len(xs), len(ys)
    dx, dy = np.diff(xs), np.diff(ys)
    yc = (ys[:-1] + ys[1:]) / 2
    epsc = np.where(yc < hb, erb, era)[:, None] * np.ones(nx - 1)[None, :]       # cell permittivity
    V = np.zeros((ny, nx)); fixed = np.zeros((ny, nx), bool)
    fixed[0, :] = True; fixed[:, 0] = True; fixed[:, -1] = True
    if not microstrip:
        fixed[-1, :] = True
    yin = (ys >= hb - 1e-9) & (ys <= hb + t + 1e-9)
    for x0, x1, v in traces:
        m = yin[:, None] & ((xs >= x0 - 1e-9) & (xs <= x1 + 1e-9))[None, :]
        fixed |= m; V[m] = v
    if cpw is not None:                                    # coplanar ground (pour) beside the trace(s), 0 V
        m = yin[:, None] & (np.abs(xs) >= span / 2 + cpw - 1e-9)[None, :]
        fixed |= m; V[m] = 0.0
    # padded cell arrays (zero outside) so every node has 4 surrounding cells: cell (j, i) spans nodes j..j+1, i..i+1
    E = np.zeros((ny + 1, nx + 1)); E[1:-1, 1:-1] = epsc
    DX = np.zeros(nx + 1); DX[1:-1] = dx
    DY = np.zeros(ny + 1); DY[1:-1] = dy
    J, I = np.mgrid[0:ny, 0:nx]
    # cells around node (j, i): SW = E[j, i], SE = E[j, i+1], NW = E[j+1, i], NE = E[j+1, i+1]
    sw, se, nw, ne = E[J, I], E[J, I + 1], E[J + 1, I], E[J + 1, I + 1]
    dxw, dxe, dys, dyn = DX[I], DX[I + 1], DY[J], DY[J + 1]
    with np.errstate(divide="ignore", invalid="ignore"):
        cE = np.where(dxe > 0, (se * dys + ne * dyn) / 2 / dxe, 0)
        cW = np.where(dxw > 0, (sw * dys + nw * dyn) / 2 / dxw, 0)
        cN = np.where(dyn > 0, (nw * dxw + ne * dxe) / 2 / dyn, 0)
        cS = np.where(dys > 0, (sw * dxw + se * dxe) / 2 / dys, 0)
    unk = ~fixed
    idx = -np.ones((ny, nx), int); idx[unk] = np.arange(unk.sum())
    jj, ii = np.nonzero(unk)
    k = idx[jj, ii]
    rows, cols, vals = [k], [k], [np.zeros(len(k))]
    rhs = np.zeros(len(k))
    for dj, di, c in ((0, 1, cE), (0, -1, cW), (1, 0, cN), (-1, 0, cS)):
        nj, ni = jj + dj, ii + di
        ok = (nj >= 0) & (nj < ny) & (ni >= 0) & (ni < nx)
        coef = np.where(ok, c[jj, ii], 0.0)
        vals[0] = vals[0] + coef
        njc, nic = np.clip(nj, 0, ny - 1), np.clip(ni, 0, nx - 1)
        u = ok & unk[njc, nic]
        rows.append(k[u]); cols.append(idx[njc[u], nic[u]]); vals.append(-coef[u])
        f = ok & fixed[njc, nic]
        np.add.at(rhs, k[f], coef[f] * V[njc[f], nic[f]])
    A = sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(len(k), len(k)))
    V[unk] = spla.spsolve(A, rhs)
    # field energy per cell (2D: units cancel, W in J/m per eps0)
    Ex = ((V[:-1, 1:] - V[:-1, :-1]) + (V[1:, 1:] - V[1:, :-1])) / (2 * dx[None, :])
    Ey = ((V[1:, :-1] - V[:-1, :-1]) + (V[1:, 1:] - V[:-1, 1:])) / (2 * dy[:, None])
    W = 0.5 * EPS0 * np.sum(epsc * (Ex ** 2 + Ey ** 2) * dx[None, :] * dy[:, None])
    vsq = sum(v * v for *_, v in traces)
    return 2 * W / vsq


def z(w, s, t, above, below, microstrip, h, mode, cpw=None):
    c = solve(w, s, t, above, below, microstrip, h, mode=mode, cpw=cpw)
    c0 = solve(w, s, t, above, below, microstrip, h, er_override=1.0, mode=mode, cpw=cpw)
    return 1 / (C_LIGHT * math.sqrt(c * c0)), c / c0


def report(a, h):
    if a.s is None:
        z0, ee = z(a.w, None, a.t, a.above, a.below, a.microstrip, h, "single", a.cpw)
        return z0, f"Z0 {z0:6.2f} ohm  Er_eff {ee:.2f}  (grid {h * 1000:.1f} um)"
    zo, ee = z(a.w, a.s, a.t, a.above, a.below, a.microstrip, h, "odd", a.cpw)
    ze, _ = z(a.w, a.s, a.t, a.above, a.below, a.microstrip, h, "even", a.cpw)
    return 2 * zo, f"Zdiff {2 * zo:6.2f} ohm  Zodd {zo:.2f}  Zeven {ze:.2f}  Zcommon {ze / 2:.2f}  Er_eff(odd) {ee:.2f}  (grid {h * 1000:.1f} um)"


def selftest():
    """Two closed forms: symmetric stripline (Cohn, exact for zero thickness) and microstrip (Hammerstad-Jensen 1980,
    zero thickness, quoted ~0.2 % accurate). Very thin trace so the thickness effect is negligible."""
    from scipy.special import ellipk
    ok = True
    b, w, er, t = 0.5, 0.2, 4.3, 0.0002
    k = 1 / math.cosh(math.pi * w / (2 * b)); kp = math.sqrt(1 - k * k)
    exact = 30 * math.pi / math.sqrt(er) * ellipk(k * k) / ellipk(kp * kp)
    num, _ = z(w, None, t, ((b - t) / 2, er), ((b - t) / 2, er), False, 0.0005, "single")
    good = abs(num - exact) / exact < 0.015
    ok &= good
    print(f"selftest stripline  b={b} w={w} Er={er}: Cohn {exact:.2f} ohm, solver {num:.2f} ohm -> {'OK' if good else 'FAIL'}")
    hh, w = 0.2, 0.35
    u = w / hh
    a_ = 1 + math.log((u ** 4 + (u / 52) ** 2) / (u ** 4 + 0.432)) / 49 + math.log(1 + (u / 18.1) ** 3) / 18.7
    b_ = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    ee = (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a_ * b_)
    f = 6 + (2 * math.pi - 6) * math.exp(-(30.666 / u) ** 0.7528)
    hj = 60 / math.sqrt(ee) * math.log(f / u + math.sqrt(1 + (2 / u) ** 2))
    num, ee2 = z(w, None, t, None, (hh, er), True, 0.0005, "single")
    good = abs(num - hj) / hj < 0.015
    ok &= good
    print(f"selftest microstrip h={hh} w={w} Er={er}: Hammerstad-Jensen {hj:.2f} ohm (Er_eff {ee:.3f}), solver {num:.2f} ohm (Er_eff {ee2:.3f}) -> {'OK' if good else 'FAIL'}")
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--w", type=float)
    ap.add_argument("--s", type=float)
    ap.add_argument("--t", type=float, default=0.035)
    ap.add_argument("--above", nargs=2, type=float, metavar=("H", "ER"))
    ap.add_argument("--below", nargs=2, type=float, metavar=("H", "ER"))
    ap.add_argument("--microstrip", action="store_true")
    ap.add_argument("--grid", type=float)
    ap.add_argument("--cpw", type=float, help="ground pour on the trace's layer at this edge gap, mm (zone clearance)")
    ap.add_argument("--target", type=float, help="find the width for this impedance (single, or diff with --s)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        sys.exit(0 if selftest() else 1)
    if not a.below or (not a.microstrip and not a.above):
        ap.error("--below needed, and --above unless --microstrip")
    h = a.grid or min(a.t / 8, 0.004)
    if a.target:
        lo, hi = 0.03, 1.0
        for _ in range(14):
            a.w = (lo + hi) / 2
            zz, _ = report(a, h * 1.5)
            lo, hi = (a.w, hi) if zz > a.target else (lo, a.w)
        a.w = round((lo + hi) / 2, 4)
        print(f"width for {a.target} ohm: {a.w:.4f} mm (coarse grid; check below)")
    print(f"w {a.w} mm" + (f", gap {a.s} mm" if a.s is not None else "") + f", t {a.t} mm, above {a.above or 'air'}, below {a.below}"
          + (f", pour {a.cpw} mm beside" if a.cpw is not None else ""))
    for hh in (2 * h, h):
        print("  " + report(a, hh)[1])


if __name__ == "__main__":
    main()
