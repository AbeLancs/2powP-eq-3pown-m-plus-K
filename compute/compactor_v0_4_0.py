"""v0.1.0: compact committed v_04 batches, default 256:1 at every level."""
import argparse
import sqlite3
from contextlib import closing
from pathlib import Path
from compaction_core_v0_4_0 import (Manifest,workspace_lock,coverage,checkpoint,totals_db,
                             ingest,sorted_totals,merge_sorted,write_compact)

VERSION = '0.1.0'
COMPACTION_FACTOR = 256


def groups_at_level(sources,level,factor):
    group = []
    for src in sources:
        if src.level != level or (group and src.first != group[-1].last+1):
            group = []
        if src.level == level:
            group.append(src)
            if len(group) == factor:
                yield group
                group = []


def compact(directory='results_v04', *, state_file='state_v0_4.json', factor=COMPACTION_FACTOR, higher_factor=None, expected_dataset=None):
    higher_factor = factor if higher_factor is None else higher_factor
    if not 2 <= factor <= 256 or not 2 <= higher_factor <= 256:
        raise ValueError('Compaction factors must be between 2 and 256')
    with workspace_lock(directory), closing(Manifest(directory)) as manifest:
        lower,upper,current = checkpoint(state_file)
        sources,skipped,retired = manifest.discover()
        if not sources:
            print('No active v_04 files to compact.'); return 0
        dataset,gaps = coverage(sources,expected_dataset)
        # Snapshot only ranges durably committed by the producer checkpoint.
        eligible = []
        for src in sources:
            if src.first < lower: raise ValueError(f'Range precedes checkpoint: {src.path}')
            if src.last >= current:
                if src.level or src.first < current:
                    raise ValueError(f'Checkpoint cuts across an active range: {src.path}')
                continue
            eligible.append(src)
        manifest.archive_pending()
        made = 0; level = 0
        while eligible and level <= max(s.level for s in eligible):
            groups = list(groups_at_level(eligible,level,factor if level==0 else higher_factor))
            consumed = set(); outputs = []
            for group in groups:
                path = manifest.chunks / f'L{level+1}_{group[0].first}_{group[-1].last}.bin'
                if manifest.db.execute('SELECT 1 FROM files WHERE path=?',(manifest.rel(path),)).fetchone():
                    raise ValueError(f'Chunk path already tracked: {path}')
                # An untracked file at this path can only be an unpublished orphan
                # from an earlier interrupted compaction; replace it safely.
                if level == 0:
                    with totals_db() as db:
                        for src in group: ingest(db,src)
                        out = write_compact(path,group,level+1,sorted_totals(db))
                else:
                    with closing(merge_sorted(group)) as rows:
                        out = write_compact(path,group,level+1,rows)
                manifest.commit(group,out)
                manifest.archive_pending()
                consumed.update(s.path for s in group); outputs.append(out); made += 1
                print(f'L{level} -> L{level+1}: {len(group)} files, xH {out.first}–{out.last}, {out.header[3]:,} payload bytes')
            eligible = sorted([s for s in eligible if s.path not in consumed]+outputs,key=lambda s:s.first)
            level += 1
        print(f'Compaction complete: {made} new chunks; {len(eligible)} active committed files; {skipped} non-v_04 files skipped.')
        return made


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',default='results_v04')
    parser.add_argument('--state',default='state_v0_4.json',help='Producer checkpoint; only committed ranges are compacted')
    parser.add_argument('--factor',type=int,default=COMPACTION_FACTOR)
    parser.add_argument('--higher-factor',type=int)
    parser.add_argument('--dataset-id')
    args = parser.parse_args()
    try: compact(args.input,state_file=args.state,factor=args.factor,higher_factor=args.higher_factor,expected_dataset=args.dataset_id)
    except (ValueError,OSError,sqlite3.Error) as exc: parser.exit(1,f'Error: {exc}\n')
