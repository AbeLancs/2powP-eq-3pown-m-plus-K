"""Build, convert and load the immutable v0.4 packed pval dataset."""

from array import array
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
from struct import Struct
from tempfile import NamedTemporaryFile
from types import MappingProxyType


VERSION = "0.4.1"
PVAL_COUNT = 1 << 16
EXP_BITS = 5
EXP_MASK = (1 << EXP_BITS) - 1
FINAL_OVERRIDE = 1 << 15
FORMAT_VERSION = b"PVAL041\0"
HEADER = Struct("<8s7I32s")


@dataclass(frozen=True, slots=True)
class Dataset:
    dataset_id: str
    T: int
    P2T: memoryview
    PAIRS: memoryview
    START: memoryview
    PVALS: memoryview
    FINAL: memoryview
    FINAL_OVERRIDES: MappingProxyType
    EID: memoryview
    EPAIRS: tuple

    def iter_tuples(self):
        for tid, word in enumerate(self.PAIRS):
            yield tid, (word >> EXP_BITS, word & EXP_MASK)

    def pair_by_tid(self, tid):
        word = self.PAIRS[tid]
        return word >> EXP_BITS, word & EXP_MASK

    def pvals_by_tid(self, tid):
        return self.PVALS[self.START[tid]:self.START[tid + 1]]

    def getFinals(self, pval):
        _check_pval(pval)
        tid = self.P2T[pval]
        if tid >= self.T:
            print(f"getFinals: pval {pval} does not terminate")
            return 0, 0, 0
        word = self.FINAL[tid]
        if word == FINAL_OVERRIDE:
            word = self.FINAL_OVERRIDES[pval]
        return word >> 8, (word >> 4) & 15, word & 15

    def getExceeded(self, pval):
        _check_pval(pval)
        return self.EPAIRS[self.EID[pval]]


def _check_pval(pval):
    if type(pval) is not int:
        raise TypeError("pval must be an integer")
    if not 0 <= pval < PVAL_COUNT:
        raise IndexError(f"pval {pval} is outside 0–65535")


def _uint(value, maximum, name):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"{name} must be an integer in 0–{maximum}")
    return value


def _packed_values(kind, values):
    values = array(kind, values)
    if os.sys.byteorder == "big":
        values.byteswap()
    return values.tobytes()


def build(data_file, helper, *, json_file=None):
    """Build packed data and a readable JSON companion from one helper pass."""
    data_file = Path(data_file)
    json_file = Path(json_file) if json_file is not None else data_file.with_suffix(".json")
    if data_file.resolve() == json_file.resolve():
        raise ValueError("Choose distinct binary and JSON paths")
    triples = []

    def rows():
        for pval in range(PVAL_COUNT):
            try:
                cf, exp, terminated, pF, kF, nF, exceeded, pE, kE, nE = helper(pval)
                _uint(cf, (1 << 26) - 1, "cf")
                _uint(exp, 16, "exp")
                if type(terminated) is not bool or type(exceeded) is not bool:
                    raise ValueError("terminated and exceeded must be bools")
                for name, value in zip(("pF", "kF", "nF", "pE", "kE", "nE"),
                                       (pF, kF, nF, pE, kE, nE)):
                    if type(value) is not int or value < 0:
                        raise ValueError(f"{name} must be a nonnegative integer")
                if terminated:
                    _uint(pF, 31, "pF")
                    _uint(kF, 15, "kF")
                    _uint(nF, 15, "nF")
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Invalid helper result for pval {pval}: {exc}") from exc
            triples.append((0, 0, 0) if pval == 0 else (pE, kE, nE))
            yield cf, exp, terminated, (pF, kF, nF), (kE, nE)

    _write(data_file, rows(), json_file=json_file, exceeded_triples=triples)


