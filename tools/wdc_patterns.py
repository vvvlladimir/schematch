#!/usr/bin/env python3
"""Step 2 of the course "Vorgehensweise" (Einführung, slide 8): patterns between
corresponding columns of the WDC Product tables.

    .venv/bin/python tools/wdc_patterns.py run                       # concepts from the ground truth
    .venv/bin/python tools/wdc_patterns.py run --clusters results/<run>/global_schema.csv

Input is one concept per column: either the ground truth (ground_truth/wdc_product,
tools/wdc_gt.py) or the clusters of step 1 (tools/wdc_schema.py). Values are read
from vorbereitete_tabellen/ with lists unpacked and null words removed, but numbers
are *not* normalized: "$116.45" vs "116,45" is exactly what the format analysis
looks at.

Analyses (one CSV each, written to datasets-local/wdc/patterns/<source>/):

    cooccurrence  "if column A is in a table, then also B" / "then rarely B"
    formats       formats of one concept across tables (dates, numbers, codes)
    encodings     vocabularies of categorical concepts and value mappings between them
    merges        columns that contain or concatenate other columns; composite values
    units         units in values, numeric scales and the neighbouring columns that explain them
    naming        which schema.org property each concept is published under
    order         whether the column order carries information (it does not here)

docs/wdc-step2-patterns-report.md describes the methods and the results.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import re
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wdc_prepare as prep  # noqa: E402

csv.field_size_limit(sys.maxsize)

ROOT = Path(__file__).resolve().parent.parent
TABLES = ROOT / "vorbereitete_tabellen"
GT_COLUMNS = ROOT / "ground_truth" / "wdc_product" / "columns.csv"
RAW_DIR = ROOT / "datasets-local" / "wdc" / "raw" / "Product_top100"
OUT_DIR = ROOT / "datasets-local" / "wdc" / "patterns"
EXCLUDE = "_exclude"


# ------------------------------------------------------------------ data --

@dataclass
class Col:
    table: str
    name: str
    concept: str
    cells: list[str]                      # one cell per row, "" when empty
    values: list[str] = field(init=False)  # the non-empty cells

    def __post_init__(self):
        self.values = [v for v in self.cells if v]


def light_clean(header: list[str], body: list[list[str]]) -> tuple[list[str], list[list[str]]]:
    """Rules 1, 2 and 4 of wdc_prepare.py clean (lists, null words, split columns),
    without rule 3: numbers keep the form the shop wrote them in."""
    out = []
    for row in body:
        new = []
        for v in row:
            v, _ = prep.unpack_list(v)
            v = v.strip()
            new.append("" if v.lower() in prep.NULL_TOKENS else v)
        out.append(new)
    return prep.merge_split_columns(header, out, Counter())


def read_tables(tables_dir: Path = TABLES) -> dict[str, dict[str, list[str]]]:
    """{table: {column: cells}} with the column names of the cleaned tables."""
    tables = {}
    for path in sorted(tables_dir.glob("*.csv")):
        header, body = light_clean(*prep.read_table(path))
        tables[prep.table_id(path)] = {h: [r[i] for r in body] for i, h in enumerate(header)}
    return tables


def gt_concepts(path: Path = GT_COLUMNS) -> dict[tuple[str, str], str]:
    with path.open(encoding="utf-8", newline="") as fh:
        return {(r["table"], r["column"]): r["concept"] for r in csv.DictReader(fh)
                if r["evaluated"] == "1" and r["concept"] != EXCLUDE}


def cluster_concepts(path: Path) -> dict[tuple[str, str], str]:
    """Clusters of tools/wdc_schema.py; a cluster is named after its most common
    column name, made unique by its number when two clusters share that name."""
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    names = Counter(r["most_common_name"] for r in rows)
    out = {}
    for r in rows:
        label = r["most_common_name"]
        if names[label] > 1:
            label = f"{label}#{r['cluster']}"
        for member in r["members"].split("; "):
            table, _, column = member.partition(":")
            out[(table, column)] = label
    return out


def load(concepts: dict[tuple[str, str], str], tables_dir: Path = TABLES) -> list[Col]:
    cols = []
    for table, columns in read_tables(tables_dir).items():
        for name, cells in columns.items():
            concept = concepts.get((table, name))
            if concept and any(cells):
                cols.append(Col(table, name, concept, cells))
    return cols


def by_table(cols: list[Col]) -> dict[str, list[Col]]:
    out = defaultdict(list)
    for c in cols:
        out[c.table].append(c)
    return out


def by_concept(cols: list[Col]) -> dict[str, list[Col]]:
    out = defaultdict(list)
    for c in cols:
        out[c.concept].append(c)
    return out


def write_csv(path: Path, rows: list[dict], fields: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = fields or (list(rows[0]) if rows else ["empty"])
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


# ------------------------------------------------------------ statistics --

def fisher_p(both: int, a_only: int, b_only: int, neither: int) -> float:
    """Two-sided Fisher exact test on the 2x2 table of two concepts' presence."""
    from scipy.stats import fisher_exact
    return float(fisher_exact([[both, a_only], [b_only, neither]])[1])


def benjamini_hochberg(ps: list[float]) -> list[float]:
    """q-values (false discovery rate) for a list of p-values."""
    n = len(ps)
    order = sorted(range(n), key=lambda i: ps[i])
    q = [1.0] * n
    running = 1.0
    for rank, i in reversed(list(enumerate(order, 1))):
        running = min(running, ps[i] * n / rank)
        q[i] = running
    return q


# --------------------------------------------------------- co-occurrence --

