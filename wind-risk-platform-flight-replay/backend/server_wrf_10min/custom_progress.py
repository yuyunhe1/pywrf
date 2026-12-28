"""Estimate custom WRF progress from its grid, stages and generated frames."""

from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import re
import stat

RUNNER_EVENT = 'runner-progress.json'
HEARTBEAT_SECONDS = 5
STAGES = ('preparing', 'geogrid', 'meteorology', 'waiting_gpu', 'integrating', 'exporting')
RAW_FRAME = re.compile(r'wrfout_d02_(\d{4}-\d{2}-\d{2}_\d{2}[:-]\d{2}[:-]\d{2})(?:\.nc)?')


class Estimate:
    def __init__(self, job):
        if __package__:
            from .custom_runner import nested_grid
        else:
            from custom_runner import nested_grid

        self.cycle = datetime.fromisoformat(job['cycle']).astimezone(timezone.utc)
        start = datetime.fromisoformat(job['start_time'])
        end = datetime.fromisoformat(job['end_time'])
        self.first_minute = round((start - self.cycle).total_seconds() / 60)
        self.last_minute = round((end - self.cycle).total_seconds() / 60)
        hours = math.ceil((end - self.cycle).total_seconds() / 3600)
        self.native_frames = hours * 6 + 1
        self.total_frames = (self.last_minute - self.first_minute) // 10 + 1
        dimensions = nested_grid(job['bounds'])
        x, y = ([int(v) - 1 for v in dimensions[key].split(',')] for key in ('e_we', 'e_sn'))
        relative_cells = (x[0] * y[0] + x[1] * y[1]) / (108 ** 2 + 84 ** 2)
        self.integrating_fixed = 39.
        self.integrating_per_frame = (22.5 / 6) * relative_cells ** .8
        # Baseline timing recorded on the production 109/85-square domains:
        # 11 and 15 hours integrated in 286 and 376 s; export took about 18 s.
        self.seconds = dict(
            preparing=2., geogrid=7. * relative_cells ** .5,
            meteorology=max(23., 9.5 * hours - 48.) * relative_cells ** .5,
            waiting_gpu=0., integrating=self.integrating_fixed + hours * 6 * self.integrating_per_frame,
            exporting=3. + .42 * self.total_frames * relative_cells ** .5,
        )

    @property
    def duration(self):
        return math.ceil(sum(self.seconds.values()))

    def summary(self, wall, percent=0., remaining=None, frames=0, eta=False):
        return dict(percent=round(percent, 1), observed_at=wall.isoformat(),
                    remaining_seconds=math.ceil(remaining) if remaining is not None else None,
                    estimated_completion_at=(wall + timedelta(seconds=math.ceil(remaining))).isoformat()
                    if eta and remaining is not None else None,
                    estimated_duration_seconds=self.duration, completed_frames=frames, total_frames=self.total_frames)


class JobProgress:
    """Parent-worker observation only. Exporters and GPU processes never write status."""

    def __init__(self, job, started):
        self.estimate = Estimate(job)
        self.stage = 'preparing'
        self.entered = started
        self.percent = 0.
        self.completed_frames = 0
        self.previous_files = {}
        self.raw_minutes = set()
        self.exported_minutes = set()

    def advance(self, event, clock):
        stage = event.get('stage')
        entered = event.get('monotonic')
        if (stage in STAGES and STAGES.index(stage) > STAGES.index(self.stage) and
                type(entered) in (int, float) and self.entered <= entered <= clock):
            self.stage, self.entered = stage, entered
            self.previous_files.clear()

    def _frame_paths(self, folder):
        scratch = [p for p in Path(folder).glob('scratch-*') if p.is_dir() and not p.is_symlink()]
        if len(scratch) != 1:
            return ()
        if self.stage == 'integrating':
            return (scratch[0] / 'output' / 'wrfout').rglob('wrfout_d02_*')
        if self.stage == 'exporting':
            cycle = self.estimate.cycle.strftime('%Y%m%d%H')
            return (scratch[0] / 'product' / cycle).glob('wrf_d02_{}_m*.npz'.format(cycle))
        return ()

    def _minute(self, path):
        if self.stage == 'integrating':
            match = RAW_FRAME.fullmatch(path.name)
            if match is None:
                return None
            name = match[1]
            stamp = datetime.strptime(name[:11] + name[11:].replace('-', ':'), '%Y-%m-%d_%H:%M:%S')
            seconds = (stamp.replace(tzinfo=timezone.utc) - self.estimate.cycle).total_seconds()
            return int(seconds // 60) if seconds % 600 == 0 and 0 <= seconds < self.estimate.native_frames * 600 else None
        match = re.search(r'_m(\d{5})\.npz$', path.name)
        return int(match[1]) if match else None

    def _read_frames(self, folder):
        files = {}
        for path in self._frame_paths(folder):
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or not info.st_size:
                    continue
                minute = self._minute(path)
            except (OSError, ValueError):
                continue
            if minute is not None:
                files[path] = (info.st_size, info.st_mtime_ns)
                if files[path] == self.previous_files.get(path):
                    if self.stage == 'integrating':
                        self.raw_minutes.add(minute)
                    elif self.estimate.first_minute <= minute <= self.estimate.last_minute and minute % 10 == 0:
                        self.exported_minutes.add(minute)
        self.previous_files = files
        requested = sum(self.estimate.first_minute <= minute <= self.estimate.last_minute
                        for minute in self.raw_minutes)
        self.completed_frames = min(self.estimate.total_frames, max(requested, len(self.exported_minutes)))

    def snapshot(self, folder, clock, wall):
        self._read_frames(folder)
        model = self.estimate
        stages = tuple(model.seconds)
        index = stages.index(self.stage)
        planned = model.seconds[self.stage]
        before = sum(model.seconds[s] for s in stages[:index])
        after = sum(model.seconds[s] for s in stages[index + 1:])
        elapsed = max(0., clock - self.entered)
        phase = min(.92, elapsed / planned) if planned else 0.
        remaining = max(5., planned - elapsed)
        if self.stage == 'integrating' and self.raw_minutes:
            reached = max(self.raw_minutes) // 10
            expected = model.native_frames - 1
            phase = min(.995, (min(elapsed, model.integrating_fixed) +
                               reached * model.integrating_per_frame) / planned)
            pace = model.integrating_per_frame
            if reached >= 4:
                observed = max(0., elapsed - model.integrating_fixed) / reached
                pace = .5 * pace + .5 * min(3. * pace, max(.5 * pace, observed))
            remaining = max(5., (expected - reached) * pace)
        elif self.stage == 'exporting' and self.exported_minutes:
            phase = min(.995, len(self.exported_minutes) / model.total_frames)
            remaining = max(5., planned * (1. - phase))
        waiting = self.stage == 'waiting_gpu'
        self.percent = min(99., max(self.percent, 100. * (before + phase * planned) / model.duration))
        return model.summary(wall, self.percent, after + (0. if waiting else remaining),
                             self.completed_frames, eta=not waiting)
