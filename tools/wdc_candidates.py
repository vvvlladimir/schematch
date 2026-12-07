#!/usr/bin/env python3
"""Search-space reduction (blockers) for the WDC Product tables, step 3 of
docs/wdc-product-matching-report.md.

    .venv/bin/python tools/wdc_candidates.py evaluate results/<run>

Each blocker is scored against two references:

- the ground truth (ground_truth/wdc_product, tools/wdc_gt.py): which share of
  the true column pairs survives the blocker. This is the main measure;
- as proposed in the course (Einführung, slide 13), every matcher is run on all
  column pairs of all shop pairs (tools/wdc_scenarios.py) and the correspondences
  it selects (mutual top-1) serve as its reference. This shows how much a blocker
  changes a matcher's result, not whether it removes correct pairs.

    PC = reference pairs kept by the blocker / all reference pairs
    RR = 1 - candidates / all cross-table column pairs

A blocker suits a matcher when it keeps almost all of that matcher's
correspondences (PC near 100%) while removing many pairs (high RR).
The blockers look only at values, never at column names.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import math
import re
import sys
import time
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

import wdc_matches
from wdc_scenarios import safe_name

csv.field_size_limit(sys.maxsize)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = ROOT / "datasets-local" / "wdc"
SAMPLE = 100  # values per column used for profiling


# ------------------------------------------------------------------ data --

class Column:
    __slots__ = ("idx", "table", "name", "values", "type", "tokens", "patterns", "features")

    def __init__(self, idx, table, name, values):
        self.idx, self.table, self.name, self.values = idx, table, name, values


def load(base: Path = DEFAULT_DIR) -> list[Column]:
    """Non-empty columns of the cleaned tables (empty ones cannot be matched from values)."""
    cols = []
    for path in sorted((base / "clean").glob("*.csv")):
        with path.open(encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh))
        header, body = rows[0], rows[1:]
        for c, name in enumerate(header):
            values = [r[c] for r in body if c < len(r) and r[c]]
            if values:
                cols.append(Column(len(cols), path.stem, name, values))
    return cols


# --------------------------------------------------------- column profile --

NUM_RE = re.compile(r"^[+-]?(\d+(\.\d+)?|\.\d+)$")
DATE_RE = re.compile(
    r"^(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}"                      # 2023-10-04, 2023/10/12
    r"|\d{1,2}[-/.]\d{1,2}[-/.]\d{4}"                       # 04.10.2023
    r"|(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4})",  # Oct. 21, 2023
    re.I)
# ISO 4217 codes; other three-letter capitals (brands such as "ESR") are not currency.
CURRENCIES = set("""
AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD
CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD
GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT
LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR
NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP
STN SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD XOF XPF
YER ZAR ZMW ZWL RUR
""".split())
URL_RE = re.compile(r"^(https?:)?//")
ENUM_RE = re.compile(r"schema\.org/", re.I)
# schema.org ItemAvailability and OfferItemCondition members, compared without
# case, spaces, "_" or "-": InStock, in_stock, inStock -> instock.
ENUM_VALUES = {
    "instock", "outofstock", "preorder", "presale", "backorder", "discontinued",
    "instoreonly", "onlineonly", "limitedavailability", "soldout", "madetoorder",
    "newcondition", "usedcondition", "refurbishedcondition", "damagedcondition",
}
ID_RE = re.compile(r"^[\w\-./#:\[\]|]{3,80}$")


def value_type(v: str) -> str:
    if (ENUM_RE.search(v) and len(v) < 80) or re.sub(r"[\s_\-]", "", v.lower()) in ENUM_VALUES:
        return "enum"
    if URL_RE.match(v):
        return "url"
    if DATE_RE.match(v):
        return "date"
    if v.upper() in CURRENCIES and len(v) == 3:
        return "currency"
    if NUM_RE.match(v):
        return "number"
    if ID_RE.match(v) and (any(ch.isdigit() for ch in v) or re.search(r"[a-z][\-:_\[][A-Za-z]", v)):
        return "code"
    return "text"


def column_type(values: list[str]) -> str:
    return Counter(value_type(v) for v in values[:SAMPLE]).most_common(1)[0][0]


def features(values: list[str]) -> list[float]:
    vs = values[:SAMPLE]
    lengths = [len(v) for v in vs]
    s = "".join(vs) or " "
    n = len(s)
    mean = sum(lengths) / len(lengths)
    sd = (sum((x - mean) ** 2 for x in lengths) / len(lengths)) ** 0.5
    return [
        math.log1p(mean), math.log1p(sd),
        sum(ch.isdigit() for ch in s) / n,
        sum(ch.isalpha() for ch in s) / n,
        sum(ch.isspace() for ch in s) / n,
        sum(not ch.isalnum() and not ch.isspace() for ch in s) / n,
        sum(ch.isupper() for ch in s) / n,
        len(set(vs)) / len(vs),
        math.log1p(sum(len(v.split()) for v in vs) / len(vs)),
    ]


def profile(cols: list[Column]) -> None:
    for c in cols:
        c.type = column_type(c.values)
        c.tokens = {w for v in c.values[:SAMPLE] for w in re.findall(r"\w+", v.lower())}
        c.patterns = {shape(v) for v in c.values[:SAMPLE]}
        c.features = features(c.values)
    dims = len(cols[0].features)
    mu = [sum(c.features[k] for c in cols) / len(cols) for k in range(dims)]
    sd = [(sum((c.features[k] - mu[k]) ** 2 for c in cols) / len(cols)) ** 0.5 or 1.0 for k in range(dims)]
    for c in cols:
        c.features = [(c.features[k] - mu[k]) / sd[k] for k in range(dims)]


# -------------------------------------------------------- candidate rules --

def pairs_from_buckets(cols: list[Column], buckets: dict) -> set[tuple[int, int]]:
    out = set()
    for ids in buckets.values():
        for i, j in combinations(ids, 2):
            if cols[i].table != cols[j].table:
                out.add((i, j) if i < j else (j, i))
    return out


def blocking(cols: list[Column], key) -> set[tuple[int, int]]:
    buckets = defaultdict(list)
    for c in cols:
        k = key(c)
        if k is not None:
            buckets[k].append(c.idx)
    return pairs_from_buckets(cols, buckets)


# Further passes group types that the same attribute takes in different shops:
# pass 2: SKUs are numbers in one shop and codes in another;
# pass 3: IDs are codes in one shop and free text in another.
PASS2 = {"number": "idlike", "code": "idlike"}
PASS3 = {"code": "codetext", "text": "codetext"}


def type_blocking_two_pass(cols):
    return blocking(cols, lambda c: c.type) | blocking(cols, lambda c: PASS2.get(c.type, c.type))


def type_blocking_three_pass(cols):
    return type_blocking_two_pass(cols) | blocking(cols, lambda c: PASS3.get(c.type))


def top_k(cols, base: set[tuple[int, int]], k: int) -> set[tuple[int, int]]:
    """Keep, for every column, its k nearest columns per other table (union of both directions)."""
    near = defaultdict(lambda: defaultdict(list))
    for i, j in base:
        d = sum((x - y) ** 2 for x, y in zip(cols[i].features, cols[j].features))
        near[i][cols[j].table].append((d, j))
        near[j][cols[i].table].append((d, i))
    out = set()
    for i, per_table in near.items():
        for lst in per_table.values():
            for _, j in sorted(lst)[:k]:
                out.add((i, j) if i < j else (j, i))
    return out


def inverted_index(cols, max_df_share=0.10):
    df = Counter(w for c in cols for w in c.tokens)
    limit = int(max_df_share * len(cols))
    buckets = defaultdict(list)
    for c in cols:
        for w in c.tokens:
            if df[w] <= limit:
                buckets[w].append(c.idx)
    return pairs_from_buckets(cols, buckets)


def minhash_lsh(cols, bands=16, rows=4, attr="tokens"):
    k = bands * rows
    buckets = defaultdict(list)
    for c in cols:
        items = getattr(c, attr)
        if not items:
            continue
        sig = [min(int(hashlib.md5(f"{h}:{w}".encode()).hexdigest()[:8], 16) for w in items)
               for h in range(k)]
        for b in range(bands):
            buckets[(b, tuple(sig[b * rows:(b + 1) * rows]))].append(c.idx)
    return pairs_from_buckets(cols, buckets)


# Blockers from the literature (see section 4.3 of the report).

def shape(v: str) -> str:
    """Format of a value as in D3L's regex index: runs of upper/lower letters,
    digits and spaces collapse to A, a, 9 and _; other characters stay."""
    s = re.sub(r"[A-Z]+", "A", v)
    s = re.sub(r"[a-z]+", "a", s)
    s = re.sub(r"\d+", "9", s)
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"[^\x00-\x7f]+", "a", s)   # other scripts count as letters
    return s[:12]                          # the start of long texts is enough


def pattern_lsh(cols, bands=32, rows=2):
    """D3L format index: MinHash/LSH over each column's set of value shapes."""
    return minhash_lsh(cols, bands, rows, attr="patterns")


