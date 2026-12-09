"""wdc_patterns finds step-2 patterns between corresponding columns (course slide 8)."""
from pathlib import Path
import gzip
import json
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wdc_patterns as tool


def col(table, name, concept, cells):
    return tool.Col(table, name, concept, list(cells))


class FormatTest(unittest.TestCase):
    def test_value_formats(self):
        cases = {
            "https://schema.org/InStock": "url schema.org",
            "2024-10-04": "date YYYY-MM-DD",
            "2023-09-28T23:59:59+10:00": "datetime ISO+zone",
            "Oct. 21, 2023": "date text month",
            "P0Y0M0DT0H55M0.000S": "duration ISO 8601",
            "USD": "currency ISO code",
            "4.5E0": "number exponent 4.5E0",
            "1,299.00": "number 1,234.56",
            "16,99": "number 1,5",
            "$116.45": "money symbol+number",
            "12.99 EUR": "money number+code",
            "10 - 20": "range a-b",
            "2.98/5": "rating a/b",
            "in_stock": "snake_case",
            "InStock": "CamelCase word",
            "500 ml": "quantity number+unit",
        }
        for value, expected in cases.items():
            self.assertEqual(tool.value_format(value), expected, value)

    def test_codes_are_not_money_or_ranges(self):
        self.assertEqual(tool.value_format("GZZ52898"), "code (letters+digits)")   # GZZ is no currency
        self.assertEqual(tool.value_format("10096-634"), "code (letters+digits)")  # 10096 > 634

    def test_slash_dates_are_resolved_per_column(self):
        self.assertEqual(tool.column_format(["01/02/2023", "25/02/2023"])[0], "date DD/MM/YYYY")
        self.assertEqual(tool.column_format(["01/02/2023", "02/25/2023"])[0], "date MM/DD/YYYY")
        self.assertEqual(tool.column_format(["01/02/2023"])[0], "date ??/??/YYYY (ambiguous)")


class CooccurrenceTest(unittest.TestCase):
    def test_implies_and_excludes(self):
        presence = {}
        for i in range(40):
            cs = {"name"}
            if i < 10:
                cs |= {"lowprice", "highprice"}
            elif i < 30:
                cs |= {"price", "brand"}
            else:
                cs |= {"creator"}
            presence[f"t{i}"] = cs
        rules = {(r["kind"], r["antecedent"], r["consequent"]) for r in tool.cooccurrence(presence)}
        self.assertIn(("implies", "lowprice", "highprice"), rules)
        self.assertIn(("excludes", "brand", "creator"), rules)
        self.assertNotIn(("implies", "price", "name"), rules)   # name is everywhere: lift 1

    def test_benjamini_hochberg(self):
        self.assertEqual(tool.benjamini_hochberg([0.01, 0.04, 0.03]), [0.03, 0.04, 0.04])


class EncodingTest(unittest.TestCase):
    def test_canonical_forms(self):
        for v in ["https://schema.org/InStock", "http://schema.org/InStock", "//schema.org/InStock",
                  "InStock", "in_stock", "In Stock"]:
            self.assertEqual(tool.canonical(v), "instock")

    def test_styles_and_value_map(self):
        cols = [col(f"t{i}", "offers.availability", "availability",
                    ["https://schema.org/InStock"] * 8 + ["https://schema.org/OutOfStock"] * 2) for i in range(3)]
        cols.append(col("t3", "availability", "availability", ["in_stock"] * 9 + ["out_of_stock"]))
        cols.append(col("t4", "offers.itemcondition", "availability", ["InStock"] * 6 + ["Sold"] * 4))
        styles, vocab, vmap = tool.encodings(cols)
        by_style = {r["style"]: r["style_tables"] for r in styles}
        self.assertEqual(by_style["https://schema.org/…"], 3)
        self.assertEqual(by_style["snake_case"], 1)
        instock = next(r for r in vocab if r["canonical"] == "instock")
        self.assertEqual(instock["tables"], 5)
        self.assertEqual([(r["value"], r["suggested"]) for r in vmap], [("Sold", "outofstock")])

    def test_numbers_are_not_categories(self):
        self.assertFalse(tool.is_categorical(["5"] * 10))
        self.assertTrue(tool.is_categorical(["5"] * 10, numbers=True))


