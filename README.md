# Observations of Collatz Sequences in Altered Form — v04

Technical workflow and reproducibility log, 15 December 2026.

## Step 1 — Preprocessing

`preprocessor_v0_4_0.py` provides `build()` and `load()` for generating and loading the predefined immutable lookup structure. It evaluates the 16-bit pval domain, deduplicates `(cf, exp)` tuples and `(k, n)` pairs, and uses compact fixed-width arrays for indexed access.

| Array | Type | Purpose |
|---|---|---|
| `P2T` | uint16 | pval to tuple ID |
| `CF32` | uint32 | 32-bit cf values |
| `CF64` | uint64 | Larger cf values, if required |
| `EXP` | uint8 | Tuple exponent |
| `P_OFFSET` | uint16 | Start offset for reverse tuple lookup |
| `P_VALUES` | uint16 | pvals grouped by tuple ID |
| `P2KN` | uint8 | pval to (k,n) ID |
| `K` | uint8 | Distinct pair k components |
| `N` | uint8 | Distinct pair n components |

Terminating tuples occupy the initial tuple IDs, allowing termination detection by integer comparison. Additional lookup structures provide terminating payloads `(pF, kF, nF)` and reverse mappings. The binary dataset and accompanying metadata support dataset identification through SHA-256. The loaded lookup structure is immutable, enabling cache-efficient access and reuse across independent processes while retaining exact integer arithmetic.

## Step 2 — Baseline computation and dataset generation

`preprocess_for_v04.py` contains the mathematical computation functions:

| Function | Purpose |
|---|---|
| `computeBaseline()` | Provides the tuples required for preprocessing, stopping at k. |
| `computeFull()` | Computes the full result instead of stopping at k. |
| `computeKasW()` | Computes the full result and additionally returns the pattern for K. |

Imports `preprocessor_v0_4_0.py` and uses `build()` with `computeBaseline()` to generate `dataset_v0_4_0.bin` from all possible 16-bit pvals.

```bash
python preprocess_for_v04.py
```

## Step 3 — Optimised post-processing

`postprocess_for_v04.py` imports `load()` from `preprocessor_v0_4_0`, loads `dataset_v0_4_0.bin`, and reads the master checkpoint in single-run mode. The main function, `process_optimization()`, uses grouped tuples representing partially processed data from the first $2^{16}$ numbers.

| Loop | Responsibility |
|---|---|
| Loop 1 | Iterate through assigned high-bit values (`xH0`). |
| Loop 2 | Process each distinct precomputed `(cf, exp)` tuple. |
| Loop 3 | Complete the computation using indexed lookups and iterative updates of `xHi` and `xLi`. |

Each tuple is processed once per outer iteration, and the result is applied to the associated pvals. Termination handling covers termination under $2^{16}$, termination across blocks involving `xHi` and `xLi`, and standard termination when `xHi = 0` and `xLi` terminates within the block.

Results are aggregated by `(P, K, N)`, retaining `minPi`, `maxPi` and occurrence count `cnt`. Each Loop 1 iteration uses an independent aggregation dictionary, serialises it into a binary batch buffer and discards the dictionary. After `BATCH_SIZE` iterations (64 in the latest production configuration), or at the end of the assigned range:

1. Write the binary batch to `results_v04/`, including its xH coverage, dataset identifier, payload size and SHA-256 checksum.
2. After successful binary persistence, update the checkpoint with the next unprocessed xH and write timestamp.
3. Clear the buffer and continue.

Atomic file replacement protects individual writes against interruption. The checkpoint and binary coverage must agree; an interruption between the two commits may require reconciliation. This design bounds memory use and supports resumed computation.

```bash
python postprocess_for_v04.py
```

## Step 4 — Shared binary compaction infrastructure

`compaction_core_v0_4_0.py` supplies common binary formats, file I/O, dataset and checksum validation, range validation, exact aggregation, manifest management, file locking and atomic persistence. It tracks active and superseded files to prevent duplicate aggregation and supports interruption recovery.

## Step 5 — Incremental binary compaction

`compactor_v0_4_0.py` uses the shared infrastructure to reduce active binary files through hierarchical aggregation. By default, 256 contiguous files are consolidated into one chunk. For each `(P, K, N)`, it retains the minimum of minima, maximum of maxima and sum of counts. Sorted consolidated records allow streaming merges at higher levels. Superseded source files are archived after the manifest commit; incomplete groups remain active for future compaction. Previously retired payloads are not reread during ordinary consolidation.