def sorted_neighbourhood(cols, window=150):
    """Sorted neighbourhood (Hernández & Stolfo): sort the columns by a key and pair
    every column with the next window-1 columns. Key: type, most frequent shape,
    rounded mean length."""
    def key(c):
        top = Counter(shape(v) for v in c.values[:SAMPLE]).most_common(1)[0][0]
        return (PASS3.get(PASS2.get(c.type, c.type), c.type), top, round(c.features[0], 1))
    order = sorted(cols, key=key)
    out = set()
    for x, c in enumerate(order):
        for d in order[x + 1:x + window]:
            if c.table != d.table:
                out.add((c.idx, d.idx) if c.idx < d.idx else (d.idx, c.idx))
    return out


def simhash_lsh(cols, bits=8, tables=10, seed=0):
    """Cosine LSH with random hyperplanes on the value features (the SimHash index
    of Starmie, here on the nine profile features instead of embeddings)."""
    import random
    rnd = random.Random(seed)
    dims = len(cols[0].features)
    buckets = defaultdict(list)
    for t in range(tables):
        planes = [[rnd.gauss(0, 1) for _ in range(dims)] for _ in range(bits)]
        for c in cols:
            code = tuple(sum(p * f for p, f in zip(pl, c.features)) >= 0 for pl in planes)
            buckets[(t, code)].append(c.idx)
    return pairs_from_buckets(cols, buckets)


