"""Health tracking for the cron-driven management commands (PLANNING.md R1).

Each command runs inside `track_job(name)`, which writes a JobRun row: when
it last started and last succeeded, and -- while failing -- since when, how
often in a row and the last error. `job_status()` turns that into ok /
failing / stale / never / disabled for Settings, and `jobs_needing_attention()`
picks the outages send_notifications warns the household about, once each.

"Stale" (no success for STALE_FACTOR x the job's interval) catches a job that
stopped running at all -- crontab lost, venv broken -- not only one that runs
and fails. Nothing on the Pi can report the Pi itself being down, though.
"""
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from ..models import GoogleCalendarLink, JobRun

STALE_FACTOR = 3

JOBS = {
    # name: (expected interval, failures in a row before notifying)
    'send_notifications': (timedelta(minutes=15), 2),
    'sync_google_calendar': (timedelta(minutes=15), 2),
    # Once a night: a single failure already means no backup for a day.
    'backup_db': (timedelta(days=1), 1),
}


def _row(name):
    row, _ = JobRun.objects.get_or_create(name=name)
    return row


def record_success(name):
    row = _row(name)
    row.last_succeeded_at = timezone.now()
    row.failing_since = None
    row.consecutive_failures = 0
    row.last_error = ''
    row.save()


def record_failure(name, error):
    row = _row(name)
    row.consecutive_failures += 1
    row.last_error = str(error)[:255]
    if row.failing_since is None:
        row.failing_since = timezone.now()
    row.save()


class _Run:
    """Handle yielded by track_job: a job that handles its own errors (and so
    doesn't raise) marks the run failed with `.fail(error)`."""

    def __init__(self):
        self.error = None

    def fail(self, error):
        self.error = error


@contextmanager
def track_job(name):
    """Records one run of `name`: success, an explicit `.fail()`, or an
    exception (recorded, then re-raised). Recording never breaks the job --
    a failing write here is swallowed, the job's own outcome stands."""
    try:
        JobRun.objects.update_or_create(name=name, defaults={'last_started_at': timezone.now()})
    except Exception:
        pass
    run = _Run()
    try:
        yield run
    except Exception as exc:
        _safely(record_failure, name, exc)
        raise
    if run.error is not None:
        _safely(record_failure, name, run.error)
    else:
        _safely(record_success, name)


def _safely(fn, *args):
    try:
        fn(*args)
    except Exception:
        pass


def _enabled(name):
    if name == 'backup_db':
        return bool(settings.BACKUP_DIR)
    if name == 'sync_google_calendar':
        link = GoogleCalendarLink.objects.filter(pk=1).first()
        return bool(link and link.is_connected and link.sync_enabled)
    return True


def job_status(name, now=None):
    """{'name', 'status', 'last_succeeded_at', 'failing_since', 'last_error',
    'consecutive_failures'} -- status one of ok / failing / stale / never /
    disabled."""
    now = now or timezone.now()
    interval, _ = JOBS[name]
    row = JobRun.objects.filter(name=name).first()
    info = {
        'name': name,
        'last_succeeded_at': row.last_succeeded_at if row else None,
        'failing_since': row.failing_since if row else None,
        'last_error': row.last_error if row else '',
        'consecutive_failures': row.consecutive_failures if row else 0,
    }
    if not _enabled(name):
        status = 'disabled'
    elif row is None or (row.last_succeeded_at is None and row.failing_since is None):
        status = 'never'
    elif row.failing_since is not None:
        status = 'failing'
    elif row.last_succeeded_at < now - interval * STALE_FACTOR:
        status = 'stale'
    else:
        status = 'ok'
    return {**info, 'status': status}


def all_job_statuses(now=None):
    return [job_status(name, now) for name in JOBS]


def jobs_needing_attention(now=None):
    """[(status dict, outage key)] for the outages worth a notification:
    failing at least the job's threshold in a row, or stale. The key marks
    the outage (its start), so each one is reported once -- and a new one
    after a recovery again. Calendar *failures* are left to their own, more
    specific calendar_sync_failed notification (with the reconnect hint);
    a calendar sync that stopped running still counts here."""
    result = []
    for info in all_job_statuses(now):
        name = info['name']
        _, threshold = JOBS[name]
        if info['status'] == 'failing':
            if name == 'sync_google_calendar' or info['consecutive_failures'] < threshold:
                continue
            result.append((info, f"job_failing:{name}:{info['failing_since'].isoformat()}"))
        elif info['status'] == 'stale':
            result.append((info, f"job_stale:{name}:{info['last_succeeded_at'].isoformat()}"))
    return result
