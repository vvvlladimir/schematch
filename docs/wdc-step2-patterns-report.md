# Report: Step 2 – patterns between corresponding columns (WDC Product)

Step 2 of the "Vorgehensweise" (Einführung, slide 8): given the correspondences
of step 1, find relationships between corresponding columns. The slide lists five
analyses; slide 3 adds column order. All six are done for the 100 WDC Product tables
by `tools/wdc_patterns.py`.

```shell
.venv/bin/python tools/wdc_patterns.py run                     # concepts from the ground truth
.venv/bin/python tools/wdc_patterns.py run --clusters results/11-23-2026_14-03-00/global_schema.csv
```

The output goes to `datasets-local/wdc/patterns/{ground_truth,clusters}/`:
one CSV per analysis plus `summary.json`. A run takes about 10 seconds.
Tests: `tools/tests/test_wdc_patterns.py`.

## 1. Summary

| Slide 8 / slide 3 | Result on WDC Product | Main finding |
|---|---|---|
| Co-occurrence ("if A, then B") | 44 significant rules, 2 exclusions | `lowprice` ⇒ `highprice` (95%), `ratingvalue` ⇔ `reviewcount`, `itemcondition` ⇒ `availability` (95%); `brand` and `creator` never together |
| Encodings / formats | 29 of 46 concepts have several formats | availability: 34 shops use `https://schema.org/…`, 30 use `http://…`, and 5 use bare words; prices as `4.5E0` in 6 shops; dates in 5 formats; HTML entities in 43 shops |
| Merges of columns | no concatenations; 10 shops put the brand into `name` | brand inside name (10/56 shops), name inside description (9/82); `sku` published twice in 22/56 shops |
| Units of neighbouring columns | 59 shops with enough quantities in their texts | metric vs imperial depends on the currency: USD shops are imperial or mixed far more often (Fisher p = 0.006); price magnitude depends on `pricecurrency` (η² = 0.21) |
| Naming rules | names are schema.org properties | property choice per concept: brand as `brand.name` vs `brand` vs `manufacturer`, gtin under 9 names, `ratingcount` instead of `reviewcount` in 10 shops |
| Column order (slide 3) | top level fixed by WDC; order inside `offers` and `aggregaterating` varies | `itemcondition` after `availability`, `price` and `pricecurrency` in 91–94% of shops; `worstrating` last in 86% |

All results come from 100 tables of 100 rows. They describe these shops, not the
web. Section 9 lists the errors to expect.

## 2. Input

Each analysis needs one **concept** per column. There are two sources:

- **Ground truth** (`ground_truth/wdc_product/columns.csv`): 1,110 evaluated
  columns, 82 concepts. This is the clean experiment. Unless stated otherwise,
  all numbers below are from it.
- **Clusters of step 1** (`global_schema.csv` of `tools/wdc_schema.py`): 1,124
  columns in 59 clusters. A cluster is named after its most common column name.
  This is the end-to-end pipeline; section 8 compares the two.

Values are read from `vorbereitete_tabellen/` with three of the four cleaning rules
of `wdc_prepare.py`: lists are unpacked, null words are removed, and columns split
by JSON shape are joined. The rule that normalizes numbers is left out on purpose:
`$116.45`, `1,299.00` and `4.5E0` are exactly what the format analysis looks at.

## 3. Co-occurrence of columns

**Method.** Each table is one transaction and its concepts are the items, as in
association rule mining (Apriori). WebTables (Cafarella et al., VLDB 2008) uses the
same statistics for schema auto-complete. For every pair of concepts that each
occur in at least 5 tables:

- confidence P(B | A) and lift P(B | A) / P(B);
- a two-sided Fisher exact test on the 2×2 presence table, with
  Benjamini–Hochberg correction over all 378 tested pairs (28 concepts; q < 0.05).

The test gives three kinds of rule:

| Kind | Condition |
|---|---|
| implies (A ⇒ B) | confidence ≥ 0.8, lift ≥ 1.1, significant. The lift bound removes trivial rules such as "price ⇒ name": almost every table has a name. |
| excludes (A ⇒ ¬B) | lift ≤ 0.5, significant |
| never | never together although chance would put them together in ≥ 2 tables; not significant, so these are only candidates for alternative properties |

**Results** (`cooccurrence.csv`): 44 implies, 2 excludes, 4 never.