def knn_features(cols, k=3):
    """Nearest neighbours on the value features over all pairs, no type blocking
    (exact version of an HNSW/kNN index as in Starmie and ColRel)."""
    return top_k(cols, all_pair_set(cols), k)


def containment(cols, threshold=0.5):
    """Token containment |A ∩ B| / min(|A|, |B|) >= threshold, the joinability
    criterion of LSH Ensemble and JOSIE (computed exactly via an inverted index)."""
    index = defaultdict(list)
    for c in cols:
        for w in c.tokens:
            index[w].append(c.idx)
    overlap = Counter()
    for ids in index.values():
        if len(ids) > 200:   # skip tokens in very many columns, as JOSIE's cost model does
            continue
        for i, j in combinations(ids, 2):
            if cols[i].table != cols[j].table:
                overlap[(i, j) if i < j else (j, i)] += 1
    return {p for p, n in overlap.items()
            if n / min(len(cols[p[0]].tokens), len(cols[p[1]].tokens)) >= threshold}


def meta_blocking(cols):
    """Meta-blocking (Papadakis et al.; Blast): the blocks of several blockers form a
    graph whose edge weight is the number of blocks two columns share. Weighted node
    pruning keeps an edge when its weight reaches the mean weight of either node."""
    keys = [
        lambda c: [c.type, PASS2.get(c.type, c.type), PASS3.get(c.type)],
        lambda c: [("p", s) for s, _ in Counter(shape(v) for v in c.values[:SAMPLE]).most_common(3)],
        lambda c: [("l", round(c.features[0]), round(c.features[7]))],
    ]
    weight = Counter()
    for key in keys:
        buckets = defaultdict(list)
        for c in cols:
            for k in key(c):
                if k is not None:
                    buckets[k].append(c.idx)
        for p in pairs_from_buckets(cols, buckets):
            weight[p] += 1
    total, deg = defaultdict(float), Counter()
    for (i, j), w in weight.items():
        for n in (i, j):
            total[n] += w
            deg[n] += 1
    return {(i, j) for (i, j), w in weight.items()
            if w >= total[i] / deg[i] or w >= total[j] / deg[j]}


def size_filter(cols, base, min_ratio=0.1):
    dc = {c.idx: len(set(c.values)) for c in cols}
    return {(i, j) for i, j in base if min(dc[i], dc[j]) / max(dc[i], dc[j]) >= min_ratio}


# ------------------------------------------------------------ evaluation --

def all_pairs(cols):
    per_table = Counter(c.table for c in cols)
    n = sum(per_table.values())
    return (n * n - sum(v * v for v in per_table.values())) // 2


def all_pair_set(cols):
    return {(c.idx, d.idx) for c, d in combinations(cols, 2) if c.table != d.table}


