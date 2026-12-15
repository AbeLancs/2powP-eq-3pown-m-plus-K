"""Plot consolidated v_04 results, including count > 1 helper pairs.

Run: python plot_results_v0_4_1.py
Or:  python plot_results_v0_4_1.py consolidated_2p34.json --helper my_module:getPairs
Requires matplotlib only. Import computeFull or use --compute module:computeFull.
Optional --helper module:getPairs accepts (min, max, cnt, P).
"""
import argparse
import importlib
import json
import math
import sqlite3
from pathlib import Path
from contextlib import closing
from operator import index
from preprocess_for_v04 import computeFull

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

VERSION = "0.4.1"
DEFAULT_FILE = "consolidated_2p34.json"
LINE_P_LIMIT = 650
SEARCH_P_LIMIT = 350
DEFAULT_CACHE = "helper_cache_v0_1.sqlite"
CACHE_REVISION = "1"
COLOURS = {0: "red", 1: "orange", 2: "blue"}


def prediction(m):
    return (2*m - 1)//3 if m % 3 == 2 else 2*m


def getPairs(m_min, m_max, cnt, P):
    """Return endpoint and discovered intermediate (m, successor) pairs.

    Supply computeFull in this module, or via --compute MODULE:FUNCTION.
    No intermediate search is performed beyond SEARCH_P_LIMIT.
    """
    pairs = [(m, prediction(m)) for m in dict.fromkeys((m_min, m_max))]
    if cnt <= 2 or P > SEARCH_P_LIMIT:
        return pairs
    compute = globals().get("computeFull")
    if compute is None:
        raise RuntimeError("Supply computeFull via --compute module:function "
                           "or import it into this plotting file.")
    found = 0
    for i in range(m_min + 1, m_max):
        if compute(i)[0] == P:
            pairs.append((i, (2*i-1)//3 if i % 3 == 2 else 0))
            found += 1
            if found == cnt - 2:
                break
    return pairs


class HelperCache:
    """Persistent exact-match cache; SQLite commits each completed search.

    Change revision when computeFull or helper semantics change. Decimal JSON
    preserves arbitrary-size integers, including values beyond SQLite INTEGER.
    """
    def __init__(self, filename=DEFAULT_CACHE, revision=CACHE_REVISION):
        self.filename = Path(filename)
        self.revision = str(revision)
        self.hits = self.misses = 0
        self.filename.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS pairs (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")

    def _connect(self):
        db = sqlite3.connect(self.filename, timeout=30)
        db.execute("PRAGMA synchronous=FULL")
        return db

    def get(self, helper, mn, mx, cnt, p, namespace):
        # Include cutoff and callable namespace to distinguish different policies.
        key = json.dumps([self.revision, SEARCH_P_LIMIT, namespace,
                          p, mn, mx, cnt], separators=(",", ":"))
        with closing(self._connect()) as db:
            row = db.execute("SELECT payload FROM pairs WHERE key=?", (key,)).fetchone()
        if row is not None:
            self.hits += 1
            return [tuple(pair) for pair in json.loads(row[0])]
        self.misses += 1
        print(f"Computing helper results for P={p}", flush=True)
        pairs = [tuple(map(index, pair)) for pair in helper(mn, mx, cnt, p)]
        if any(len(pair) != 2 or min(pair) < 0 for pair in pairs):
            raise ValueError(f"Invalid helper pairs at P={p}")
        # Do not cache a failed or incomplete brute-force search. Endpoint-only
        # results above the cutoff are intentional and can be cached.
        if p <= SEARCH_P_LIMIT and len({h for h, _ in pairs}) != cnt:
            print(f"Warning: P={p}: found {len({h for h, _ in pairs})}/{cnt} distinct values; not cached", flush=True)
            return pairs
        payload = json.dumps(pairs, separators=(",", ":"))
        with closing(self._connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO pairs VALUES (?, ?)", (key, payload))
        return pairs


def helper_namespace(helper):
    def name(fn):
        return f"{getattr(fn, '__module__', '')}:{getattr(fn, '__qualname__', type(fn).__qualname__)}"
    return name(helper) + ("|" + name(globals().get("computeFull")) if helper is getPairs else "")


def extractResults(filename=DEFAULT_FILE):
    """Return aligned lists of (P,k,n,min), (P,k,n,max), and counts."""
    with open(filename, "r", encoding="utf-8") as f:
        data = json.load(f)

    m_min, m_max, counts = [], [], []
    groups = sorted(data["pkn_m_min_max_cnt"], key=lambda g: g["P"])
    for group in groups:
        p = index(group["P"])
        if m_min and p == m_min[-1][0]:
            raise ValueError(f"Duplicate P group: {p}")
        if not group["entries"]:
            continue
        entry = group["entries"][-1]  # consolidator sorts by numeric (k,n)
        keys = [key for key in entry if key != "cnt"]
        if len(keys) != 1:
            raise ValueError(f"Expected exactly one k,n key at P={p}")
        k, n = map(int, keys[0].split(","))
        mn, mx = map(index, entry[keys[0]])
        cnt = index(entry["cnt"])
        if not (0 <= mn <= mx and cnt >= 0):
            raise ValueError(f"Invalid min/max/count at P={p}")
        m_min.append((p, k, n, mn))
        m_max.append((p, k, n, mx))
        counts.append(cnt)
    return m_min, m_max, counts


def plotResults(m_min, m_max, counts, helper=None, *, show=True, cache_file=DEFAULT_CACHE, cache_revision=CACHE_REVISION):
    """Plot aligned result lists. helper(min, max, cnt, P) returns (h0,hF) pairs.

    Returns (fig, ax); show=False is useful for testing or embedding.
    All classification and edge tests use exact integers.
    Zero counts are accepted; positive endpoints are plotted even for zero
    counts. Zero-valued endpoints are omitted, without joining across them.
    """
    if helper is None:
        helper = getPairs
    if not (len(m_min) == len(m_max) == len(counts)):
        raise ValueError("Result arrays must have the same length")
    for a, b, cnt in zip(m_min, m_max, counts):
        if a[:3] != b[:3] or not (0 <= a[3] <= b[3] and cnt >= 0):
            raise ValueError(f"Misaligned or invalid result: {a}, {b}, {cnt}")
    if any(a[0] >= b[0] for a, b in zip(m_min, m_min[1:])):
        raise ValueError("P must be strictly increasing")

    cache = HelperCache(cache_file, cache_revision) if cache_file is not None else None

    # Compute helper results only for multiple-result groups.
    extra = {0: [], 1: [], 2: []}
    helper_pairs = {}
    purple_edges = set()
    predicted = []
    for a, b, cnt in zip(m_min, m_max, counts):
        p, k, n, mn = a
        mx = b[3]
        if cnt <= 1:
            continue
        # Even external helpers cannot launch expensive searches above 320.
        # Endpoint predictions are still generated by the built-in helper.
        active_helper = getPairs if p > SEARCH_P_LIMIT else helper
        pairs = set()
        raw_pairs = (cache.get(active_helper, mn, mx, cnt, p, helper_namespace(active_helper))
                     if cache is not None else active_helper(mn, mx, cnt, p))
        for pair in raw_pairs:
            h0, hF = map(index, pair)
            if h0 < 0 or hF < 0:
                raise ValueError(f"Negative helper value at P={p}")
            if h0 > 0:
                pairs.add((h0, hF))
        helper_pairs[p] = sorted(pairs)
        for h0, hF in sorted(pairs):
            if h0 not in (mn, mx):
                extra[h0 % 3].append((p, k, n, h0, cnt, hF))

    if cache is not None:
        print(f"Helper cache: {cache.hits} hits, {cache.misses} misses", flush=True)

    fig, ax = plt.subplots(figsize=(16, 9))
    ax.set_yscale("log", base=2)
    scatter_data = {}

    def scatter_points(kind, points, mod, marker, size, zorder):
        if not points:
            return
        artist = ax.scatter([r[0] for r in points], [r[3] for r in points],
                            color=COLOURS[mod], marker=marker, s=size,
                            zorder=zorder, picker=6)
        scatter_data[artist] = (kind, points)

    for mod in range(3):
        scatter_points("m_min", [(*r, c, None) for r, c in zip(m_min, counts)
                                  if r[3] > 0 and r[3] % 3 == mod], mod, "o", 8, 3)
        scatter_points("m_max", [(*r, c, None) for r, a, c in zip(m_max, m_min, counts)
                                  if r[3] > 0 and r[3] != a[3] and r[3] % 3 == mod], mod, "x", 12, 4)
        scatter_points("m_extra", extra[mod], mod, "D", 6, 4)

    for i, (a, b) in enumerate(zip(m_min, m_min[1:])):
        p0, k, n, h0 = a
        p1, _, _, h1 = b
        if p1 != p0 + 1 or p1 > LINE_P_LIMIT or h0 <= 0 or h1 <= 0:
            continue
        # Both exact minimum transitions remain eligible.
        if h1 == 2 * h0:
            ax.plot([p0, p1], [h0, h1], color="green", linewidth=1, zorder=1)
        elif h0 % 3 == 2 and 3 * h1 == 2 * h0 - 1:
            ax.plot([p0, p1], [h0, h1], color="blue", linewidth=1, zorder=1)
        else:
            # The requested fallback is doubling, even for an m2 source.
            predicted.append((p1, k, n, 2*h0, counts[i], None))
            ax.plot([p0, p1], [h0, 2*h0], color="grey",
                    linestyle="--", linewidth=1, alpha=0.7, zorder=1)
        # Match source helper successors to the actual next minimum.
        # Exclude the minimum itself to avoid painting over green/blue lines.
        for hm, hf in helper_pairs.get(p0, ()):
            if hm != h0 and hf == h1:
                purple_edges.add((p0, hm, p1, h1))

    for p0, h0, p1, h1 in sorted(purple_edges):
        ax.plot([p0, p1], [h0, h1], color="purple", linewidth=0.6, zorder=2)

    if predicted:
        artist = ax.scatter([r[0] for r in predicted], [r[3] for r in predicted],
                            color="grey", marker="_", s=15, zorder=3, picker=6)
        scatter_data[artist] = ("doubling prediction", predicted)

    for (p, _, _, _), cnt in zip(m_min, counts):
        if cnt > 1:
            ax.axvline(p, color="grey", linewidth=0.4, alpha=0.3, zorder=0)

    # Preserve the P extent even if a group has only zero-valued points.
    if m_min:
        ax.update_datalim([(r[0], 1) for r in m_min], updatey=False)
        ax.autoscale_view(scaley=False)
    if not scatter_data:
        ax.set_ylim(1, 2)


    # Secondary axis: successive minimum ratios
    ax_ratio = ax.twinx()

    ratio_p = []
    ratio_values = []

    for a, b in zip(m_min, m_min[1:]):

        p0, k0, n0, h0 = a
        p1, k1, n1, h1 = b

        # Require actual consecutive P values
        if p1 != p0 + 1:
            continue

        # Avoid division by zero
        if h0 <= 0:
            continue

        ratio_p.append(p1)
        ratio_values.append(h1 / h0)

    # Ratio scatter points
    ax_ratio.scatter(
        ratio_p,
        ratio_values,
        marker="+",
        color="darkblue",
        s=12,
        linewidths=0.7,
        alpha=0.8,
        label=r"$h_1/h_0$"
    )

    # Horizontal reference lines
    ax_ratio.axhline(
        y=2,
        color="skyblue",
        linewidth=0.8,
        alpha=0.7
    )

    ax_ratio.axhline(
        y=2/3,
        color="skyblue",
        linewidth=0.8,
        alpha=0.7
    )

    # Secondary axis configuration
    ax_ratio.set_ylim(0, 4)
    ax_ratio.set_yticks([0, 2/3, 1, 2, 3, 4])
    ax_ratio.set_yticklabels(
        ["0", r"$2/3$", "1", "2", "3", "4"]
    )

    ax_ratio.set_ylabel(
        r"Successive minimum ratio ($h_1/h_0$)",
        color="darkblue"
    )

    ax_ratio.tick_params(axis="y", colors="darkblue")
    ax_ratio.spines["right"].set_color("darkblue")
    ax_ratio.grid(False)    

    ax.set_xlabel("P")
    ax.set_ylabel("m (log2 scale)")
    ax.set_title("Hailstones (hg, same tuple) by terminating P")
    ax.grid(True, alpha=0.15)
    handles = [Line2D([], [], marker="o", linestyle="None", color=COLOURS[m],
                      label=f"$h_g \equiv m_{m}$ {m} mod 3") for m in range(3)]
    handles += [Line2D([], [], marker="o", linestyle="None", color="grey", label="$h_g = h_{min}$ for $(P,k,n)$"),
                Line2D([], [], marker="x", linestyle="None", color="grey", label="$h_{max}$ for $(P,k,n)$"),
                Line2D([], [], marker="D", linestyle="None", color="grey", label="$h_{alt}$ for $(P,k,n)$"),
                Line2D([], [], marker="_", linestyle="--", color="grey", label="$h_{g(P+1)} = 2\cdot h_{g(P)}$"),
                Line2D([], [], color="blue", label="$h_{g(P)} \equiv m_2 \Rightarrow h_{g(P+1)}$"),
                Line2D([], [], color="green", label="$h_{g(P)} \Rightarrow (2 \cdot h_{g(P)},P+1)$"),
                Line2D([], [], color="purple", label="$h_{alt(P)} \equiv m_2 \Rightarrow h_{g(P+1)}$"),
                Line2D([], [], color="grey", alpha=0.4, label="Count > 1")]
    ax.legend(handles=handles, loc="upper left", ncol=2)
    fig.tight_layout()
    original_xlim = ax.get_xlim()
    original_ylim = ax.get_ylim()

    # Native Matplotlib hover: exact values are taken from the stored tuples,
    # never reconstructed from floating-point screen coordinates.
    annotation = ax.annotate("", xy=(0, 1), xytext=(12, 12),
                             textcoords="offset points", zorder=10,
                             bbox=dict(boxstyle="round", fc="white", ec="grey", alpha=.95),
                             arrowprops=dict(arrowstyle="->", color="grey"))
    annotation.set_visible(False)
    last_hit = None

    def hide_hover():
        nonlocal last_hit
        last_hit = None
        if annotation.get_visible():
            annotation.set_visible(False)
            fig.canvas.draw_idle()

    def onHover(event):
        nonlocal last_hit
        toolbar = getattr(fig.canvas, "toolbar", None)
        if event.inaxes != ax or getattr(toolbar, "mode", ""):
            hide_hover()
            return
        candidates = []
        for artist, (kind, points) in scatter_data.items():
            hit, info = artist.contains(event)
            if hit:
                for j in info["ind"]:
                    j = int(j)
                    p, k, n, m, cnt, hF = points[j]
                    x, y = ax.transData.transform((p, m))
                    distance = (x-event.x)**2 + (y-event.y)**2
                    candidates.append((distance, kind, j, artist, points[j]))
        if not candidates:
            hide_hover()
            return
        # Prefer minimum points at identical screen positions; report all
        # coincident records at that exact (P,m), including helper successors.
        _, kind, j, artist, point = min(candidates, key=lambda q: (q[0], q[1] != "m_min"))
        p, k, n, m, cnt, hF = point
        coincident = [(kind2, r[5]) for _, kind2, _, _, r in candidates
                      if r[0] == p and r[3] == m]
        details = tuple(sorted(set(coincident), key=lambda v: (v[0], v[1] is not None, v[1] or 0)))
        hit_key = (p, m, details)
        if hit_key == last_hit and annotation.get_visible():
            return
        last_hit = hit_key
        kinds = " / ".join(sorted({v[0] for v in details}))
        text = (f"P = {p}\nk = {k}\nn = {n}\n{kinds} = {m:,}"
                f"\nm mod 3 = {m % 3}\nCount = {cnt:,}")
        if kind == "doubling prediction":
            text = (f"P = {p}\nPredicted m = {m:,}\nSource P = {p-1}"
                    f"\nSource m_min = {m//2:,}\nSource k = {k}\nSource n = {n}"
                    f"\nSource count = {cnt:,}")
        for successor in sorted({v[1] for v in details if v[1] is not None}):
            text += f"\nHelper hF = {successor:,}"
        annotation.xy = (p, m)
        annotation.set_text(text)
        # Flip offset near top/right so annotation stays on the plot.
        right = event.x > ax.bbox.x0 + .65 * ax.bbox.width
        top = event.y > ax.bbox.y0 + .65 * ax.bbox.height
        annotation.set_position((-12 if right else 12, -12 if top else 12))
        annotation.set_ha("right" if right else "left")
        annotation.set_va("top" if top else "bottom")
        annotation.set_visible(True)
        fig.canvas.draw_idle()

    def onScroll(event):
        if event.inaxes != ax or event.xdata is None or event.ydata is None:
            return
        if event.ydata <= 0 or event.button not in ("up", "down"):
            return
        hide_hover()
        steps = abs(getattr(event, "step", 1) or 1)
        scale = 1.25 ** (-steps if event.button == "up" else steps)
        xmin, xmax = ax.get_xlim()
        ymin, ymax = map(math.log2, ax.get_ylim())
        x, y = event.xdata, math.log2(event.ydata)
        new_x = (x + (xmin-x)*scale, x + (xmax-x)*scale)
        new_log_y = (y + (ymin-y)*scale, y + (ymax-y)*scale)
        # Bound extreme zooms to finite, positive float coordinates.
        if not all(map(math.isfinite, (*new_x, *new_log_y))):
            return
        if new_log_y[0] < -1022 or new_log_y[1] > 1023:
            return
        new_y = tuple(2.0 ** v for v in new_log_y)
        if new_x[0] >= new_x[1] or new_y[0] >= new_y[1]:
            return
        ax.set_xlim(new_x)
        ax.set_ylim(new_y)
        fig.canvas.draw_idle()

    def onKey(event):
        if event.key in ("r", "R"):
            hide_hover()
            ax.set_xlim(original_xlim)
            ax.set_ylim(original_ylim)
            fig.canvas.draw_idle()

    fig.canvas.mpl_connect("motion_notify_event", onHover)
    fig.canvas.mpl_connect("axes_leave_event", lambda event: hide_hover())
    fig.canvas.mpl_connect("scroll_event", onScroll)
    fig.canvas.mpl_connect("key_press_event", onKey)
    if show:
        plt.show()
    return fig, ax


def main():
    print(f"Not all hailstones are plotted for P>{SEARCH_P_LIMIT}. Beyond P={SEARCH_P_LIMIT}, only min and max hg are shown")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("filename", nargs="?", default=DEFAULT_FILE)
    parser.add_argument("--helper", metavar="MODULE:FUNCTION",
                        help="Import helper instead of using getPairs in this file")
    parser.add_argument("--compute", metavar="MODULE:FUNCTION",
                        help="Import computeFull for the built-in helper")
    parser.add_argument("--cache", default=DEFAULT_CACHE, help="SQLite helper cache path")
    parser.add_argument("--cache-revision", default=CACHE_REVISION,
                        help="Change after modifying computeFull or helper logic")
    parser.add_argument("--no-cache", action="store_true", help="Bypass persistent cache")
    args = parser.parse_args()
    if args.compute:
        module, _, function = args.compute.partition(":")
        globals()["computeFull"] = getattr(importlib.import_module(module), function or "computeFull")
    helper = getPairs
    if args.helper:
        module, sep, function = args.helper.partition(":")
        helper = getattr(importlib.import_module(module), function if sep else "getPairs")
    plotResults(*extractResults(args.filename), helper=helper,
                cache_file=None if args.no_cache else args.cache,
                cache_revision=args.cache_revision)


if __name__ == "__main__":
    main()
