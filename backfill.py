"""Explicit bounded Ethereum historical ingestion. No autonomous/background scanning."""
import argparse
import json
import os
import time
import sqlite3
from contextlib import closing, nullcontext
from pathlib import Path

from chain import ChainError, MAX_EVENTS, _endpoint, crawl, normalize_address
from store import Store, event_digest, validate_blocks

MAX_BLOCKS = 128
LIMITS = ('Ethereum mainnet, finalized blocks only. At most 128 inclusive blocks per invocation, '
          '1 to 8 blocks per window, at most two retries per failed RPC window. Only exact successful '
          'address/window checkpoints are reused. No internal transfers, fees, NFT or complete-history claim. '
          'A checkpoint is local provider-observed evidence, not independent consensus verification. '
          'Rerun the identical command after failure; successful windows remain committed.')


def _bounds(start, end, window, retries):
    if any(type(v) is not int for v in (start, end, window, retries)):
        raise ValueError('Start, end, window and retries must be integers.')
    if not 0 <= start <= end <= 2**53-1 or end-start+1 > MAX_BLOCKS:
        raise ValueError('Choose an inclusive range of 1 to 128 non-negative blocks.')
    if not 1 <= window <= 8:
        raise ValueError('Window must be 1 to 8 blocks.')
    if not 0 <= retries <= 2:
        raise ValueError('Retries must be 0 to 2 per RPC window.')


def _checkpoint(store, address, first, last):
    """Reuse exact durable headers and event witnesses from one database snapshot."""
    with store.db() as db:
        db.execute('BEGIN')
        return _saved_window(db, address, first, last)


def _saved_window(db, address, first, last):
    rows = db.execute('SELECT id,record FROM scans WHERE address=? AND from_block=? AND to_block=? ORDER BY id DESC', (address, first, last))
    for row in rows:
        try:
            record = json.loads(row['record'])
            if not isinstance(record, dict) or type(record.get('chain_id')) is not int:
                continue
            if (record.get('dataset'), record.get('chain_id'), record.get('address'), record.get('from_block'), record.get('to_block')) != ('live', 1, address, first, last):
                continue
            validate_blocks(db, record['blocks'], first, last, require_saved=True)
            count = record.get('events')
            if type(count) is not int or not 0 <= count <= MAX_EVENTS:
                continue
            linked = db.execute("SELECT e.* FROM scan_events w LEFT JOIN events e "
                                "ON e.dataset='live' AND e.id=w.event_id "
                                "WHERE w.scan_id=? LIMIT ?", (row['id'], count+1)).fetchall()
            if len(linked) != count or any(event['id'] is None for event in linked):
                continue
            # Legacy nonempty windows must reobserve the records once to bind exact rows.
            expected = record.get('events_sha256')
            if expected is None:
                if count:
                    continue
            elif event_digest(linked) != expected:
                continue
            return True
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return False


def _windows(start, end, window):
    for first in range(start, end+1, window):
        yield first, min(end, first+window-1)


def _adaptive_windows(db, address, start, end, width):
    """Best exact tiling by unsaved blocks, new windows, then total windows."""
    if db is None:
        return list(_windows(start, end, width))
    saved = set()
    spans = db.execute("SELECT DISTINCT from_block,to_block FROM scans WHERE address=? "
                       "AND from_block>=? AND to_block<=?", (address, start, end))
    for first, last in spans:
        if (type(first) is int and type(last) is int and 1 <= last - first + 1 <= width
                and _saved_window(db, address, first, last)):
            saved.add((first, last))

    return _adaptive_partition(saved, start, end, width)


def _adaptive_partition(saved, start, end, width):
    # Each suffix can begin with any one legal window. Prefer wider first steps on ties.
    costs = {end + 1: (0, 0, 0)}
    next_block = {}
    for first in range(end, start - 1, -1):
        choices = []
        for last in range(first, min(end, first + width - 1) + 1):
            blocks, calls, total = costs[last + 1]
            if (first, last) not in saved:
                blocks += last - first + 1
                calls += 1
            choices.append(((blocks, calls, total + 1), -last))
        costs[first], negative_last = min(choices)
        next_block[first] = 1 - negative_last
    schedule = []
    first = start
    while first <= end:
        schedule.append((first, next_block[first] - 1))
        first = next_block[first]
    return schedule