def convert_json(json_file, data_file):
    """Convert a v0.2 or v0.3 baseline JSON file without rerunning the helper."""
    with Path(json_file).open(encoding="utf-8") as stream:
        payload = json.load(stream)

    version = payload["version"]
    if version not in ("0.2.0", "0.3.0", VERSION):
        raise ValueError(f"Unsupported source version {version!r}")
    groups = payload["tuple_groups"]
    p2t = payload["P2T"]
    cutoff = payload["T"]
    finals = {record["pval"]: record["triple_pkn" if version == VERSION else "triple"] for record in payload["finals"]}
    exceeded = payload["exceeded_triples" if version == "0.2.0" else "exceeded_pairs"]
    pair_ids = payload.get("exceeded_pair_ids") if version == VERSION else None
    if pair_ids is not None:
        exceeded = [exceeded[_uint(i, len(exceeded) - 1, "exceeded pair ID")]
                    for i in pair_ids]
    if len(p2t) != PVAL_COUNT or len(exceeded) != PVAL_COUNT:
        raise ValueError("Expected an entry for every pval")

    def rows():
        for pval, tid in enumerate(p2t):
            group = groups[_uint(tid, len(groups) - 1, "tuple ID")]
            terminated = tid < cutoff
            if terminated != (pval in finals):
                raise ValueError(f"Missing or unexpected finals for pval {pval}")
            pair = exceeded[pval][1:] if version == "0.2.0" else exceeded[pval]
            yield group["cf"], group["exp"], terminated, finals.get(pval), pair

    _write(data_file, rows())


def _write(data_file, rows, *, json_file=None, exceeded_triples=None):
    final_triples = []
    groups = {}
    flags = {}
    finals = {}
    exceeded = []
    for pval, (cf, exp, terminated, final, pair) in enumerate(rows):
        cf = _uint(cf, (1 << 26) - 1, "cf")
        exp = _uint(exp, 16, "exp")
        if type(terminated) is not bool:
            raise ValueError("terminated must be a bool")
        key = cf, exp
        if flags.setdefault(key, terminated) != terminated:
            raise ValueError(f"Inconsistent termination status for {key}")
        groups.setdefault(key, []).append(pval)
        if terminated:
            pF, kF, nF = final
            if json_file is not None:
                final_triples.append((pval, final))
            finals[pval] = (
                (_uint(pF, 31, "pF") << 8)
                | (_uint(kF, 15, "kF") << 4)
                | _uint(nF, 15, "nF")
            )
        kE, nE = (0, 0) if pval == 0 else pair
        if any(type(value) is not int or value < 0 for value in (kE, nE)):
            raise ValueError("Exceeded fields must be nonnegative integers")
        exceeded.append((kE, nE))

    if len(exceeded) != PVAL_COUNT:
        raise ValueError("Expected exactly 65536 pvals")
    epairs = sorted(set(exceeded))
    if len(epairs) > 256:
        raise ValueError("Exceeded pairs do not fit in byte IDs")
    exceeded_ids = {pair: index for index, pair in enumerate(epairs)}
    eid = bytes(exceeded_ids[pair] for pair in exceeded)

    keys = sorted(groups, key=lambda key: (not flags[key], key))
    cutoff = sum(flags.values())
    p2t = [0] * PVAL_COUNT
    starts = []
    grouped = []
    final_words = []
    overrides = {}
    for tid, key in enumerate(keys):
        members = groups[key]
        starts.append(len(grouped))
        grouped.extend(members)
        for pval in members:
            p2t[pval] = tid
        if tid < cutoff:
            word = finals[members[0]]
            if any(finals[pval] != word for pval in members):
                overrides.update((pval, finals[pval]) for pval in members)
                word = FINAL_OVERRIDE
            final_words.append(word)

    metadata = json.dumps({
        "exceeded_pairs": [(hex(k), hex(n)) for k, n in epairs],
        "final_overrides": sorted(overrides.items()),
    }, separators=(",", ":")).encode("ascii")
    blocks = (
        _packed_values("H", p2t),
        _packed_values("I", ((cf << EXP_BITS) | exp for cf, exp in keys)),
        _packed_values("I", (*starts, PVAL_COUNT)),
        _packed_values("H", grouped),
        _packed_values("H", final_words),
        eid,
        metadata,
    )
    body = b"".join(blocks)
    counts = (len(p2t), len(keys), len(starts) + 1, len(grouped),
              len(final_words), len(exceeded), len(metadata))
    digest = sha256(body).digest()
    header = HEADER.pack(FORMAT_VERSION, *counts, digest)
    packed = header + body
    dataset_id = sha256(packed).hexdigest()
    _save(data_file, packed)
    if json_file is not None:
        _write_json(json_file, dataset_id, cutoff, keys, groups, p2t,
                    final_triples, exceeded_triples, epairs, eid)


