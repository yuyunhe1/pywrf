"""Run the local custom forecast cache cleanup without connecting to SSH."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
STATE = BACKEND.parents[1] / 'data' / 'platform_gateway'


def sweep(state, *, apply=False):
    from gateway.downscale import DownscaleCache
    # The :8001 direct API keeps its own cache alongside the :18080 gateway.
    roots = {'gateway': state, 'standalone': state / 'standalone'}
    if any(path.resolve() != path.absolute() for path in roots.values()):
        raise ValueError('Unexpected redirected platform state directory')
    details = {name: DownscaleCache(path, None).prune(apply=apply) for name, path in roots.items()}
    counts = {key: sum(item[key] for item in details.values()) for key in ('expired_jobs', 'bytes', 'skipped')}
    return dict(counts, caches=details)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--record', action='store_true')
    args = parser.parse_args()
    record = {'at': datetime.now(timezone.utc).astimezone().isoformat(), 'apply': args.apply}
    status = 0
    try:
        record.update(sweep(STATE, apply=args.apply))
    except Exception as exc:
        record['error'] = f'{type(exc).__name__}: {exc}'
        status = 1
    if args.record:
        target = STATE / 'custom-downscale-retention.json'
        pending = target.with_name(target.stem + '-' + uuid4().hex + '.tmp')
        try:
            pending.write_text(json.dumps(record, ensure_ascii=False) + '\n', encoding='utf8')
            pending.replace(target)
        finally:
            pending.unlink(missing_ok=True)
    if sys.stdout is not None:
        print(json.dumps(record, ensure_ascii=False))
    return status


if __name__ == '__main__':
    raise SystemExit(main())