def plan_backfill(path, address, *, start, end, window=8, adaptive=False, newest_first=False):
    """Inspect one read-only snapshot without initializing a store or contacting a provider."""
    address = normalize_address(address)
    _bounds(start, end, window, 0)
    path = Path(path)
    resumed, pending = [], []
    connection = closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True)) if path.exists() else nullcontext()
    with connection as db:
        if db is not None:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')
        schedule = (_adaptive_windows(db, address, start, end, window) if adaptive
                    else list(_windows(start, end, window)))
        if newest_first:
            schedule.reverse()
        for first, last in schedule:
            saved = db is not None and _saved_window(db, address, first, last)
            (resumed if saved else pending).append(dict(from_block=first, to_block=last))
    return dict(status='planned', chain_id=1, address=address, from_block=start, to_block=end,
                resumed_windows=resumed, pending_windows=pending, limits=LIMITS)


def _intervals(heights):
    ranges = []
    for n in heights:
        if ranges and n == ranges[-1][1] + 1:
            ranges[-1][1] = n
        else:
            ranges.append([n, n])
    return ranges


def compare_windows(path, address, *, start, end, adaptive=False):
    """Distinguish observed heights from exact resumable windows on a single snapshot."""
    address = normalize_address(address)
    _bounds(start, end, 8, 0)
    path = Path(path)
    hits = {height: 0 for height in range(start, end + 1)}
    saved = set()
    if path.exists():
        with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')
            spans = db.execute('SELECT DISTINCT from_block,to_block FROM scans WHERE address=? '
                               'AND from_block<=? AND to_block>=?', (address, end, start))
            for first, last in spans:
                if type(first) is not int or type(last) is not int:
                    continue
                if not _saved_window(db, address, first, last):
                    continue
                saved.add((first, last))
                for height in range(max(start, first), min(end, last) + 1):
                    hits[height] += 1
    coverage = dict(covered_blocks=sum(count > 0 for count in hits.values()),
                    covered=_intervals(n for n, count in hits.items() if count),
                    overlap=_intervals(n for n, count in hits.items() if count > 1),
                    gaps=_intervals(n for n, count in hits.items() if not count))
    options = []
    for size in range(1, 9):
        schedule = (_adaptive_partition(saved, start, end, size) if adaptive
                    else _windows(start, end, size))
        pending = [span for span in schedule if span not in saved]
        options.append(dict(window=size, pending_windows=len(pending),
                            pending_blocks=sum(b - a + 1 for a, b in pending)))
    # Prefer fewer windows for equal block counts, then the widest size for ties.
    blocks = min(options, key=lambda r: (r['pending_blocks'], r['pending_windows'], -r['window']))
    windows = min(options, key=lambda r: (r['pending_windows'], r['pending_blocks'], -r['window']))
    report = dict(status='compared', chain_id=1, address=address, from_block=start, to_block=end,
                coverage=coverage, options=options, fewest_blocks=blocks['window'],
                fewest_windows=windows['window'], limits=LIMITS)
    if adaptive:
        report['adaptive'] = True
    return report


