"""v0.3.0: export active v_04 raw batches and compacted chunks to JSON."""
import argparse
import json
import os
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path
from compaction_core_v0_4_0 import Manifest, workspace_lock, coverage, checkpoint, totals_db, ingest

VERSION = '0.3.0'

def check_hg(db):
    """Verify that the greatest (k,n) has the global minimum lo for each P."""
    checked = violations = 0
    # lo is fixed-width decimal text, so SQL min preserves uint64 ordering.
    query = """SELECT t.p, t.k, t.n, t.lo, m.min_lo
        FROM (SELECT p, min(lo) AS min_lo FROM totals GROUP BY p) AS m
        JOIN totals AS t ON t.p = m.p
        WHERE (t.k, t.n) = (
            SELECT k, n FROM totals WHERE p = m.p
            ORDER BY k DESC, n DESC LIMIT 1
        ) ORDER BY t.p"""
    for p, k, n, hg, actual_min in db.execute(query):
        checked += 1
        if hg != actual_min:
            violations += 1
            print(f'WARNING: HG invariant failed: P={p}, K={k}, N={n}, '
                  f'hg={int(hg)}, global minPi={int(actual_min)}')
    print(f'HG invariant: {checked-violations:,}/{checked:,} P groups passed; '
          f'{violations:,} violations')
    return dict(checked=checked, passed=checked-violations,
                violations=violations, status=('WARNING' if violations else
                                                'PASS' if checked else 'NO_DATA'))


def export_json(db, output, metadata):
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=output.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write('{\n  "metadata": ')
            f.write(json.dumps(metadata, indent=2).replace('\n', '\n  '))
            # Select the lexicographically greatest (k,n) for each P.
            # Scan in descending pair order; emit only the first row per P.
            f.write(',\n  "hg_p_k_n": [')
            previous_p = None
            first = True
            for p,k,n,lo in db.execute(
                'SELECT p,k,n,lo FROM totals ORDER BY p,k DESC,n DESC'
            ):
                if p == previous_p:
                    continue
                previous_p = p
                f.write('\n' if first else ',\n')
                f.write('    ' + json.dumps(dict(P=p,k=k,n=n,hg=int(lo))))
                first = False
            f.write('\n  ],\n  "pkn_m_min_max_cnt": [')

            # Stream one P group at a time, without materialising it in RAM.
            previous_p = None
            for p,k,n,lo,hi,cnt in db.execute(
                'SELECT p,k,n,lo,hi,cnt FROM totals ORDER BY p,k,n'
            ):
                if p != previous_p:
                    if previous_p is not None:
                        f.write('\n      ]\n    },')
                    f.write('\n    {"P": ' + str(p) + ', "entries": [')
                    previous_p = p
                    first_entry = True
                f.write('\n' if first_entry else ',\n')
                f.write('        ' + json.dumps({f'{k},{n}': [int(lo), int(hi)], 'cnt': int(cnt)}))
                first_entry = False
            if previous_p is not None:
                f.write('\n      ]\n    }')
            f.write('\n  ]\n}\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, output)
        if os.name == 'posix':
            fd = os.open(output.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def consolidate(directory='results_v04', output='consolidated_v04.json', *, allow_gaps=False, expected_dataset=None, state_file=None):
    directory,output = Path(directory),Path(output)
    if output.suffix.lower() != '.json': raise ValueError('Output must be a JSON file')
    if state_file is not None and output.resolve() == Path(state_file).resolve():
        raise ValueError('Output cannot overwrite checkpoint')
    with workspace_lock(directory), closing(Manifest(directory)) as manifest:
        sources,skipped,retired = manifest.discover()
        dataset,gaps = coverage(sources,expected_dataset)
        if state_file is not None:
            lower,upper,current = checkpoint(state_file)
            if sources[0].first != lower or sources[-1].last+1 != current:
                raise ValueError('Batch coverage disagrees with checkpoint; reconcile before consolidation')
        if gaps and not allow_gaps:
            raise ValueError(f'Missing internal xH ranges: {gaps}; use --allow-gaps for partial output')
        total_records = total_occurrences = 0
        levels = Counter(s.level for s in sources)
        with totals_db() as db:
            for src in sources:
                count,occurrences = ingest(db,src)
                total_records += count; total_occurrences += occurrences
            unique = db.execute('SELECT count(*) FROM totals').fetchone()[0]
            metadata = dict(consolidator_version=VERSION,processor_version='v_04',dataset_id=dataset,
                batches=len(sources), active_files_by_level={str(k):v for k,v in sorted(levels.items())},
                skipped_files=skipped,retired_files_ignored=retired,
                first_xH=sources[0].first,last_xH=sources[-1].last,missing_internal_ranges=gaps,
                iterations=sum(s.last-s.first+1 for s in sources),input_records=total_records,
                unique_triplets=unique,total_count=total_occurrences)
            metadata['hg_invariant'] = check_hg(db)
            export_json(db,output,metadata)
    print(f'Written {output}: {unique:,} distinct triplets; {total_occurrences:,} contributions')
    return metadata


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',default='results_v04')
    parser.add_argument('--output',default='consolidated_v04.json')
    parser.add_argument('--allow-gaps',action='store_true')
    parser.add_argument('--dataset-id')
    parser.add_argument('--state')
    args = parser.parse_args()
    try: consolidate(args.input,args.output,allow_gaps=args.allow_gaps,expected_dataset=args.dataset_id,state_file=args.state)
    except (ValueError,OSError,sqlite3.Error) as exc: parser.exit(1,f'Error: {exc}\n')
