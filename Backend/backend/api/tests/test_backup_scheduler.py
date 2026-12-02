"""Scheduled backups run from one dedicated process, at IST times.

The schedule saved on the Backups page never ran: AppConfig.ready() started the
scheduler only if the backup tables existed in the ERP database, but they live
in system_db, so it was silently skipped (last_run_at and next_run_at stayed
empty). Starting it in ready() would also have meant one scheduler per gunicorn
worker, i.e. every backup three times. Now the web app only stores schedules and
their next run time; `manage.py run_backup_scheduler` (its own systemd service)
runs them.
"""
import datetime
import io
import os
import subprocess
import tempfile
from unittest import mock

from apscheduler.schedulers.background import BackgroundScheduler
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse
from django.utils import timezone
from rest_framework import status

from .. import scheduler
from ..models import BackupRecord, BackupSchedule
from .test_backup_restore import ConsoleAPITestCase

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

# Database names a schedule may target, as if configured in settings.DATABASES.
KNOWN_DBS = {'test_db': 'default', 'erp_db': 'default', 'fusion_system_db': 'system_db'}


def known_databases(test):
    patcher = mock.patch(
        'api.views.backups._alias_for_db_name', side_effect=lambda name: KNOWN_DBS.get(name)
    )
    patcher.start()
    test.addCleanup(patcher.stop)


def _ist(dt):
    return dt.astimezone(IST)