| Rule | Tables with A | Confidence | Lift |
|---|---|---|---|
| highprice ⇒ lowprice | 19 | 100% | 5.0 |
| lowprice ⇒ highprice | 20 | 95% | 5.0 |
| ratingvalue ⇒ reviewcount | 34 | 100% | 2.9 |
| worstrating ⇒ bestrating | 14 | 100% | 6.3 |
| bestrating ⇒ worstrating | 16 | 88% | 6.3 |
| offercount ⇒ lowprice | 15 | 93% | 4.7 |
| itemcondition ⇒ availability | 40 | 95% | 1.4 |
| pricevaliduntil ⇒ availability | 40 | 98% | 1.4 |
| mpn ⇒ brand | 14 | 93% | 1.7 |
| review.reviewbody ⇒ review.datepublished | 9 | 89% | 11.1 |
| brand ⇒ ¬creator | 56 | 0% | 0 |

The rules group into **blocks that are published together**:

- price range: `lowprice`, `highprice`, `offercount`. This is schema.org's AggregateOffer.
- rating: `ratingvalue`, `reviewcount`, `bestrating`, `worstrating`.
- offer details: `availability`, `itemcondition`, `pricevaliduntil`.

The single exclusion separates two kinds of product: shops with a `brand` sell goods,
shops with a `creator` sell books, art and media.

## 4. Encodings and formats

### 4.1 Formats (`formats.csv`)

**Method.** Each value gets a format from an ordered list of 34 rules, with fallbacks
for quantities, codes, words and text by script. The families are URLs, eight date and time forms, ISO 8601 durations, number notations
(`1.5`, `1,5`, `1,234.56`, `1.234,56`, `4.5E0`), money with a symbol or code,
ranges, CamelCase and snake_case words, codes, and text by script. A column gets
its majority format; slash dates are resolved per column (a day > 12 decides
DD/MM vs MM/DD). Then, for each concept, we count the tables per format.

29 of the 46 concepts that occur in two or more tables have more than one format:

| Concept | Formats (tables) |
|---|---|
| price | `1.5` 50, integer 24, `4.5E0` 6, mixed 3, `1,234.56` 1, `$116.45` 1 |
| pricevaliduntil | `YYYY-MM-DD` 30, ISO datetime with zone 7, ISO datetime 1, `YYYY/MM/DD` 1, `Oct. 21, 2023` 1 |
| ratingvalue | `1.5` 13, integer 12, `4.5E0` 7, `2.98/5` 1, Russian text 1 ("4,7 рейтинг основан на …") |
| review.datepublished | `YYYY-MM-DD` 4, Java `Date.toString()` 1 (`Fri May 03 06:15:02 PDT 2013`), `YYYY-MM-DD hh:mm` 1, `YYYY.MM.DD hh:mm` 1, Russian relative text 1 ("Месяц назад") |
| sku | code 27, integer 26, word 2, mixed 2 |
| availability | schema.org URL 64, CamelCase 3, snake_case 2, word 1 |

Two observations:

