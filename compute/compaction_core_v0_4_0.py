"""Shared binary formats, validation, and durable compaction manifest (v0.1.0)."""
import hashlib
import heapq
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager, ExitStack, closing
from dataclasses import dataclass
from pathlib import Path
from struct import Struct

BATCH_MAGIC = b'XHBV0401'
COMPACT_MAGIC = b'XHCV0401'
BATCH_HEADER = Struct('<8sQQQ32s32s')
ITER_HEADER = Struct('<QI')
RESULT_RECORD = Struct('<HHHQQQ')
COMPACT_RECORD = Struct('<HHHQQQQ')
MASK64 = (1 << 64) - 1
UPSERT = '''INSERT INTO totals VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT(p,k,n) DO UPDATE SET lo=min(totals.lo,excluded.lo),
hi=max(totals.hi,excluded.hi),cnt=add_counts(totals.cnt,excluded.cnt)'''


def fsync_dir(path):
    if os.name == 'posix':
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def workspace_lock(root):
    root = Path(root)
    if not root.is_dir():
        raise ValueError(f'Input directory does not exist: {root}')
    work = root / '.compaction'
    work.mkdir(exist_ok=True)
    with (work / 'lock').open('a+b') as f:
        if f.tell() == 0:
            f.write(b'\0'); f.flush()
        f.seek(0)
        if os.name == 'nt':
            import msvcrt
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ValueError('Another compactor/consolidator holds the workspace lock') from exc
            try:
                yield
            finally:
                f.seek(0); msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError('Another compactor/consolidator holds the workspace lock') from exc
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


@dataclass(frozen=True)
class Source:
    path: Path
    level: int
    header: tuple

    @property
    def first(self): return self.header[1]
    @property
    def last(self): return self.header[2]
    @property
    def dataset(self): return self.header[4]


def read_exact(f, size):
    raw = f.read(size)
    if len(raw) != size:
        raise ValueError(f'Truncated file: {f.name}')
    return raw


def read_header(path, level):
    with path.open('rb') as f:
        header = BATCH_HEADER.unpack(read_exact(f, BATCH_HEADER.size))
        magic, first, last, size, _, _ = header
        if magic != (COMPACT_MAGIC if level else BATCH_MAGIC):
            raise ValueError(f'Wrong magic: {path}')
        if first > last or (not level and size < (last-first+1)*ITER_HEADER.size):
            raise ValueError(f'Invalid batch boundaries: {path}')
        if level and size % COMPACT_RECORD.size:
            raise ValueError(f'Invalid compact record alignment: {path}')
        if os.fstat(f.fileno()).st_size != BATCH_HEADER.size + size:
            raise ValueError(f'Invalid payload size: {path}')
    return Source(path, level, header)