def cooccurrence(presence: dict[str, set[str]], min_tables: int = 5, alpha: float = 0.05,
                 min_confidence: float = 0.8, min_lift: float = 1.1,
                 max_lift_negative: float = 0.5, min_expected: float = 2.0) -> list[dict]:
    """Association rules between concepts over tables (each table is a transaction).

    implies:  A => B   confidence P(B|A) >= min_confidence, lift >= min_lift, significant
              (the lift bound drops rules whose consequent is in almost every table)
    excludes: A => ¬B  lift P(B|A)/P(B) <= max_lift_negative, significant
    never:    A and B never together although chance would put them together in
              >= min_expected tables; not significant, but candidates for alternatives
    Significance: two-sided Fisher exact test, Benjamini-Hochberg corrected over all
    tested concept pairs."""
    n = len(presence)
    count = Counter(c for cs in presence.values() for c in cs)
    frequent = sorted(c for c, k in count.items() if k >= min_tables)
    pairs, ps = [], []
    for a, b in combinations(frequent, 2):
        both = sum(1 for cs in presence.values() if a in cs and b in cs)
        na, nb = count[a], count[b]
        p = fisher_p(both, na - both, nb - both, n - na - nb + both)
        pairs.append((a, b, both))
        ps.append(p)
    qs = benjamini_hochberg(ps)
    rules = []
    for (a, b, both), p, q in zip(pairs, ps, qs):
        for x, y in ((a, b), (b, a)):
            conf = both / count[x]
            lift = conf / (count[y] / n)
            row = {"antecedent": x, "consequent": y, "tables_a": count[x], "tables_b": count[y],
                   "tables_both": both, "confidence": round(conf, 3), "lift": round(lift, 2),
                   "p": f"{p:.2g}", "q": f"{q:.2g}"}
            expected = count[x] * count[y] / n
            if q < alpha and conf >= min_confidence and lift >= min_lift:
                rules.append({**row, "kind": "implies"})
            elif q < alpha and lift <= max_lift_negative:
                rules.append({**row, "kind": "excludes"})
            elif both == 0 and expected >= min_expected and x < y:
                rules.append({**row, "kind": "never"})
    order = {"implies": 0, "excludes": 1, "never": 2}
    rules.sort(key=lambda r: (order[r["kind"]], -r["confidence"] if r["kind"] == "implies" else r["lift"],
                              -r["tables_both"], r["antecedent"]))
    return rules


# ----------------------------------------------------------------- formats --

CURRENCY_SYMBOLS = "$€£¥₽₩₹"
CURRENCY_OF_SYMBOL = {"€": "EUR", "£": "GBP", "₽": "RUB", "₩": "KRW", "₹": "INR"}  # $ and ¥ are ambiguous
ISO_CURRENCIES = set("""
AED ARS AUD BAM BGN BRL BYN CAD CHF CLP CNY COP CZK DKK EGP EUR GBP HKD HUF IDR ILS INR ISK JPY
KRW KZT MAD MXN MYR NGN NOK NZD PEN PHP PKR PLN RON RSD RUB SAR SEK SGD THB TRY TWD UAH USD VND ZAR
""".split())
NUM = r"[+-]?(?:\d{1,3}(?:[,.]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"

# unit token -> (dimension, system)
UNITS = {
    "mg": ("mass", "metric"), "g": ("mass", "metric"), "gr": ("mass", "metric"),
    "gram": ("mass", "metric"), "grams": ("mass", "metric"), "kg": ("mass", "metric"),
    "lb": ("mass", "imperial"), "lbs": ("mass", "imperial"), "pound": ("mass", "imperial"),
    "pounds": ("mass", "imperial"), "oz": ("mass", "imperial"), "ounce": ("mass", "imperial"),
    "ounces": ("mass", "imperial"),
    "mm": ("length", "metric"), "cm": ("length", "metric"), "m": ("length", "metric"),
    "km": ("length", "metric"), "in": ("length", "imperial"), "inch": ("length", "imperial"),
    "inches": ("length", "imperial"), '"': ("length", "imperial"), "″": ("length", "imperial"),
    "ft": ("length", "imperial"), "feet": ("length", "imperial"), "yd": ("length", "imperial"),
    "ml": ("volume", "metric"), "l": ("volume", "metric"), "ltr": ("volume", "metric"),
    "liter": ("volume", "metric"), "litre": ("volume", "metric"), "cl": ("volume", "metric"),
    "fl oz": ("volume", "imperial"), "floz": ("volume", "imperial"), "gal": ("volume", "imperial"),
    "w": ("power", "si"), "kw": ("power", "si"), "v": ("voltage", "si"), "mah": ("charge", "si"),
    "gb": ("data", "si"), "tb": ("data", "si"), "mb": ("data", "si"),
    "mhz": ("frequency", "si"), "ghz": ("frequency", "si"), "hz": ("frequency", "si"),
    "px": ("pixel", "si"), "%": ("percent", "si"),
}
_UNIT_ALT = "|".join(sorted((re.escape(u) for u in UNITS), key=len, reverse=True))
QUANTITY_RE = re.compile(rf"^({NUM})\s?({_UNIT_ALT})$", re.I)
# a quantity inside free text: "500 ml", "12 oz", "2.5kg", '15"'
QUANTITY_IN_TEXT_RE = re.compile(rf"(?<![\w.,])(\d+(?:[.,]\d+)?)\s?({_UNIT_ALT})(?![\w])", re.I)