class MergeTest(unittest.TestCase):
    def test_contains_copy_concat_between(self):
        t = [
            col("t", "name", "name", [f"Acme Drill {i}" for i in range(6)]),
            col("t", "brand", "brand", ["Acme"] * 6),
            col("t", "url.name", "name", [f"Acme Drill {i}" for i in range(6)]),
            col("t", "title", "title", [f"Acme / Drill {i}" for i in range(6)]),
            col("t", "model", "model", [f"Drill {i}" for i in range(6)]),
            col("t", "ratingvalue", "ratingvalue", ["4.5", "3", "5", "4", "4.8", "1"]),
            col("t", "worst", "worstrating", ["1"] * 6),
            col("t", "best", "bestrating", ["5"] * 6),
        ]
        found, _ = tool.merges(t)
        rel = {(f["relation"], f["a"], f["b"], f["c"]) for f in found}
        self.assertIn(("contains", "name", "brand", ""), rel)
        self.assertIn(("copy", "name", "url.name", ""), rel)
        self.assertIn(("concat", "title", "brand", "model"), rel)
        self.assertIn(("between", "ratingvalue", "worst", "best"), rel)

    def test_between_needs_same_magnitude(self):
        self.assertIsNone(tool.between_share(["4", "5", "3", "4", "5"], ["1"] * 5, ["200", "300", "250", "90", "80"]))


class UnitTest(unittest.TestCase):
    def test_mentions(self):
        m = tool.unit_mentions(['Shampoo 500 ml', 'Bottle 12 oz', 'Phone 5G 128 GB', '15" laptop'])
        units = {u for (_, _, u) in m}
        self.assertEqual(units, {"ml", "oz", "gb", '"'})

    def test_currency_agreement(self):
        cols = [col("t", "price", "price", ["€10", "€12", "$5"]),
                col("t", "pricecurrency", "pricecurrency", ["EUR", "EUR", "EUR"])]
        r = tool.currency_agreement(cols)[0]
        self.assertEqual((r["agree"], r["disagree"]), (2, 1))


class NamingTest(unittest.TestCase):
    def test_conventional_property(self):
        cols = [col("a", "brand.name", "brand", ["x"]), col("b", "brand", "brand", ["x"]),
                col("c", "manufacturer", "brand", ["x"]), col("d", "gtin13", "gtin", ["1"])]
        detail, summary = tool.naming(cols)
        flags = {r["column"]: r["property_is_concept"] for r in detail}
        self.assertEqual(flags, {"brand.name": 1, "brand": 1, "manufacturer": 0, "gtin13": 1})


class OrderTest(unittest.TestCase):
    def test_nested_order_counts_sites(self):
        with tempfile.TemporaryDirectory() as d:
            for i, first in enumerate(["price", "price", "pricecurrency"]):
                second = "pricecurrency" if first == "price" else "price"
                rec = {"row_id": 1, "name": "x", "offers": {first: "1", second: "2"}}
                with gzip.open(Path(d) / f"Product_s{i}_October2023.json.gz", "wt") as fh:
                    fh.write(json.dumps(rec) + "\n")
            rows, summary = tool.order(Path(d), min_sites=2)
        r = next(r for r in rows if r["parent"] == "offers")
        self.assertEqual((r["a"], r["b"], r["a_before_b"], r["b_before_a"]), ("price", "pricecurrency", 2, 1))
        self.assertEqual(summary["nested"]["pairs_with_both_orders"], 1)


if __name__ == "__main__":
    unittest.main()