- **Exponent notation is a platform signature.** `4.5E0` (Java's `Double.toString`) appears in 6 shops for price and 7 for ratingvalue. It is not a shop's choice but the output of the shop software.
- **The date formats split into machine and human forms.** 37 of the 40 shops use ISO forms; three use a local display format.

### 4.2 Encodings of categorical values (`encoding_styles.csv`, `encoding_vocabulary.csv`)

**Method.** A column is categorical when it has at most 15 distinct values that
repeat (distinct ≤ 50% of the values) and is not numeric or a date. Each value is
reduced to a canonical form: the schema.org prefix, case and punctuation are dropped,
so `https://schema.org/InStock`, `InStock`, `in_stock` and `In Stock` all become
`instock`. Values with the same canonical form are spellings of one category. The
**style** of a column is how it writes them.

| Concept | Tables | Styles (tables) | Tables mixing styles |
|---|---|---|---|
| availability | 68 | `https://schema.org/…` 34, `http://schema.org/…` 30, CamelCase 2, snake_case 1, other word 1 | 17 |
| itemcondition | 38 | `https://…` 21, `http://…` 14, CamelCase 3, Russian 1 | 7 |
| pricecurrency | 80 | ISO 4217 code 80 (one shop also writes `€`) | 4 |

**Number of categories.** The 100-row samples hold few categories: 32 of 68
availability columns use one value only, 19 use two and 13 use three. The
vocabulary has 9 schema.org values plus local ones (`В наличии`, `На складе`).
This matches the slide's example "2 vs 3 genders": the category counts differ
between shops, but here because of the sample, not the model.

**Rating scales.** The best rating is 5 in 13 shops, 10 in `steampowered.com` and
100 in `creativelive.com` (`encoding_vocabulary.csv`, numbers excluded from styles).

**Value mapping** (`encoding_value_map.csv`). Values that no other shop uses are
mapped to the concept's shared values:

- *substring* (medium confidence): `http://schema.org/New` → `newcondition`. This is correct.
- *frequency rank* (low confidence, the `{f,m,d}` vs `{0,1,2}` idea of slide 4): 10
  suggestions, checked by hand, **none correct**. For example, `В наличии`
  ("in stock") → `limitedavailability`, `es` → `english`.

Rank alignment needs two columns with the same categories at similar frequencies.
Here the local values are single rows next to standard values, so the method fails.
It stays in the output only as a documented negative result.

### 4.3 Broken text (`broken_text.csv`)

The encoding problem in the literal sense:

| Problem | Shops | Columns | Cells |
|---|---|---|---|
| HTML entities left in text (`&amp;`, `&#171;`) | 43 | 89 | 1,599 |
| U+FFFD replacement character (charset lost) | 4 | 8 | 18 |
| Mojibake (UTF-8 read as Latin-1, `Ã©`) | 2 | 2 | 3 |

Entities are a merge of two encodings, HTML and text. The same brand appears as
`H&M` and `H&amp;M` in one shop (hm.com, 97 vs 3 rows).

## 5. Merges of columns

**Method** (`merges.csv`, per column: `merges_columns.csv`). For every pair and
triple of columns of one table, values are compared row by row after HTML unescaping
and lowercasing:

| Relation | Condition (rows with both values, at least 5) |
|---|---|
| copy | equal in ≥ 90% of rows |
| contains | b is a substring of a in ≥ 80% of rows, equal in < 50% |
| concat | a = b + separator (≤ 3 non-word characters) + c in ≥ 80% of rows |
| between | lo ≤ x ≤ hi in ≥ 95% of rows. x must vary, and x must be of the same magnitude as hi: any rating lies below any price. |
| composite | the column's format carries a second attribute: a currency inside the price, a unit inside the value, a range in one cell |

At concept level each relation is counted against the tables that have all of its
concepts.

| Relation | Tables / possible | Meaning |
|---|---|---|
| ratingvalue between worstrating and bestrating | 12 / 14 | the rating scale is consistent; the other 2 break it |
| sku copied in a second column | 22 / 56 | `sku` and `offers.sku` both published |
| name copied (`url.name`, `offers.name`) | 18 / 97 | |
| name contains brand | 10 / 56 | brand merged into the product name |
| description contains name | 9 / 82 | |
| description contains brand | 9 / 51 | |
| mpn contains sku | 3 / 11 | |
| image.height = image.width | 3 / 3 | square images (the ground truth audit knows this case) |
| composite: currency in price | 2 | `woot.com` (`$116.45`), `odoo.com` list price |
| composite: unit in value | 1 | `kozaleathers.com` `weight.value` = `1.2 kg` |

- **No concatenation was found** (`title = brand + " " + model` would be one). The
  schema.org vocabulary has a single `name`, so there is nothing to split it
  into. Vorname + Nachname needs the class Person, which is not in the corpus.
- **The n:m correspondence of step 1** (`price` ↔ `lowprice` + `highprice`, ground
  truth `complex.csv`) is an alternative, not a merge. The co-occurrence rules show
  that shops choose either a single price or a range block.

## 6. Units and dependencies between neighbouring columns

WDC Product has almost no unit columns (one `weight.value`, one `floorsize`). The
units are inside the texts: `500 ml`, `12 oz`, `15"`.

**Method** (`unit_columns.csv`, `unit_systems.csv`). Quantities (number + unit)
are extracted from all values of a table, using a dictionary of 46 unit spellings
with dimension and system. These are left out:

- the ambiguous `m`, `in`, `l`, `w`, `v` and `%`;
- `4G`/`5G` (networks, not grams).

A table is *metric* or *imperial* when ≥ 80% of its mass, length and volume
quantities agree, and *mixed* otherwise. A system is assigned only with at least 5
quantities.

59 shops have a system: 29 metric, 7 imperial, 22 mixed.

| Unit system | USD | other currency | no currency |
|---|---|---|---|
| imperial | 6 | 1 | 0 |
| metric | 7 | 21 | 1 |
| mixed | 17 | 2 | 3 |

**The unit system depends on the neighbouring column `pricecurrency`.** Shops that
price in USD use imperial or mixed units; the others are metric (Fisher test,
imperial vs metric × USD vs other: p = 0.006). This is the slide's
"Abhängigkeiten der Maßeinheiten benachbarter Spalten". Many of the mixed USD shops are
marketplaces (amazonaws, chairish, mercari) whose sellers use both systems.

**Scale of a numeric column vs a categorical neighbour** (`scale_dependencies.csv`).
For every numeric concept and every categorical concept in the same tables, the
log10 of the column medians is grouped by the neighbour's value. η² measures the
variance explained and Kruskal–Wallis tests significance. One pair qualifies
(η² ≥ 0.15, p < 0.05):

- price ~ pricecurrency (66 tables, η² = 0.21, p = 0.003). Median price: USD 29, EUR 33, RUB 821, JPY 3,539.
- η² is low because prices within one currency range from stickers to cars.

**Currency symbol vs currency code** (`currency_agreement.csv`): 3 shops write a
symbol into the price and a code into `pricecurrency`. They agree in all 48 rows.

## 7. Naming and order

### 7.1 Naming (`naming.csv`, `naming_columns.csv`)

The names are schema.org property paths, lowercased by WDC. Style rules (camelCase,
abbreviations, prefixes) **cannot be observed**. What can be observed is which
property a shop chooses for a concept:

| Concept | Shops | Names (columns) |
|---|---|---|
| brand | 56 | `brand.name` 46, `brand` 15, `manufacturer` 2, `producer` 1 |
| gtin | 16 | 9 names: `gtin13` 5, `sku` 4, `productid` 3, `gtin12` 3, `offers.gtin12` 3, `offers.gtin13` 3, `isbn` 2, `offers.gtin` 2, `offers.sku` 2 |
| sku | 56 | `sku` 55, `offers.sku` 12, `mpn` 8, `productid` 7, `url.sku` 4, `url.mpn` 2 |
| reviewcount | 35 | `aggregaterating.reviewcount` 31, `aggregaterating.ratingcount` 10 |
| pricevaliduntil | 40 | `offers.pricevaliduntil` 40, `offers.validthrough` 1, `offers.availabilityends` 1 |

For most concepts the property matches the concept in 92–100% of columns
(`naming.csv`, `share_property_is_concept`). The exceptions:

- identifiers: a GTIN is published as `sku`, `offers.sku` or `productid` in 9 of 27 columns (59% conventional), and a shop's own article number as `mpn`, `url.mpn` or `productid` in 17 of 88 (81%);
- `reviewcount` as `ratingcount` (76%);
- `seller`, which shops put into `brand` (17%).

Identifiers are the main naming problem of this corpus.

### 7.2 Order (`order.csv`)

**Method.** In the raw JSON records, the written order of sibling properties
(same parent object) is counted per site. A pair counts for the order most of the
site's records use. Across sites a binomial test checks whether one order is
preferred.

- **Top level: 363 pairs, not a single inversion** (`name`, `offers`,
  `description`, … in the same order for all 100 sites). WDC writes the top
  level itself, so this order carries no information. Our CSVs are sorted
  alphabetically, which adds nothing either.
- **Nested: all 29 pairs seen in ≥ 10 sites occur in both orders.** The order
  inside `offers` and `aggregaterating` is the shop's markup. 10 pairs have a
  significant preference (binomial p < 0.05, not corrected):

| Object | Order | Sites | p |
|---|---|---|---|
| offers | pricecurrency before itemcondition | 31 / 33 | 1e-7 |
| offers | availability before itemcondition | 31 / 34 | 8e-7 |
| offers | price before itemcondition | 30 / 33 | 1e-6 |
| offers | pricevaliduntil before itemcondition | 18 / 19 | 8e-5 |
| offers | availability before price | 46 / 69 | 0.008 |
| aggregaterating | bestrating before worstrating | 12 / 14 | 0.013 |
| offers | price ↔ pricecurrency | 44 vs 39 | 0.66 (no preference) |

`itemcondition` and `worstrating` come last: optional properties are appended
after the required ones.

## 8. Ground truth vs clusters of step 1

The same analyses run on the 59 clusters of step 1. Each cluster is mapped to the
majority ground-truth concept of its columns, and the co-occurrence rules are
compared:

| | Ground truth | Clusters | In both | Precision | Recall |
|---|---|---|---|---|---|
| implies | 44 | 31 | 20 | 64.5% | 45.5% |
| excludes | 2 | 0 | 0 | – | 0% |
| never | 4 | 0 | 0 | – | 0% |

Errors of step 1 change the rules of step 2. Two effects:

- **Wrong members** create false rules: the `image.width` cluster also holds a `lowprice` column of profi.ru and a production date, which gives "image.width ⇒ highprice".
- **Split concepts** weaken or lose rules: `pricevaliduntil` is split into a cluster of 34 shops and one of 10 that also holds `datemodified`. Rules of the small part become noise; rules of the large part have less support.

Format, encoding, unit and naming results change little. They are per column and
need only roughly correct groups.

## 9. Possible errors

**Data**
- 100 shops, 100 rows each, the first records of each file. In 34 shops these
  come from a few pages. Category counts, value ranges and unit systems describe
  the sample, not the shop.
- WDC filled the corpus: the top-level order and lowercased names come from the
  extraction, not from the shops. Order and naming rules are therefore limited to
  the nested order and the choice of property.
- The class Person is not in the corpus, so the slide's "Vorname + Nachname = Name"
  cannot occur.

**Input of step 2**
- Errors of the concept assignment pass straight through (section 8). The ground
  truth itself started from header names (`ground_truth/wdc_product/README.md`).
- Several columns of one table may share a concept (`sku`, `offers.sku`). Co-occurrence counts the concept once per table; merges report them as copies.

**Methods**
- *Co-occurrence:* 378 tests at 100 tables. The FDR correction keeps false rules
  at about 5% of the rules found, but weak rules are missed. "Never" is never
  significant here, and rules for concepts in fewer than 5 tables are not tested.
- *Formats:* rule-based and ordered; the first matching rule wins.
  - Ambiguous values: `1.234` is read as a decimal, not as 1,234.
  - Codes that look like money or ranges are excluded by ISO currency and order checks.
  - Slash dates with both parts ≤ 12 stay ambiguous.
  - The majority format hides a minority (`mixed` below 50%).
- *Encodings:* the canonical form joins spellings, not meanings. `In Stock` and
  `В наличии` stay different categories. The rank-based value mapping was wrong in
  all 10 cases (section 4.2).
- *Merges:*
  - Substring tests find coincidences in short values (a 3-letter brand inside many names).
  - `between` can hold by magnitude alone, which the tightness rule only partly prevents.
  - Copies of the same concept are expected and not merges.
- *Units:*
  - Extraction from free text is noisy: `5G`, `15"` as a quote, sizes in model names (`iPhone 15 Pro 128 GB` is data, not a unit of the product). Ambiguous units are skipped, so true metres and inches are missed.
  - A marketplace with both systems counts as mixed.
  - The currency dependency rests on 35 shops with a clear system.
- *Scale dependency:* table medians and η² ignore the spread inside a table. Currencies with one shop drop out of the test.
- *Order:* majority per site, no correction over the 29 tested pairs. Pairs at p ≈ 0.01 are not robust.

## 10. Files

| File | Content |
|---|---|
| `cooccurrence.csv` | rules with support, confidence, lift, p, q |
| `formats.csv` | concept × format: tables, example values |
| `encoding_styles.csv`, `encoding_vocabulary.csv`, `encoding_value_map.csv` | styles, canonical values with spellings, suggested mappings |
| `broken_text.csv` | HTML entities, replacement characters, mojibake per column |
| `merges.csv`, `merges_columns.csv` | relations per concept and per column |
| `unit_columns.csv`, `unit_systems.csv`, `unit_vs_currency.csv` | quantities per column, system per table, cross table |
| `scale_dependencies.csv`, `currency_agreement.csv` | numeric scale vs categorical neighbour, symbol vs code |
| `naming.csv`, `naming_columns.csv` | property names per concept |
| `order.csv` | sibling order per pair, top and nested |
| `summary.json` | counts; for clusters also the agreement with the ground truth |