FORMAT_RULES: list[tuple[str, re.Pattern]] = [(name, re.compile(rx, re.I if flags else 0)) for name, rx, flags in [
    ("url schema.org", r"^(https?:)?//(www\.)?schema\.org/\w+$", 1),
    ("url", r"^(https?:)?//\S+$", 1),
    ("path /…", r"^/[^\s]+$", 0),
    ("HTML markup", r"(&lt;|<)/?[a-z][a-z0-9]*[\s>&]", 1),
    ("datetime ISO+zone", r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$", 0),
    ("datetime ISO", r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$", 0),
    ("datetime YYYY-MM-DD hh:mm", r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}", 0),
    ("date YYYY-MM-DD", r"^\d{4}-\d{2}-\d{2}$", 0),
    ("date YYYY/MM/DD", r"^\d{4}/\d{1,2}/\d{1,2}$", 0),
    ("date DD.MM.YYYY", r"^\d{1,2}\.\d{1,2}\.\d{4}$", 0),
    ("date NN/NN/YYYY", r"^\d{1,2}/\d{1,2}/\d{4}$", 0),
    ("datetime YYYY.MM.DD hh:mm", r"^\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}", 0),
    ("date Java toString", r"^[A-Z][a-z]{2} [A-Z][a-z]{2} \d{1,2} \d{2}:\d{2}:\d{2} [A-Z]{2,4} \d{4}$", 0),
    ("date text month", rf"^({MONTHS} \d{{1,2}},? \d{{4}}|\d{{1,2}}\.? {MONTHS},? \d{{4}})$", 1),
    ("duration ISO 8601", r"^P(\d+[YMWD])*(T(\d+(\.\d+)?[HMS])+)?$", 0),
    ("boolean", r"^(true|false)$", 1),
    ("currency ISO code", r"^[A-Z]{3}$", 0),
    ("currency symbol", rf"^[{CURRENCY_SYMBOLS}]$", 0),
    ("number exponent 4.5E0", r"^[+-]?\d+(\.\d+)?[eE][+-]?\d+$", 0),
    ("number 1,234.56", r"^[+-]?\d{1,3}(,\d{3})+(\.\d+)?$", 0),
    ("number 1.234,56", r"^[+-]?\d{1,3}(\.\d{3})+,\d+$|^[+-]?\d{1,3}(\.\d{3}){2,}$", 0),
    ("number 1,5", r"^[+-]?\d+,\d+$", 0),
    ("digits with leading 0", r"^0\d+$", 0),
    ("integer", r"^[+-]?\d+$", 0),
    ("number 1.5", r"^[+-]?\d*\.\d+$", 0),
    ("rating a/b", r"^\d+([.,]\d+)?\s?/\s?(5|10|100)$", 0),
    ("money symbol+number", rf"^[{CURRENCY_SYMBOLS}]\s?{NUM}$", 0),
    ("money number+symbol", rf"^{NUM}\s?[{CURRENCY_SYMBOLS}]$", 0),
    ("money number+code", rf"^{NUM}\s?(?P<code>[A-Z]{{3}})$", 0),
    ("money code+number", rf"^(?P<code>[A-Z]{{3}})\s?{NUM}$", 0),
    ("range a-b", rf"^[{CURRENCY_SYMBOLS}]?(?P<lo>{NUM})(\s[-–~]\s|\s?[–~]\s?)[{CURRENCY_SYMBOLS}]?(?P<hi>{NUM})$", 0),
    ("CamelCase word", r"^[A-Z][a-z]+([A-Z][a-z]+)+$", 0),
    ("UPPER_SNAKE", r"^[A-Z]+(_[A-Z]+)+$", 0),
    ("snake_case", r"^[a-z]+(_[a-z]+)+$", 0),
]]
CJK_RE = re.compile(r"[぀-ヿ㐀-鿿가-힯＀-￯]")
CYRILLIC_RE = re.compile(r"[Ѐ-ӿ]")


def script(v: str) -> str:
    if CJK_RE.search(v):
        return "CJK"
    if CYRILLIC_RE.search(v):
        return "Cyrillic"
    return ""


def value_format(v: str) -> str:
    v = v.strip()
    for name, rx in FORMAT_RULES:
        m = rx.search(v) if name == "HTML markup" else rx.match(v)
        if not m:
            continue
        if name == "currency ISO code" and v not in ISO_CURRENCIES:
            break
        if "code" in rx.groupindex and m.group("code") not in ISO_CURRENCIES:
            continue
        if name == "range a-b":
            lo, hi = to_number(m.group("lo")), to_number(m.group("hi"))
            if lo is None or hi is None or lo > hi:
                continue
        return name
    if QUANTITY_RE.match(v):
        return "quantity number+unit"
    if not re.search(r"\s", v) and re.search(r"\d", v) and len(v) <= 80:
        return "code (letters+digits)"
    kind = "word" if not re.search(r"\s", v) else "text"
    s = script(v)
    if re.search(r"&(amp|quot|#\d+);", v):
        kind += " with HTML entities"
    return f"{kind} ({s})" if s else kind


def column_format(values: list[str], min_share: float = 0.5) -> tuple[str, float]:
    """Majority format of a column and its share; "mixed" below min_share.
    Slash dates are resolved per column: one day > 12 decides the order."""
    labels = [value_format(v) for v in values]
    fmt, n = Counter(labels).most_common(1)[0]
    share = n / len(labels)
    if fmt == "date NN/NN/YYYY":
        parts = [v.split("/") for v, f in zip(values, labels) if f == fmt]
        if any(int(a) > 12 for a, _, _ in parts):
            fmt = "date DD/MM/YYYY"
        elif any(int(b) > 12 for _, b, _ in parts):
            fmt = "date MM/DD/YYYY"
        else:
            fmt = "date ??/??/YYYY (ambiguous)"
    return (fmt if share >= min_share else "mixed"), share


def formats(cols: list[Col], min_tables: int = 2) -> list[dict]:
    """For every concept: which formats its columns use, in how many tables."""
    rows = []
    for concept, members in sorted(by_concept(cols).items()):
        tables = {c.table for c in members}
        if len(tables) < min_tables:
            continue
        per_format = defaultdict(list)
        for c in members:
            fmt, share = column_format(c.values)
            per_format[fmt].append((c, share))
        for fmt, items in sorted(per_format.items(), key=lambda kv: -len(kv[1])):
            ftables = {c.table for c, _ in items}
            ex = items[0][0]
            rows.append({"concept": concept, "concept_tables": len(tables), "format": fmt,
                         "tables": len(ftables), "share_of_tables": round(len(ftables) / len(tables), 3),
                         "formats_of_concept": len(per_format),
                         "mean_share_in_column": round(statistics.mean(s for _, s in items), 3),
                         "example_table": ex.table, "example_column": ex.name,
                         "examples": " | ".join(dict.fromkeys(v[:40] for v in ex.values))[:160]})
    return rows


# --------------------------------------------------------------- encodings --

SCHEMA_PREFIX_RE = re.compile(r"^(https?:)?(//)?(www\.)?schema\.org/", re.I)


def canonical(v: str) -> str:
    """'https://schema.org/InStock', 'in_stock', 'In Stock' -> 'instock'"""
    v = SCHEMA_PREFIX_RE.sub("", v.strip())
    return re.sub(r"[\W_]+", "", v.lower())


def enum_style(v: str) -> str:
    m = SCHEMA_PREFIX_RE.match(v.strip())
    if m:
        prefix = (m.group(1) or "") + (m.group(2) or "") + (m.group(3) or "")
        return f"{prefix}schema.org/…"
    return value_format(v)


NOT_CATEGORY = ("integer", "number", "digits", "date", "datetime", "duration", "money", "range",
                "quantity", "rating")


def is_categorical(values: list[str], max_distinct: int = 15, max_ratio: float = 0.5,
                   min_values: int = 5, numbers: bool = False) -> bool:
    """Few distinct values that repeat. Numbers and dates only with numbers=True:
    their differences are scales and formats, not vocabularies."""
    distinct = len(set(values))
    if not (len(values) >= min_values and distinct <= max_distinct and distinct <= max_ratio * len(values)):
        return False
    return numbers or not column_format(values)[0].startswith(NOT_CATEGORY)


def encodings(cols: list[Col], min_tables: int = 3) -> tuple[list[dict], list[dict], list[dict]]:
    """Vocabularies of categorical concepts.

    Returns (styles, vocabulary, value_map):
    styles      how the values of a concept are written per table (URL, CamelCase, ...),
                with tables that mix several styles
    vocabulary  canonical values of a concept, number of tables, raw spellings and
                the number of categories per table
    value_map   values without a shared canonical form, aligned to the concept's
                shared values by frequency rank (low confidence, as on slide 4:
                {f,m,d} vs {0,1,2})"""
    styles, vocab, vmap = [], [], []
    for concept, members in sorted(by_concept(cols).items()):
        cat = [c for c in members if is_categorical(c.values)]
        tables = {c.table for c in cat}
        if len(tables) < min_tables or len(cat) < len(members) / 2:
            continue
        # styles
        style_tables, mixed = defaultdict(set), set()
        for c in cat:
            counts = Counter(enum_style(v) for v in c.values)
            used = [s for s, k in counts.items() if k / len(c.values) >= 0.05]
            if len(used) > 1:
                mixed.add(c.table)
            style_tables[counts.most_common(1)[0][0]].add(c.table)
        for style, ts in sorted(style_tables.items(), key=lambda kv: -len(kv[1])):
            styles.append({"concept": concept, "tables": len(tables), "style": style,
                           "style_tables": len(ts), "tables_mixing_styles": len(mixed),
                           "example_tables": ", ".join(sorted(ts)[:4])})
        # vocabulary
        canon_tables, spellings, rows_n = defaultdict(set), defaultdict(Counter), Counter()
        cardinality = Counter()
        for c in cat:
            cardinality[len({canonical(v) for v in c.values})] += 1
            for v in c.values:
                k = canonical(v)
                canon_tables[k].add(c.table)
                spellings[k][v] += 1
                rows_n[k] += 1
        card = ", ".join(f"{k} values: {n}" for k, n in sorted(cardinality.items()))
        for k, ts in sorted(canon_tables.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            vocab.append({"concept": concept, "canonical": k, "tables": len(ts), "rows": rows_n[k],
                          "spellings": len(spellings[k]),
                          "top_spellings": " | ".join(f"{s} ({n})" for s, n in spellings[k].most_common(5)),
                          "categories_per_table": card})
        # value map for values no other table uses. Codes (ISO currencies) are not
        # encodings of each other: KZT is not another spelling of RUB.
        if max(style_tables, key=lambda s: len(style_tables[s])) == "currency ISO code":
            continue
        shared = [k for k, ts in sorted(canon_tables.items(), key=lambda kv: (-sum(
            spellings[kv[0]].values()), kv[0])) if len(ts) >= 2]
        for c in cat:
            counts = Counter(c.values)
            local = [v for v, _ in counts.most_common() if len(canon_tables[canonical(v)]) < 2]
            if not local or not shared:
                continue
            mapped = {canonical(v) for v in counts if len(canon_tables[canonical(v)]) >= 2}
            free = [k for k in shared if k not in mapped]
            rest = []
            for v in local:
                k = canonical(v)
                hits = [t for t in shared if k and (k in t or t in k)]
                if len(hits) == 1:
                    vmap.append({"concept": concept, "table": c.table, "column": c.name, "value": v,
                                 "rows": counts[v], "suggested": hits[0], "method": "substring",
                                 "confidence": "medium"})
                    free = [t for t in free if t != hits[0]]
                else:
                    rest.append(v)
            for v, target in zip(rest, free):
                vmap.append({"concept": concept, "table": c.table, "column": c.name, "value": v,
                             "rows": counts[v], "suggested": target, "method": "frequency rank",
                             "confidence": "low"})
    return styles, vocab, vmap


def broken_text(cols: list[Col]) -> list[dict]:
    """Cells with broken character encoding (U+FFFD, mojibake such as 'Ã©') or
    HTML entities left in the text ('&amp;', '&#171;')."""
    checks = {"replacement character": re.compile("\ufffd"),
              "mojibake (UTF-8 read as Latin-1)": re.compile("Ã[\u0080-\u00bf]|Â[\u0080-\u00bf]|Ð[\u0080-\u00bf]"),
              "HTML entity": re.compile(r"&(amp|lt|gt|quot|apos|nbsp|#\d+|#x[0-9a-f]+);", re.I)}
    rows = []
    for c in cols:
        for kind, rx in checks.items():
            n = sum(bool(rx.search(v)) for v in c.values)
            if n:
                ex = next(v for v in c.values if rx.search(v))
                rows.append({"table": c.table, "column": c.name, "concept": c.concept, "problem": kind,
                             "cells": n, "share": round(n / len(c.values), 3), "example": ex[:80]})
    rows.sort(key=lambda r: (r["problem"], -r["cells"]))
    return rows


# ------------------------------------------------------------------ merges --

def norm(v: str) -> str:
    import html
    return re.sub(r"\s+", " ", html.unescape(html.unescape(v)).lower()).strip()


SEP_RE = re.compile(r"^[\s\W_]{0,3}$")


def pair_relations(a: list[str], b: list[str], min_rows: int = 5) -> dict | None:
    """Row-wise relation of two aligned columns of one table: share of rows where the
    values are equal and where a contains b (b is part of a, as brand in name)."""
    rows = [(norm(x), norm(y)) for x, y in zip(a, b) if x and y]
    rows = [(x, y) for x, y in rows if len(y) >= 3 and not re.fullmatch(r"[\d.,]{1,3}", y)]
    if len(rows) < min_rows:
        return None
    equal = sum(x == y for x, y in rows) / len(rows)
    contains = sum(y in x for x, y in rows) / len(rows)
    prefix = sum(x.startswith(y) for x, y in rows) / len(rows)
    suffix = sum(x.endswith(y) for x, y in rows) / len(rows)
    return {"rows": len(rows), "equal": equal, "contains": contains, "prefix": prefix, "suffix": suffix}


def concat_share(a: list[str], b: list[str], c: list[str], min_rows: int = 5) -> float | None:
    """Share of rows where a == b + separator + c (separator: up to 3 non-word characters)."""
    rows = [(norm(x), norm(y), norm(z)) for x, y, z in zip(a, b, c) if x and y and z]
    if len(rows) < min_rows:
        return None
    ok = 0
    for x, y, z in rows:
        if len(x) >= len(y) + len(z) and x.startswith(y) and x.endswith(z):
            ok += bool(SEP_RE.match(x[len(y):len(x) - len(z)]))
    return ok / len(rows)


def to_number(v: str) -> float | None:
    p = prep.parse_number(v.strip())
    try:
        return float(p) if p is not None else None
    except ValueError:
        return None


def between_share(x: list[str], lo: list[str], hi: list[str], min_rows: int = 5,
                  min_tightness: float = 0.2) -> float | None:
    """Share of rows with lo <= x <= hi, over rows where all three are numbers and lo < hi
    in at least one row (a constant pair lo == hi says nothing)."""
    rows = []
    for a, b, c in zip(x, lo, hi):
        na, nb, nc = to_number(a), to_number(b), to_number(c)
        if None not in (na, nb, nc):
            rows.append((na, nb, nc))
    if len(rows) < min_rows or not any(b < c for _, b, c in rows):
        return None
    # the upper bound must be of the same magnitude as x: any rating lies below any price
    if statistics.median(a for a, _, _ in rows) < min_tightness * statistics.median(c for _, _, c in rows):
        return None
    return sum(b <= a <= c for a, b, c in rows) / len(rows)


COMPOSITE_PARTS = {
    "money symbol+number": "currency symbol inside the value",
    "money number+symbol": "currency symbol inside the value",
    "money number+code": "currency code inside the value",
    "money code+number": "currency code inside the value",
    "range a-b": "low and high value in one cell",
    "quantity number+unit": "unit inside the value",
}


def merges(cols: list[Col], equal_min: float = 0.9, contain_min: float = 0.8,
           concat_min: float = 0.8, between_min: float = 0.95) -> tuple[list[dict], list[dict]]:
    """Returns (column-level findings, concept-level summary).

    copy      two columns of one table hold the same value in >= equal_min of rows
    contains  a holds b inside a longer value (brand inside name) in >= contain_min
    concat    a == b + sep + c in >= concat_min of rows
    between   lo <= x <= hi in >= between_min of rows (price inside lowprice..highprice)
    composite the values of one column carry a second attribute (currency, unit, range)"""
    found = []
    for table, tcols in sorted(by_table(cols).items()):
        rel = {}
        for a in tcols:
            for b in tcols:
                if a is b:
                    continue
                r = pair_relations(a.cells, b.cells)
                if r is None:
                    continue
                rel[(a.name, b.name)] = r
                base = {"table": table, "a": a.name, "concept_a": a.concept, "b": b.name,
                        "concept_b": b.concept, "c": "", "concept_c": "", "rows": r["rows"]}
                if r["equal"] >= equal_min:
                    if a.name < b.name:
                        found.append({**base, "relation": "copy", "share": round(r["equal"], 3)})
                elif r["contains"] >= contain_min and r["equal"] < 0.5:
                    found.append({**base, "relation": "contains", "share": round(r["contains"], 3)})
        byname = {c.name: c for c in tcols}
        for a in tcols:
            prefixes = [n for (x, n), r in rel.items() if x == a.name and r["prefix"] >= concat_min]
            suffixes = [n for (x, n), r in rel.items() if x == a.name and r["suffix"] >= concat_min]
            for b in prefixes:
                for c in suffixes:
                    if b == c or rel[(a.name, b)]["equal"] >= 0.5 or rel[(a.name, c)]["equal"] >= 0.5:
                        continue
                    s = concat_share(a.cells, byname[b].cells, byname[c].cells)
                    if s is not None and s >= concat_min:
                        found.append({"table": table, "a": a.name, "concept_a": a.concept, "b": b,
                                      "concept_b": byname[b].concept, "c": c,
                                      "concept_c": byname[c].concept, "rows": rel[(a.name, b)]["rows"],
                                      "relation": "concat", "share": round(s, 3)})
        numeric = [c for c in tcols if sum(to_number(v) is not None for v in c.values) >= 0.9 * len(c.values)]
        for x in [c for c in numeric if len(set(c.values)) > 1]:
            for lo in numeric:
                for hi in numeric:
                    if len({x.name, lo.name, hi.name}) < 3 or len({x.concept, lo.concept, hi.concept}) < 3:
                        continue
                    s = between_share(x.cells, lo.cells, hi.cells)
                    if s is not None and s >= between_min:
                        found.append({"table": table, "a": x.name, "concept_a": x.concept, "b": lo.name,
                                      "concept_b": lo.concept, "c": hi.name, "concept_c": hi.concept,
                                      "rows": len(x.values), "relation": "between", "share": round(s, 3)})
        for c in tcols:
            fmt, share = column_format(c.values)
            if fmt in COMPOSITE_PARTS:
                found.append({"table": table, "a": c.name, "concept_a": c.concept, "b": "", "concept_b": "",
                              "c": "", "concept_c": "", "rows": len(c.values),
                              "relation": f"composite: {COMPOSITE_PARTS[fmt]}", "share": round(share, 3)})
    # concept level: in how many of the tables that have all involved concepts the relation holds
    concepts_of = {t: {c.concept for c in tc} for t, tc in by_table(cols).items()}
    summary = defaultdict(set)
    for f in found:
        key = (f["relation"], f["concept_a"], f["concept_b"], f["concept_c"])
        summary[key].add(f["table"])
    rows = []
    for (relation, a, b, c), ts in summary.items():
        need = {x for x in (a, b, c) if x}
        possible = sum(1 for cs in concepts_of.values() if need <= cs)
        rows.append({"relation": relation, "concept_a": a, "concept_b": b, "concept_c": c,
                     "tables": len(ts), "tables_with_concepts": possible,
                     "share": round(len(ts) / possible, 3) if possible else 0,
                     "example_tables": ", ".join(sorted(ts)[:4])})
    # "between" over three numeric columns is often a coincidence of magnitudes; keep the
    # concept triples that hold in at least half of the tables where they can be tested
    rows = [r for r in rows if r["relation"] != "between" or (r["tables"] >= 3 and r["share"] >= 0.5)]
    rows.sort(key=lambda r: (-r["tables"], r["relation"], r["concept_a"]))
    return found, rows


# ------------------------------------------------------------------- units --

def unit_mentions(values: list[str]) -> Counter:
    """(dimension, system, unit) of every quantity written in the values, as '500 ml'."""
    import html
    out = Counter()
    for v in values:
        text = re.sub(r"\s+", " ", html.unescape(html.unescape(v)))
        for number, unit in QUANTITY_IN_TEXT_RE.findall(text):
            u = unit.lower()
            if u in ("%", "m", "in", "l", "v", "w"):     # too ambiguous in free text
                continue
            if unit == "G" and number in ("2", "3", "4", "5", "6"):   # 4G/5G networks, not grams
                continue
            if u in UNITS:
                dim, system = UNITS[u]
                out[(dim, system, u)] += 1
    return out


def table_unit_system(cols: list[Col], min_mentions: int = 5, purity: float = 0.8) -> dict[str, tuple[str, Counter]]:
    """Unit system of each table from the quantities in all its text columns:
    metric / imperial when >= purity of the mass, length and volume mentions agree."""
    out = {}
    for table, tcols in by_table(cols).items():
        mentions = Counter()
        for c in tcols:
            mentions.update(unit_mentions(c.values))
        systems = Counter()
        for (dim, system, _), n in mentions.items():
            if dim in ("mass", "length", "volume"):
                systems[system] += n
        total = sum(systems.values())
        if total < min_mentions:
            continue
        top, n = systems.most_common(1)[0]
        out[table] = (top if n / total >= purity else "mixed", mentions)
    return out


def table_mode(cols: list[Col], concept: str) -> dict[str, str]:
    out = {}
    for c in cols:
        if c.concept == concept and c.values:
            out[c.table] = Counter(c.values).most_common(1)[0][0]
    return out


def numeric_medians(cols: list[Col], min_share: float = 0.9) -> dict[str, dict[str, float]]:
    """{concept: {table: median}} for columns whose values are almost all numbers."""
    out = defaultdict(dict)
    for c in cols:
        nums = [x for x in (to_number(v) for v in c.values) if x is not None]
        if nums and len(nums) >= min_share * len(c.values):
            out[c.concept][c.table] = statistics.median(nums)
    return out


def scale_dependencies(cols: list[Col], min_tables: int = 8, min_group: int = 2,
                       min_eta2: float = 0.15, alpha: float = 0.05) -> list[dict]:
    """Does the magnitude of a numeric concept depend on a categorical neighbour?
    (price ~ pricecurrency, ratingvalue ~ bestrating). For each pair: log10 of the
    column medians grouped by the neighbour's most common value per table;
    eta² = share of variance explained by the groups, Kruskal-Wallis p-value."""
    from scipy.stats import kruskal
    medians = numeric_medians(cols)
    cats = {}
    for concept, members in by_concept(cols).items():
        ok = [is_categorical(c.values, numbers=True) and not column_format(c.values)[0].startswith(("date", "datetime"))
              for c in members]
        if sum(ok) >= len(members) / 2:
            cats[concept] = table_mode(cols, concept)
    rows = []
    for x, per_table in medians.items():
        logs = {t: math.log10(m) for t, m in per_table.items() if m > 0}
        for y, modes in cats.items():
            if y == x:
                continue
            groups = defaultdict(list)
            for t, lv in logs.items():
                if t in modes:
                    groups[modes[t]].append(lv)
            groups = {g: vs for g, vs in groups.items() if len(vs) >= min_group}
            n = sum(len(vs) for vs in groups.values())
            if len(groups) < 2 or n < min_tables:
                continue
            allv = [v for vs in groups.values() for v in vs]
            mean = statistics.mean(allv)
            total = sum((v - mean) ** 2 for v in allv)
            if total == 0:
                continue
            between = sum(len(vs) * (statistics.mean(vs) - mean) ** 2 for vs in groups.values())
            eta2 = between / total
            try:
                p = float(kruskal(*groups.values())[1])
            except ValueError:
                continue
            if eta2 >= min_eta2 and p < alpha:
                rows.append({"numeric": x, "neighbour": y, "tables": n, "groups": len(groups),
                             "eta2": round(eta2, 3), "p": f"{p:.2g}",
                             "median_by_group": "; ".join(
                                 f"{g}: {10 ** statistics.median(vs):.4g} ({len(vs)})"
                                 for g, vs in sorted(groups.items(), key=lambda kv: statistics.median(kv[1])))})
    rows.sort(key=lambda r: -r["eta2"])
    return rows


def currency_agreement(cols: list[Col]) -> list[dict]:
    """Price written with a currency symbol vs the pricecurrency column of the same row:
    the symbol is the price's unit, the neighbouring column states it a second time."""
    rows = []
    for table, tcols in sorted(by_table(cols).items()):
        cur = [c for c in tcols if c.concept == "pricecurrency"]
        if not cur:
            continue
        for c in tcols:
            if c.concept == "pricecurrency":
                continue
            agree = disagree = 0
            for v, code in zip(c.cells, cur[0].cells):
                m = re.search(rf"[{CURRENCY_SYMBOLS}]", v)
                if not (m and code and to_number(re.sub(rf"[{CURRENCY_SYMBOLS}\s]", "", v)) is not None):
                    continue
                sym = m.group(0)
                expected = CURRENCY_OF_SYMBOL.get(sym)
                ok = code == expected if expected else (
                    code in {"USD", "AUD", "CAD", "NZD", "HKD", "SGD", "MXN"} if sym == "$" else code in {"JPY", "CNY"})
                agree += ok
                disagree += not ok
            if agree + disagree:
                rows.append({"table": table, "column": c.name, "concept": c.concept,
                             "rows_with_symbol": agree + disagree, "agree": agree, "disagree": disagree})
    return rows


def unit_columns(cols: list[Col]) -> list[dict]:
    rows = []
    for c in cols:
        m = unit_mentions(c.values)
        fmt, share = column_format(c.values)
        if fmt == "quantity number+unit" or (m and sum(m.values()) >= 5):
            rows.append({"table": c.table, "column": c.name, "concept": c.concept, "format": fmt,
                         "values": len(c.values), "mentions": sum(m.values()),
                         "units": ", ".join(f"{u} ({n})" for (_, _, u), n in m.most_common(6))})
    rows.sort(key=lambda r: -r["mentions"])
    return rows


def units(cols: list[Col]) -> dict[str, list[dict]]:
    systems = table_unit_system(cols)
    currency = table_mode(cols, "pricecurrency")
    sys_rows = [{"table": t, "system": s, "currency": currency.get(t, ""),
                 "mentions": sum(m.values()),
                 "units": ", ".join(f"{u} ({n})" for (_, _, u), n in m.most_common(6))}
                for t, (s, m) in sorted(systems.items())]
    # unit system vs currency: is the US dollar a hint for imperial units?
    cross = Counter((r["system"], "USD" if r["currency"] == "USD" else ("other" if r["currency"] else "none"))
                    for r in sys_rows)
    cross_rows = [{"system": s, "currency": c, "tables": n} for (s, c), n in sorted(cross.items())]
    usd_imp, usd_met = cross[("imperial", "USD")], cross[("metric", "USD")]
    oth_imp, oth_met = cross[("imperial", "other")], cross[("metric", "other")]
    if (usd_imp + usd_met) and (oth_imp + oth_met):
        cross_rows.append({"system": "Fisher p (imperial|metric x USD|other)", "currency": "",
                           "tables": f"{fisher_p(usd_imp, usd_met, oth_imp, oth_met):.2g}"})
    return {"unit_columns": unit_columns(cols), "unit_systems": sys_rows, "unit_vs_currency": cross_rows,
            "scale_dependencies": scale_dependencies(cols), "currency_agreement": currency_agreement(cols)}


# ------------------------------------------------------------------ naming --

def naming(cols: list[Col]) -> tuple[list[dict], list[dict]]:
    """Which schema.org property path a concept is published under.
    Returns (per concept and column name, per concept summary)."""
    detail, summary = [], []
    for concept, members in sorted(by_concept(cols).items()):
        names = Counter(c.name for c in members)
        tables = {c.table for c in members}
        prop = concept.split(".")[-1].split("#")[0]
        conventional = 0
        for name, n in names.most_common():
            segments = [re.sub(r"\[\]|\d+$", "", x) for x in name.split(".")]
            last = segments[-1]
            parent = ".".join(name.split(".")[:-1])
            # brand.name and gtin13 are the conventional properties for brand and gtin
            same = prop in segments or (last == "name" and len(segments) > 1 and segments[-2] == prop)
            conventional += n if same else 0
            detail.append({"concept": concept, "column": name, "columns": n, "parent": parent,
                           "property": last, "property_is_concept": int(same)})
        summary.append({"concept": concept, "tables": len(tables), "columns": len(members),
                        "names": len(names), "share_property_is_concept": round(conventional / len(members), 3),
                        "most_common_name": names.most_common(1)[0][0],
                        "other_names": "; ".join(f"{n} ({k})" for n, k in names.most_common()[1:6])})
    summary.sort(key=lambda r: -r["tables"])
    return detail, summary


# ------------------------------------------------------------------- order --

def sibling_orders(obj, parent: str = "", out: list | None = None) -> list[tuple[str, list[str]]]:
    """(parent path, child keys in written order) for every JSON object of a record."""
    out = [] if out is None else out
    if isinstance(obj, dict):
        out.append((parent, [k for k in obj if k not in ("row_id", "page_url")]))
        for k, v in obj.items():
            sibling_orders(v, f"{parent}.{k}" if parent else k, out)
    elif isinstance(obj, list):
        for v in obj:
            sibling_orders(v, parent, out)
    return out


def order(raw_dir: Path = RAW_DIR, records: int = 100, min_sites: int = 10) -> tuple[list[dict], dict]:
    """Order of sibling properties (same parent object) in the raw JSON records.

    Per site, a pair of siblings counts as "a before b" when it is written that way in
    most of the site's records. Across sites, a pair whose order differs between sites
    carries information; a pair that is always in the same order is fixed by the
    corpus or by schema.org tooling. Top level ("") and nested objects (offers,
    aggregaterating, ...) are reported separately: WDC builds the top level itself."""
    from scipy.stats import binomtest
    site_votes = Counter()
    for path in sorted(raw_dir.glob("*.json.gz")):
        votes = Counter()
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for i, line in enumerate(fh):
                if i >= records:
                    break
                for parent, keys in sibling_orders(json.loads(line)):
                    for x, y in combinations(keys, 2):
                        votes[(parent, x, y)] += 1
        for (parent, x, y), n in votes.items():
            if (parent, y, x) in votes and votes[(parent, y, x)] > n:
                continue
            if (parent, y, x) in votes and votes[(parent, y, x)] == n and y < x:
                continue
            site_votes[(parent, x, y)] += 1
    rows = []
    for (parent, x, y), n in site_votes.items():
        m = site_votes.get((parent, y, x), 0)
        if m > n or (m == n and y < x):
            continue
        total = n + m
        row = {"level": "top" if parent == "" else "nested", "parent": parent, "a": x, "b": y,
               "sites": total, "a_before_b": n, "b_before_a": m, "share_a_first": round(n / total, 3),
               "p_binomial": f"{binomtest(n, total, 0.5).pvalue:.2g}" if total >= min_sites else ""}
        rows.append(row)
    rows.sort(key=lambda r: (r["level"] != "nested", -r["sites"]))
    summary = {}
    for level in ("top", "nested"):
        lv = [r for r in rows if r["level"] == level]
        summary[level] = {"pairs": len(lv), "pairs_with_both_orders": sum(r["b_before_a"] > 0 for r in lv),
                          f"pairs_in_{min_sites}+_sites": sum(r["sites"] >= min_sites for r in lv),
                          f"pairs_in_{min_sites}+_sites_with_both_orders":
                              sum(r["sites"] >= min_sites and r["b_before_a"] > 0 for r in lv)}
    return rows, summary


# -------------------------------------------------------------------- run --

def analyse(cols: list[Col], out: Path, min_tables: int, raw_dir: Path | None) -> dict:
    presence = defaultdict(set)
    for c in cols:
        presence[c.table].add(c.concept)
    rules = cooccurrence(presence, min_tables=min_tables)
    write_csv(out / "cooccurrence.csv", rules)
    fmt = formats(cols)
    write_csv(out / "formats.csv", fmt)
    styles, vocab, vmap = encodings(cols)
    write_csv(out / "encoding_styles.csv", styles)
    write_csv(out / "encoding_vocabulary.csv", vocab)
    write_csv(out / "encoding_value_map.csv", vmap)
    broken = broken_text(cols)
    write_csv(out / "broken_text.csv", broken)
    found, msum = merges(cols)
    write_csv(out / "merges_columns.csv", found)
    write_csv(out / "merges.csv", msum)
    u = units(cols)
    for name, rows in u.items():
        write_csv(out / f"{name}.csv", rows)
    ndetail, nsum = naming(cols)
    write_csv(out / "naming_columns.csv", ndetail)
    write_csv(out / "naming.csv", nsum)
    summary = {
        "tables": len(presence), "columns": len(cols), "concepts": len({c.concept for c in cols}),
        "rules_implies": sum(r["kind"] == "implies" for r in rules),
        "rules_excludes": sum(r["kind"] == "excludes" for r in rules),
        "rules_never": sum(r["kind"] == "never" for r in rules),
        "concepts_with_formats": len({r["concept"] for r in fmt}),
        "concepts_with_several_formats": len({r["concept"] for r in fmt if r["formats_of_concept"] > 1}),
        "categorical_concepts": len({r["concept"] for r in styles}),
        "value_map_suggestions": Counter(r["method"] for r in vmap),
        "broken_text": {k: {"columns": sum(r["problem"] == k for r in broken),
                            "tables": len({r["table"] for r in broken if r["problem"] == k}),
                            "cells": sum(r["cells"] for r in broken if r["problem"] == k)}
                        for k in sorted({r["problem"] for r in broken})},
        "merge_findings": Counter(f["relation"].split(":")[0] for f in found),
        "unit_columns": len(u["unit_columns"]), "tables_with_unit_system": len(u["unit_systems"]),
        "scale_dependencies": len(u["scale_dependencies"]),
    }
    if raw_dir and raw_dir.exists():
        orows, osum = order(raw_dir)
        write_csv(out / "order.csv", orows)
        summary["order"] = osum
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=dict), encoding="utf-8")
    return summary


def compare_rules(gt_dir: Path, cl_dir: Path, cluster_to_gt: dict[str, str]) -> dict:
    """Agreement of the co-occurrence rules found with step-1 clusters and with the
    ground truth, after naming each cluster by the majority concept of its columns."""
    def rules(path, mapping=None):
        with path.open(encoding="utf-8") as fh:
            out = set()
            for r in csv.DictReader(fh):
                a, b = r["antecedent"], r["consequent"]
                if mapping is not None:
                    a, b = mapping.get(a, a), mapping.get(b, b)
                out.add((r["kind"], a, b))
            return out
    g = rules(gt_dir / "cooccurrence.csv")
    c = rules(cl_dir / "cooccurrence.csv", cluster_to_gt)
    res = {}
    for kind in ("implies", "excludes", "never"):
        gk = {r for r in g if r[0] == kind}
        ck = {r for r in c if r[0] == kind}
        res[kind] = {"ground_truth": len(gk), "clusters": len(ck), "both": len(gk & ck),
                     "precision": round(len(gk & ck) / len(ck), 3) if ck else None,
                     "recall": round(len(gk & ck) / len(gk), 3) if gk else None}
    return res


def cmd_run(args) -> int:
    gt = gt_concepts(args.gt)
    raw_dir = None if args.no_order else args.raw
    if args.clusters:
        concepts = cluster_concepts(args.clusters)
        out = args.out / "clusters"
    else:
        concepts = gt
        out = args.out / "ground_truth"
    cols = load(concepts, args.tables)
    summary = analyse(cols, out, args.min_tables, raw_dir)
    if args.clusters:
        votes = defaultdict(Counter)
        for (t, n), label in concepts.items():
            if (t, n) in gt:
                votes[label][gt[(t, n)]] += 1
        mapping = {label: v.most_common(1)[0][0] for label, v in votes.items()}
        gt_out = args.out / "ground_truth"
        if not (gt_out / "cooccurrence.csv").exists():
            analyse(load(gt, args.tables), gt_out, args.min_tables, None)
        summary["agreement_with_ground_truth"] = compare_rules(gt_out, out, mapping)
        (out / "summary.json").write_text(json.dumps(summary, indent=2, default=dict), encoding="utf-8")
    print(json.dumps(summary, indent=2, default=dict))
    print(f"\nwritten to {out}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run all analyses")
    run.add_argument("--clusters", type=Path, help="global_schema.csv of tools/wdc_schema.py (default: ground truth)")
    run.add_argument("--gt", type=Path, default=GT_COLUMNS)
    run.add_argument("--tables", type=Path, default=TABLES)
    run.add_argument("--raw", type=Path, default=RAW_DIR, help="raw JSON files, for the order analysis")
    run.add_argument("--no-order", action="store_true")
    run.add_argument("--out", type=Path, default=OUT_DIR)
    run.add_argument("--min-tables", type=int, default=5, help="minimum tables per concept in rules")
    args = ap.parse_args(argv)
    return cmd_run(args)


if __name__ == "__main__":
    sys.exit(main())
