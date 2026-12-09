# Report: Schema matching of 100 web-shop product tables

Matching the 100 product tables in `vorbereitete_tabellen/` with Schematch,
following the Data Engineering practical (Einführung, WS 2026/27): search-space
reduction, pairwise matching, clustering and 1:n/n:m correspondences (step 1
of the "Vorgehensweise", slide 8).

Schematch itself only computes similarity matrices. Everything the slides list
as missing from it (slide 10: "Bisher keine Suchraumreduzierung und kein
Clustering") — blocking, clustering, the selection of 1:n/n:m correspondences
and the evaluation without ground truth — is done by the Python tools in
`tools/wdc_*.py` around it.

## 1. Summary

- **Data:** 100 web-shop tables from the WDC Schema.org Table Corpus 2023
  (class Product), 1,124 non-empty columns, 624,076 cross-table column pairs.
- **Ground truth (2026-11-24):** `ground_truth/wdc_product/` labels every
  column with a concept by the meaning of its values (82 concepts, 32,687
  corresponding pairs; see its README). Section 7 scores everything against
  it: matching by values reaches F1 59.8%, and two-pass type blocking keeps
  99.5% of the true pairs.
- **Without ground truth (sections 4–6).** As proposed on slide 13, all matchers were run on all
  pairs (4,950 shop pairs, about 30 seconds); the correspondences each matcher
  selects serve as the reference for evaluating the blockers.
- **Blockers:** eight blockers from the course ideas were compared. Two-pass
  type blocking removes 71.5% of all pairs and keeps 91–99% of the
  correspondences of four of the seven matchers (95.8% of the combined
  matcher). It suits KolmogorovSmirnov less (74%) and PMF and ValueShapeRole
  not at all (38–43%). Token-based blockers (inverted index, MinHash/LSH) are
  unsuitable here. Six more blockers from the literature (D3L, Starmie,
  LSH Ensemble/JOSIE, sorted neighbourhood, meta-blocking) were tested
  against the ground truth (section 4.3); none beats two-pass type blocking,
  and its combination with a top-3 cut per table is the best higher-RR option
  (75.6% RR, 97.9% of the true pairs).
- **Clustering:** the pairwise correspondences of the combined matcher, with
  two-pass type blocking as prefilter, form 59 clusters, i.e. attributes of a
  shared Product schema.
- **1:n and n:m:** selection MaxDelta + Both (as in COMA) keeps near-best
  partners and yields 1,098 1:n, 1,029 n:1 and 383 n:m correspondences
  (δ = 0.05). The most frequent pattern is the expected price range:
  `offers.price` ↔ `offers.lowprice` + `offers.highprice`.

## 2. Data and cleaning

One table per web shop, 100 products each, values in many languages and
currencies. Column headers are flattened schema.org property paths
(`offers.price`, `brand.name`).

### 2.1 From the raw corpus to CSV

`vorbereitete_tabellen/` is derived from the raw corpus (WDC Schema.org Table
Corpus 2023, Product, top 100 sites; one `Product_<site>_October2023.json.gz`
per shop, JSON Lines, 790 MB) by `tools/wdc_expand.py`, which reproduces it
byte for byte. Each JSON record becomes one row; nested values are flattened
into column names:

| JSON | Column |
|---|---|
| `{"offers": {"price": 5}}` | `offers.price` |
| `{"image": ["a.jpg", "b.jpg"]}` | `image[]` |
| `{"offers": [{"price": 5}]}` | `offers[].price` |

`row_id` and `page_url` are dropped. Each table keeps the **first 100
records** of its file but lists every column that occurs anywhere in the
file, which is why many columns are empty.

The first 100 records are not a fair sample: in 34 of the 100 shops several of
them share a page URL (kozaleathers.com: all 100 from 3 of its 654 pages;
farfetch.com: all 100 from 9 pages). `tools/wdc_expand.py expand --sample random`
draws a uniform, seeded sample instead; the results below use the first
records.

### 2.2 Cleaning (`tools/wdc_prepare.py clean`)

The input files are never changed; cleaned copies go to
`datasets-local/wdc/clean/`. Every column passes through four rules, in this
order:

1. **Lists keep their first value.** A cell such as `["31.70", "31.16"]` is
   parsed as JSON and replaced by its first non-empty element (`31.70`). This
   keeps one value per cell, so the rows of a table stay aligned.
2. **Null words become empty.** `undefined`, `null`, `none`, `nan`, `n/a`,
   `na`, `-` and `[]` (any case) become the empty string.
3. **Numbers are normalized, but only in numeric columns.** A column counts as
   numeric when at least 80% of its non-empty values parse as numbers. Only
   then are currency symbols and separators removed and exponents expanded:
   `$116.45` → `116.45`, `1,299.00` → `1299.00`, `12,5` → `12.5`,
   `2.4E1` → `24`. The 80% threshold protects identifier columns: a code like
   `12E3` in an SKU column is never rewritten to `12000`.
4. **Columns split by JSON shape are joined.** Some shops publish a price
   sometimes as an object and sometimes as a list, so flattening produces
   both `offers.price` and `offers[].price`. Columns whose names are equal
   once `[]` and case are ignored are joined into one — but only when no row
   fills more than one of them, so no value is lost or overwritten.

| | Raw | After cleaning |
|---|---|---|
| Tables | 100 | 100 |
| Columns | 1,448 | 1,243 |
| Empty columns | 234 | 119 |
| Non-empty columns | 1,214 | 1,124 |
| Cross-table pairs of non-empty columns | – | 624,076 |

| Cleaning rule | Cells / columns |
|---|---|
| JSON list cells (`["31.70", "31.16"]`) keep their first element | 3,341 cells |
| `undefined`, `null`, `n/a`, … become empty | 233 cells |
| Numbers normalized (`2.4E1` → 24, `$116.45` → 116.45) in mostly numeric columns | 1,489 cells |
| Columns split by JSON shape (`offers.price` / `offers[].price`) joined when they never overlap | 205 columns |

Empty columns are left out: there is nothing to match from. The 624,076
pairs are all pairs of non-empty columns from two different shops; pairs
within one shop are never compared.

## 3. Pipeline

```
raw JSON ──wdc_expand──► 100 CSV ──wdc_prepare──► cleaned tables (1,124 columns)
                                                        │
                                    wdc_scenarios: 4,950 shop pairs → Schematch (Java)
                                                        │
                                  7 similarity matrices per shop pair
                                                        │
                       wdc_matches: normalize, average, mutual top-1
                         ├──► wdc_candidates  blocker evaluation (PC / RR)
                         ├──► wdc_schema      clustering (shared schema)
                         ├──► wdc_complex     1:n / n:m correspondences
                         └──► wdc_evaluate    precision / recall against the ground truth
```

| Step | Tool |
|---|---|
| Raw JSON → CSV (`vorbereitete_tabellen/`) | `tools/wdc_expand.py` |
| Ground truth (concept per column) | `tools/wdc_gt.py` |
| Cleaning | `tools/wdc_prepare.py` |
| Scenarios, Schematch configuration and run | `tools/wdc_scenarios.py` |
| Blockers and their evaluation | `tools/wdc_candidates.py` |
| Reading matcher outputs, mutual top-1 | `tools/wdc_matches.py` |
| Clustering | `tools/wdc_schema.py` |
| 1:n and n:m correspondences | `tools/wdc_complex.py` |
| Evaluation against the ground truth | `tools/wdc_evaluate.py` |
| Step 2: patterns between corresponding columns | `tools/wdc_patterns.py` ([report](wdc-step2-patterns-report.md)) |

### 3.1 Running Schematch on all shop pairs

Schematch matches one *source* table against one *target* table. So
`wdc_scenarios.py build` writes one Schematch scenario per pair of shops:
C(100, 2) = **4,950 scenarios**, each with `source/<shop A>.csv` and
`target/<shop B>.csv` (empty columns removed). `config` writes a Schematch
configuration that runs only the first-line matchers, saves their outputs and
switches evaluation off (Schematch has no ground truth for these data). `run`
starts `de.uni_marburg.schematch.Main` with that configuration; the active
configuration in `src/main/resources` is not touched.

The output of every matcher for every shop pair is a **similarity matrix**:
one row per column of shop A, one column per column of shop B, each cell a
score (higher = more similar). The whole run takes about 30 seconds.

### 3.2 The seven matchers

Fast Schematch first-line matchers only: no Python server, no trained model.
One matcher looks at the column names (label-based, slide 7 "schema based"),
six look at the values (instance-based).

| Matcher | Looks at | How the score is computed |
|---|---|---|
| `LevenshteinMatcher` | column name | `1 − edit distance / length of the longer name`. `offers.price` vs. `offers.lowprice`: distance 3, longer name 15 characters → 0.8. |
| `CharDistributionMatcher` | characters of the values | Character features of Sherlock (Hulsebos et al. 2019): for each of the 95 printable ASCII characters plus one "other" bucket, the share of cells containing it and its mean count per cell (194 numbers per column). Score = cosine of the two vectors. Prices (digits, `.`) look like prices, URLs (`/`, `:`, `h`, `t`) like URLs. |
| `PatternProfileMatcher` | format of the values | Each value becomes its shape: upper-case letter → `A`, lower-case → `a`, digit → `9`, other characters kept, repeats collapsed (`2024-01-31` → `9-9-9`, `ABC-123` → `A-9`). Score = 1 − Jensen–Shannon divergence of the two shape distributions. |
| `JensenShannonValueMatcher` | the values themselves | Score = 1 − Jensen–Shannon divergence of the value frequencies. High only when both columns contain the *same* values (`EUR`, `https://schema.org/InStock`). Precise, but finds few pairs, because most attributes share no values across shops. |
| `KolmogorovSmirnovMatcher` | value distribution | Score = 1 − two-sample Kolmogorov–Smirnov statistic (largest gap between the two empirical distribution functions). If at least 90% of both columns are numbers it compares the numbers, otherwise the **lengths** of the values. |
| `PMFMatcher` | value frequencies, without the values | The frequencies of the distinct values are sorted in descending order; the values themselves are thrown away. Score = `1 − ‖p − q‖₂ / √2`. Two columns whose 100 values are all different (name, description, SKU, URL) have the same profile `[0.01, 0.01, …]` and score 1, so PMF cannot tell most columns apart. |
| `ValueShapeRoleMatcher` | the column's role in its own table | Compares each column with the other columns *of its own table* by CharDistribution and keeps three numbers: maximum, mean and share ≥ 0.5 of those similarities. Score = 1 − mean absolute difference of the three numbers. Three numbers carry little information. |

### 3.3 Combined matcher and correspondences

The matchers' scores live on different scales, so for each shop pair every
matrix is **min-max normalized**: `(score − min) / (max − min)` over the whole
matrix, so its smallest cell becomes 0 and its largest 1. The **combined
matcher** is the cell-wise mean of the seven normalized matrices
(`wdc_matches.py`).

A matrix is turned into correspondences by **mutual top-1**: cell (i, j) is a
correspondence when column j is the best partner of column i (maximum of row
i), column i is the best partner of column j (maximum of column j), and the
score is positive. Ties are kept. Example: shop A's `price` and shop B's
`offers.price` correspond when no other column of B is closer to `price` and
no other column of A is closer to `offers.price`.

Mutual top-1 gives every column at most one partner per shop pair, so it
yields 1:1 correspondences only. It uses **no threshold**: a column that has
no true counterpart in the other shop still gets a partner when the two
happen to be each other's best choice.

| Matcher | Correspondences |
|---|---|
| CharDistribution | 24,180 |
| JensenShannonValue | 7,928 |
| KolmogorovSmirnov | 27,224 |
| Levenshtein | 30,240 |
| PMF | 47,083 |
| PatternProfile | 39,712 |
| ValueShapeRole | 19,798 |
| Combined (mean) | 28,818 |

## 4. Search-space reduction

**Why.** Comparing every column with every column grows quadratically. For
these 1,124 columns the 624,076 pairs are cheap, but the other corpora of
slide 9 have up to millions of columns. A blocker is a cheap prefilter: it
removes pairs that are unlikely to match, and only the remaining
*candidates* go to the (expensive) matchers.

**Evaluation (slide 13).** Each matcher's correspondences on *all* pairs serve
as its reference (the ground truth of section 7 is the second, decisive
reference; `blocker_evaluation.csv` has both):

- **PC** (pair completeness) = correspondences of the matcher kept by the
  blocker / all correspondences of the matcher;
- **RR** (reduction ratio) = 1 − candidates / all 624,076 pairs.

A blocker suits a matcher when PC is close to 100% and RR is high. Blockers
look only at values, never at column names (`wdc_candidates.py`).

| Blocker | RR | CharDist | JS | KS | Leven. | PMF | Pattern | VShape | **Mean** |
|---|---|---|---|---|---|---|---|---|---|
| Type, one pass | 75.4% | 86.7% | 98.9% | 71.5% | 88.5% | 33.9% | 96.5% | 40.3% | 92.5% |
| **Type, two passes** | **71.5%** | 91.1% | 99.4% | 74.0% | 92.6% | 38.0% | 98.6% | 43.4% | **95.8%** |
| Type, three passes | 67.0% | 91.3% | 99.4% | 79.2% | 93.0% | 48.7% | 98.7% | 48.1% | 96.0% |
| Three passes + top-3 per table | 74.6% | 90.8% | 98.1% | 76.1% | 90.3% | 40.2% | 93.8% | 41.8% | 95.1% |
| Three passes + top-1 per table | 88.0% | 82.1% | 89.7% | 64.0% | 75.1% | 25.8% | 69.8% | 27.0% | 84.1% |
| Three passes + size filter | 75.7% | 84.3% | 87.0% | 71.3% | 82.8% | 48.4% | 70.8% | 39.9% | 90.1% |
| Inverted index on value tokens | 81.1% | 61.7% | 77.5% | 54.6% | 61.0% | 32.4% | 32.0% | 29.6% | 64.4% |
| MinHash + LSH (16 bands × 4 rows) | 99.1% | 15.0% | 34.5% | 8.8% | 11.7% | 3.2% | 8.7% | 4.3% | 12.7% |

### 4.1 The blockers

**Type blocking.** Every value gets a type; the column gets the type most of
its values have (majority vote over its first 100 values, i.e. all of them
here). The rules are tried in this order and the first that fits wins:

| Type | Rule | Example |
|---|---|---|
| enum | contains `schema.org/`, or is a schema.org availability/condition word | `https://schema.org/InStock`, `in_stock` |
| url | starts with `http:`, `https:` or `//` | `https://shop.com/p/1` |
| date | `yyyy-mm-dd`, `dd.mm.yyyy` or `Oct 21, 2023` (also with `/`, `.`, `-`) | `2023-10-04` |
| currency | a three-letter ISO 4217 code | `EUR`, `USD` |
| number | plain number | `116.45` |
| code | 3–80 characters without spaces that contain a digit (or look like `abc-Def`) | `AB-12345`, `SKU_9` |
| text | everything else | `Leather jacket, black` |

Columns are put into buckets by type, and only columns in the same bucket
(and from different shops) become candidates. The passes widen this:

- **Pass 1:** same type only.
- **Pass 2:** additionally, number and code share a bucket. An SKU is
  `12345` in one shop and `AB-12345` in another.
- **Pass 3:** additionally, code and text share a bucket (identifiers with
  spaces fall to text).

The candidates of "two passes" are the union of the pairs of passes 1 and 2;
"three passes" adds pass 3.

**Top-k per table** (on top of three passes). Every column is described by
nine value features: log of the mean value length, log of its standard
deviation, the shares of digits, letters, spaces, punctuation and upper-case
letters, the share of distinct values, and log of the mean number of words.
Each feature is standardized (z-score over all columns). Of its candidate
pairs, each column keeps only the k closest columns (Euclidean distance) per
other table; a pair stays when either side keeps it.

**Size filter** (on top of three passes). A pair is dropped when one column
has more than ten times as many distinct values as the other.

**Inverted index on value tokens.** The values are split into lower-case word
tokens (`\w+`). Tokens that occur in more than 10% of all columns are ignored
as too common (like stop words). Two columns are candidates when they share
at least one remaining token.

**MinHash + LSH.** Each column's token set gets a MinHash signature of 64
hash values; the signature is cut into 16 bands of 4 values. Two columns are
candidates when at least one band is identical. This catches pairs whose
token sets have a Jaccard similarity of roughly 0.5 or more
((1/16)^(1/4) ≈ 0.5).

### 4.2 Findings

1. **Two-pass type blocking is the best compromise** for the combined matcher:
   95.8% of its correspondences at 71.5% reduction. A third pass adds 0.2 PC
   for 4.5 points of RR.
2. **Which blocker suits which matcher** (the question of slide 13): type
   blocking suits JensenShannon, PatternProfile, CharDistribution and
   Levenshtein (91–99%). It does not suit PMF and ValueShapeRole: most of
   their correspondences pair columns of different types (e.g. a number with
   a text). Section 7 shows that these were mostly wrong correspondences,
   which the blocker rightly removes.
3. **Top-1 and the size filter** buy RR with PC roughly one to one; top-1
   reaches 88% RR but loses 16% of the combined matcher's correspondences.
4. **Token-based blockers fail.** Different shops sell different products in
   different languages, so columns with the same meaning share almost no
   values. Inverted index and MinHash/LSH therefore lose most correspondences.

### 4.3 Blockers from the literature

PC against the matchers' own decisions cannot show whether a blocker drops
*correct* pairs, so the blockers below are scored against the ground truth
(section 7): **PC (GT)** = true pairs kept / all 32,687 true pairs. All of them
look at values only; parameters were chosen by a small sweep on these data.

| Blocker | Source idea | RR | PC (GT) |
|---|---|---|---|
| Type, two passes (reference) | section 4.1 | 71.5% | **99.5%** |
| **Two passes + top-3 per table** | section 4.1, on the two-pass set | **75.6%** | **97.9%** |
| kNN on value features, top-3 per table | embedding/HNSW candidate retrieval (Starmie, ColRel) | 62.3% | 94.9% |
| Sorted neighbourhood, window 250 | Hernández & Stolfo; key = type, main shape, length | 60.6% | 88.6% |
| SimHash on value features (6 bits × 10 tables) | random-hyperplane LSH of Starmie, D3L | 76.7% | 86.6% |
| Meta-blocking (type + shape + length blocks, WNP) | Papadakis et al., Blast | 85.0% | 73.4% |
| Shape MinHash + LSH (32 bands × 1 row) | D3L format (regex) index | 85.8% | 61.5% |
| Token containment ≥ 0.5 | LSH Ensemble, JOSIE (joinability) | 97.4% | 19.0% |

*Shape* of a value: runs of upper-case letters, lower-case letters, digits and
spaces become `A`, `a`, `9` and `_` (`RM-SUZH-009` → `A-A-9`). kNN and SimHash
use the nine standardized value features of section 4.1 in place of language
model embeddings (no embedding model is installed).

Findings:

1. **Nothing beats two-pass type blocking on PC.** Every alternative that
   reaches a higher RR pays with far more true pairs than the type rules do.
2. **Feature kNN and SimHash are the next best** (87–95%), but without the
   type rule they mix up columns that look alike yet differ in type, so they
   need a lower RR for the same PC. As a filter on top of two-pass type
   blocking, the top-3 cut is best: +4.1 points RR for −1.6 points PC. SimHash
   (6 bits × 20 tables) on top of type blocking (81% RR, 91% PC) and the other combinations lose more.
3. **Shape LSH and meta-blocking are too strict.** The same concept has many
   formats across shops (prices `9.9` vs `9`, SKUs `9` vs `A-A-9`), so blocks on
   shapes split true pairs; meta-blocking prunes exactly the pairs that share
   only the coarse type block.
4. **Containment (joinability) is the wrong criterion here.** LSH Ensemble and
   JOSIE look for columns that share values, i.e. joinable tables. Shops sell
   different products, so columns with the same meaning rarely share values.

### 4.4 Run time

`blocker_evaluation.csv` also has time columns (seconds, Apple Silicon, one
thread):

- **blocker time:** measured wall time of the blocker (`time.perf_counter`).
  Blockers built on another one include its time. The column profiles that all
  blockers share (types, tokens, shapes, features) take another 1.7 s once.
- **matcher time:** Schematch logs the time of every matcher on every shop
  pair (`MatchingStep`, `System.nanoTime`). The matchers always compute the
  full matrix, so the time *with* a blocker is estimated. Per matcher, a
  non-negative least-squares fit over the 4,950 shop pairs splits the time into
  a per-column part (profiling each column, still needed after blocking) and a
  per-column-pair part, which shrinks with the share of pairs kept:
  `time = fixed + pairs × (1 − RR)`. The row "No blocker" holds the measured times.

| Matcher | Measured, all pairs | Per column (fixed) | Per pair | R² of the fit |
|---|---|---|---|---|
| JensenShannonValue | 4.19 s | 2.33 s | 1.86 s | 0.66 |
| PatternProfile | 3.06 s | 2.46 s | 0.60 s | 0.52 |
| ValueShapeRole | 2.76 s | 2.76 s | 0.00 s | 0.57 |
| PMF | 2.47 s | 0.59 s | 1.88 s | 0.82 |
| CharDistribution | 1.38 s | 1.29 s | 0.09 s | 0.33 |
| KolmogorovSmirnov | 1.13 s | 1.06 s | 0.07 s | 0.33 |
| Levenshtein | 0.30 s | 0.02 s | 0.28 s | 0.33 |
| **All seven** | **15.3 s** | **10.5 s** | **4.8 s** | |

| Blocker | Blocker | Matchers (est.) | Total |
|---|---|---|---|
| No blocker | – | 15.3 s | 15.3 s |
| **Type, two passes** | 0.07 s | 11.9 s | **11.9 s** |
| Two passes + top-3 per table | 0.67 s | 11.7 s | 12.3 s |
| kNN on value features, top-3 | 1.53 s | 12.3 s | 13.8 s |
| MinHash + LSH on value tokens | 9.70 s | 10.5 s | 20.2 s |

Findings:

1. **On this corpus blocking saves at most about a quarter of the time.** Two
   thirds of the matching time is spent per column (building value profiles),
   which a blocker cannot remove. Only PMF, JensenShannon and Levenshtein
   spend most of their time per pair.
2. **Type blocking is also the cheapest blocker** (0.07 s). The extra top-3 cut
   costs more (nearest-neighbour search in Python) than it saves in the matchers.
3. **MinHash makes the run slower** than no blocking: 64 MD5 hashes per token
   in pure Python cost more than the matching they avoid.
4. The saving grows with the corpus: the per-pair part grows with the square
   of the number of columns, the fixed part only linearly.

The per-shop-pair times are a few tenths of a millisecond, so the fits are noisy
(R² 0.33–0.82); the split into fixed and per-pair time is an estimate.

## 5. Clustering

Pairwise correspondences say "column a of shop A matches column b of shop
B". The goal of clustering is the step from pairs to a **shared schema**:
groups of columns that mean the same thing in all shops, just as duplicate
pairs become entity clusters in entity matching (slide 8).

**Input.** The combined matcher with two-pass type blocking as prefilter:
cells of pairs the blocker removes are set to 0, then mutual top-1 is taken
per shop pair. This gives 28,688 correspondences (edges) over the 4,950 shop
pairs, each with its score.

**Algorithm** (`wdc_schema.py`). Every column starts as its own cluster. The
edges are sorted by score, strongest first, and each edge joins the clusters
of its two columns (union-find, like Kruskal's algorithm). One rule:
**one column per shop and cluster** — a join is refused when the two clusters
already contain columns of the same shop.

The rule matters. Without it, chains such as `name` — `brand.name` —
`brand` — `manufacturer.name` would merge most columns into a few huge
clusters; with it, every cluster can be read as one attribute that each shop
has at most once. Because edges are processed strongest first, a column ends
up in the cluster of its most confident partners.

Result: **59 clusters** (33 with at least five shops, 16 single columns),
written to `results/<run>/global_schema.csv`. Largest clusters:

| Shops | Column names in the cluster |
|---|---|
| 97 | name (94), review.name, brand.name, image.name |
| 91 | description (89), review.description, offers.url |
| 84 | offers.pricecurrency (83), pricecurrency |
| 80 | offers.price (74), aggregaterating.ratingvalue, offers.lowprice, … |
| 70 | offers.availability (70) |
| 64 | sku (59), offers.price (2), … |
| 61 | brand.name (38), brand (14), manufacturer.name, … |
| 42 | aggregaterating.reviewcount (27), aggregaterating.ratingcount (4), … |
| 34 | offers.pricevaliduntil (33), offers.validfrom |
| 33 | brand.name (14), brand (6), inlanguage, offers.category, … |
| 32 | mpn (18), gtin13 (4), offers.gtin12 (3), gtin12 (3), … |
| 29 | aggregaterating.ratingvalue (27), … |

Clusters of fixed formats (currency, availability, validity date) are clean.
Brand is split over two clusters, and the product identifiers (sku, mpn, gtin)
mix, because by their values alone they are hard to tell apart: `AB12345`
may be an SKU or a manufacturer part number.

## 6. 1:n and n:m correspondences

Mutual top-1 gives every column at most one partner, so it yields only 1:1
correspondences. Slide 6 also asks for 1:n, n:1 and n:m (e.g. one `price`
column in one shop ↔ `lowprice` + `highprice` in another).

**Selection MaxDelta + Both** (as in COMA; Do & Rahm 2002, Massmann et al.
2011, `wdc_complex.py`). On the combined matrix with the type-blocker
prefilter, a cell (i, j) is kept when its score is within a relative distance
δ of the best score of its row **and** of its column:

```
score(i, j) ≥ (1 − δ) · max(row i)   and   score(i, j) ≥ (1 − δ) · max(column j)
```

δ = 0 is exactly mutual top-1. With δ > 0 a column can keep several
*near-best* partners instead of only the single best one.

**From kept cells to correspondences.** The kept cells of one shop pair form
a bipartite graph (columns of shop A on one side, of shop B on the other).
Each connected component is one correspondence, typed by its number of
columns on each side: one column on each side is 1:1, one on the left and
several on the right is 1:n, and so on.

Example: shop A has only `offers.price`; shop B has `offers.lowprice` and
`offers.highprice`. Both columns of B score almost equally well against
`offers.price`, so with δ = 0.05 both are kept, they form one component, and
the result is a 1:2 correspondence.

| δ | 1:1 | 1:n | n:1 | n:m | Columns in 1:n/n:1/n:m |
|---|---|---|---|---|---|
| 0 | 28,356 | 92 | 74 | 0 | 498 |
| 0.02 | 27,796 | 511 | 526 | 89 | 3,531 |
| **0.05** | **26,942** | **1,098** | **1,029** | **383** | **8,369** |
| 0.1 | 24,937 | 1,838 | 1,755 | 1,190 | 17,464 |
| 0.2 | 18,847 | 2,706 | 2,542 | 3,735 | 39,861 |

At δ = 0 the few complex correspondences are ties (columns with identical
values). From δ = 0.1 the n:m groups grow quickly and mix unrelated columns;
δ = 0.05 is used. Most frequent patterns at δ = 0.05 (number of shop pairs):

| Shop pairs | Pattern |
|---|---|
| 88 | `aggregaterating.reviewcount` ↔ `aggregaterating.ratingcount` + `aggregaterating.reviewcount` |
| 65 | `offers.price` ↔ `offers.lowprice` + `offers.highprice` |
| 46 | `offers.availability` ↔ `offers.availability` + `offers.itemcondition` |
| 38 | `offers.price` ↔ `offers.lowprice` + `offers.highprice` + `offers.price` |
| 25 | `description` ↔ `description` + `review.description` |
| 22 | `name` ↔ `name` + `brand.name` |
| 17 | `sku` ↔ `sku` + `productid` |
| 16 | `offers.offercount` ↔ `image.height` + `image.width` |

The price range (one price ↔ low and high price), the two review counters and
the product identifiers are meaningful 1:n correspondences. Others are
confusions of similar values: availability and condition are both schema.org
enumerations, and small integers (offer count, image size) look alike. All
correspondences are written to `results/<run>/complex_correspondences.csv`.

## 7. Evaluation against the ground truth

### 7.1 How the ground truth was built

`tools/wdc_gt.py build` gives every column a **concept** (82 in total). Two
columns of different shops correspond when they have the same concept.
Labels follow the meaning of the values, not the header. They are built in
layers, each later layer overriding the earlier ones:

1. **AI draft:** pre-labels per column, derived from the header paths only.
2. **Concept rules** (`concept_rules.csv`): group-level decisions that merge
   synonyms (e.g. `manufacturer.name` → `brand`, `offers.minprice` →
   `lowprice`).
3. **Identifier checks in code:** a column of an identifier concept (sku,
   mpn, gtin, isbn, productid) where at least 80% of the values are valid
   GTIN/EAN/UPC/ISBN codes by check digit becomes `gtin`, whatever its header
   says; an mpn or productid that equals the shop's SKU column in at least
   90% of the rows (and at least 5 rows) becomes `sku`.
4. **Overrides** (`overrides.csv`): decisions per column after looking at the
   values; `_exclude` removes a column from the evaluation.

`tools/wdc_gt.py audit` flags labels that the values contradict (for example
a column whose type differs from the other columns of its concept, a "brand"
that looks like "Last, First", or a "name" that is one word long), so they
could be checked by hand.

Several columns of one shop may share a concept when they carry the same
information (`name` and `url.name`), so the reference contains 1:n
correspondences.

### 7.2 Metrics

`tools/wdc_evaluate.py` scores the same run against the ground truth (1,110
evaluated columns, 32,687 corresponding pairs). Every method is treated as a
set of column pairs over all shop pairs:

- **Precision** = correct predicted pairs / predicted pairs;
- **Recall** = correct predicted pairs / reference pairs;
- **F1** = 2 · P · R / (P + R).

For the clustering, every pair of columns in one cluster counts as predicted.
A 1:1 selection (mutual top-1, clustering) can reach at most **78.9%
recall**, because the reference allows several columns of one shop per
concept and a 1:1 selection keeps only one of them. The bound is a maximum
bipartite matching of the reference pairs per shop pair.

| Method | Predicted | P | R | F1 |
|---|---|---|---|---|
| LevenshteinMatcher (names) | 29,464 | 84.2% | 75.9% | 79.8% |
| CharDistribution | 23,943 | 58.9% | 43.2% | 49.8% |
| KolmogorovSmirnov | 26,667 | 47.1% | 38.4% | 42.3% |
| PatternProfile | 39,549 | 31.2% | 37.7% | 34.2% |
| JensenShannonValue | 7,927 | 73.9% | 17.9% | 28.8% |
| PMF | 45,788 | 19.3% | 27.1% | 22.6% |
| ValueShapeRole | 19,372 | 19.8% | 11.7% | 14.7% |
| Mean of all matchers | 28,403 | 76.9% | 66.8% | 71.5% |
| Mean + type blocker | 28,213 | 78.0% | 67.4% | 72.3% |
| **Mean of value matchers + type blocker** | 27,361 | **65.6%** | **54.9%** | **59.8%** |
| Clustering (mean + type blocker) | 27,532 | 79.8% | 67.2% | 73.0% |
| MaxDelta 0.05 (1:n allowed) | 32,342 | 71.2% | 70.4% | 70.8% |

For the blockers, the recall column is the share of reference pairs that
survive the blocker:

| Blocker | RR | Recall of reference pairs |
|---|---|---|
| Type, one pass | 75.4% | 93.3% |
| **Type, two passes** | **71.5%** | **99.5%** |
| Type, three passes | 67.0% | 99.5% |
| Three passes + top-3 per table | 74.6% | 96.6% |
| Three passes + top-1 per table | 88.0% | 80.3% |
| Three passes + size filter | 75.7% | 89.9% |
| Inverted index on value tokens | 81.1% | 64.1% |
| MinHash + LSH | 99.1% | 11.0% |

The blockers from the literature are in section 4.3.

### 7.3 Findings

1. **The label matcher is favoured.** The reference started from header names,
   and schema.org headers are nearly identical across shops, so Levenshtein
   and every mean containing it look better than matching by values can be.
   The fair figure for matching by values is the mean of the six value
   matchers: F1 59.8%.
2. **Of the value matchers, CharDistribution is best** (F1 49.8%).
   JensenShannon is precise (73.9%) but finds few pairs. PMF and ValueShapeRole
   are mostly wrong: under 20% precision. For PMF the reason is that it
   ignores the values, so all columns with mostly distinct values look alike.
3. **Two-pass type blocking is confirmed by the reference.** It keeps 99.5% of
   the true pairs while removing 71.5% of all pairs, and it improves the mean's
   precision and recall. PMF and ValueShapeRole lost many correspondences to this
   blocker in section 4; those correspondences were mostly wrong.
4. **Clustering** raises precision slightly (79.8%) at the same recall: the
   one-column-per-shop rule refuses some wrong pairs.
   **MaxDelta** trades 7 points of precision for 3 points of recall.
5. **Per concept** (value matchers): fixed formats are found almost perfectly
   (currency 99.6% / 99.6%, availability 90%). Identifiers (sku, gtin, mpn),
   brand, category and price ranges are weak. Their values look alike across
   concepts, so value-based matching cannot tell them apart.

## 8. Limitations and open points

- The reference for PC is each matcher's own decisions, not the truth
  (section 7 adds the evaluation against a real reference): PC
  measures how much a blocker changes a matcher's result, not whether that
  result is correct.
- Mutual top-1 has no threshold. It always picks a partner when one has a
  positive score, so weak matchers produce many doubtful correspondences.
- Min-max normalization is done per shop pair, so the best cell of every
  matrix scores 1 even when the two shops have little in common. Scores of
  different shop pairs are therefore not directly comparable, which also
  affects the strongest-first order of the clustering.
- The ground truth started from AI labels of the header names; this favours
  the label matcher (section 7.3).
- Only the WDC Product corpus was used, not WikiDBs, SchemaPile or
  SportsTables.
- 1:n/n:m correspondences are only *candidates*: δ is chosen by inspection,
  not tuned, and the selection cannot tell a real 1:n (price range) from two
  similar-looking columns (availability, condition).
- Step 2 of the "Vorgehensweise" (dependencies between corresponding columns:
  co-occurrence, encodings, merges, units, naming rules, order) is in
  [wdc-step2-patterns-report.md](wdc-step2-patterns-report.md) (`tools/wdc_patterns.py`).
- Blocking and clustering are Python tools around Schematch, not part of the
  Java framework.
- Not tried from the course ideas: blockers on column names, on joinable
  attributes, on entropy, on embeddings of value sets; sorted neighbourhood
  and canopy clustering.

## 9. Reproduction

From the repository root, with JDK 21 (`export JAVA_HOME=$(/usr/libexec/java_home -v 21)`),
a built Schematch (`mvn -DskipTests compile dependency:build-classpath -Dmdep.outputFile=target/cp.txt`)
and `.venv` with `requirements.txt`:

The raw corpus goes to `datasets-local/wdc/raw/Product_top100/` (git-ignored);
it is only needed to rebuild or check `vorbereitete_tabellen/`:

```shell
python tools/wdc_expand.py check     # vorbereitete_tabellen/ matches the raw corpus
python tools/wdc_prepare.py clean
python tools/wdc_scenarios.py build
python tools/wdc_scenarios.py config
python tools/wdc_scenarios.py run --jvm-arg=-Xmx8g
.venv/bin/python tools/wdc_candidates.py evaluate results/<run>
.venv/bin/python tools/wdc_schema.py results/<run>
.venv/bin/python tools/wdc_complex.py results/<run>
.venv/bin/python tools/wdc_evaluate.py results/<run>
```

Outputs are written to `datasets-local/wdc/` and `results/` (both git-ignored).