```bash
python compactor_v0_4_0.py --state state_v0_4.json
```

## Step 6 — Final result consolidation

`consolidator_v0_4_1.py` aggregates all active original batches and compacted chunks into human-readable JSON, excluding superseded files using the manifest. It validates dataset identity, integrity, coverage and checkpoint consistency, sorts numerically by P, K and N, and extracts HG from the minimum associated with the highest K and then highest N for each P. It reports violations of the expected equality between HG and the global minimum for that P.

| JSON section | Content |
|---|---|
| `metadata` | Coverage, dataset identifier, statistics and HG invariant validation |
| `hg_p_k_n` | HG values and corresponding P, K, N |
| `pkn_m_min_max_cnt` | Grouped minimum, maximum and count per triplet |

```bash
python consolidator_v0_4_1.py --input results_v04 --state state_v0_4.json --output consolidated_2p34.json
```

Use a milestone-specific output filename. Always use a compaction-aware consolidator and supply the master state explicitly: older versions omit compacted chunks.

## Step 7 — Parallel execution launcher

`launcher_v0_4_0.py` partitions the remaining master range into non-overlapping xH intervals, creates persistent plans and independent worker checkpoints, assigns CPU affinity, passes worker configuration through environment variables and maintains individual worker logs. Workers share `results_v04/`, using globally distinct batch boundaries. The master checkpoint advances only after completed coverage is validated.

Example on the i7-8700, assigning ten logical CPUs and leaving CPUs 0 and 1 unassigned to workers:

```bat
python launcher_v0_4_0.py --script postprocess_for_v04.py --workers 10 --cpus 2,3,4,5,6,7,8,9,10,11 --state state_v0_4.json --plan .launcher/run_2p34.json
```

Resume an incomplete plan with its original configuration and worker checkpoints. Do not delete a plan while workers are active or discard checkpoints without reconciling persisted batches. CPU assignments and worker count cannot be changed directly mid-plan in this version. Graceful pause/resume is a subsequent launcher revision. Verify physical-core topology before choosing affinity. Run compaction and final consolidation after workers finish.

## Step 8 — Binary Line Explorer

`binary_explorer_scroll.py` is an interactive Python tool for exploring
the geometric and arithmetic properties of line families generated by
binary weight classes.

Each integer $z \in \mathcal{W}_{k,n}$ generates a line

$$
y = f(n)x + \sum_{j=1}^{n} e^{j-1} \cdot 2^{i_j},
\qquad k=i_1>i_2>\cdots>i_n\geq0.
$$

The explorer identifies intersections with horizontal reference lines
$y=2^h$ for which $x\in\mathbb{Z}^+$.

### Features

- Configurable gradient function and exponential base.
- Filtering by MSB position and Hamming weight.
- Linear and logarithmic axes with interactive zoom and pan.
- Exact integer and rational arithmetic for intersection calculations.
- Tabulated results and CSV export.

Large weight classes are sampled deterministically to limit computational
cost. Sampled results are explicitly identified and are not exhaustive.

### Requirements

- Python 3.10+
- Tkinter
- Matplotlib

### Usage

    pip install matplotlib
    python binary_explorer_scroll.py

## Step 9 — Hailstone visualisation and prediction analysis

`hailstone-plot.py` reads `pkn_m_min_max_cnt` from the consolidated JSON and selects the last entry for each P (highest K, then highest N), extracting three aligned arrays:

```python
m_min = [(p, k, n, mn), ...]
m_max = [(p, k, n, mx), ...]
counts = [cnt, ...]
```

P is plotted on a linear horizontal axis and m on a base-2 logarithmic vertical axis.

| Value | Marker |
|---|---|
| Minimum | Circle |
| Maximum, if different from minimum | Cross |
| Intermediate, excluding endpoints | Diamond |
| Unmatched doubling prediction | Grey horizontal dash |
| Count greater than one | Grey vertical line |

Actual points are coloured by modulo 3: m0 red, m1 orange, m2 blue.