def run_backfill(store, address, *, start, end, rpc_url, window=8, retries=1,
                 crawler=crawl, sleep=time.sleep, max_new_windows=None,
                 adaptive=False, newest_first=False):
    """Return a credential-free report. Failed window is never checkpointed.

    RPC URL is operator-controlled environment configuration, not a client field.
    Earlier commits survive failure. Resume checks exact same address AND window;
    overlapping scans or another address's scan never substitute for coverage.
    """
    address = normalize_address(address)
    _bounds(start, end, window, retries)
    if max_new_windows is not None and (type(max_new_windows) is not int or not 1 <= max_new_windows <= MAX_BLOCKS):
        raise ValueError('Choose a limit of 1 to 128 new windows.')
    _endpoint(rpc_url)
    report = dict(status='complete', chain_id=1, address=address, from_block=start,
                  to_block=end, completed_windows=[], resumed_windows=[], failed_window=None,
                  limits=LIMITS)
    if adaptive:
        with store.db() as db:
            db.execute('BEGIN')
            schedule = _adaptive_windows(db, address, start, end, window)
    else:
        schedule = list(_windows(start, end, window))
    if newest_first:
        schedule.reverse()
    # Recheck each checkpoint at use time, including after an interrupted run.
    for first, last in schedule:
        interval = dict(from_block=first, to_block=last)
        if _checkpoint(store, address, first, last):
            report['resumed_windows'].append(interval)
            continue
        if max_new_windows is not None and len(report['completed_windows']) >= max_new_windows:
            report.update(status='paused', next_window=interval)
            return report
        result = None
        for attempt in range(retries+1):
            try:
                result = crawler(address, rpc_url=rpc_url, start=first, end=last, max_blocks=window)
                break
            except ChainError:
                if attempt < retries:
                    sleep(min(2**attempt, 2))
            except Exception:
                # Unexpected provider failures are not echoed or retried.
                break
        if result is None:
            report.update(status='failed', failed_window=interval,
                          error='RPC window failed. Verify provider configuration, finality and access, then rerun. No failed-window data was committed.')
            return report
        # Defend the boundary even when an alternate adapter is supplied.
        try:
            if type(result.get('chain_id')) is not int:
                raise ValueError('Invalid chain identifier')
            if (result.get('chain_id'),result.get('address'),result.get('from_block'),result.get('to_block')) != (1,address,first,last):
                raise ValueError('Adapter scope mismatch')
            if [b['number'] for b in result['blocks']] != list(range(first,last+1)):
                raise ValueError('Adapter omitted a block')
            record = store.record_scan(result)
        except Exception:
            report.update(status='failed', failed_window=interval,
                          error='Window evidence could not be committed. Verify local index and block consistency before rerunning.')
            return report
        report['completed_windows'].append({**interval, 'events':record['events']})
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=LIMITS)
    parser.add_argument('address', help='Explicit public Ethereum address to inspect')
    parser.add_argument('--start', type=int, required=True, help='First block, inclusive')
    parser.add_argument('--end', type=int, required=True, help='Last block, inclusive; must be finalized')
    parser.add_argument('--window', type=int, help='Window size in blocks (default 8).')
    parser.add_argument('--adaptive', action='store_true',
                        help='Mix exact window widths up to --window to minimize pending blocks.')
    parser.add_argument('--newest-first', action='store_true',
                        help='Start with the most recent window, keeping the same boundaries.')
    parser.add_argument('--retries', type=int, default=1)
    parser.add_argument('--db', default=os.getenv('VISION_DB','./data/vision.sqlite3'))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--compare-windows', action='store_true',
                      help='Compare local coverage and exact checkpoint reuse at all eight sizes offline.')
    mode.add_argument('--plan', action='store_true', help='Inspect local checkpoints only, without RPC or writes.')
    parser.add_argument('--max-new-windows', type=int, help='Limit ingestion or preview the next 1 to 128 new windows with --plan.')
    args = parser.parse_args(argv)
    if args.compare_windows and (args.max_new_windows is not None or args.newest_first):
        parser.error('Use --plan to inspect a specific schedule.')
    if args.compare_windows and args.window is not None:
        parser.error('--compare-windows examines every size. Omit --window.')
    if args.window is None:
        args.window = 8
    try:
        normalize_address(args.address)
        _bounds(args.start,args.end,args.window,args.retries)
        if args.max_new_windows is not None and not 1 <= args.max_new_windows <= MAX_BLOCKS:
            parser.error('Choose a limit of 1 to 128 new windows.')
        if args.plan or args.compare_windows:
            try:
                if args.compare_windows:
                    plan = compare_windows(args.db, args.address, start=args.start, end=args.end, adaptive=args.adaptive)
                else:
                    plan = plan_backfill(args.db, args.address, start=args.start, end=args.end,
                                         window=args.window, adaptive=args.adaptive,
                                         newest_first=args.newest_first)
                    if args.max_new_windows is not None:
                        pending = plan['pending_windows']
                        cap = args.max_new_windows
                        deferred = pending[cap:]
                        plan.update(max_new_windows=cap, next_run=pending[:cap],
                                    deferred_windows=deferred, next_window=deferred[0] if deferred else None)
            except (OSError, sqlite3.Error):
                print(json.dumps({'status': 'failed', 'error': 'Unable to read local checkpoints.'}))
                return 1
            print(json.dumps(plan, sort_keys=True))
            return 0
        rpc_url = os.getenv('VISION_RPC_URL')
        if not rpc_url:
            raise ValueError('Set VISION_RPC_URL in the server environment before historical ingestion.')
        _endpoint(rpc_url)
    except (ValueError, ChainError) as error:
        parser.error(str(error))
    os.umask(0o077)
    try:
        report = run_backfill(Store(args.db), args.address, start=args.start,end=args.end,
                              window=args.window,retries=args.retries,rpc_url=rpc_url,
                              max_new_windows=args.max_new_windows, adaptive=args.adaptive,
                              newest_first=args.newest_first)
    except Exception:
        print(json.dumps({'status':'failed','error':'Local index could not be accessed. Verify path and permissions.','limits':LIMITS}))
        return 1
    print(json.dumps(report,sort_keys=True))
    return {'complete': 0, 'paused': 2}.get(report['status'], 1)


if __name__ == '__main__':
    raise SystemExit(main())
