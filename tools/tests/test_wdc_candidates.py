"""Blockers of wdc_candidates on small synthetic columns: what each one keeps and drops."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import wdc_candidates as wc
except ImportError:  # wdc_matches needs numpy
    wc = None


def make(spec):
    """spec: list of (table, name, values)."""
    cols = [wc.Column(i, t, n, v) for i, (t, n, v) in enumerate(spec)]
    wc.profile(cols)
    return cols


def ids(cols, *names):
    return tuple(sorted(c.idx for c in cols if f"{c.table}.{c.name}" in names))


SHOPS = [
    ("A", "sku", ["1158827001", "0688916115", "1067430031"]),
    ("A", "price", ["19.99", "5.00", "120.50"]),
    ("A", "name", ["Leather jacket black", "Wool scarf", "Running shoes"]),
    ("A", "currency", ["EUR", "EUR", "EUR"]),
    ("B", "sku", ["RM-SUZH-009", "RB-And-261", "RB-Elf-395"]),
    ("B", "price", ["7.50", "33.00", "2.10"]),
    ("B", "title", ["Robot arm kit", "Servo motor small", "Wheel set"]),
    ("B", "currency", ["USD", "USD", "USD"]),
    ("C", "url", ["https://c.com/p/1", "https://c.com/p/2", "https://c.com/p/3"]),
]


@unittest.skipIf(wc is None, "numpy is not installed")
class BlockerTest(unittest.TestCase):
    def setUp(self):
        self.cols = make(SHOPS)
        self.b = wc.blockers(self.cols)

    def pair(self, x, y):
        return ids(self.cols, x, y)

    def test_value_types(self):
        types = {f"{c.table}.{c.name}": c.type for c in self.cols}
        self.assertEqual(types["A.sku"], "number")
        self.assertEqual(types["B.sku"], "code")
        self.assertEqual(types["A.currency"], "currency")
        self.assertEqual(types["C.url"], "url")

    def test_every_candidate_is_cross_table(self):
        for label, cand in self.b.items():
            for i, j in cand:
                self.assertLess(i, j, label)
                self.assertNotEqual(self.cols[i].table, self.cols[j].table, label)

    def test_passes_only_add_and_filters_only_remove(self):
        one, two, three = (self.b[f"Type blocking, {n}"] for n in ("one pass", "two passes", "three passes"))
        self.assertLessEqual(one, two)
        self.assertLessEqual(two, three)
        self.assertLessEqual(self.b["Three passes + top-1 per table"], self.b["Three passes + top-3 per table"])
        self.assertLessEqual(self.b["Three passes + top-3 per table"], three)
        self.assertLessEqual(self.b["Three passes + size filter (distinct ratio >= 0.1)"], three)
        self.assertLessEqual(self.b["Two passes + top-3 per table"], two)

    def test_second_pass_joins_numeric_and_coded_skus(self):
        sku = self.pair("A.sku", "B.sku")
        self.assertNotIn(sku, self.b["Type blocking, one pass"])
        self.assertIn(sku, self.b["Type blocking, two passes"])

    def test_type_blocking_separates_types(self):
        self.assertIn(self.pair("A.price", "B.price"), self.b["Type blocking, one pass"])
        self.assertIn(self.pair("A.currency", "B.currency"), self.b["Type blocking, one pass"])
        self.assertNotIn(self.pair("A.price", "B.currency"), self.b["Type blocking, three passes"])
        self.assertNotIn(self.pair("A.price", "C.url"), self.b["Type blocking, three passes"])

    def test_token_blockers_miss_pairs_without_shared_values(self):
        # same meaning, no common token: the reason token blockers fail on WDC
        for label in ("Inverted index on value tokens", "Token containment >= 0.5 (LSH Ensemble/JOSIE)"):
            self.assertNotIn(self.pair("A.currency", "B.currency"), self.b[label])

    def test_shape(self):
        self.assertEqual(wc.shape("RM-SUZH-009"), "A-A-9")
        self.assertEqual(wc.shape("19.99"), "9.9")
        self.assertEqual(wc.shape("Wool scarf"), "Aa_a")

    def test_pattern_lsh_joins_same_format(self):
        cols = make([("A", "p", ["1.50", "2.00"]), ("B", "p", ["9.99", "10.00"]),
                     ("B", "t", ["Robot arm", "Wheel"])])
        cand = wc.pattern_lsh(cols, 16, 1)
        self.assertIn((0, 1), cand)        # identical shape sets {9.9}
        self.assertNotIn((0, 2), cand)

    def test_containment(self):
        cols = make([("A", "x", ["red", "green"]), ("B", "y", ["red", "green", "blue", "pink"]),
                     ("B", "z", ["one", "two"])])
        self.assertEqual(wc.containment(cols, 0.5), {(0, 1)})

    def test_sorted_neighbourhood_window(self):
        cols = make([("A", "a", ["1", "2"]), ("B", "b", ["3", "4"]), ("C", "c", ["5", "6"])])
        self.assertEqual(len(wc.sorted_neighbourhood(cols, 2)), 2)   # neighbours only
        self.assertEqual(len(wc.sorted_neighbourhood(cols, 3)), 3)

    def test_knn_keeps_k_per_other_table(self):
        n = len(self.b["kNN on value features, top-3 per table"])
        self.assertLessEqual(n, wc.all_pairs(self.cols))
        k1 = wc.knn_features(self.cols, 1)
        # every column keeps at least one partner in each other table
        for c in self.cols:
            partners = {self.cols[j if i == c.idx else i].table for i, j in k1 if c.idx in (i, j)}
            self.assertEqual(partners, {t for t in "ABC" if t != c.table})


@unittest.skipIf(wc is None, "numpy is not installed")
class TimingTest(unittest.TestCase):
    def test_run_log_name(self):
        self.assertEqual(wc.run_log(Path("results/12-07-2026_14-36-57")).name,
                         "schematch_2026-12-07_14-36-57.log")

    def test_matcher_times_from_log(self):
        import tempfile
        lines = [
            "[DEBUG] x MatchingStep - Running 1. line matching on scenario: /d/wdc/a__b",
            "[DEBUG] x MatchingStep - Finished 1. line matcher PMFMatcher(distance=L2) in 2.5000 ms",
            "[DEBUG] x MatchingStep - Running 1. line matching on scenario: /d/wdc/a__c",
            "[DEBUG] x MatchingStep - Finished 1. line matcher PMFMatcher(distance=L2) in 1.0000 ms",
        ]
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "run.log"
            log.write_text("\n".join(lines) + "\n")
            self.assertEqual(wc.matcher_times(log), {"PMFMatcher": {"a__b": 0.0025, "a__c": 0.001}})

    def test_cost_model_splits_fixed_and_pair_time(self):
        dims = {f"s{m}_{n}": (m, n) for m in range(1, 8) for n in range(1, 8)}
        # 1 ms per shop pair, 0.1 ms per column, 0.01 ms per column pair
        times = {s: 1e-3 + 1e-4 * (m + n) + 1e-5 * m * n for s, (m, n) in dims.items()}
        c = wc.cost_model(times, dims)
        self.assertAlmostEqual(c["measured"], sum(times.values()))
        self.assertAlmostEqual(c["pairs"], sum(1e-5 * m * n for m, n in dims.values()))
        self.assertAlmostEqual(c["fixed"] + c["pairs"], c["measured"])
        self.assertAlmostEqual(c["r2"], 1.0)


if __name__ == "__main__":
    unittest.main()