| Transition from P to literal P+1 | Connection |
|---|---|
| Next minimum equals `2*h0` | Green |
| Minimum source is m2 and `3*h1 == 2*h0-1` | Blue |
| Matching helper successor | Purple |
| Neither minimum prediction matches | Dashed grey line from `(P,h0)` to `(P+1,2*h0)`, with a grey dash at the prediction |

Predictions and connecting lines are limited to endpoints with P ≤ 650. Actual points remain visible beyond this boundary.

`getPairs(m_min, m_max, cnt, P)` returns originating values and predicted successors. It is not called for counts ≤ 1; for count 2 it returns endpoint predictions; for larger counts it searches intermediate values using `computeFull()` up to P = 320. Above P = 320 it returns endpoint predictions without expensive searches. The helper checks P alone; its equivalence to matching the selected `(P,K,N)` triplet remains a mathematical assumption to verify.

Persistent SQLite cache `helper_cache_v0_1.sqlite` keys results by P, minimum, maximum, count and revision. Unchanged entries are reused between sessions; change the cache revision when the helper algorithm changes. Intentionally truncated endpoint-only results are not exhaustive.

Interactive features include exact-integer hover annotations, mouse-wheel zoom centred on the pointer, log-correct vertical zoom, toolbar pan and R to reset. Zero values are retained in the data but not plotted on the logarithmic axis. Mathematical comparisons remain exact integers; floating point is restricted to rendering and navigation.

```bash
python hailstone-plot.py
```

## Repository setup and reproducibility

Commit source files, this README, dependency declarations and a clean checkpoint template. Do not reset or commit a live production checkpoint. Generated datasets can be rebuilt; milestone consolidated JSON outputs may be published separately as research artefacts.

The documentation uses `state_v0_4.json` consistently. Earlier notes also used `state_v04.json`; verify the actual local source configuration and use the matching name throughout before publication.

### Initial setup

```bash
python -m pip install -r requirements.txt
```

Copy the example checkpoint to the working checkpoint only in a fresh run directory. On Windows Command Prompt:

```bat
copy state_v0_4.example.json state_v0_4.json
```

On Linux/macOS:

```bash
cp state_v0_4.example.json state_v0_4.json
```

The supplied template starts at xH = 0 and ends at 15 inclusive, representing $2^{20}$ numbers. Then run Step 2 (dataset generation), Step 3 or Step 7 (computation), Step 5 (compaction), Step 6 (consolidation), and Step 9 (visualisation). Step 8 is an independent exploratory tool. Steps 1 and 4 provide shared infrastructure rather than separate mandatory execution stages.

### Scaling the computation

For a fresh zero-based target of $2^b$ numbers, set the inclusive upper xH to $2^{b-16}-1$. For an extension, retain the next unprocessed `current` and actual timestamp, and increase only the upper bound after validating prior coverage. Use a new launcher plan after the previous plan completes.

| Target | Inclusive upper xH | Completed checkpoint |
|---|---:|---:|
| $2^{32}$ | 65535 | 65536 |
| $2^{33}$ | 131071 | 131072 |
| $2^{34}$ | 262143 | 262144 |
| $2^{35}$ | 524287 | 524288 |
| $2^{36}$ | 1048575 | 1048576 |

### Development and execution milestones

The reported production runs reached $2^{32}$ on one worker, $2^{33}$ using four workers on the i7-11370H, and $2^{34}$ using ten workers on the i7-8700. Reported throughput was approximately 0.76M/s for the optimised single-worker configuration, 2.4M/s for four workers, and 2.7M/s during the ten-worker run. These are observational measurements, not controlled hardware benchmarks. The user confirmed successful compaction-aware consolidation at $2^{33}$; the $2^{34}$ computation was reported complete and subsequent plotting used its consolidated output. Exact reference-design equivalence is a separate validation task.

### Runtime data and version control

Use the accompanying `.gitignore` to exclude live checkpoints, launcher plans, binary outputs, compaction manifests and helper caches. Back these up independently when preserving computational progress. Git ignore rules do not untrack files already committed; review `git status` before publishing and remove any tracked runtime files from the index without deleting local data. Preserve dataset identity and all active chunks and manifests when migrating a computation.

### Documentation scope

This log records the agreed workflow and filenames supplied during development. Locally renamed scripts and their complete current interfaces have not been independently audited for this publication; confirm command-line options, state filename, imports and dependencies before releasing the repository. The source code and mathematical reference validation are separate from this documentation package.
