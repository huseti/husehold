from django.core.management.base import BaseCommand
from django.utils import timezone

from household.services import google_calendar
from household.services.jobs import track_job


class Command(BaseCommand):
    help = (
        "Pulls events from the linked Google Calendar into the read-only "
        "overlay cache. Meant to run periodically via cron (every 15 "
        "minutes) -- a no-op if nothing is connected or sync is turned off. "
        "A failure is recorded on the link (send_notifications turns a "
        "lasting one into a heads-up) and logged as one line, not a traceback."
    )

    def handle(self, *args, **options):
        with track_job('sync_google_calendar') as run:
            try:
                count = google_calendar.sync()
            except google_calendar.SyncError as exc:
                run.fail(exc.code)
                self.stderr.write(f'{timezone.now():%Y-%m-%d %H:%M} Sync failed: {exc}')
                return
            if count is None:
                self.stdout.write('No Google Calendar connected (or sync disabled) -- nothing to do.')
            else:
                self.stdout.write(self.style.SUCCESS(f'Synced {count} event(s).'))