class Manifest:
    """SQLite transaction is the commit point; archives are moved afterwards."""
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.work = self.root / '.compaction'
        self.chunks = self.work / 'chunks'
        self.archive = self.work / 'archive'
        path = self.work / 'manifest.sqlite'
        if not path.exists() and any(p.is_file() for d in (self.chunks,self.archive) if d.exists() for p in d.rglob('*')):
            raise ValueError('Manifest missing but compacted/archive files exist; restore manifest before proceeding')
        self.chunks.mkdir(exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('''CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY, level INTEGER NOT NULL, header BLOB NOT NULL,
            active INTEGER NOT NULL, archived INTEGER NOT NULL DEFAULT 0)''')
        self.db.commit()
        fsync_dir(self.work)

    def close(self): self.db.close()
    def rel(self, path): return path.resolve().relative_to(self.root).as_posix()

    def discover(self):
        sources = []
        skipped = 0
        retired = 0
        for rel, level, raw in self.db.execute('SELECT path,level,header FROM files WHERE active=1'):
            src = read_header(self.root / rel, level)
            if BATCH_HEADER.pack(*src.header) != raw:
                raise ValueError(f'Active chunk differs from manifest: {src.path}')
            sources.append(src)
        for path in self.root.glob('*.bin'):
            with path.open('rb') as f:
                magic = f.read(8)
            if magic != BATCH_MAGIC:
                if magic == COMPACT_MAGIC:
                    raise ValueError(f'Untracked compact file in input root: {path}')
                skipped += 1
                continue
            src = read_header(path, 0)
            row = self.db.execute('SELECT header,active FROM files WHERE path=?', (self.rel(path),)).fetchone()
            if row:
                if row[0] != BATCH_HEADER.pack(*src.header) or row[1]:
                    raise ValueError(f'Reappearing batch conflicts with manifest: {path}')
                retired += 1
                continue
            sources.append(src)
        sources.sort(key=lambda s: (s.first,s.last))
        return sources, skipped, retired

    def commit(self, sources, output):
        # File has already been flushed, atomically published and validated.
        with self.db:
            self.db.execute('INSERT INTO files(path,level,header,active) VALUES (?,?,?,1)',
                            (self.rel(output.path),output.level,BATCH_HEADER.pack(*output.header)))
            for src in sources:
                rel = self.rel(src.path)
                raw = BATCH_HEADER.pack(*src.header)
                if src.level:
                    cur = self.db.execute('UPDATE files SET active=0,archived=0 WHERE path=? AND active=1 AND header=?',(rel,raw))
                    if cur.rowcount != 1:
                        raise ValueError(f'Source no longer active: {src.path}')
                else:
                    self.db.execute('INSERT INTO files(path,level,header,active) VALUES (?,?,?,0)',(rel,0,raw))

    def archive_pending(self):
        # Idempotent recovery if interrupted after manifest commit or after move.
        while True:
            rows = self.db.execute('SELECT path,level,header FROM files WHERE active=0 AND archived=0 LIMIT 256').fetchall()
            if not rows: break
            for rel, level, raw in rows:
                src = self.root / rel
                dest = self.archive / ('chunks' if level else 'raw') / src.name
                dest.parent.mkdir(parents=True,exist_ok=True)
                if src.exists():
                    if BATCH_HEADER.pack(*read_header(src,level).header) != raw:
                        raise ValueError(f'Retired source changed: {src}')
                    if dest.exists():
                        raise ValueError(f'Archive collision: {dest}')
                    os.replace(src,dest)
                    fsync_dir(dest.parent); fsync_dir(src.parent)
                elif not dest.exists():
                    raise ValueError(f'Retired source missing from live directory and archive: {src}')
                if BATCH_HEADER.pack(*read_header(dest,level).header) != raw:
                    raise ValueError(f'Archive header mismatch: {dest}')
                with self.db:
                    self.db.execute('UPDATE files SET archived=1 WHERE path=?',(rel,))


def coverage(sources, expected_dataset=None):
    if not sources: raise ValueError('No active v_04 files found')
    dataset = sources[0].dataset
    if expected_dataset is not None and dataset.hex() != expected_dataset.lower():
        raise ValueError('Unexpected dataset identifier')
    gaps = []
    previous = None
    for src in sources:
        if src.dataset != dataset: raise ValueError(f'Mixed dataset identifiers: {src.path}')
        if previous is not None:
            if src.first <= previous: raise ValueError(f'Overlapping active ranges: {src.path}')
            if src.first > previous+1: gaps.append([previous+1,src.first-1])
        previous = src.last
    return dataset.hex(),gaps


def checkpoint(path):
    state = json.loads(Path(path).read_text(encoding='utf-8'))['xH']
    lower,upper = state['range']; current = state['current']
    if not all(type(x) is int for x in (lower,upper,current)) or not 0 <= lower <= upper or not lower <= current <= upper+1:
        raise ValueError('Invalid checkpoint')
    return lower,upper,current


def records(src):
    """Yield six Python integers; validate payload checksum when exhausted."""
    remaining = src.header[3]
    digest = hashlib.sha256()
    with src.path.open('rb') as f:
        if BATCH_HEADER.unpack(read_exact(f,BATCH_HEADER.size)) != src.header:
            raise ValueError(f'Header changed: {src.path}')
        def take(size):
            nonlocal remaining
            if size > remaining: raise ValueError(f'Record exceeds payload: {src.path}')
            data = read_exact(f,size); remaining -= size; digest.update(data)
            return data
        if src.level:
            prev = None
            while remaining:
                p,k,n,lo,hi,low,high = COMPACT_RECORD.unpack(take(COMPACT_RECORD.size))
                key = (p,k,n); cnt = low | (high << 64)
                if (prev is not None and key <= prev) or lo > hi or not cnt:
                    raise ValueError(f'Invalid/unsorted compact record: {src.path}, {key}')
                prev = key
                yield p,k,n,lo,hi,cnt
        else:
            for expected in range(src.first,src.last+1):
                xh,count = ITER_HEADER.unpack(take(ITER_HEADER.size))
                if xh != expected or count*RESULT_RECORD.size > remaining:
                    raise ValueError(f'Invalid iteration header: {src.path}, xH={xh}')
                seen = set()
                for _ in range(count):
                    row = RESULT_RECORD.unpack(take(RESULT_RECORD.size)); key = row[:3]
                    if key in seen or row[3] > row[4] or not row[5]:
                        raise ValueError(f'Invalid/duplicate record: {src.path}, xH={xh}, key={key}')
                    seen.add(key)
                    yield row
        if remaining or f.read(1) or digest.digest() != src.header[5]:
            raise ValueError(f'Payload length/checksum mismatch: {src.path}')


@contextmanager
def totals_db():
    with tempfile.TemporaryDirectory(prefix='xh-totals-') as scratch:
        db = sqlite3.connect(Path(scratch)/'totals.sqlite')
        try:
            db.execute('PRAGMA cache_size=-8192')
            db.create_function('add_counts',2,lambda a,b:str(int(a)+int(b)))
            db.execute('CREATE TABLE totals (p INTEGER,k INTEGER,n INTEGER,lo TEXT,hi TEXT,cnt TEXT, PRIMARY KEY(p,k,n)) WITHOUT ROWID')
            yield db
        finally: db.close()


def ingest(db,src):
    count = occurrences = 0
    with db, closing(records(src)) as stream:
        pending = []
        for p,k,n,lo,hi,cnt in stream:
            pending.append((p,k,n,f'{lo:020d}',f'{hi:020d}',str(cnt)))
            count += 1; occurrences += cnt
            if len(pending) == 4096:
                db.executemany(UPSERT,pending); pending.clear()
        if pending: db.executemany(UPSERT,pending)
    return count,occurrences


def sorted_totals(db):
    for p,k,n,lo,hi,cnt in db.execute('SELECT p,k,n,lo,hi,cnt FROM totals ORDER BY p,k,n'):
        yield p,k,n,int(lo),int(hi),int(cnt)


def merge_sorted(sources):
    with ExitStack() as stack:
        streams = [stack.enter_context(closing(records(src))) for src in sources]
        prev = None
        for p,k,n,lo,hi,cnt in heapq.merge(*streams,key=lambda row:row[:3]):
            key = (p,k,n)
            if key == prev:
                low = min(low,lo); high = max(high,hi); total += cnt
            else:
                if prev is not None: yield (*prev,low,high,total)
                prev = key; low,high,total = lo,hi,cnt
        if prev is not None: yield (*prev,low,high,total)


def write_compact(path, sources, level, rows):
    first,last = sources[0].first,sources[-1].last
    digest = hashlib.sha256(); size = 0; prev = None; tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w+b',dir=path.parent,delete=False) as f:
            tmp = Path(f.name); f.write(b'\0'*BATCH_HEADER.size)
            for p,k,n,lo,hi,cnt in rows:
                key = (p,k,n)
                if (prev is not None and key <= prev) or lo > hi or not 0 < cnt < 1<<128:
                    raise ValueError(f'Invalid compact record or uint128 count overflow: {key}')
                prev = key
                raw = COMPACT_RECORD.pack(p,k,n,lo,hi,cnt&MASK64,cnt>>64)
                f.write(raw); digest.update(raw); size += len(raw)
            header = (COMPACT_MAGIC,first,last,size,sources[0].dataset,digest.digest())
            f.seek(0); f.write(BATCH_HEADER.pack(*header)); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path); fsync_dir(path.parent)
        # Validate published bytes before manifest commit. No source is retired yet.
        out = read_header(path,level)
        if out.header != header: raise ValueError(f'Published header mismatch: {path}')
        for _ in records(out): pass
        return out
    finally:
        if tmp is not None: tmp.unlink(missing_ok=True)
