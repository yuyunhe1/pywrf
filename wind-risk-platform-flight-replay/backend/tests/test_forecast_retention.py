"""Cache retirement is tested only on synthetic, isolated platform directories."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from app import forecast_retention as retention, forecast_store, gfs_provider, route_storage
from app.wrf_native_schema import NATIVE_WRF_TIME_MODEL


NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc).timestamp()
OLD = NOW - 3*86400


def write(path, value=b'data'):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, dict):
        value = json.dumps(value).encode()
    path.write_bytes(value)
    return path


def age(path, stamp=OLD):
    for item in [*path.rglob('*'),path]:
        os.utime(item,(stamp,stamp))


def label(cycle):
    return datetime.strptime(cycle,'%Y%m%d%H').strftime('%Y-%m-%d %H:%M UTC')


def raw_batch(raw, cycle):
    return write(raw/cycle/f'wrf_d02_{cycle}_m00000.npz')


def publish(raw, cycle):
    return write(raw/'index.json', dict(forecast_duration_minutes=0,output_interval_seconds=600,
        wind_time_model=NATIVE_WRF_TIME_MODEL, files=[dict(cycle=label(cycle),valid_time=label(cycle),
        forecast_minutes=0,output_interval_seconds=600,wind_time_model=NATIVE_WRF_TIME_MODEL,
        path=raw_batch(raw,cycle).relative_to(raw).as_posix(),size_bytes=4,sha256='0'*64)]))


def snapshot(root, path, cycle):
    digest = hashlib.sha256(cycle.encode()).hexdigest()
    src = write(root/'sources'/(digest+'.npz'))
    ref = write(root/'sources/references'/(digest+'.json'),dict(digest=digest,source=[str(root),str(path)]))
    field = forecast_store.Product(digest,'100m AGL','wrf',None,None).directory
    for name in retention._FIELDS:
        write(field/name,dict(cycle=label(cycle),source=f'WRF cache: {digest}.npz') if name=='grid.json' else b'array')
    return src,ref,field


@pytest.fixture
def dirs(tmp_path,monkeypatch):
    root,raw,mirror,managed = [tmp_path/name for name in ('forecast_derived','wrf_platform_cache_10min','mirror','managed')]
    monkeypatch.setenv('FORECAST_DERIVED_CACHE_DIR',str(root))
    monkeypatch.setenv('FORECAST_CACHE_CLEANUP','1')
    monkeypatch.setenv('PLATFORM_NODE_ROLE','local')
    monkeypatch.setenv('PLATFORM_CLUSTER','primary')
    monkeypatch.setattr(gfs_provider,'refresh_file_index',lambda:None)
    publish(raw,'2026121200')
    route_storage.list_routes()
    return root,raw,mirror,managed,route_storage.DB_PATH


def save(cycle,source='wrf'):
    route_storage.save_route(dict(name='protected',source=source,level='100m AGL',start=[1,1],end=[2,2],
                                  points=[[1,1],[2,2]],cycle=label(cycle)))


def test_dry_run_retire_unreferenced_only_and_repeat(dirs):
    root,raw,mirror,managed,db = dirs
    retired, saved, indexed, valid, fresh = '2026120100','2026120200','2026120300','2026121112','2026120500'
    publish(raw,indexed)
    paths = {c:raw_batch(raw,c) for c in (retired,saved,valid,fresh)}
    old = snapshot(root,paths[retired],retired)
    retained = snapshot(root,paths[saved],saved)
    save(saved)
    history = route_storage.list_routes()
    unknown = write(raw/'2026120400'/'keep.txt')
    outside = write(root.parent/'unrelated'/'field.npy')
    tmp = write(root/'sources'/('a'*32+'.tmp'))
    transport = write(root/'transports'/('b'*32)/'1/u.npy')
    age(root);age(raw)
    os.utime(paths[fresh],(NOW-60,NOW-60))
    preview = retention.sweep(*dirs,now=NOW)
    assert preview['candidates']==1 and preview['planned_wrf']==4 and preview['files_removed']==0
    assert all(p.exists() for p in old) and not (root/'leases').exists()
    result=retention.sweep(*dirs,apply=True,now=NOW)
    assert result['retired']==1 and result['wrf_bytes']==4 and result['temporary_bytes']==8
    assert not any(p.exists() for p in (*old,paths[retired],tmp,transport))
    assert all(p.exists() for p in (*retained,paths[saved],paths[valid],paths[fresh],raw/indexed,unknown,outside))
    assert route_storage.list_routes()==history
    assert retention.sweep(*dirs,apply=True,now=NOW)['files_removed']==0


def test_newly_saved_or_published_batch_wins_over_stale_scan(dirs,monkeypatch):
    root,raw,*_ = dirs
    saved = raw_batch(raw,'2026120100'); indexed = raw_batch(raw,'2026120200')
    age(raw)
    original = retention._inventory
    def change(*args):
        records = original(*args)
        save('2026120100')
        publish(raw,'2026120200');age(indexed.parent)
        return records
    monkeypatch.setattr(retention,'_inventory',change)
    report=retention.sweep(*dirs,now=NOW,apply=True)
    assert report['retired']==0 and saved.exists() and indexed.exists()


def test_other_process_keeps_lazy_sources_and_batch_alive(dirs):
    root,raw,*_ = dirs
    path=raw_batch(raw,'2026120100'); snapshot(root,path,'2026120100')
    script="from app.forecast_retention import pin; lease=pin('wrf','2026120100'); print('ready',flush=True); input()"
    with subprocess.Popen([sys.executable,'-c',script],cwd=Path(__file__).resolve().parents[1],
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as child:
        try:
            assert child.stdout.readline().strip()=='ready'
            age(root);age(raw)
            assert retention.sweep(*dirs,now=NOW,apply=True)['skipped']==1
            assert path.is_file()
        finally:
            child.communicate('\n',timeout=5)
    assert retention.sweep(*dirs,now=NOW,apply=True)['retired']==1 and not path.exists()


def test_gfs_complete_horizon_index_and_saved_routes(dirs):
    root,raw,mirror,managed,_=dirs
    old,saved,latest,valid='2026120200','2026120300','2026121200','2026121106'
    files={}; index={}
    for cycle in (old,saved,latest,valid):
        name=f'gfs_{cycle[:8]}_{cycle[8:]}z_f036_china_windcheck.grib2'
        relative=hashlib.sha256(name.encode()).hexdigest()+'/'+name
        files[cycle]=write(mirror/relative)
        index[cycle]=[relative]
        write(managed/cycle/'.v2-hourly',cycle.encode())
        write(managed/cycle/name)
    marker=write(mirror/'published.json',index)
    unowned=write(managed/'2026110100'/'unknown.grib2')
    unrelated=write(mirror.parent/'old.grib2')
    save(saved,'gfs');age(mirror);age(managed)
    with closing_guard(mirror/'.retention.lock'):
        assert retention.sweep(*dirs,now=NOW,apply=True)['skipped']==1
        assert json.loads(marker.read_text())==index
    report=retention.sweep(*dirs,now=NOW,apply=True)
    assert report['gfs_bytes']>0 and not files[old].exists() and not (managed/old).exists()
    assert all(files[c].exists() and (managed/c).exists() for c in (saved,latest,valid))
    assert unowned.exists() and unrelated.exists()
    assert json.loads(marker.read_text())=={k:v for k,v in index.items() if k!=old}


def closing_guard(path):
    guard=retention._try_lock(path,True)
    assert guard is not None
    return guard


def test_invalid_catalog_or_missing_history_stops_cleanup(dirs):
    root,raw,mirror,managed,db=dirs
    old=raw_batch(raw,'2026120100');age(raw)
    with pytest.raises(FileNotFoundError):
        retention.sweep(root,raw,mirror,managed,db.with_name('missing.db'),apply=True,now=NOW)
    assert old.exists()
    write(raw/'index.json',{})
    with pytest.raises(ValueError):retention.sweep(*dirs,now=NOW,apply=True)
    assert old.exists()


def test_unknown_files_and_links_are_never_followed(dirs):
    root,raw,*_=dirs
    outside=root.parent/'foreign'
    protected=raw_batch(outside,'2026110100')
    link=raw/'2026110100'
    try:
        link.symlink_to(protected.parent,target_is_directory=True)
    except OSError:
        if os.name!='nt': raise
        import _winapi
        _winapi.CreateJunction(str(protected.parent),str(link))
    try:
        assert retention.sweep(*dirs,now=NOW,apply=True)['retired']==0
        assert protected.read_bytes()==b'data'
    finally:
        if link.is_symlink():link.unlink()
        else:link.rmdir()


def test_live_lazy_dataset_protects_even_undecoded_frame(dirs,monkeypatch):
    from app import wrf_cache_provider
    import numpy as np
    root,raw,*_=dirs
    path=raw_batch(raw,'2026120100')
    monkeypatch.setattr(wrf_cache_provider,'cache_dir',lambda:raw)
    monkeypatch.setenv('WRF_NATIVE_10MIN_REQUIRED','0')
    cycle=label('2026120100')
    np.savez(path, cycle_utc=cycle,valid_time_utc=cycle,forecast_hour=0,levels_m=[100],
             lons=[1.,2.],lats=[1.,0.],u=np.ones((1,2,2)),v=np.zeros((1,2,2)))
    grid,_=forecast_store.wrf_product(dict(cycle=cycle,path=path.relative_to(raw).as_posix()),'100m AGL',forecast_store.IOStats())
    age(raw);age(root)
    result=retention.sweep(*dirs,now=NOW,apply=True)
    assert result['skipped']==1 and path.is_file() and grid.u[0,0]==1.


def test_low_disk_stops_new_snapshot_but_reuses_existing_files(dirs,monkeypatch):
    from types import SimpleNamespace
    root,raw,*_=dirs
    src=raw_batch(raw,'2026120100')
    saved,_=forecast_store.snapshot_file(src,forecast_store.IOStats())
    monkeypatch.setenv('FORECAST_DISK_RESERVE_GIB','10')
    monkeypatch.setattr(forecast_store.shutil,'disk_usage',lambda _:SimpleNamespace(free=10*2**30+2))
    assert forecast_store.snapshot_file(src,forecast_store.IOStats())[0]==saved
    with pytest.raises(OSError,match='余量'):
        forecast_store.snapshot_file(raw_batch(raw,'2026120300'),forecast_store.IOStats())
    assert saved.exists() and not list((root/'sources').glob('*.tmp'))