BLOCKERS = {
    "Type blocking, one pass": lambda cols: blocking(cols, lambda c: c.type),
    "Type blocking, two passes": type_blocking_two_pass,
    "Type blocking, three passes": type_blocking_three_pass,
    "Three passes + top-3 per table": lambda cols: top_k(cols, type_blocking_three_pass(cols), 3),
    "Three passes + top-1 per table": lambda cols: top_k(cols, type_blocking_three_pass(cols), 1),
    "Three passes + size filter (distinct ratio >= 0.1)":
        lambda cols: size_filter(cols, type_blocking_three_pass(cols)),
    "Two passes + top-3 per table": lambda cols: top_k(cols, type_blocking_two_pass(cols), 3),
    "Inverted index on value tokens": inverted_index,
    "MinHash + LSH on value tokens (b=16, r=4)": minhash_lsh,
    "Token containment >= 0.5 (LSH Ensemble/JOSIE)": containment,
    "Pattern MinHash + LSH (D3L format, b=32, r=1)": lambda cols: pattern_lsh(cols, 32, 1),
    "Sorted neighbourhood (window 250)": lambda cols: sorted_neighbourhood(cols, 250),
    "SimHash on value features (6 bits x 10 tables)": lambda cols: simhash_lsh(cols, 6, 10),
    "kNN on value features, top-3 per table": lambda cols: knn_features(cols, 3),
    "Meta-blocking (type + pattern + length, WNP)": meta_blocking,
}


def timed_blockers(cols) -> dict[str, tuple[set[tuple[int, int]], float]]:
    """Candidates and wall time in seconds of every blocker on profiled columns. A
    blocker built on another one (top-k, size filter) includes the time of its base."""
    out = {}
    for label, build in BLOCKERS.items():
        started = time.perf_counter()
        cand = build(cols)
        out[label] = (cand, time.perf_counter() - started)
    return out


def blockers(cols) -> dict[str, set[tuple[int, int]]]:
    return {label: cand for label, (cand, _) in timed_blockers(cols).items()}


# ------------------------------------------------------------ matcher time --

FINISHED_RE = re.compile(r"Finished 1\. line matcher (\w+)\(.*\) in ([\d.]+) ms")


def run_log(run: Path) -> Path:
    """Schematch log of a run: results/MM-DD-YYYY_HH-MM-SS -> logs/schematch_YYYY-MM-DD_HH-MM-SS.log."""
    m = re.fullmatch(r"(\d\d)-(\d\d)-(\d{4})_(.+)", run.name)
    return ROOT / "logs" / (f"schematch_{m[3]}-{m[1]}-{m[2]}_{m[4]}.log" if m else "missing.log")


def matcher_times(log: Path) -> dict[str, dict[str, float]]:
    """Wall time in seconds per matcher and shop pair, from the 'Finished ... in x ms'
    lines Schematch writes (MatchingStep)."""
    times = defaultdict(dict)
    scenario = None
    if not log.is_file():
        return {}
    with log.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if "Running 1. line matching on scenario: " in line:
                scenario = line.rstrip().rsplit("/", 1)[1]
            elif (m := FINISHED_RE.search(line)) and scenario:
                times[m[1]][scenario] = float(m[2]) / 1e3
    return dict(times)


def cost_model(times: dict[str, float], dims: dict[str, tuple[int, int]]) -> dict[str, float]:
    """Split a matcher's time into a part that blocking cannot save and a part per
    column pair. Fit per shop pair (non-negative least squares):

        time = a + b * (source columns + target columns) + c * source columns * target columns

    `fixed` = sum of a + b * columns (profiling every column, still needed after
    blocking); `pairs` = sum of c * column pairs (the part blocking removes)."""
    import numpy as np
    from scipy.optimize import nnls
    names = [s for s in times if s in dims]
    X = np.array([[1.0, sum(dims[s]), dims[s][0] * dims[s][1]] for s in names])
    y = np.array([times[s] for s in names])
    coef, _ = nnls(X, y)
    pred = X @ coef
    return {"measured": float(y.sum()), "fixed": float((X[:, :2] @ coef[:2]).sum()),
            "pairs": float(X[:, 2].sum() * coef[2]),
            "r2": float(1 - ((y - pred) ** 2).sum() / ((y - y.mean()) ** 2).sum())}


def matcher_correspondences(run: Path, cols, dims: dict | None = None) -> dict[str, set[tuple[int, int]]]:
    """Mutual top-1 pairs of every matcher over all shop pairs, as global column index pairs.
    Fills `dims` (if given) with the matrix size of every shop pair."""
    index = {f"{safe_name(c.table)}.{c.name}": c.idx for c in cols}
    found = defaultdict(set)
    n = 0
    for scenario, sources, targets, mats in wdc_matches.scenarios(run):
        if dims is not None:
            dims[scenario] = (len(sources), len(targets))
        gi, gj = [index[s] for s in sources], [index[t] for t in targets]
        for matcher, m in mats.items():
            for i, j in wdc_matches.mutual_top1(m):
                a, b = gi[i], gj[j]
                found[matcher].add((a, b) if a < b else (b, a))
        n += 1
    print(f"{n} shop pairs read from {run}")
    return dict(found)