class ScheduleTimesAreIST(ConsoleAPITestCase):

    def setUp(self):
        super().setUp()
        known_databases(self)

    def test_saving_a_schedule_sets_its_next_run_in_ist(self):
        response = self.client.post(
            reverse('save-schedule'),
            {'db_name': 'test_db', 'frequency': 'daily', 'hour': 12, 'minute': 0},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        schedule = BackupSchedule.objects.get(db_name='test_db')
        self.assertIsNotNone(schedule.next_run_at)
        nxt = _ist(schedule.next_run_at)
        self.assertEqual((nxt.hour, nxt.minute), (12, 0))
        self.assertGreater(schedule.next_run_at, timezone.now())
        self.assertLessEqual(schedule.next_run_at - timezone.now(), datetime.timedelta(days=1))
        self.assertEqual(response.json()['next_run_at'], schedule.next_run_at.isoformat())

    def test_weekly_and_custom_schedules_are_ist(self):
        weekly = BackupSchedule(frequency='weekly', hour=2, minute=30, day_of_week=0)
        nxt = _ist(scheduler.next_run_time(weekly))
        self.assertEqual((nxt.weekday(), nxt.hour, nxt.minute), (0, 2, 30))

        custom = BackupSchedule(frequency='custom', cron_expression='15 23 * * *')
        nxt = _ist(scheduler.next_run_time(custom))
        self.assertEqual((nxt.hour, nxt.minute), (23, 15))

    def test_a_disabled_schedule_has_no_next_run(self):
        schedule = BackupSchedule.objects.create(db_name='test_db', enabled=True, hour=1)
        scheduler.refresh_next_run(schedule)
        self.assertIsNotNone(schedule.next_run_at)

        response = self.client.post(reverse('toggle-schedule', args=[schedule.id]))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        schedule.refresh_from_db()
        self.assertFalse(schedule.enabled)
        self.assertIsNone(schedule.next_run_at)

    def test_preview_lists_ist_times(self):
        response = self.client.post(
            reverse('preview-next-runs'),
            {'frequency': 'daily', 'hour': 9, 'minute': 45},
            format='json',
        )

        runs = response.json()['next_runs']
        self.assertEqual(len(runs), 5)
        for run in runs:
            nxt = _ist(datetime.datetime.fromisoformat(run))
            self.assertEqual((nxt.hour, nxt.minute), (9, 45))

    def test_a_bad_cron_expression_is_refused(self):
        response = self.client.post(
            reverse('save-schedule'),
            {'db_name': 'test_db', 'frequency': 'custom', 'cron_expression': '99 * * * *'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class WebWorkersDoNotSchedule(ConsoleAPITestCase):

    def test_app_startup_does_not_start_a_scheduler(self):
        from django.apps import apps

        with mock.patch('apscheduler.schedulers.base.BaseScheduler.start') as start:
            apps.get_app_config('api').ready()
        start.assert_not_called()


class SyncJobsTests(ConsoleAPITestCase):
    """The service reloads schedules from the database every minute."""

    def setUp(self):
        super().setUp()
        known_databases(self)
        self.sched = BackgroundScheduler(timezone=scheduler.SCHEDULE_TZ)

    def _jobs(self):
        return {job.id: job for job in self.sched.get_jobs()}

    def test_enabled_schedules_become_jobs_and_changes_are_picked_up(self):
        main = BackupSchedule.objects.create(db_name='erp_db', hour=12, minute=0)
        BackupSchedule.objects.create(db_name='off_db', enabled=False)

        scheduler.sync_jobs(self.sched)
        self.assertEqual(set(self._jobs()), {'backup_erp_db'})
        job = self._jobs()['backup_erp_db']
        self.assertEqual(job.kwargs, {'db_name': 'erp_db', 'schedule_id': str(main.id)})
        self.assertIn("hour='12'", str(job.trigger))

        # Edited on the Backups page: the job is replaced with the new time.
        main.hour = 3
        main.save()
        scheduler.sync_jobs(self.sched)
        self.assertIn("hour='3'", str(self._jobs()['backup_erp_db'].trigger))

        # Disabled, then deleted: the job goes away.
        main.enabled = False
        main.save()
        scheduler.sync_jobs(self.sched)
        self.assertEqual(self._jobs(), {})

    def test_an_unchanged_schedule_keeps_its_job(self):
        BackupSchedule.objects.create(db_name='erp_db', hour=12)
        scheduler.sync_jobs(self.sched)
        first = self._jobs()['backup_erp_db']

        with mock.patch.object(self.sched, 'add_job', wraps=self.sched.add_job) as add_job:
            scheduler.sync_jobs(self.sched)
        add_job.assert_not_called()
        self.assertIs(self._jobs()['backup_erp_db'].func, first.func)

    def test_a_broken_schedule_does_not_stop_the_others(self):
        BackupSchedule.objects.create(db_name='bad_db', frequency='custom', cron_expression='nonsense')
        BackupSchedule.objects.create(db_name='erp_db', hour=12)

        scheduler.sync_jobs(self.sched)

        self.assertEqual(set(self._jobs()), {'backup_erp_db'})


class RunScheduledBackupTests(ConsoleAPITestCase):

    def setUp(self):
        super().setUp()
        known_databases(self)
        self.schedule = BackupSchedule.objects.create(db_name='test_db', hour=12, retain_last_n=0)
        patcher = mock.patch('api.views.backups._get_db_config', return_value={
            'name': 'test_db_resolved', 'user': 'u', 'password': 'p', 'host': 'localhost', 'port': '5432',
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, **subprocess_kwargs):
        with mock.patch('subprocess.run', **subprocess_kwargs) as run:
            scheduler.run_scheduled_backup('test_db', str(self.schedule.id))
        self.schedule.refresh_from_db()
        return run

    def test_a_successful_run_records_the_backup_and_the_run_times(self):
        def fake_pg_dump(cmd, **kwargs):
            with open(cmd[cmd.index('-f') + 1], 'wb') as f:
                f.write(b'dump')
            return subprocess.CompletedProcess(cmd, 0, '', '')

        run = self._run(side_effect=fake_pg_dump)

        cmd = run.call_args[0][0]
        self.assertEqual(cmd[0], 'pg_dump')
        # The configured database name goes to pg_dump, not the stored text.
        self.assertEqual(cmd[-1], 'test_db_resolved')
        record = BackupRecord.objects.get(db_name='test_db')
        self.assertEqual(record.status, 'success')
        self.assertEqual(record.size_bytes, 4)
        self.addCleanup(lambda: os.path.exists(record.file_path) and os.remove(record.file_path))
        self.assertIsNotNone(self.schedule.last_run_at)
        nxt = _ist(self.schedule.next_run_at)
        self.assertEqual((nxt.hour, nxt.minute), (12, 0))

    def test_a_missing_pg_dump_is_recorded_as_a_failure(self):
        self._run(side_effect=FileNotFoundError(2, 'No such file or directory', 'pg_dump'))

        record = BackupRecord.objects.get(db_name='test_db')
        self.assertEqual(record.status, 'failed')
        self.assertIn('pg_dump', record.error_message)
        self.assertIsNotNone(self.schedule.last_run_at)
        self.assertIsNotNone(self.schedule.next_run_at)


class RunBackupSchedulerCommandTests(ConsoleAPITestCase):

    def setUp(self):
        super().setUp()
        self.lock_path = os.path.join(tempfile.mkdtemp(), 'scheduler.lock')

    def test_only_one_scheduler_can_run(self):
        held = scheduler.acquire_single_runner_lock(self.lock_path)
        self.assertIsNotNone(held)
        self.addCleanup(held.close)

        self.assertIsNone(scheduler.acquire_single_runner_lock(self.lock_path))
        with self.assertRaises(CommandError):
            call_command('run_backup_scheduler', lock_file=self.lock_path)

    def test_list_prints_schedules_with_their_next_run(self):
        BackupSchedule.objects.create(db_name='erp_db', hour=12)
        out = io.StringIO()

        call_command('run_backup_scheduler', list=True, stdout=out)

        self.assertIn('erp_db', out.getvalue())
        self.assertIn('12:00 IST', out.getvalue())


class ScheduleSafetyTests(ConsoleAPITestCase):
    """A schedule can only back up a configured database, at most hourly, and
    only an admin operator can change schedules."""

    def setUp(self):
        super().setUp()
        known_databases(self)

    def _save(self, **data):
        payload = {'db_name': 'test_db', 'frequency': 'daily', 'hour': 2, 'minute': 0}
        payload.update(data)
        return self.client.post(reverse('save-schedule'), payload, format='json')

    def test_an_unknown_database_cannot_be_scheduled(self):
        for name in ('host=evil.example dbname=x', '--file=/etc/passwd', 'not_configured'):
            with self.subTest(name=name):
                response = self._save(db_name=name)
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(BackupSchedule.objects.exists())

    def test_a_stored_unknown_database_is_skipped_at_run_time(self):
        schedule = BackupSchedule.objects.create(db_name='host=evil.example dbname=x', hour=2)

        with mock.patch('subprocess.run') as run:
            scheduler.run_scheduled_backup(schedule.db_name, str(schedule.id))
        run.assert_not_called()

        sched = BackgroundScheduler(timezone=scheduler.SCHEDULE_TZ)
        scheduler.sync_jobs(sched)
        self.assertEqual(sched.get_jobs(), [])

    def test_backups_run_at_most_hourly(self):
        for cron in ('* * * * *', '*/30 * * * *', '0,30 2 * * *'):
            with self.subTest(cron=cron):
                response = self._save(frequency='custom', cron_expression=cron)
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.content)
                self.assertIn('hour', response.json()['error'])
        self.assertFalse(BackupSchedule.objects.exists())

        self.assertEqual(self._save(frequency='custom', cron_expression='0 */6 * * *').status_code, 201)

    def test_retention_must_be_a_non_negative_number(self):
        for bad in (-1, 'many'):
            with self.subTest(retain_last_n=bad):
                self.assertEqual(self._save(retain_last_n=bad).status_code, status.HTTP_400_BAD_REQUEST)

    def test_only_admin_operators_change_schedules(self):
        from django.contrib.auth.models import User

        schedule = BackupSchedule.objects.create(db_name='test_db', hour=2)
        viewer = User.objects.create_user(username='viewer', password='x', is_staff=False)
        self.client.force_authenticate(user=viewer)

        self.assertEqual(self._save().status_code, status.HTTP_403_FORBIDDEN)
        response = self.client.post(reverse('toggle-schedule', args=[schedule.id]))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        schedule.refresh_from_db()
        self.assertTrue(schedule.enabled)