def _save(data_file, data):
    path = Path(data_file)
    temp_path = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temp_path = Path(stream.name)
            stream.write(data)
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _write_json(path, dataset_id, cutoff, keys, groups, p2t, finals, triples, pairs, pair_ids):
    def compact(value):
        return json.dumps(value, separators=(",", ":"))

    def blocks(values, width):
        return ",\n".join(
            "    " + ", ".join(map(compact, values[i:i + width]))
            for i in range(0, len(values), width)
        )

    group_lines = []
    for tid, (cf, exp) in enumerate(keys):
        group_lines.append(
            f'    {{"tid": {tid}, "cf": {cf}, "exp": {exp},\n'
            f'      "pvals": {compact(groups[cf, exp])}}}'
        )
    final_lines = [
        f'    {{"pval": {pval}, "triple_pkn": {compact(triple)}}}'
        for pval, triple in finals
    ]
    distinct_triples = sorted(set(triples))
    triple_index = {triple: index for index, triple in enumerate(distinct_triples)}
    triple_ids = [triple_index[triple] for triple in triples]
    fields = [
        f'  "version": {compact(VERSION)}',
        f'  "dataset_id": {compact(dataset_id)}',
        f'  "T": {cutoff}',
        '  "tuple_groups": [\n' + ",\n".join(group_lines) + "\n  ]",
        '  "P2T": [\n' + blocks(p2t, 128) + "\n  ]",
        '  "finals": [\n' + ",\n".join(final_lines) + "\n  ]",
        '  "exceeded_triples": [\n' + blocks(distinct_triples, 16) + "\n  ]",
        '  "exceeded_triple_ids": [\n' + blocks(triple_ids, 128) + "\n  ]",
        '  "exceeded_pairs": [\n' + blocks(pairs, 16) + "\n  ]",
        '  "exceeded_pair_ids": [\n' + blocks(pair_ids, 128) + "\n  ]",
    ]
    _save(path, ("{\n" + ",\n".join(fields) + "\n}\n").encode("utf-8"))


def load(data_file):
    """Read and verify v0.4.1, then expose its packed buffers read-only."""
    raw = Path(data_file).read_bytes()
    if len(raw) < HEADER.size:
        raise ValueError("Truncated dataset")
    version, p2t_count, count, start_count, pval_count, cutoff, eid_count, metadata_size, digest = HEADER.unpack_from(raw)
    if version != FORMAT_VERSION:
        raise ValueError("Unsupported packed dataset version. Rebuild or convert the baseline JSON.")
    if (not 0 <= cutoff <= count <= PVAL_COUNT or count == 0
            or start_count != count + 1
            or p2t_count != pval_count or pval_count != eid_count or eid_count != PVAL_COUNT):
        raise ValueError("Invalid packed dataset counts")
    body = memoryview(raw)[HEADER.size:]
    expected = 2 * p2t_count + 4 * count + 4 * start_count + 2 * pval_count + 2 * cutoff + eid_count
    if len(body) != expected + metadata_size:
        raise ValueError("Invalid dataset length")
    if sha256(body).digest() != digest:
        raise ValueError("Dataset checksum mismatch")

    offset = 0

    def take(kind, size):
        nonlocal offset
        block = body[offset:offset + size]
        offset += size
        if kind != "B" and os.sys.byteorder == "big":
            native = array(kind)
            native.frombytes(block)
            native.byteswap()
            block = memoryview(native.tobytes())
        return block.cast(kind)

    p2t = take("H", 2 * PVAL_COUNT)
    pairs = take("I", 4 * count)
    starts = take("I", 4 * (count + 1))
    pvals = take("H", 2 * PVAL_COUNT)
    finals = take("H", 2 * cutoff)
    eid = take("B", PVAL_COUNT)
    metadata = json.loads(body[offset:].tobytes())

    epairs = tuple((int(k, 16), int(n, 16)) for k, n in metadata["exceeded_pairs"])
    overrides = MappingProxyType(dict(metadata["final_overrides"]))
    return Dataset(sha256(raw).hexdigest(), cutoff, p2t, pairs, starts, pvals,
                   finals, overrides, eid, epairs)