def cmd_evaluate(args):
    cols = load(args.dir)
    started = time.perf_counter()
    profile(cols)
    profiled = time.perf_counter() - started
    total = all_pairs(cols)
    print(f"non-empty columns {len(cols)}, all cross-table pairs {total}")
    print(f"column profiles (types, tokens, shapes, features; shared by all blockers, "
          f"not in their times): {profiled:.2f}s")
    print("column types:", dict(Counter(c.type for c in cols).most_common()))
    dims = {}
    ref = matcher_correspondences(args.run, cols, dims)
    names = sorted(ref, key=lambda m: (m == "Mean of all matchers", m))
    print("\ncorrespondences per matcher (mutual top-1):")
    for m in names:
        print(f"  {m:<28} {len(ref[m]):>7}")

    from wdc_evaluate import load_reference  # numpy is needed there; import late
    _, truth = load_reference(cols)
    print(f"ground truth pairs: {len(truth)}")

    log = args.log or run_log(args.run)
    costs = {m: cost_model(t, dims) for m, t in sorted(matcher_times(log).items())}
    if costs:
        print(f"\nmatcher time on all pairs, from {log} (fixed = per column, blocking cannot save it)")
        for m, c in costs.items():
            print(f"  {m:<28} {c['measured']:6.2f}s  fixed {c['fixed']:5.2f}s  "
                  f"per pair {c['pairs']:5.2f}s  R2 {c['r2']:.2f}")
    else:
        print(f"\nno matcher times in {log}: rerun tools/wdc_scenarios.py run with the current "
              "Schematch build to get the time columns")

    def times(row, kept, blocker_s):
        """Time columns: blocker, every matcher on the kept share of pairs, sum."""
        row["blocker time (s)"] = round(blocker_s, 3)
        if not costs:
            return
        for m, c in costs.items():
            row[f"{m} time (s)"] = round(c["fixed"] + c["pairs"] * kept, 3)
        matching = sum(c["fixed"] + c["pairs"] * kept for c in costs.values())
        row["all matchers time (s)"] = round(matching, 3)
        row["total time (s)"] = round(blocker_s + matching, 3)

    rows = []
    base = {"blocker": "No blocker (all pairs)", "candidates": total, "RR": 0.0,
            "PC (ground truth)": 1.0, **{m: 1.0 for m in names}}
    times(base, 1.0, 0.0)
    for m, c in costs.items():   # measured, not estimated
        base[f"{m} time (s)"] = round(c["measured"], 3)
    if costs:
        base["all matchers time (s)"] = base["total time (s)"] = round(sum(c["measured"] for c in costs.values()), 3)
    rows.append(base)

    for label, (cand, seconds) in timed_blockers(cols).items():
        row = {"blocker": label, "candidates": len(cand), "RR": round(1 - len(cand) / total, 4),
               "PC (ground truth)": round(len(cand & truth) / len(truth), 4)}
        for m in names:
            row[m] = round(len(cand & ref[m]) / len(ref[m]), 4)
        times(row, len(cand) / total, seconds)
        rows.append(row)

    short = {m: m.replace("Matcher", "")[:10] for m in names}
    print(f"\nPC per matcher (share of its correspondences the blocker keeps)\n")
    print(f"{'blocker':<52}{'RR':>7}{'PC (GT)':>9}" + "".join(f"{short[m]:>11}" for m in names))
    for r in rows:
        print(f"{r['blocker']:<52}{r['RR']:>7.1%}{r['PC (ground truth)']:>9.1%}"
              + "".join(f"{r[m]:>11.1%}" for m in names))

    out = args.run / "blocker_evaluation.csv"
    with out.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    if costs:
        print(f"\ntime in seconds (matchers: estimated for the kept pairs, see cost_model)\n")
        print(f"{'blocker':<52}{'blocker':>9}{'matchers':>10}{'total':>9}")
        for r in rows:
            print(f"{r['blocker']:<52}{r['blocker time (s)']:>9.2f}"
                  f"{r['all matchers time (s)']:>10.2f}{r['total time (s)']:>9.2f}")
    print(f"\nwritten to {out}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    sub = p.add_subparsers(dest="command", required=True)
    e = sub.add_parser("evaluate", help="PC/RR of every blocker against every matcher's correspondences")
    e.add_argument("run", type=Path, help="results/<run> of tools/wdc_scenarios.py run")
    e.add_argument("--log", type=Path, help="Schematch log of the run (default: logs/ by run name)")
    args = p.parse_args()
    {"evaluate": cmd_evaluate}[args.command](args)


if __name__ == "__main__":
    main()
