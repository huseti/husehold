import io
import json
import os
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import MagicMock, patch

import requests
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone as dj_timezone
from rest_framework.test import APIClient

from .models import (
    HouseholdMember, HouseholdSettings, HouseholdTaskDefinition, HouseholdTaskInstance, HouseholdTaskEvent,
    CookingPlanConfig, CookingPlanEntry, Ingredient, IngredientCategory, Label, MealEvent, MealTimeCategory, NotificationPreference,
    PurchaseRecord, Recipe, RecipeRating, ShoppingList, ShoppingListItem, UnitOfMeasure, Voucher, VoucherRedemption,
    PackingList, PackingListParticipant, PackingListItem, PackingBucket, PackingBucketItem,
    GoogleCalendarLink, CalendarEvent, ApiUsageRecord, IngredientAlias, RecipeIngredient, JobRun,
)
from .services.task_generation import generate_instances_for_range
from .services import analytics as analytics_service
from .services import google_calendar as google_calendar_service
from .services import ingredient_categorization as categorization_service
from .services import ingredient_units as units_service
from .services import jobs as jobs_service
from .services import recipe_import as recipe_import_service
from .services import social_recipe_import
from .services import api_usage as api_usage_service


class HouseholdSettingsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_get_creates_default_on_first_access(self):
        response = self.client.get('/api/household-settings/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['household_name'], 'Our Household')
        self.assertEqual(HouseholdSettings.objects.count(), 1)

    def test_patch_updates_name_and_reuses_singleton(self):
        self.client.get('/api/household-settings/')
        response = self.client.patch('/api/household-settings/', {'household_name': 'The Smiths'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['household_name'], 'The Smiths')
        self.assertEqual(HouseholdSettings.objects.count(), 1)

    def test_patch_rejects_unknown_timezone(self):
        response = self.client.patch('/api/household-settings/', {'timezone': 'Not/A_Real_Zone'})

        self.assertEqual(response.status_code, 400)

    def test_patch_accepts_valid_timezone(self):
        response = self.client.patch('/api/household-settings/', {'timezone': 'America/New_York'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['timezone'], 'America/New_York')


class HouseholdTimezoneMiddlewareTests(TestCase):
    def test_activates_configured_household_timezone_during_the_request(self):
        from django.utils import timezone as dj_timezone
        from .middleware import HouseholdTimezoneMiddleware

        HouseholdSettings.objects.create(pk=1, timezone='America/New_York')

        seen = {}

        def get_response(request):
            seen['tz'] = str(dj_timezone.get_current_timezone())
            return 'ok'

        middleware = HouseholdTimezoneMiddleware(get_response)
        middleware(request=object())

        self.assertEqual(seen['tz'], 'America/New_York')
        # Deactivated again afterwards, back to the settings.py default.
        self.assertEqual(str(dj_timezone.get_current_timezone()), 'Europe/Berlin')

    def test_falls_back_to_default_when_unconfigured(self):
        from django.utils import timezone as dj_timezone
        from .middleware import HouseholdTimezoneMiddleware

        seen = {}

        def get_response(request):
            seen['tz'] = str(dj_timezone.get_current_timezone())
            return 'ok'

        middleware = HouseholdTimezoneMiddleware(get_response)
        middleware(request=object())

        self.assertEqual(seen['tz'], 'Europe/Berlin')


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class HouseholdMemberAvatarTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.member = HouseholdMember.objects.create(user=self.user, role='member')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _tiny_png(self):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        buffer = io.BytesIO()
        Image.new('RGB', (2, 2), color='red').save(buffer, format='PNG')
        return SimpleUploadedFile('avatar.png', buffer.getvalue(), content_type='image/png')

    def test_upload_avatar_via_patch(self):
        response = self.client.patch(f'/api/members/{self.member.id}/', {'avatar': self._tiny_png()}, format='multipart')

        self.assertEqual(response.status_code, 200, response.data)
        self.member.refresh_from_db()
        self.assertTrue(self.member.avatar)

    def test_replacing_avatar_deletes_previous_file(self):
        self.client.patch(f'/api/members/{self.member.id}/', {'avatar': self._tiny_png()}, format='multipart')
        self.member.refresh_from_db()
        old_name = self.member.avatar.name
        storage = self.member.avatar.storage
        self.assertTrue(storage.exists(old_name))

        self.client.patch(f'/api/members/{self.member.id}/', {'avatar': self._tiny_png()}, format='multipart')
        self.member.refresh_from_db()

        self.assertNotEqual(self.member.avatar.name, old_name)
        self.assertFalse(storage.exists(old_name))
        self.assertTrue(storage.exists(self.member.avatar.name))

    def test_patch_without_avatar_keeps_existing_file(self):
        self.client.patch(f'/api/members/{self.member.id}/', {'avatar': self._tiny_png()}, format='multipart')
        self.member.refresh_from_db()
        name = self.member.avatar.name

        self.client.patch(f'/api/members/{self.member.id}/', {'color_hex': '#123456'}, format='json')
        self.member.refresh_from_db()

        self.assertEqual(self.member.avatar.name, name)
        self.assertTrue(self.member.avatar.storage.exists(name))

    def test_cleanup_orphan_avatars_command(self):
        from django.core.management import call_command

        self.client.patch(f'/api/members/{self.member.id}/', {'avatar': self._tiny_png()}, format='multipart')
        self.member.refresh_from_db()
        storage = self.member.avatar.storage
        orphan = storage.save('avatars/orphan.png', self._tiny_png())

        call_command('cleanup_orphan_avatars', stdout=io.StringIO())
        self.assertTrue(storage.exists(orphan))  # dry run by default

        call_command('cleanup_orphan_avatars', '--delete', stdout=io.StringIO())
        self.assertFalse(storage.exists(orphan))
        self.assertTrue(storage.exists(self.member.avatar.name))

    def test_delete_avatar_clears_it_back_to_default(self):
        self.client.patch(f'/api/members/{self.member.id}/', {'avatar': self._tiny_png()}, format='multipart')
        self.member.refresh_from_db()
        self.assertTrue(self.member.avatar)

        response = self.client.delete(f'/api/members/{self.member.id}/avatar/')

        self.assertEqual(response.status_code, 200, response.data)
        self.member.refresh_from_db()
        self.assertFalse(self.member.avatar)

    def test_me_endpoint_returns_own_member_record(self):
        response = self.client.get('/api/members/me/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['id'], self.member.id)

    def test_me_endpoint_404_without_member_record(self):
        other = User.objects.create_user(username='ghost', password='pw')
        client = APIClient()
        client.force_authenticate(user=other)

        response = client.get('/api/members/me/')

        self.assertEqual(response.status_code, 404)


class TaskGenerationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')

    def test_weekly_recurrence_generates_one_instance_per_week(self):
        definition = HouseholdTaskDefinition.objects.create(
            title='Take out trash',
            starts_on=date(2026, 1, 5),  # a Monday
            recurrence_rule='FREQ=WEEKLY;BYDAY=MO',
            assignment_mode='fixed',
            default_assignee=self.user,
        )

        created = generate_instances_for_range(date(2026, 9, 14), date(2026, 9, 28))

        self.assertEqual(len(created), 3)
        dates = sorted(i.scheduled_date for i in created)
        self.assertEqual(dates, [date(2026, 9, 14), date(2026, 9, 21), date(2026, 9, 28)])
        self.assertTrue(all(i.assigned_to == self.user for i in created))
        self.assertTrue(all(not i.is_in_backlog for i in created))

    def test_created_at_is_monday_of_the_occurrences_week_not_real_time(self):
        HouseholdTaskDefinition.objects.create(
            title='Water plants',
            starts_on=date(2026, 9, 14),
            recurrence_rule='FREQ=WEEKLY;BYDAY=WE',  # Wednesday, not Monday
        )

        created = generate_instances_for_range(date(2026, 9, 16), date(2026, 9, 16))

        instance = created[0]
        self.assertEqual(instance.scheduled_date, date(2026, 9, 16))  # the Wednesday
        self.assertEqual(dj_timezone.localtime(instance.created_at).date(), date(2026, 9, 14))  # Monday of that week

    def test_first_monday_of_month_recurrence(self):
        HouseholdTaskDefinition.objects.create(
            title='Deep clean bathroom',
            starts_on=date(2026, 1, 1),
            recurrence_rule='FREQ=MONTHLY;BYDAY=1MO',
        )

        created = generate_instances_for_range(date(2026, 9, 1), date(2026, 12, 31))

        dates = sorted(i.scheduled_date for i in created)
        self.assertEqual(dates, [date(2026, 9, 7), date(2026, 10, 5), date(2026, 11, 2), date(2026, 12, 7)])

    def test_none_assignment_mode_leaves_instances_unassigned(self):
        HouseholdTaskDefinition.objects.create(
            title='Water plants',
            starts_on=date(2026, 9, 14),
            recurrence_rule='FREQ=WEEKLY;BYDAY=MO',
            assignment_mode='none',
        )

        created = generate_instances_for_range(date(2026, 9, 14), date(2026, 9, 14))

        self.assertIsNone(created[0].assigned_to)

    def test_has_preferred_day_false_lands_in_backlog(self):
        HouseholdTaskDefinition.objects.create(
            title='Whenever chore',
            starts_on=date(2026, 9, 14),
            recurrence_rule='FREQ=WEEKLY',
            has_preferred_day=False,
        )

        created = generate_instances_for_range(date(2026, 9, 14), date(2026, 9, 14))

        self.assertTrue(created[0].is_in_backlog)

    def test_alternating_assignment_mode_rotates_between_members(self):
        other = User.objects.create_user(username='partner', password='pw')
        HouseholdMember.objects.create(user=self.user, role='member')
        HouseholdMember.objects.create(user=other, role='member')

        HouseholdTaskDefinition.objects.create(
            title='Take out trash',
            starts_on=date(2026, 9, 14),
            recurrence_rule='FREQ=WEEKLY;BYDAY=MO',
            assignment_mode='alternating',
        )

        created = generate_instances_for_range(date(2026, 9, 14), date(2026, 10, 5))

        assignees = [i.assigned_to for i in sorted(created, key=lambda i: i.scheduled_date)]
        self.assertEqual(assignees, [self.user, other, self.user, other])

    def test_alternating_skips_dont_advance_rotation(self):
        """If an occurrence is skipped, the same person keeps it next time
        instead of the rotation moving on to the other member."""
        other = User.objects.create_user(username='partner', password='pw')
        HouseholdMember.objects.create(user=self.user, role='member')
        HouseholdMember.objects.create(user=other, role='member')

        definition = HouseholdTaskDefinition.objects.create(
            title='Take out trash',
            starts_on=date(2026, 9, 14),
            recurrence_rule='FREQ=WEEKLY;BYDAY=MO',
            assignment_mode='alternating',
        )

        # Week 1 generates for self.user (first member).
        generate_instances_for_range(date(2026, 9, 14), date(2026, 9, 14))
        week1 = HouseholdTaskInstance.objects.get(occurrence_date=date(2026, 9, 14))
        self.assertEqual(week1.assigned_to, self.user)

        # Skip week 1's occurrence, then generate week 2.
        week1.status = 'skipped'
        week1.save()
        generate_instances_for_range(date(2026, 9, 21), date(2026, 9, 21))
        week2 = HouseholdTaskInstance.objects.get(occurrence_date=date(2026, 9, 21))

        self.assertEqual(week2.assigned_to, self.user)  # not other -- rotation didn't advance

    def test_alternating_skip_retroactively_fixes_an_already_generated_next_occurrence(self):
        """Weekly planning mode can generate several weeks in one request,
        before a skip happens -- the next occurrence would already be
        resolved under the old rotation by then. skip() must correct it,
        not just affect occurrences generated afterwards."""
        other = User.objects.create_user(username='partner', password='pw')
        HouseholdMember.objects.create(user=self.user, role='member')
        HouseholdMember.objects.create(user=other, role='member')

        HouseholdTaskDefinition.objects.create(
            title='Take out trash',
            starts_on=date(2026, 9, 14),
            recurrence_rule='FREQ=WEEKLY;BYDAY=MO',
            assignment_mode='alternating',
        )

        # Both weeks generated in one go, as planning mode would -- week 2
        # gets resolved to `other` under the normal rotation, before any skip.
        generate_instances_for_range(date(2026, 9, 14), date(2026, 9, 21))
        week1 = HouseholdTaskInstance.objects.get(occurrence_date=date(2026, 9, 14))
        week2 = HouseholdTaskInstance.objects.get(occurrence_date=date(2026, 9, 21))
        self.assertEqual(week1.assigned_to, self.user)
        self.assertEqual(week2.assigned_to, other)

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(f'/api/task-instances/{week1.id}/skip/')

        self.assertEqual(response.status_code, 200)
        week2.refresh_from_db()
        self.assertEqual(week2.assigned_to, self.user)  # corrected retroactively

    def test_generation_is_idempotent(self):
        HouseholdTaskDefinition.objects.create(
            title='Water plants',
            starts_on=date(2026, 1, 1),
            recurrence_rule='FREQ=WEEKLY;BYDAY=MO',
        )

        generate_instances_for_range(date(2026, 9, 1), date(2026, 9, 30))
        second_run = generate_instances_for_range(date(2026, 9, 1), date(2026, 9, 30))

        self.assertEqual(len(second_run), 0)
        self.assertEqual(HouseholdTaskInstance.objects.count(), 4)  # Sep 7, 14, 21, 28

    def test_postponing_an_instance_does_not_cause_a_duplicate_on_regeneration(self):
        """Regression test for the drag-and-drop duplication bug: moving an
        instance's scheduled_date away from its natural occurrence_date must
        not make the generator think that slot is unfulfilled again."""
        definition = HouseholdTaskDefinition.objects.create(
            title='Take out trash',
            starts_on=date(2026, 9, 14),
            recurrence_rule='FREQ=WEEKLY;BYDAY=MO',
        )

        generate_instances_for_range(date(2026, 9, 14), date(2026, 9, 20))
        instance = HouseholdTaskInstance.objects.get(definition=definition)
        instance.scheduled_date = date(2026, 9, 16)  # drag Monday's task to Wednesday
        instance.save()

        # Re-fetching the same week (as the frontend does on every load)
        # must not regenerate a fresh instance for the original Monday slot.
        generate_instances_for_range(date(2026, 9, 14), date(2026, 9, 20))

        self.assertEqual(HouseholdTaskInstance.objects.filter(definition=definition).count(), 1)

    def test_creating_an_instance_logs_a_created_event(self):
        HouseholdTaskDefinition.objects.create(
            title='Water plants',
            starts_on=date(2026, 1, 1),
            recurrence_rule='FREQ=WEEKLY;BYDAY=MO',
        )

        generate_instances_for_range(date(2026, 9, 14), date(2026, 9, 14))

        instance = HouseholdTaskInstance.objects.get(scheduled_date=date(2026, 9, 14))
        self.assertEqual(instance.events.count(), 1)
        self.assertEqual(instance.events.first().event_type, 'created')


class TaskInstanceListEndpointTests(TestCase):
    """Regression test: the list endpoint receives start/end as query-string
    text, not date objects -- generate_instances_for_range() requires real
    date objects, so this exercises the actual HTTP path instead of calling
    the service function directly (which is how the other tests missed this)."""

    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        HouseholdTaskDefinition.objects.create(
            title='Take out trash',
            starts_on=date(2026, 9, 14),
            recurrence_rule='FREQ=WEEKLY;BYDAY=MO',
        )

    def test_list_with_start_end_query_params_generates_and_returns_instances(self):
        response = self.client.get('/api/task-instances/', {'start': '2026-09-14', 'end': '2026-09-20'})

        self.assertEqual(response.status_code, 200)
        results = response.data.get('results', response.data)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['scheduled_date'], '2026-09-14')

    def test_instance_exposes_definition_system_action(self):
        """The frontend needs this to override a system task's displayed
        title/icon with a translated label instead of the raw stored text."""
        HouseholdTaskDefinition.objects.create(
            title='Weekly Household Planning',
            starts_on=date(2026, 9, 13),
            recurrence_rule='FREQ=WEEKLY;BYDAY=SU',
            system_action='weekly_household_planning',
        )

        response = self.client.get('/api/task-instances/', {'start': '2026-09-13', 'end': '2026-09-20'})

        results = response.data.get('results', response.data)
        planning_row = next(r for r in results if r['system_action'] == 'weekly_household_planning')
        self.assertIsNotNone(planning_row)


class TaskInstanceActionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.other = User.objects.create_user(username='partner', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.definition = HouseholdTaskDefinition.objects.create(
            title='Take out trash',
            starts_on=date(2026, 9, 14),
            recurrence_rule='FREQ=WEEKLY;BYDAY=MO',
            default_assignee=self.user,
        )
        self.instance = HouseholdTaskInstance.objects.create(
            definition=self.definition, occurrence_date=date(2026, 9, 14),
            scheduled_date=date(2026, 9, 14), assigned_to=self.user,
        )

    def test_snooze_freezes_original_in_place_and_creates_open_copy_in_backlog(self):
        response = self.client.post(f'/api/task-instances/{self.instance.id}/snooze/')

        self.assertEqual(response.status_code, 200)
        self.instance.refresh_from_db()
        # Original stays exactly where it was, just marked snoozed.
        self.assertEqual(self.instance.status, 'snoozed')
        self.assertFalse(self.instance.is_in_backlog)
        self.assertEqual(self.instance.scheduled_date, date(2026, 9, 14))
        self.assertEqual(self.instance.occurrence_date, date(2026, 9, 14))
        self.assertEqual(self.instance.events.filter(event_type='snoozed', actor=self.user).count(), 1)

        # A separate, fully-open copy lands in next week's backlog.
        copy = HouseholdTaskInstance.objects.exclude(id=self.instance.id).get()
        self.assertIsNone(copy.definition)
        self.assertEqual(copy.standalone_title, 'Take out trash')
        self.assertEqual(copy.status, 'pending')
        self.assertTrue(copy.is_in_backlog)
        self.assertEqual(copy.scheduled_date, date(2026, 9, 21))
        self.assertEqual(copy.assigned_to, self.instance.assigned_to)
        self.assertEqual(copy.events.filter(event_type='snoozed').count(), 1)
        # localtime() first: a freshly-queried aware datetime comes back
        # from the DB normalized to UTC, so .date() alone would reflect the
        # UTC calendar day, not the day it was actually set to.
        self.assertEqual(dj_timezone.localtime(copy.created_at).date(), date(2026, 9, 21))
        self.assertEqual(copy.system_action, self.instance.system_action)
        self.assertEqual(copy.origin_instance, self.instance)

    def test_snooze_copy_of_a_system_task_carries_its_system_action(self):
        """Regression test: a snoozed system task (e.g. weekly planning)
        must still be recognized as that system task after being snoozed,
        so the frontend translates its title instead of showing the raw
        stored (English) text -- system_action lives on the copy itself
        now, since the copy has no definition to look it up through."""
        definition = HouseholdTaskDefinition.objects.create(
            title='Weekly Household Planning',
            starts_on=date(2026, 9, 13),
            recurrence_rule='FREQ=WEEKLY;BYDAY=SU',
            system_action='weekly_household_planning',
        )
        instance = HouseholdTaskInstance.objects.create(
            definition=definition, occurrence_date=date(2026, 9, 13), scheduled_date=date(2026, 9, 13),
            system_action=definition.system_action,
        )

        self.client.post(f'/api/task-instances/{instance.id}/snooze/')

        copy = HouseholdTaskInstance.objects.get(origin_instance=instance)
        self.assertEqual(copy.system_action, 'weekly_household_planning')

    def test_reopen_after_snooze_deletes_the_untouched_copy(self):
        self.client.post(f'/api/task-instances/{self.instance.id}/snooze/')
        copy = HouseholdTaskInstance.objects.get(origin_instance=self.instance)

        self.client.post(f'/api/task-instances/{self.instance.id}/reopen/')

        self.assertFalse(HouseholdTaskInstance.objects.filter(id=copy.id).exists())

    def test_reopen_after_snooze_keeps_a_copy_thats_already_been_acted_on(self):
        self.client.post(f'/api/task-instances/{self.instance.id}/snooze/')
        copy = HouseholdTaskInstance.objects.get(origin_instance=self.instance)
        copy.status = 'done'
        copy.save()

        self.client.post(f'/api/task-instances/{self.instance.id}/reopen/')

        self.assertTrue(HouseholdTaskInstance.objects.filter(id=copy.id).exists())

    def test_skip_sets_status_and_logs_event(self):
        response = self.client.post(f'/api/task-instances/{self.instance.id}/skip/')

        self.assertEqual(response.status_code, 200)
        self.instance.refresh_from_db()
        self.assertEqual(self.instance.status, 'skipped')
        self.assertEqual(self.instance.events.filter(event_type='skipped', actor=self.user).count(), 1)

    def test_reopen_undoes_skip(self):
        self.client.post(f'/api/task-instances/{self.instance.id}/skip/')

        response = self.client.post(f'/api/task-instances/{self.instance.id}/reopen/')

        self.assertEqual(response.status_code, 200)
        self.instance.refresh_from_db()
        self.assertEqual(self.instance.status, 'pending')
        self.assertEqual(self.instance.events.filter(event_type='reopened').count(), 1)

    def test_reopen_undoes_complete(self):
        self.client.post(f'/api/task-instances/{self.instance.id}/complete/')

        response = self.client.post(f'/api/task-instances/{self.instance.id}/reopen/')

        self.assertEqual(response.status_code, 200)
        self.instance.refresh_from_db()
        self.assertEqual(self.instance.status, 'pending')
        self.assertIsNone(self.instance.completed_at)

    def test_reopen_undoes_snooze_on_the_frozen_original(self):
        self.client.post(f'/api/task-instances/{self.instance.id}/snooze/')

        response = self.client.post(f'/api/task-instances/{self.instance.id}/reopen/')

        self.assertEqual(response.status_code, 200)
        self.instance.refresh_from_db()
        self.assertEqual(self.instance.status, 'pending')
        self.assertFalse(self.instance.is_in_backlog)
        self.assertEqual(self.instance.scheduled_date, date(2026, 9, 14))

    def test_reassign_changes_assignee_and_logs_event(self):
        response = self.client.post(
            f'/api/task-instances/{self.instance.id}/reassign/', {'assigned_to': self.other.id},
        )

        self.assertEqual(response.status_code, 200)
        self.instance.refresh_from_db()
        self.assertEqual(self.instance.assigned_to, self.other)
        self.assertEqual(self.instance.events.filter(event_type='reassigned').count(), 1)

    def test_delete_instance(self):
        response = self.client.delete(f'/api/task-instances/{self.instance.id}/')

        self.assertEqual(response.status_code, 204)
        self.assertFalse(HouseholdTaskInstance.objects.filter(id=self.instance.id).exists())

    def test_postpone_changes_scheduled_date_but_not_occurrence_date(self):
        response = self.client.post(
            f'/api/task-instances/{self.instance.id}/postpone/', {'scheduled_date': '2026-09-16'},
        )

        self.assertEqual(response.status_code, 200)
        self.instance.refresh_from_db()
        self.assertEqual(self.instance.scheduled_date, date(2026, 9, 16))
        self.assertEqual(self.instance.occurrence_date, date(2026, 9, 14))
        self.assertFalse(self.instance.is_in_backlog)
        self.assertEqual(self.instance.events.filter(event_type='postponed').count(), 1)

    def test_postpone_with_is_in_backlog_moves_to_backlog_without_changing_date(self):
        response = self.client.post(
            f'/api/task-instances/{self.instance.id}/postpone/', {'is_in_backlog': True},
        )

        self.assertEqual(response.status_code, 200)
        self.instance.refresh_from_db()
        self.assertTrue(self.instance.is_in_backlog)
        self.assertEqual(self.instance.scheduled_date, date(2026, 9, 14))  # unchanged

    def test_complete_sets_status_and_timestamp(self):
        response = self.client.post(f'/api/task-instances/{self.instance.id}/complete/')

        self.assertEqual(response.status_code, 200)
        self.instance.refresh_from_db()
        self.assertEqual(self.instance.status, 'done')
        self.assertIsNotNone(self.instance.completed_at)
        self.assertEqual(self.instance.events.filter(event_type='completed').count(), 1)

    def test_unauthenticated_request_is_rejected(self):
        anonymous_client = APIClient()
        response = anonymous_client.post(f'/api/task-instances/{self.instance.id}/complete/')

        self.assertEqual(response.status_code, 401)


class StandaloneTaskTests(TestCase):
    """One-off tasks created directly via the '+' button, not tied to any
    recurring HouseholdTaskDefinition."""

    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_create_standalone_task_with_a_day(self):
        response = self.client.post('/api/task-instances/', {
            'standalone_title': 'Pick up package',
            'standalone_icon': 'other',
            'scheduled_date': '2026-09-16',
            'assigned_to': self.user.id,
        })

        self.assertEqual(response.status_code, 201, response.data)
        instance = HouseholdTaskInstance.objects.get(id=response.data['id'])
        self.assertIsNone(instance.definition)
        self.assertEqual(instance.occurrence_date, date(2026, 9, 16))
        self.assertEqual(response.data['title'], 'Pick up package')
        self.assertEqual(instance.created_by, self.user)
        self.assertEqual(response.data['created_by_username'], 'tim')
        # Manually created tasks get the real creation moment, unlike
        # auto-generated ones (which get Monday-of-the-occurrence's-week).
        self.assertEqual(dj_timezone.localtime(instance.created_at).date(), dj_timezone.localdate())

    def test_icon_accepts_any_phosphor_name_but_not_arbitrary_text(self):
        def create(icon):
            return self.client.post('/api/task-instances/', {
                'standalone_title': 'Vacuum', 'standalone_icon': icon,
                'scheduled_date': '2026-09-16', 'assigned_to': self.user.id,
            })

        phosphor = create('ArrowsCounterClockwise')
        invalid = create('<svg onload=x>')

        self.assertEqual(phosphor.status_code, 201, phosphor.data)
        self.assertEqual(phosphor.data['icon'], 'ArrowsCounterClockwise')
        self.assertEqual(invalid.status_code, 400)

    def test_create_standalone_task_without_a_day_goes_to_backlog(self):
        response = self.client.post('/api/task-instances/', {
            'standalone_title': 'Fix the shelf',
            'standalone_icon': 'tool',
            'scheduled_date': '2026-09-14',
            'is_in_backlog': True,
            'assigned_to': '',
        })

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data['is_in_backlog'])
        self.assertIsNone(response.data['assigned_to'])


class TaskDefinitionDeletionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.definition = HouseholdTaskDefinition.objects.create(
            title='Take out trash',
            starts_on=date(2026, 9, 14),
            recurrence_rule='FREQ=WEEKLY;BYDAY=MO',
        )

    def test_delete_without_instances_succeeds_immediately(self):
        response = self.client.delete(f'/api/task-definitions/{self.definition.id}/')

        self.assertEqual(response.status_code, 204)
        self.assertFalse(HouseholdTaskDefinition.objects.filter(id=self.definition.id).exists())

    def test_delete_with_instances_requires_confirmation(self):
        HouseholdTaskInstance.objects.create(
            definition=self.definition, occurrence_date=date(2026, 9, 14), scheduled_date=date(2026, 9, 14),
        )

        response = self.client.delete(f'/api/task-definitions/{self.definition.id}/')

        self.assertEqual(response.status_code, 409)
        self.assertTrue(response.data['requires_confirmation'])
        self.assertEqual(response.data['instance_count'], 1)
        self.assertTrue(HouseholdTaskDefinition.objects.filter(id=self.definition.id).exists())

    def test_delete_with_confirm_flag_removes_definition_and_instances(self):
        instance = HouseholdTaskInstance.objects.create(
            definition=self.definition, occurrence_date=date(2026, 9, 14), scheduled_date=date(2026, 9, 14),
        )

        response = self.client.delete(f'/api/task-definitions/{self.definition.id}/?confirm=true')

        self.assertEqual(response.status_code, 204)
        self.assertFalse(HouseholdTaskDefinition.objects.filter(id=self.definition.id).exists())
        self.assertFalse(HouseholdTaskInstance.objects.filter(id=instance.id).exists())


class RecipeApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.other = User.objects.create_user(username='anna', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.gram = UnitOfMeasure.objects.get(abbreviation_de='g')

    def _create(self, **extra):
        payload = {
            'title': 'Spaghetti', 'servings': 2,
            'ingredients': [
                {'ingredient_name': 'Spaghetti', 'quantity': '200', 'unit': self.gram.id},
                {'ingredient_name': 'Salz'},
            ],
            **extra,
        }
        return self.client.post('/api/recipes/', payload, format='json')

    def test_seed_data_present(self):
        self.assertTrue(Label.objects.filter(name_de='Schnell').exists())
        self.assertEqual(MealTimeCategory.objects.count(), 4)
        self.assertTrue(ShoppingList.objects.filter(is_favorite_for_cooking_plan=True).exists())

    def test_create_builds_ingredients_and_reuses_case_insensitively(self):
        first = self._create()
        second = self.client.post('/api/recipes/', {
            'title': 'Salat', 'ingredients': [{'ingredient_name': 'salz'}],
        }, format='json')

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 201)
        self.assertEqual(Ingredient.objects.filter(name__iexact='salz').count(), 1)
        self.assertEqual(first.data['ingredients'][0]['unit_name'], 'g')
        self.assertIsNone(first.data['ingredients'][1]['quantity'])

    def test_patch_without_ingredients_keeps_them_but_with_replaces(self):
        recipe_id = self._create().data['id']

        self.client.patch(f'/api/recipes/{recipe_id}/', {'title': 'Nudeln'}, format='json')
        self.assertEqual(Recipe.objects.get(pk=recipe_id).ingredients.count(), 2)

        self.client.patch(f'/api/recipes/{recipe_id}/', {
            'ingredients': [{'ingredient_name': 'Pfeffer'}],
        }, format='json')
        lines = Recipe.objects.get(pk=recipe_id).ingredients.all()
        self.assertEqual([line.ingredient.name for line in lines], ['Pfeffer'])

    def test_filters_by_query_label_and_category(self):
        label = Label.objects.get(name_de='Schnell')
        category = MealTimeCategory.objects.get(name_de='Abendessen')
        self._create(labels=[label.id], categories=[category.id])
        self.client.post('/api/recipes/', {'title': 'Kuchen'}, format='json')

        def titles(query):
            return [r['title'] for r in self.client.get(f'/api/recipes/?{query}').data['results']]

        self.assertEqual(titles(f'label={label.id}'), ['Spaghetti'])
        self.assertEqual(titles(f'category={category.id}'), ['Spaghetti'])
        self.assertEqual(titles('q=kuch'), ['Kuchen'])
        self.assertEqual(titles('q=salz'), ['Spaghetti'])

    def test_rating_average_my_rating_and_clear(self):
        recipe_id = self._create().data['id']
        self.client.post(f'/api/recipes/{recipe_id}/rate/', {'score': 5})
        other = APIClient()
        other.force_authenticate(user=self.other)
        response = other.post(f'/api/recipes/{recipe_id}/rate/', {'score': 2})

        self.assertEqual(response.data['average_rating'], 3.5)
        self.assertEqual(response.data['my_rating'], 2)
        self.assertEqual(len(response.data['ratings']), 2)

        # Re-rating changes the caller's own row rather than adding one.
        self.client.post(f'/api/recipes/{recipe_id}/rate/', {'score': 3})
        self.assertEqual(RecipeRating.objects.filter(recipe_id=recipe_id).count(), 2)

        cleared = self.client.delete(f'/api/recipes/{recipe_id}/rate/')
        self.assertIsNone(cleared.data['my_rating'])
        self.assertEqual(cleared.data['average_rating'], 2.0)

    def test_rating_rejects_out_of_range(self):
        recipe_id = self._create().data['id']

        self.assertEqual(self.client.post(f'/api/recipes/{recipe_id}/rate/', {'score': 6}).status_code, 400)
        self.assertEqual(self.client.post(f'/api/recipes/{recipe_id}/rate/', {'score': 'x'}).status_code, 400)

    def test_deleting_unit_or_ingredient_in_use_is_409(self):
        self._create()
        ingredient = Ingredient.objects.get(name='Spaghetti')

        self.assertEqual(self.client.delete(f'/api/units/{self.gram.id}/').status_code, 409)
        self.assertEqual(self.client.delete(f'/api/ingredients/{ingredient.id}/').status_code, 409)

    def test_duplicate_label_name_rejected_case_insensitively(self):
        response = self.client.post('/api/labels/', {'name_de': 'schnell', 'color_hex': '#111111'})

        self.assertEqual(response.status_code, 400)


class ShoppingApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.other = User.objects.create_user(username='anna', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.other_client = APIClient()
        self.other_client.force_authenticate(user=self.other)

    def test_only_one_favorite_list(self):
        new_id = self.client.post('/api/shopping-lists/', {
            'name': 'Baumarkt', 'is_favorite_for_cooking_plan': True,
        }, format='json').data['id']

        favorites = ShoppingList.objects.filter(is_favorite_for_cooking_plan=True)
        self.assertEqual([f.id for f in favorites], [new_id])

    def test_restricted_list_hidden_from_others_and_includes_creator(self):
        response = self.client.post('/api/shopping-lists/', {
            'name': 'Geschenke', 'visible_to': [self.user.id],
        }, format='json')
        list_id = response.data['id']

        mine = [item['id'] for item in self.client.get('/api/shopping-lists/').data['results']]
        theirs = [item['id'] for item in self.other_client.get('/api/shopping-lists/').data['results']]
        self.assertIn(list_id, mine)
        self.assertNotIn(list_id, theirs)
        self.assertEqual(self.other_client.get(f'/api/shopping-lists/{list_id}/').status_code, 404)

    def test_creator_is_added_when_they_forget_themselves(self):
        response = self.client.post('/api/shopping-lists/', {
            'name': 'Geheim', 'visible_to': [self.other.id],
        }, format='json')

        self.assertCountEqual(response.data['visible_to'], [self.user.id, self.other.id])

    def test_cannot_add_item_to_hidden_list_or_toggle_its_items(self):
        hidden = ShoppingList.objects.create(name='Privat')
        hidden.visible_to.add(self.user)
        item = ShoppingListItem.objects.create(shopping_list=hidden, title='Geheim', created_by=self.user)

        add = self.other_client.post('/api/shopping/', {'shopping_list': hidden.id, 'title': 'x'}, format='json')
        toggle = self.other_client.post('/api/shopping/toggle_completed/', {'id': item.id}, format='json')

        self.assertEqual(add.status_code, 400)
        self.assertEqual(toggle.status_code, 404)

    def test_item_with_quantity_unit_and_ingredient_autolink(self):
        shopping_list = ShoppingList.objects.first()
        milk = Ingredient.objects.create(name='Milch')
        litre = UnitOfMeasure.objects.get(abbreviation_de='l')

        response = self.client.post('/api/shopping/', {
            'shopping_list': shopping_list.id, 'title': 'milch', 'quantity': '2', 'unit': litre.id,
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['ingredient'], milk.id)
        self.assertEqual(response.data['unit_name'], 'l')
        self.assertEqual(response.data['source'], 'manual')

    def test_filter_by_list_and_clear_completed(self):
        first = ShoppingList.objects.first()
        second = ShoppingList.objects.create(name='Drogerie')
        ShoppingListItem.objects.create(shopping_list=first, title='a', is_completed=True)
        ShoppingListItem.objects.create(shopping_list=first, title='b')
        ShoppingListItem.objects.create(shopping_list=second, title='c', is_completed=True)

        listed = self.client.get(f'/api/shopping/?list={first.id}').data['results']
        cleared = self.client.post(f'/api/shopping-lists/{first.id}/clear-completed/')

        self.assertEqual(len(listed), 2)
        self.assertEqual(cleared.data['deleted'], 1)
        self.assertEqual(second.items.count(), 1)

    def test_item_quantity_unit_and_title_are_editable(self):
        shopping_list = ShoppingList.objects.first()
        litre = UnitOfMeasure.objects.get(abbreviation_de='l')
        item = ShoppingListItem.objects.create(
            shopping_list=shopping_list, title='Milch', quantity='1', unit=litre, created_by=self.user,
        )

        response = self.client.patch(f'/api/shopping/{item.id}/', {
            'title': 'Hafermilch', 'quantity': '2', 'unit': litre.id,
        }, format='json')

        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        self.assertEqual((item.title, item.quantity, item.unit), ('Hafermilch', Decimal('2'), litre))


class BilingualNamesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_seeded_rows_have_both_languages(self):
        label = Label.objects.get(name_de='Schnell')
        unit = UnitOfMeasure.objects.get(name_de='Esslöffel')
        category = MealTimeCategory.objects.get(name_de='Frühstück')

        self.assertEqual(label.name_en, 'Quick')
        self.assertEqual((unit.abbreviation_de, unit.abbreviation_en), ('EL', 'tbsp'))
        self.assertEqual(category.name_en, 'Breakfast')

    def test_api_exposes_both_names_and_english_is_optional(self):
        response = self.client.post('/api/labels/', {'name_de': 'Herzhaft', 'color_hex': '#111111'})

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['name_de'], 'Herzhaft')
        self.assertEqual(response.data['name_en'], '')

        updated = self.client.patch(f"/api/labels/{response.data['id']}/", {'name_en': 'Savory'})
        self.assertEqual(updated.data['name_en'], 'Savory')

    def test_german_name_is_required(self):
        response = self.client.post('/api/labels/', {'name_en': 'Only English', 'color_hex': '#111111'})

        self.assertEqual(response.status_code, 400)

    def test_unit_carries_both_abbreviations(self):
        response = self.client.post('/api/units/', {
            'name_de': 'Tasse', 'name_en': 'Cup', 'abbreviation_de': 'Tas.', 'abbreviation_en': 'cup',
        })

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['abbreviation_en'], 'cup')


class MealEventTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.recipe = Recipe.objects.create(title='Spaghetti', servings=2, created_by=self.user)
        self.other_recipe = Recipe.objects.create(title='Salat', servings=2, created_by=self.user)

    def _log(self, recipe, day, servings=2):
        return self.client.post('/api/meal-events/', {
            'recipe': recipe.id, 'date_cooked': day, 'servings_made': servings,
        }, format='json')

    def test_log_defaults_and_records_who(self):
        response = self.client.post('/api/meal-events/', {'recipe': self.recipe.id}, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['date_cooked'], str(dj_timezone.localdate()))
        self.assertEqual(response.data['logged_by_username'], 'tim')

    def test_future_date_rejected(self):
        tomorrow = dj_timezone.localdate() + timedelta(days=1)

        self.assertEqual(self._log(self.recipe, str(tomorrow)).status_code, 400)

    def test_recipe_shows_last_cooked_count_and_history(self):
        self._log(self.recipe, '2026-01-05')
        self._log(self.recipe, '2026-03-10')
        self._log(self.recipe, '2026-02-01')

        data = self.client.get(f'/api/recipes/{self.recipe.id}/').data

        self.assertEqual(data['last_cooked_date'], '2026-03-10')
        self.assertEqual(data['times_cooked'], 3)
        self.assertEqual([e['date_cooked'] for e in data['meal_history']],
                         ['2026-03-10', '2026-02-01', '2026-01-05'])
        untouched = self.client.get(f'/api/recipes/{self.other_recipe.id}/').data
        self.assertIsNone(untouched['last_cooked_date'])
        self.assertEqual(untouched['times_cooked'], 0)

    def test_what_was_cooked_on_a_day_and_range(self):
        self._log(self.recipe, '2026-03-10')
        self._log(self.other_recipe, '2026-03-10')
        self._log(self.recipe, '2026-03-12')

        on_day = self.client.get('/api/meal-events/?date=2026-03-10').data['results']
        in_range = self.client.get('/api/meal-events/?start=2026-03-11&end=2026-03-31').data['results']
        for_recipe = self.client.get(f'/api/meal-events/?recipe={self.other_recipe.id}').data['results']

        self.assertCountEqual([e['recipe_title'] for e in on_day], ['Spaghetti', 'Salat'])
        self.assertEqual([e['date_cooked'] for e in in_range], ['2026-03-12'])
        self.assertEqual(len(for_recipe), 1)

    def test_deleting_an_entry_restores_last_cooked(self):
        self._log(self.recipe, '2026-01-05')
        mistake = self._log(self.recipe, '2026-03-10').data['id']

        self.assertEqual(self.client.delete(f'/api/meal-events/{mistake}/').status_code, 204)

        self.assertEqual(self.client.get(f'/api/recipes/{self.recipe.id}/').data['last_cooked_date'], '2026-01-05')

    def test_entries_are_not_editable(self):
        event_id = self._log(self.recipe, '2026-01-05').data['id']

        self.assertEqual(self.client.patch(f'/api/meal-events/{event_id}/', {'servings_made': 9}).status_code, 405)


class PurchaseHistoryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.shopping_list = ShoppingList.objects.first()

    def _item(self, title='Milch', **extra):
        return ShoppingListItem.objects.create(shopping_list=self.shopping_list, title=title, created_by=self.user, **extra)

    def _toggle(self, item):
        return self.client.post('/api/shopping/toggle_completed/', {'id': item.id}, format='json')

    def test_ticking_logs_a_snapshot_and_unticking_removes_it(self):
        litre = UnitOfMeasure.objects.get(abbreviation_de='l')
        item = self._item(quantity='2', unit=litre)

        self._toggle(item)
        record = PurchaseRecord.objects.get()
        self.assertEqual((record.title, str(record.quantity), record.unit, record.list_name, record.purchased_by),
                         ('Milch', '2.00', litre, self.shopping_list.name, self.user))
        self.assertEqual(record.purchased_on, dj_timezone.localdate())

        self._toggle(item)
        self.assertEqual(PurchaseRecord.objects.count(), 0)

    def _set(self, item, completed, **extra):
        return self.client.post('/api/shopping/toggle_completed/', {'id': item.id, 'completed': completed, **extra}, format='json')

    def test_setting_completed_explicitly_is_idempotent(self):
        # An offline tick replayed late (or twice) must not flip the item back.
        item = self._item()

        self._set(item, True)
        self._set(item, True)
        item.refresh_from_db()
        self.assertTrue(item.is_completed)
        self.assertEqual(PurchaseRecord.objects.count(), 1)

        self._set(item, False)
        self._set(item, False)
        item.refresh_from_db()
        self.assertFalse(item.is_completed)
        self.assertEqual(PurchaseRecord.objects.count(), 0)

    def test_an_offline_tick_is_logged_on_the_day_it_happened(self):
        two_days_ago = dj_timezone.now() - timedelta(days=2)
        self._set(self._item('Brot'), True, completed_at=two_days_ago.isoformat())
        self._set(self._item('Käse'), True, completed_at=(dj_timezone.now() + timedelta(days=1)).isoformat())  # future: ignored
        self._set(self._item('Eier'), True, completed_at='not a date')

        days = dict(PurchaseRecord.objects.values_list('title', 'purchased_on'))
        self.assertEqual(days['Brot'], dj_timezone.localtime(two_days_ago).date())
        self.assertEqual(days['Käse'], dj_timezone.localdate())
        self.assertEqual(days['Eier'], dj_timezone.localdate())

    def test_a_replayed_create_with_the_same_client_uuid_returns_the_existing_item(self):
        payload = {'shopping_list': self.shopping_list.id, 'title': 'Hafermilch', 'client_uuid': '6f1c2b1e-9a51-4c87-9d2e-2f2f4e1f0a11'}

        first = self.client.post('/api/shopping/', payload, format='json')
        again = self.client.post('/api/shopping/', payload, format='json')

        self.assertEqual((first.status_code, again.status_code), (201, 200))
        self.assertEqual(first.data['id'], again.data['id'])
        self.assertEqual(ShoppingListItem.objects.filter(title='Hafermilch').count(), 1)

    def test_history_survives_deleting_item_and_clearing_completed(self):
        deleted = self._item('Brot')
        cleared = self._item('Butter')
        self._toggle(deleted)
        self._toggle(cleared)

        self.client.delete(f'/api/shopping/{deleted.id}/')
        self.client.post(f'/api/shopping-lists/{self.shopping_list.id}/clear-completed/')

        self.assertEqual(ShoppingListItem.objects.count(), 0)
        self.assertCountEqual(PurchaseRecord.objects.values_list('title', flat=True), ['Brot', 'Butter'])

    def test_completing_via_patch_also_logs_once(self):
        item = self._item()

        self.client.patch(f'/api/shopping/{item.id}/', {'is_completed': True}, format='json')
        self.client.patch(f'/api/shopping/{item.id}/', {'title': 'Vollmilch'}, format='json')

        self.assertEqual(PurchaseRecord.objects.count(), 1)

    def test_summary_groups_case_insensitively_and_ranks_by_count(self):
        for title in ('Milch', 'milch', 'Eier'):
            self._toggle(self._item(title))
        self._toggle(self._item('Milch', quantity='3'))

        data = self.client.get('/api/purchases/summary/').data

        self.assertEqual([(e['title'].lower(), e['count']) for e in data], [('milch', 3), ('eier', 1)])
        self.assertEqual(data[0]['quantity'], Decimal('3.00'))  # latest purchase's quantity

    def test_list_filters_by_range_and_name(self):
        PurchaseRecord.objects.create(title='Alt', purchased_on='2026-01-01')
        PurchaseRecord.objects.create(title='Neu', purchased_on='2026-06-01')

        by_range = self.client.get('/api/purchases/?start=2026-03-01').data['results']
        by_name = self.client.get('/api/purchases/?q=alt').data['results']

        self.assertEqual([r['title'] for r in by_range], ['Neu'])
        self.assertEqual([r['title'] for r in by_name], ['Alt'])

    def test_history_is_read_only(self):
        response = self.client.post('/api/purchases/', {'title': 'x'}, format='json')

        self.assertEqual(response.status_code, 405)


class PurchaseHistoryPerListTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.groceries = ShoppingList.objects.first()
        self.hardware = ShoppingList.objects.create(name='Baumarkt')

    def _buy(self, shopping_list, title):
        item = ShoppingListItem.objects.create(shopping_list=shopping_list, title=title, created_by=self.user)
        self.client.post('/api/shopping/toggle_completed/', {'id': item.id}, format='json')

    def test_records_carry_their_list_and_can_be_filtered(self):
        self._buy(self.groceries, 'Milch')
        self._buy(self.hardware, 'Schrauben')
        self._buy(self.groceries, 'Milch')

        groceries = self.client.get(f'/api/purchases/?list={self.groceries.id}').data['results']
        hardware = self.client.get(f'/api/purchases/?list={self.hardware.id}').data['results']
        summary = self.client.get(f'/api/purchases/summary/?list={self.groceries.id}').data

        self.assertEqual([r['title'] for r in groceries], ['Milch', 'Milch'])
        self.assertEqual([r['title'] for r in hardware], ['Schrauben'])
        self.assertEqual([(e['title'], e['count']) for e in summary], [('Milch', 2)])

    def test_history_outlives_the_list_but_is_no_longer_reachable_by_it(self):
        self._buy(self.hardware, 'Schrauben')
        list_id = self.hardware.id

        self.hardware.delete()

        record = PurchaseRecord.objects.get()
        self.assertIsNone(record.shopping_list)
        self.assertEqual(record.list_name, 'Baumarkt')
        self.assertEqual(self.client.get(f'/api/purchases/?list={list_id}').data['results'], [])


class CookingFixtureMixin:
    """Shared setup: two members, the seeded meal types, and small helpers."""

    def setUpCooking(self):
        self.tim = User.objects.create_user(username='tim', password='pw', email='tim@example.com')
        self.anna = User.objects.create_user(username='anna', password='pw', email='anna@example.com')
        HouseholdMember.objects.create(user=self.tim)
        HouseholdMember.objects.create(user=self.anna)
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)
        self.dinner = MealTimeCategory.objects.get(name_de='Abendessen')
        self.lunch = MealTimeCategory.objects.get(name_de='Mittagessen')
        self.today = dj_timezone.localdate()

    def recipe(self, title, categories=(), rating=None, cooked_days_ago=None, servings=2):
        recipe = Recipe.objects.create(title=title, servings=servings, created_by=self.tim)
        recipe.categories.set(categories)
        if rating is not None:
            RecipeRating.objects.create(recipe=recipe, rated_by=self.tim, score=rating)
        if cooked_days_ago is not None:
            MealEvent.objects.create(recipe=recipe, date_cooked=self.today - timedelta(days=cooked_days_ago))
        return recipe

    def add_entry(self, recipe, day, meal=None, **extra):
        payload = {'date': str(day), 'meal_category': (meal or self.dinner).id, 'recipe': recipe.id, **extra}
        return self.client.post('/api/cooking-plan-entries/', payload, format='json')


class CookingSuggestionsTests(CookingFixtureMixin, TestCase):
    def setUp(self):
        self.setUpCooking()
        config = CookingPlanConfig.load()
        config.craving_count, config.top_rating_percentile = 1, 50
        config.uncooked_threshold_days, config.random_count = 21, 1
        config.save()

    def _suggest(self, meal=None, **params):
        query = '&'.join(f'{k}={v}' for k, v in params.items())
        return self.client.get(f'/api/cooking-suggestions/?meal={(meal or self.dinner).id}&{query}')

    def _titles(self, data):
        return {bucket: [r['title'] for r in data[bucket]] for bucket in ('craving', 'top_rated', 'long_ago', 'random', 'rest')}

    def test_buckets_are_evaluated_top_down_and_exclusive(self):
        self.recipe('Top', [self.dinner], rating=5, cooked_days_ago=2)
        self.recipe('Lang', [self.dinner], rating=3, cooked_days_ago=60)
        self.recipe('Neu', [self.dinner])
        self.recipe('Mittel', [self.dinner], rating=4, cooked_days_ago=5)
        self.recipe('Schlecht', [self.dinner], rating=1, cooked_days_ago=3)
        self.recipe('Ohne', [])
        self.recipe('NurMittag', [self.lunch], rating=5)

        titles = self._titles(self._suggest().data)

        self.assertEqual(titles['craving'], ['Top'])
        # best 50% of the rated recipes craving left over (Mittel, Lang, Schlecht)
        self.assertEqual(titles['top_rated'], ['Mittel', 'Lang'])
        self.assertEqual(titles['long_ago'], ['Neu', 'Ohne'])  # never cooked first, then longest ago
        self.assertEqual(titles['random'], ['Schlecht'])
        self.assertEqual(titles['rest'], [])
        everything = [t for bucket in titles.values() for t in bucket]
        self.assertEqual(len(everything), len(set(everything)))
        self.assertNotIn('NurMittag', everything)  # other meal type is not offered
        self.assertIn('Ohne', everything)  # uncategorized recipes are offered for every meal

    def test_top_rated_is_not_emptied_by_craving(self):
        # Regression: craving took every 5-star recipe, and top_rated -- then
        # the best 30% of *all* rated recipes minus craving's -- came out empty.
        config = CookingPlanConfig.load()
        config.craving_count, config.top_rating_percentile = 2, 30
        config.save()
        self.recipe('Fünf A', [self.dinner], rating=5, cooked_days_ago=30)
        self.recipe('Fünf B', [self.dinner], rating=5, cooked_days_ago=25)
        for i in range(5):
            self.recipe(f'Vier {i}', [self.dinner], rating=4, cooked_days_ago=3)

        titles = self._titles(self._suggest().data)

        self.assertEqual(titles['craving'], ['Fünf A', 'Fünf B'])
        self.assertEqual(titles['top_rated'], ['Vier 0', 'Vier 1'])  # ceil(30% of 5)

    def test_items_carry_rating_and_last_cooked(self):
        self.recipe('Top', [self.dinner], rating=5, cooked_days_ago=2)

        item = self._suggest().data['craving'][0]

        self.assertEqual(item['average_rating'], 5.0)
        self.assertEqual(item['last_cooked_date'], str(self.today - timedelta(days=2)))
        self.assertEqual(item['times_cooked'], 1)

    def test_exclude_hides_recipes_and_random_is_seedable(self):
        config = CookingPlanConfig.load()
        config.craving_count, config.random_count = 0, 3
        config.save()
        recipes = [self.recipe(f'R{i}', [self.dinner], rating=3, cooked_days_ago=1) for i in range(8)]

        first = self._titles(self._suggest(seed=7).data)['random']
        again = self._titles(self._suggest(seed=7).data)['random']
        excluded = self._titles(self._suggest(exclude=f'{recipes[0].id},{recipes[1].id}').data)

        self.assertEqual(first, again)
        self.assertEqual(len(first), 3)
        self.assertNotIn('R0', [t for bucket in excluded.values() for t in bucket])
        self.assertNotIn('R1', [t for bucket in excluded.values() for t in bucket])

    def test_requires_a_valid_meal(self):
        self.assertEqual(self.client.get('/api/cooking-suggestions/').status_code, 400)
        self.assertEqual(self.client.get('/api/cooking-suggestions/?meal=99999').status_code, 400)


class CookingPlanConfigTests(CookingFixtureMixin, TestCase):
    def setUp(self):
        self.setUpCooking()

    def test_defaults_plan_lunch_and_dinner(self):
        data = self.client.get('/api/cooking-plan-config/').data

        self.assertCountEqual(data['planned_meal_categories'], [self.lunch.id, self.dinner.id])
        self.assertEqual((data['top_rating_percentile'], data['uncooked_threshold_days']), (30, 21))
        self.assertEqual((data['rating_weight'], data['neglect_weight']), (0.7, 0.3))

    def test_patch_updates_and_rejects_bad_values(self):
        ok = self.client.patch('/api/cooking-plan-config/', {
            'random_count': 5, 'planned_meal_categories': [self.dinner.id],
        }, format='json')
        bad = self.client.patch('/api/cooking-plan-config/', {'top_rating_percentile': 0}, format='json')

        self.assertEqual(ok.data['random_count'], 5)
        self.assertEqual(ok.data['planned_meal_categories'], [self.dinner.id])
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(CookingPlanConfig.objects.count(), 1)


class CookingPlanEntryTests(CookingFixtureMixin, TestCase):
    def setUp(self):
        self.setUpCooking()
        self.pasta = self.recipe('Pasta', [self.dinner], servings=4)
        self.monday = self.today - timedelta(days=self.today.weekday())

    def test_cook_entry_defaults_servings_and_needs_a_recipe(self):
        ok = self.add_entry(self.pasta, self.monday)
        missing = self.client.post('/api/cooking-plan-entries/', {
            'date': str(self.monday), 'meal_category': self.dinner.id,
        }, format='json')

        self.assertEqual(ok.status_code, 201)
        self.assertEqual((ok.data['servings'], ok.data['recipe_title'], ok.data['kind']), (4, 'Pasta', 'cook'))
        self.assertIsNone(ok.data['task_instance'])
        self.assertEqual(missing.status_code, 400)

    def test_leftovers_need_a_cook_entry_and_copy_its_dish(self):
        cook = self.add_entry(self.pasta, self.monday, servings=3).data
        leftovers = self.client.post('/api/cooking-plan-entries/', {
            'date': str(self.monday + timedelta(days=1)), 'meal_category': self.lunch.id,
            'kind': 'leftovers', 'source_entry': cook['id'],
        }, format='json')
        orphan = self.client.post('/api/cooking-plan-entries/', {
            'date': str(self.monday), 'meal_category': self.lunch.id, 'kind': 'leftovers',
        }, format='json')
        chained = self.client.post('/api/cooking-plan-entries/', {
            'date': str(self.monday), 'meal_category': self.lunch.id, 'kind': 'leftovers',
            'source_entry': leftovers.data['id'],
        }, format='json')

        self.assertEqual(leftovers.status_code, 201)
        self.assertEqual((leftovers.data['recipe'], leftovers.data['servings']), (self.pasta.id, 3))
        self.assertEqual(leftovers.data['source_recipe_title'], 'Pasta')
        self.assertEqual(orphan.status_code, 400)
        self.assertEqual(chained.status_code, 400)  # leftovers of leftovers make no sense

    def test_leftovers_report_who_cooks_the_original_dish(self):
        entry = self._finalized()
        entry.task_instance.assigned_to = self.anna
        entry.task_instance.save()
        anna_member = HouseholdMember.objects.get(user=self.anna)
        anna_member.color_hex = '#123456'
        anna_member.save()
        leftovers = self.client.post('/api/cooking-plan-entries/', {
            'date': str(self.monday + timedelta(days=1)), 'meal_category': self.lunch.id,
            'kind': 'leftovers', 'source_entry': entry.id,
        }, format='json')

        listed = self.client.get(f'/api/cooking-plan-entries/?start={self.monday}&end={self.monday + timedelta(days=6)}')
        row = next(r for r in listed.data['results'] if r['id'] == leftovers.data['id'])

        self.assertIsNone(row['assigned_to'])  # leftovers have no cook task of their own
        self.assertEqual((row['source_assigned_to'], row['source_assigned_to_color']), (self.anna.id, '#123456'))

    def test_list_filters_by_range(self):
        self.add_entry(self.pasta, self.monday)
        self.add_entry(self.pasta, self.monday + timedelta(days=10))

        week = self.client.get(f'/api/cooking-plan-entries/?start={self.monday}&end={self.monday + timedelta(days=6)}')

        self.assertEqual(len(week.data['results']), 1)

    def test_finalize_creates_one_open_task_per_cook_entry_only(self):
        cook = self.add_entry(self.pasta, self.monday).data
        self.client.post('/api/cooking-plan-entries/', {
            'date': str(self.monday + timedelta(days=1)), 'meal_category': self.lunch.id,
            'kind': 'leftovers', 'source_entry': cook['id'],
        }, format='json')
        body = {'start': str(self.monday), 'end': str(self.monday + timedelta(days=6))}

        first = self.client.post('/api/cooking-plan-entries/finalize/', body, format='json')
        second = self.client.post('/api/cooking-plan-entries/finalize/', body, format='json')

        self.assertEqual((first.data['created'], second.data['created']), (1, 0))
        task = HouseholdTaskInstance.objects.get()
        self.assertEqual(
            (task.standalone_title, task.system_action, task.standalone_icon, task.scheduled_date, task.assigned_to),
            ('Pasta', 'cook_meal', 'cooking', self.monday, None),
        )
        self.assertEqual(CookingPlanEntry.objects.get(pk=cook['id']).task_instance, task)
        self.assertEqual(self.client.post('/api/cooking-plan-entries/finalize/', {}, format='json').status_code, 400)

    def _finalized(self, day=None):
        entry = self.add_entry(self.pasta, day or self.monday).data
        self.client.post('/api/cooking-plan-entries/finalize/', {
            'start': str(self.monday - timedelta(days=7)), 'end': str(self.monday + timedelta(days=13)),
        }, format='json')
        return CookingPlanEntry.objects.get(pk=entry['id'])

    def test_editing_an_entry_moves_its_task_and_follows_recipe_changes(self):
        entry = self._finalized()
        leftovers = self.client.post('/api/cooking-plan-entries/', {
            'date': str(self.monday + timedelta(days=3)), 'meal_category': self.lunch.id,
            'kind': 'leftovers', 'source_entry': entry.id,
        }, format='json').data
        salad = self.recipe('Salat', [self.dinner])
        new_day = self.monday + timedelta(days=2)

        self.client.patch(f'/api/cooking-plan-entries/{entry.id}/', {'date': str(new_day), 'recipe': salad.id}, format='json')

        task = HouseholdTaskInstance.objects.get()
        self.assertEqual((task.scheduled_date, task.standalone_title), (new_day, 'Salat'))
        self.assertEqual(CookingPlanEntry.objects.get(pk=leftovers['id']).recipe, salad)

    def test_deleting_an_entry_removes_its_open_task_but_keeps_a_done_one(self):
        open_entry = self._finalized()
        self.client.delete(f'/api/cooking-plan-entries/{open_entry.id}/')
        self.assertEqual(HouseholdTaskInstance.objects.count(), 0)

        done_entry = self._finalized(self.monday + timedelta(days=1))
        self.client.post(f'/api/task-instances/{done_entry.task_instance_id}/complete/')
        self.client.delete(f'/api/cooking-plan-entries/{done_entry.id}/')
        self.assertEqual(HouseholdTaskInstance.objects.filter(status='done').count(), 1)

    def test_dragging_the_task_moves_the_dish_but_the_backlog_keeps_its_day(self):
        entry = self._finalized()
        task_id = entry.task_instance_id
        new_day = self.monday + timedelta(days=3)

        self.client.post(f'/api/task-instances/{task_id}/postpone/', {'scheduled_date': str(new_day)}, format='json')
        self.assertEqual(CookingPlanEntry.objects.get(pk=entry.id).date, new_day)

        self.client.post(f'/api/task-instances/{task_id}/postpone/', {'is_in_backlog': True}, format='json')
        self.assertEqual(CookingPlanEntry.objects.get(pk=entry.id).date, new_day)

    def test_completing_logs_the_meal_once_and_undo_removes_it(self):
        yesterday = self.today - timedelta(days=1)
        entry = self._finalized(yesterday)
        self.client.patch(f'/api/cooking-plan-entries/{entry.id}/', {'servings': 6}, format='json')

        done = self.client.post(f'/api/task-instances/{entry.task_instance_id}/complete/')
        self.client.post(f'/api/task-instances/{entry.task_instance_id}/complete/')

        event = MealEvent.objects.get()
        self.assertEqual((event.recipe, event.date_cooked, event.servings_made, event.logged_by),
                         (self.pasta, yesterday, 6, self.tim))
        self.assertTrue(done.data['cooking_entry']['is_cooked'])
        self.assertIsNone(done.data['cooking_entry']['my_rating'])  # the UI asks for one

        self.client.post(f'/api/task-instances/{entry.task_instance_id}/reopen/')
        self.assertEqual(MealEvent.objects.count(), 0)
        self.assertFalse(CookingPlanEntry.objects.get(pk=entry.id).meal_event_id)

    def test_future_dish_ticked_early_is_logged_for_today(self):
        entry = self._finalized(self.today + timedelta(days=3))

        self.client.post(f'/api/task-instances/{entry.task_instance_id}/complete/')

        self.assertEqual(MealEvent.objects.get().date_cooked, self.today)

    def test_task_reports_my_rating_after_cooking(self):
        entry = self._finalized()
        RecipeRating.objects.create(recipe=self.pasta, rated_by=self.tim, score=4)

        task = self.client.get(f'/api/task-instances/{entry.task_instance_id}/').data

        self.assertEqual(task['cooking_entry']['my_rating'], 4)
        self.assertEqual(task['cooking_entry']['meal_category_name_de'], 'Abendessen')

    def test_skipping_the_task_takes_the_dish_out_of_the_plan_and_undo_brings_it_back(self):
        entry = self._finalized()
        unplanned = self.add_entry(self.pasta, self.monday + timedelta(days=1)).data  # no task yet -> stays visible

        self.client.post(f'/api/task-instances/{entry.task_instance_id}/skip/')
        listed = [e['id'] for e in self.client.get('/api/cooking-plan-entries/').data['results']]
        self.assertEqual(listed, [unplanned['id']])

        self.client.post(f'/api/task-instances/{entry.task_instance_id}/reopen/')
        listed = [e['id'] for e in self.client.get('/api/cooking-plan-entries/').data['results']]
        self.assertCountEqual(listed, [entry.id, unplanned['id']])

    def test_snoozing_moves_the_dish_to_the_copy_and_undo_hands_it_back(self):
        entry = self._finalized()
        original_id = entry.task_instance_id

        self.client.post(f'/api/task-instances/{original_id}/snooze/')
        entry.refresh_from_db()
        copy = HouseholdTaskInstance.objects.get(origin_instance_id=original_id)
        self.assertEqual(entry.task_instance_id, copy.id)
        self.assertEqual(entry.date, self.monday + timedelta(days=7))

        self.client.post(f'/api/task-instances/{original_id}/reopen/')
        entry.refresh_from_db()
        self.assertEqual(entry.task_instance_id, original_id)
        self.assertEqual(entry.date, self.monday)
        self.assertFalse(HouseholdTaskInstance.objects.filter(pk=copy.id).exists())

    def test_deleting_the_task_or_the_recipe_cleans_up_the_plan(self):
        entry = self._finalized()
        self.client.delete(f'/api/task-instances/{entry.task_instance_id}/')
        self.assertEqual(CookingPlanEntry.objects.count(), 0)

        self._finalized(self.monday + timedelta(days=1))
        self.client.delete(f'/api/recipes/{self.pasta.id}/')
        self.assertEqual((CookingPlanEntry.objects.count(), HouseholdTaskInstance.objects.count()), (0, 0))

    def test_meal_type_in_the_plan_cannot_be_deleted(self):
        self.add_entry(self.pasta, self.monday)

        self.assertEqual(self.client.delete(f'/api/meal-categories/{self.dinner.id}/').status_code, 409)


class CookingShoppingTests(CookingFixtureMixin, TestCase):
    def setUp(self):
        self.setUpCooking()
        self.gram = UnitOfMeasure.objects.get(abbreviation_de='g')
        self.spoon = UnitOfMeasure.objects.get(abbreviation_de='EL')
        self.monday = self.today - timedelta(days=self.today.weekday())
        self.list = ShoppingList.objects.first()

    def _dish(self, title, lines, servings=2):
        recipe = self.recipe(title, [self.dinner], servings=servings)
        self.client.patch(f'/api/recipes/{recipe.id}/', {'ingredients': lines}, format='json')
        return Recipe.objects.get(pk=recipe.id)

    def test_recipe_shopping_lines_scale_and_flag_staples(self):
        Ingredient.objects.create(name='Salz', default_excluded_from_shopping_list=True)
        recipe = self._dish('Pasta', [
            {'ingredient_name': 'Spaghetti', 'quantity': '200', 'unit': self.gram.id},
            {'ingredient_name': 'Salz'},
        ])

        data = self.client.get(f'/api/recipes/{recipe.id}/shopping-lines/?servings=6').data

        spaghetti, salt = data['lines']
        self.assertEqual((data['recipe_title'], data['servings']), ('Pasta', 6))
        self.assertEqual((spaghetti['quantity'], spaghetti['unit'], spaghetti['excluded_by_default']), (600.0, self.gram.id, False))
        self.assertEqual((salt['quantity'], salt['excluded_by_default']), (None, True))

    def test_plan_preview_lists_open_cook_dishes_only(self):
        pasta = self._dish('Pasta', [{'ingredient_name': 'Spaghetti', 'quantity': '200', 'unit': self.gram.id}])
        cook = self.add_entry(pasta, self.monday, servings=4).data
        self.client.post('/api/cooking-plan-entries/', {
            'date': str(self.monday + timedelta(days=1)), 'meal_category': self.lunch.id,
            'kind': 'leftovers', 'source_entry': cook['id'],
        }, format='json')
        cooked = self.add_entry(pasta, self.monday + timedelta(days=2)).data
        CookingPlanEntry.objects.filter(pk=cooked['id']).update(
            meal_event=MealEvent.objects.create(recipe=pasta, date_cooked=self.monday),
        )

        preview = self.client.get(f'/api/cooking-plan-entries/shopping-preview/?start={self.monday}&end={self.monday + timedelta(days=6)}').data

        self.assertEqual(len(preview), 1)  # not the leftovers, not the already-cooked one
        self.assertEqual((preview[0]['entry'], preview[0]['servings'], preview[0]['lines'][0]['quantity']), (cook['id'], 4, 400.0))
        self.assertFalse(preview[0]['already_added'])

    def test_adding_ingredients_with_entries_flags_them_as_already_added(self):
        pasta = self._dish('Pasta', [{'ingredient_name': 'Spaghetti', 'quantity': '200', 'unit': self.gram.id}])
        cook = self.add_entry(pasta, self.monday, servings=4).data

        self.client.post(f'/api/shopping-lists/{self.list.id}/add-ingredients/', {
            'lines': [{'ingredient': None, 'title': 'Spaghetti', 'quantity': 800, 'unit': self.gram.id}],
            'entries': [cook['id']],
        }, format='json')
        preview = self.client.get(
            f'/api/cooking-plan-entries/shopping-preview/?start={self.monday}&end={self.monday + timedelta(days=6)}',
        ).data

        self.assertTrue(preview[0]['already_added'])
        self.assertIsNotNone(CookingPlanEntry.objects.get(pk=cook['id']).shopping_added_at)

    def test_adding_without_entries_does_not_flag_anything(self):
        pasta = self._dish('Pasta', [{'ingredient_name': 'Spaghetti', 'quantity': '200', 'unit': self.gram.id}])
        cook = self.add_entry(pasta, self.monday, servings=4).data

        self.client.post(f'/api/shopping-lists/{self.list.id}/add-ingredients/', {
            'lines': [{'ingredient': None, 'title': 'Spaghetti', 'quantity': 800, 'unit': self.gram.id}],
        }, format='json')

        self.assertIsNone(CookingPlanEntry.objects.get(pk=cook['id']).shopping_added_at)

    def test_adding_merges_same_ingredient_and_unit_and_tops_up_open_items(self):
        flour = Ingredient.objects.create(name='Mehl')
        ShoppingListItem.objects.create(shopping_list=self.list, title='Mehl', ingredient=flour, unit=self.gram, quantity=100)

        result = self.client.post(f'/api/shopping-lists/{self.list.id}/add-ingredients/', {'lines': [
            {'ingredient': flour.id, 'title': 'Mehl', 'quantity': 250, 'unit': self.gram.id},
            {'ingredient': flour.id, 'title': 'Mehl', 'quantity': 50, 'unit': self.gram.id},
            {'ingredient': flour.id, 'title': 'Mehl', 'quantity': 2, 'unit': self.spoon.id},  # other unit: separate line
            {'ingredient': None, 'title': 'Servietten', 'quantity': None, 'unit': None},
            {'ingredient': None, 'title': 'servietten', 'quantity': None, 'unit': None},
        ]}, format='json')

        self.assertEqual(result.data, {'created': 2, 'merged': 1})
        grams = ShoppingListItem.objects.get(ingredient=flour, unit=self.gram)
        self.assertEqual(grams.quantity, 400)
        self.assertEqual(ShoppingListItem.objects.get(ingredient=flour, unit=self.spoon).source, 'cooking_plan')
        self.assertEqual(ShoppingListItem.objects.filter(title__iexact='servietten').count(), 1)

    def test_a_completed_item_is_not_topped_up_but_bought_again(self):
        flour = Ingredient.objects.create(name='Mehl')
        ShoppingListItem.objects.create(
            shopping_list=self.list, title='Mehl', ingredient=flour, unit=self.gram, quantity=100, is_completed=True,
        )

        result = self.client.post(f'/api/shopping-lists/{self.list.id}/add-ingredients/', {'lines': [
            {'ingredient': flour.id, 'title': 'Mehl', 'quantity': 250, 'unit': self.gram.id},
        ]}, format='json')

        self.assertEqual(result.data, {'created': 1, 'merged': 0})

    def test_lines_must_be_a_list(self):
        response = self.client.post(f'/api/shopping-lists/{self.list.id}/add-ingredients/', {'lines': 'x'}, format='json')

        self.assertEqual(response.status_code, 400)


class CookingNotificationTests(CookingFixtureMixin, TestCase):
    def setUp(self):
        self.setUpCooking()
        self.task = HouseholdTaskInstance.objects.create(
            standalone_title='Pasta', system_action='cook_meal', occurrence_date=self.today, scheduled_date=self.today,
        )

    def test_an_unclaimed_cook_task_tells_the_whole_household_once(self):
        from django.core import mail
        from .services.notifications import notify_task_due

        notify_task_due(self.task)
        notify_task_due(self.task)

        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['anna@example.com', 'tim@example.com'])
        self.assertEqual(mail.outbox[0].subject, 'Heute kochen wir: Pasta')
        self.assertTrue(NotificationPreference.objects.filter(notification_type='cooking_today').exists())

    def test_an_assigned_cook_task_only_tells_the_cook(self):
        from django.core import mail
        from .services.notifications import notify_task_due
        self.task.assigned_to = self.anna
        self.task.save()

        notify_task_due(self.task)

        self.assertEqual([m.to[0] for m in mail.outbox], ['anna@example.com'])

    def test_respects_the_users_preference(self):
        from django.core import mail
        from .services.notifications import notify_task_due
        NotificationPreference.objects.create(user=self.tim, notification_type='cooking_today', email_enabled=False)

        notify_task_due(self.task)

        self.assertEqual([m.to[0] for m in mail.outbox], ['anna@example.com'])

    def test_meal_planning_reminder_has_its_own_type(self):
        from django.core import mail
        from .services.notifications import notify_task_due
        reminder = HouseholdTaskInstance.objects.create(
            standalone_title='Weekly Meal Planning', system_action='weekly_meal_planning',
            occurrence_date=self.today, scheduled_date=self.today, assigned_to=self.tim,
        )

        notify_task_due(reminder)

        self.assertEqual(mail.outbox[0].subject, 'Kochplanung für nächste Woche ist fällig')

    def test_meal_planning_reminder_tells_everyone_even_when_assigned_to_one_member(self):
        from django.core import mail
        from .services.notifications import notify_task_due
        reminder = HouseholdTaskInstance.objects.create(
            standalone_title='Weekly Meal Planning', system_action='weekly_meal_planning',
            occurrence_date=self.today, scheduled_date=self.today, assigned_to=self.tim,
        )

        notify_task_due(reminder)

        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['anna@example.com', 'tim@example.com'])

    def test_household_planning_reminder_tells_everyone_even_when_assigned_to_one_member(self):
        from django.core import mail
        from .services.notifications import notify_task_due
        reminder = HouseholdTaskInstance.objects.create(
            standalone_title='Weekly Household Planning', system_action='weekly_household_planning',
            occurrence_date=self.today, scheduled_date=self.today, assigned_to=self.anna,
        )

        notify_task_due(reminder)

        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['anna@example.com', 'tim@example.com'])

    def test_an_unassigned_ordinary_task_now_tells_the_whole_household(self):
        from django.core import mail
        from .services.notifications import notify_task_due
        task = HouseholdTaskInstance.objects.create(
            standalone_title='Müll rausbringen', occurrence_date=self.today, scheduled_date=self.today,
        )

        notify_task_due(task)

        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['anna@example.com', 'tim@example.com'])

    def test_an_assigned_ordinary_task_still_only_tells_the_assignee(self):
        from django.core import mail
        from .services.notifications import notify_task_due
        task = HouseholdTaskInstance.objects.create(
            standalone_title='Müll rausbringen', occurrence_date=self.today, scheduled_date=self.today, assigned_to=self.anna,
        )

        notify_task_due(task)

        self.assertEqual([m.to[0] for m in mail.outbox], ['anna@example.com'])

    def test_overdue_task_sends_a_one_time_separate_notification(self):
        from django.core import mail
        from .services.notifications import notify_task_overdue
        task = HouseholdTaskInstance.objects.create(
            standalone_title='Müll rausbringen', occurrence_date=self.today - timedelta(days=1),
            scheduled_date=self.today - timedelta(days=1), assigned_to=self.anna,
        )

        notify_task_overdue(task)
        notify_task_overdue(task)

        self.assertEqual([m.to[0] for m in mail.outbox], ['anna@example.com'])
        self.assertIn('überfällig', mail.outbox[0].subject)

    def test_send_notifications_command_catches_overdue_tasks(self):
        from django.core import mail
        from django.core.management import call_command
        HouseholdTaskInstance.objects.create(
            standalone_title='Rasen mähen', occurrence_date=self.today - timedelta(days=3),
            scheduled_date=self.today - timedelta(days=3), assigned_to=self.tim,
        )

        call_command('send_notifications')

        self.assertTrue(any('überfällig' in m.subject for m in mail.outbox))

    def test_preferences_endpoint_lists_the_new_types(self):
        types = [p['notification_type'] for p in self.client.get('/api/notification-preferences/').data]

        self.assertIn('cooking_today', types)
        self.assertIn('meal_planning_due', types)


class VoucherAndTripNotificationTests(CookingFixtureMixin, TestCase):
    """voucher_expiring_soon and packing_trip_tomorrow -- the two non-task
    notification types, which dedup on NotificationLog.reference_key instead
    of a task_instance (see notifications.py and send_notifications)."""

    def setUp(self):
        self.setUpCooking()

    def test_voucher_expiring_notifies_the_whole_household_once(self):
        from django.core import mail
        from .services.notifications import notify_voucher_expiring
        voucher = Voucher.objects.create(title='IKEA-Gutschein', valid_until=self.today + timedelta(days=10))

        notify_voucher_expiring(voucher)
        notify_voucher_expiring(voucher)

        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['anna@example.com', 'tim@example.com'])
        self.assertIn('IKEA-Gutschein', mail.outbox[0].subject)

    def test_trip_tomorrow_only_notifies_its_participants(self):
        from django.core import mail
        from .services.notifications import notify_trip_tomorrow
        trip = PackingList.objects.create(name='Skiurlaub', start_date=self.today + timedelta(days=1), end_date=self.today + timedelta(days=5))
        PackingListParticipant.objects.create(packing_list=trip, user=self.tim)

        notify_trip_tomorrow(trip)

        self.assertEqual([m.to[0] for m in mail.outbox], ['tim@example.com'])
        self.assertIn('Skiurlaub', mail.outbox[0].subject)

    def test_send_notifications_command_catches_an_expiring_voucher_and_a_trip_tomorrow(self):
        from django.core import mail
        from django.core.management import call_command
        Voucher.objects.create(title='Spa-Gutschein', valid_until=self.today + timedelta(days=29))
        trip = PackingList.objects.create(name='Wochenende', start_date=self.today + timedelta(days=1), end_date=self.today + timedelta(days=2))
        PackingListParticipant.objects.create(packing_list=trip, user=self.anna)

        call_command('send_notifications')

        subjects = [m.subject for m in mail.outbox]
        self.assertTrue(any('Spa-Gutschein' in s for s in subjects))
        self.assertTrue(any('Wochenende' in s for s in subjects))

    def test_send_notifications_command_ignores_a_voucher_outside_the_window(self):
        from django.core import mail
        from django.core.management import call_command
        Voucher.objects.create(title='Weihnachtsgutschein', valid_until=self.today + timedelta(days=60))

        call_command('send_notifications')

        self.assertEqual(mail.outbox, [])

    def test_send_notifications_command_ignores_an_archived_voucher(self):
        from django.core import mail
        from django.core.management import call_command
        Voucher.objects.create(title='Alter Gutschein', valid_until=self.today + timedelta(days=5), is_archived=True)

        call_command('send_notifications')

        self.assertEqual(mail.outbox, [])


class ShoppingDigestNotificationTests(CookingFixtureMixin, TestCase):
    """shopping_purchased and shopping_items_added -- periodic digests over
    the last 15 minutes (see send_notifications' SHOPPING_DIGEST_WINDOW_MINUTES),
    deduped per shopping list per 15-minute bucket via reference_key."""

    def setUp(self):
        self.setUpCooking()
        self.list = ShoppingList.objects.create(name='Wocheneinkauf')

    def test_notify_shopping_purchased_notifies_the_whole_household_once(self):
        from django.core import mail
        from .services.notifications import notify_shopping_purchased

        notify_shopping_purchased(self.list, 'bucket-1')
        notify_shopping_purchased(self.list, 'bucket-1')

        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['anna@example.com', 'tim@example.com'])
        self.assertIn('Wocheneinkauf', mail.outbox[0].subject)

    def test_notify_shopping_items_added_respects_a_restricted_lists_visibility(self):
        from django.core import mail
        from .services.notifications import notify_shopping_items_added
        self.list.visible_to.add(self.anna)

        notify_shopping_items_added(self.list, 'bucket-1')

        self.assertEqual([m.to[0] for m in mail.outbox], ['anna@example.com'])

    def test_different_buckets_notify_again(self):
        from django.core import mail
        from .services.notifications import notify_shopping_purchased

        notify_shopping_purchased(self.list, 'bucket-1')
        notify_shopping_purchased(self.list, 'bucket-2')

        self.assertEqual(len(mail.outbox), 4)  # 2 members x 2 buckets

    def test_send_notifications_command_catches_a_recent_purchase_and_a_recent_addition(self):
        from django.core import mail
        from django.core.management import call_command
        item = ShoppingListItem.objects.create(shopping_list=self.list, title='Milch')
        PurchaseRecord.objects.create(title='Eier', shopping_list=self.list, item=item)

        call_command('send_notifications')

        subjects = [m.subject for m in mail.outbox]
        self.assertTrue(any('Einkauf wurde getätigt' in s for s in subjects))
        self.assertTrue(any('Neue Artikel' in s for s in subjects))

    def test_send_notifications_command_ignores_purchases_older_than_the_window(self):
        from django.core import mail
        from django.core.management import call_command
        item = ShoppingListItem.objects.create(shopping_list=self.list, title='Milch')
        record = PurchaseRecord.objects.create(title='Milch', shopping_list=self.list, item=item)
        PurchaseRecord.objects.filter(pk=record.pk).update(created_at=dj_timezone.now() - timedelta(minutes=30))
        ShoppingListItem.objects.filter(pk=item.pk).update(created_at=dj_timezone.now() - timedelta(minutes=30))

        call_command('send_notifications')

        self.assertEqual(mail.outbox, [])

    def test_send_notifications_command_ignores_a_purchase_with_no_shopping_list(self):
        from django.core import mail
        from django.core.management import call_command
        PurchaseRecord.objects.create(title='Lose item', shopping_list=None)

        call_command('send_notifications')

        self.assertEqual(mail.outbox, [])


class LeftoversOrderTests(CookingFixtureMixin, TestCase):
    """Leftovers must come after the dish: a later day, or a later meal the same day."""

    def setUp(self):
        self.setUpCooking()
        self.pasta = self.recipe('Pasta', [self.dinner, self.lunch])
        self.monday = self.today - timedelta(days=self.today.weekday())

    def _leftovers(self, source, day, meal):
        return self.client.post('/api/cooking-plan-entries/', {
            'date': str(day), 'meal_category': meal.id, 'kind': 'leftovers', 'source_entry': source['id'],
        }, format='json')

    def test_same_meal_same_day_is_rejected(self):
        dish = self.add_entry(self.pasta, self.monday, meal=self.lunch).data

        response = self._leftovers(dish, self.monday, self.lunch)

        self.assertEqual(response.status_code, 400)
        self.assertIn('leftovers', response.data)

    def test_earlier_meal_on_the_same_day_is_rejected_but_a_later_one_is_fine(self):
        dish = self.add_entry(self.pasta, self.monday, meal=self.dinner).data
        cooked_at_lunch = self.add_entry(self.pasta, self.monday + timedelta(days=1), meal=self.lunch).data

        before = self._leftovers(dish, self.monday, self.lunch)
        cook_lunch_eat_dinner = self._leftovers(cooked_at_lunch, self.monday + timedelta(days=1), self.dinner)
        next_day = self._leftovers(dish, self.monday + timedelta(days=1), self.lunch)

        self.assertEqual(before.status_code, 400)
        self.assertEqual(cook_lunch_eat_dinner.status_code, 201)  # cook at lunch, leftovers in the evening
        self.assertEqual(next_day.status_code, 201)

    def test_an_earlier_day_is_rejected(self):
        dish = self.add_entry(self.pasta, self.monday + timedelta(days=2)).data

        self.assertEqual(self._leftovers(dish, self.monday + timedelta(days=1), self.dinner).status_code, 400)

    def test_moving_leftovers_before_or_onto_their_dish_is_rejected(self):
        dish = self.add_entry(self.pasta, self.monday + timedelta(days=1), meal=self.lunch).data
        leftovers = self._leftovers(dish, self.monday + timedelta(days=1), self.dinner).data

        onto = self.client.patch(f"/api/cooking-plan-entries/{leftovers['id']}/", {'meal_category': self.lunch.id}, format='json')
        before = self.client.patch(f"/api/cooking-plan-entries/{leftovers['id']}/", {'date': str(self.monday)}, format='json')
        later = self.client.patch(f"/api/cooking-plan-entries/{leftovers['id']}/", {'date': str(self.monday + timedelta(days=3))}, format='json')

        self.assertEqual((onto.status_code, before.status_code, later.status_code), (400, 400, 200))

    def test_moving_the_dish_past_or_onto_its_leftovers_is_rejected(self):
        dish = self.add_entry(self.pasta, self.monday, meal=self.lunch).data
        self._leftovers(dish, self.monday, self.dinner)  # same day, later meal

        onto = self.client.patch(f"/api/cooking-plan-entries/{dish['id']}/", {'meal_category': self.dinner.id}, format='json')
        past = self.client.patch(f"/api/cooking-plan-entries/{dish['id']}/", {'date': str(self.monday + timedelta(days=1))}, format='json')
        earlier = self.client.patch(f"/api/cooking-plan-entries/{dish['id']}/", {'notes': 'ok'}, format='json')

        self.assertEqual((onto.status_code, past.status_code, earlier.status_code), (400, 400, 200))

    def test_dragging_the_cook_task_past_the_leftovers_is_refused(self):
        dish = self.add_entry(self.pasta, self.monday).data
        self._leftovers(dish, self.monday + timedelta(days=2), self.lunch)
        self.client.post('/api/cooking-plan-entries/finalize/', {
            'start': str(self.monday), 'end': str(self.monday + timedelta(days=6)),
        }, format='json')
        entry = CookingPlanEntry.objects.get(pk=dish['id'])

        refused = self.client.post(f'/api/task-instances/{entry.task_instance_id}/postpone/',
                                   {'scheduled_date': str(self.monday + timedelta(days=3))}, format='json')
        fine = self.client.post(f'/api/task-instances/{entry.task_instance_id}/postpone/',
                                {'scheduled_date': str(self.monday + timedelta(days=1))}, format='json')

        self.assertEqual(refused.status_code, 400)
        self.assertIn('leftovers', refused.data)
        self.assertEqual(fine.status_code, 200)
        self.assertEqual(CookingPlanEntry.objects.get(pk=dish['id']).date, self.monday + timedelta(days=1))

    def test_snoozing_the_dish_takes_its_leftovers_along_and_undo_brings_them_back(self):
        dish = self.add_entry(self.pasta, self.monday).data
        leftovers = self._leftovers(dish, self.monday + timedelta(days=1), self.lunch).data
        self.client.post('/api/cooking-plan-entries/finalize/', {
            'start': str(self.monday), 'end': str(self.monday + timedelta(days=6)),
        }, format='json')
        task_id = CookingPlanEntry.objects.get(pk=dish['id']).task_instance_id

        self.client.post(f'/api/task-instances/{task_id}/snooze/')
        self.assertEqual(CookingPlanEntry.objects.get(pk=dish['id']).date, self.monday + timedelta(days=7))
        self.assertEqual(CookingPlanEntry.objects.get(pk=leftovers['id']).date, self.monday + timedelta(days=8))

        self.client.post(f'/api/task-instances/{task_id}/reopen/')
        self.assertEqual(CookingPlanEntry.objects.get(pk=dish['id']).date, self.monday)
        self.assertEqual(CookingPlanEntry.objects.get(pk=leftovers['id']).date, self.monday + timedelta(days=1))


class FreeDishTests(CookingFixtureMixin, TestCase):
    def setUp(self):
        self.setUpCooking()
        self.monday = self.today - timedelta(days=self.today.weekday())
        self.range = {'start': str(self.monday), 'end': str(self.monday + timedelta(days=6))}

    def _free(self, title='Tiefkühlpizza', day=None, **extra):
        return self.client.post('/api/cooking-plan-entries/', {
            'date': str(day or self.monday), 'meal_category': self.dinner.id, 'kind': 'free', 'title': title, **extra,
        }, format='json')

    def test_a_free_dish_needs_a_name_and_no_recipe(self):
        recipe = self.recipe('Pasta', [self.dinner])

        ok = self._free()
        nameless = self._free(title='  ')
        with_recipe = self._free(recipe=recipe.id)

        self.assertEqual(ok.status_code, 201)
        self.assertEqual((ok.data['recipe_title'], ok.data['recipe'], ok.data['servings']), ('Tiefkühlpizza', None, 2))
        self.assertEqual(nameless.status_code, 400)
        self.assertEqual(with_recipe.status_code, 400)

    def test_finalizing_gives_it_a_task_and_ticking_it_off_needs_no_recipe(self):
        entry = self._free().data
        self.client.post('/api/cooking-plan-entries/finalize/', self.range, format='json')
        task = HouseholdTaskInstance.objects.get()
        self.assertEqual((task.standalone_title, task.system_action), ('Tiefkühlpizza', 'cook_meal'))

        done = self.client.post(f'/api/task-instances/{task.id}/complete/')

        self.assertEqual(done.status_code, 200)
        self.assertIsNone(done.data['cooking_entry']['recipe'])
        self.assertIsNone(done.data['cooking_entry']['my_rating'])  # nothing to rate
        self.assertTrue(done.data['cooking_entry']['is_cooked'])
        self.assertEqual(MealEvent.objects.count(), 0)
        listed = self.client.get(f"/api/cooking-plan-entries/{entry['id']}/").data
        self.assertTrue(listed['is_cooked'])

    def test_its_name_goes_on_the_shopping_list_until_it_is_cooked(self):
        entry = self._free().data

        preview = self.client.get('/api/cooking-plan-entries/shopping-preview/', self.range).data

        self.assertEqual(len(preview), 1)
        self.assertEqual(preview[0]['recipe_title'], 'Tiefkühlpizza')
        self.assertEqual([(l['ingredient_name'], l['quantity'], l['excluded_by_default']) for l in preview[0]['lines']],
                         [('Tiefkühlpizza', None, False)])

        shopping_list = ShoppingList.objects.first()
        added = self.client.post(f'/api/shopping-lists/{shopping_list.id}/add-ingredients/', {'lines': [
            {'ingredient': None, 'title': 'Tiefkühlpizza', 'quantity': None, 'unit': None},
        ]}, format='json')
        self.assertEqual(added.data, {'created': 1, 'merged': 0})

        self.client.post('/api/cooking-plan-entries/finalize/', self.range, format='json')
        self.client.post(f"/api/task-instances/{CookingPlanEntry.objects.get(pk=entry['id']).task_instance_id}/complete/")
        self.assertEqual(self.client.get('/api/cooking-plan-entries/shopping-preview/', self.range).data, [])

    def test_renaming_follows_into_task_and_leftovers(self):
        entry = self._free().data
        leftovers = self.client.post('/api/cooking-plan-entries/', {
            'date': str(self.monday + timedelta(days=1)), 'meal_category': self.lunch.id,
            'kind': 'leftovers', 'source_entry': entry['id'],
        }, format='json').data
        self.client.post('/api/cooking-plan-entries/finalize/', self.range, format='json')

        self.client.patch(f"/api/cooking-plan-entries/{entry['id']}/", {'title': 'Pizza Margherita'}, format='json')
        blank = self.client.patch(f"/api/cooking-plan-entries/{entry['id']}/", {'title': ''}, format='json')

        self.assertEqual(leftovers['recipe_title'], 'Tiefkühlpizza')
        self.assertEqual(CookingPlanEntry.objects.get(pk=leftovers['id']).display_title, 'Pizza Margherita')
        self.assertEqual(HouseholdTaskInstance.objects.get().standalone_title, 'Pizza Margherita')
        self.assertEqual(blank.status_code, 400)

    def test_a_recipe_cannot_be_attached_later(self):
        entry = self._free().data
        recipe = self.recipe('Pasta', [self.dinner])

        self.client.patch(f"/api/cooking-plan-entries/{entry['id']}/", {'recipe': recipe.id}, format='json')

        self.assertIsNone(CookingPlanEntry.objects.get(pk=entry['id']).recipe)


class NotificationLanguageTests(CookingFixtureMixin, TestCase):
    def setUp(self):
        self.setUpCooking()
        self.task = HouseholdTaskInstance.objects.create(
            standalone_title='Pasta', system_action='cook_meal', occurrence_date=self.today, scheduled_date=self.today,
        )

    def _subjects_by_recipient(self):
        from django.core import mail
        return {m.to[0]: m.subject for m in mail.outbox}

    def test_default_is_german_and_each_member_gets_their_own_language(self):
        from .services.notifications import notify_task_due
        HouseholdMember.objects.filter(user=self.anna).update(notification_language='en')

        notify_task_due(self.task)

        self.assertEqual(self._subjects_by_recipient(), {
            'tim@example.com': 'Heute kochen wir: Pasta',
            'anna@example.com': 'Cooking today: Pasta',
        })

    def test_every_type_exists_in_every_language(self):
        from .models import NotificationPreference
        from .services.notifications import NOTIFICATION_MESSAGES
        types = {code for code, _ in NotificationPreference.NOTIFICATION_TYPE_CHOICES}

        for language, messages in NOTIFICATION_MESSAGES.items():
            self.assertEqual(set(messages), types, language)
            for text in messages.values():
                self.assertIn('subject', text)
                self.assertIn('body', text)

    def test_an_account_without_a_member_profile_gets_german(self):
        from .services.notifications import notification_language
        admin = User.objects.create_user(username='admin', password='pw')

        self.assertEqual(notification_language(admin), 'de')

    def test_ordinary_tasks_are_translated_too(self):
        from django.core import mail
        from .services.notifications import notify_task_due
        HouseholdMember.objects.filter(user=self.tim).update(notification_language='en')
        task = HouseholdTaskInstance.objects.create(
            standalone_title='Müll rausbringen', occurrence_date=self.today, scheduled_date=self.today, assigned_to=self.tim,
        )

        notify_task_due(task)

        self.assertEqual(mail.outbox[0].subject, 'Task due today: Müll rausbringen')

    def test_test_email_uses_the_users_language(self):
        from django.core import mail
        from .services.notifications import send_test_email
        HouseholdMember.objects.filter(user=self.anna).update(notification_language='en')

        send_test_email(self.tim)
        send_test_email(self.anna)

        self.assertEqual([m.subject for m in mail.outbox], ['HUSEHOLD Test-Benachrichtigung', 'HUSEHOLD test notification'])

    def test_language_is_a_member_setting_with_validated_choices(self):
        member = HouseholdMember.objects.get(user=self.tim)

        ok = self.client.patch(f'/api/members/{member.id}/', {'notification_language': 'en'}, format='json')
        bad = self.client.patch(f'/api/members/{member.id}/', {'notification_language': 'fr'}, format='json')

        self.assertEqual(ok.data['notification_language'], 'en')
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.get('/api/members/me/').data['notification_language'], 'en')


class StayLoggedInTests(TestCase):
    def setUp(self):
        User.objects.create_user(username='tim', password='pw')

    def test_refreshing_issues_a_new_refresh_token_and_the_session_lasts_half_a_year(self):
        from datetime import datetime, timezone as dt_timezone
        from rest_framework_simplejwt.tokens import RefreshToken
        client = APIClient()
        pair = client.post('/api/auth/token/', {'username': 'tim', 'password': 'pw'}, format='json').data

        refreshed = client.post('/api/auth/token/refresh/', {'refresh': pair['refresh']}, format='json')

        self.assertEqual(refreshed.status_code, 200)
        self.assertIn('access', refreshed.data)
        self.assertIn('refresh', refreshed.data)  # rotation: store this one from now on
        self.assertNotEqual(refreshed.data['refresh'], pair['refresh'])
        lifetime = datetime.fromtimestamp(RefreshToken(pair['refresh'])['exp'], dt_timezone.utc) - datetime.now(dt_timezone.utc)
        self.assertGreater(lifetime.days, 170)


class PackingListTests(TestCase):
    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw')
        self.anna = User.objects.create_user(username='anna', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)
        self.today = dj_timezone.localdate()

    def test_creating_a_list_requires_at_least_one_participant(self):
        response = self.client.post('/api/packing-lists/', {
            'name': 'Beach week', 'start_date': self.today, 'end_date': self.today + timedelta(days=7),
            'participant_ids': [],
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertFalse(PackingList.objects.exists())

    def test_creating_a_list_adds_the_given_participants(self):
        response = self.client.post('/api/packing-lists/', {
            'name': 'Beach week', 'start_date': self.today, 'end_date': self.today + timedelta(days=7),
            'participant_ids': [self.tim.id, self.anna.id],
        }, format='json')

        self.assertEqual(response.status_code, 201)
        packing_list = PackingList.objects.get(pk=response.data['id'])
        self.assertEqual(
            set(packing_list.participants.values_list('user_id', flat=True)), {self.tim.id, self.anna.id},
        )

    def test_add_and_remove_participant(self):
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        PackingListParticipant.objects.create(packing_list=packing_list, user=self.tim)

        added = self.client.post(f'/api/packing-lists/{packing_list.id}/add-participant/', {'user_id': self.anna.id}, format='json')
        self.assertEqual(added.status_code, 200)
        self.assertTrue(PackingListParticipant.objects.filter(packing_list=packing_list, user=self.anna).exists())

        removed = self.client.post(f'/api/packing-lists/{packing_list.id}/remove-participant/', {'user_id': self.anna.id}, format='json')
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(PackingListParticipant.objects.filter(packing_list=packing_list, user=self.anna).exists())

    def test_update_with_participant_ids_syncs_them_to_match_exactly(self):
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        PackingListParticipant.objects.create(packing_list=packing_list, user=self.tim)

        response = self.client.patch(f'/api/packing-lists/{packing_list.id}/', {
            'name': 'Beach week', 'start_date': self.today, 'end_date': self.today,
            'participant_ids': [self.anna.id],
        }, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(packing_list.participants.values_list('user_id', flat=True)), {self.anna.id},
        )

    def test_update_without_participant_ids_leaves_participants_untouched(self):
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        PackingListParticipant.objects.create(packing_list=packing_list, user=self.tim)

        response = self.client.patch(f'/api/packing-lists/{packing_list.id}/', {'name': 'Beach week 2'}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(PackingListParticipant.objects.filter(packing_list=packing_list, user=self.tim).exists())

    def test_update_cannot_clear_all_participants(self):
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        PackingListParticipant.objects.create(packing_list=packing_list, user=self.tim)

        response = self.client.patch(f'/api/packing-lists/{packing_list.id}/', {'participant_ids': []}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertTrue(PackingListParticipant.objects.filter(packing_list=packing_list, user=self.tim).exists())

    def test_items_are_a_single_flat_list_not_split_per_participant(self):
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        PackingListParticipant.objects.create(packing_list=packing_list, user=self.tim)
        PackingListParticipant.objects.create(packing_list=packing_list, user=self.anna)

        response = self.client.post('/api/packing-items/', {'packing_list': packing_list.id, 'text': 'Sunscreen'}, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(list(PackingList.objects.get(pk=packing_list.id).items.values_list('text', flat=True)), ['Sunscreen'])

    def test_packing_items_are_filtered_by_list_query_param(self):
        list_a = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        list_b = PackingList.objects.create(name='Ski trip', start_date=self.today, end_date=self.today)
        PackingListItem.objects.create(packing_list=list_a, text='Towel')
        PackingListItem.objects.create(packing_list=list_b, text='Skis')

        response = self.client.get(f'/api/packing-items/?list={list_a.id}')

        self.assertEqual([i['text'] for i in response.data['results']], ['Towel'])

    def test_toggling_is_packed_via_patch(self):
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        item = PackingListItem.objects.create(packing_list=packing_list, text='Towel')

        response = self.client.patch(f'/api/packing-items/{item.id}/', {'is_packed': True}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['is_packed'])

    def test_add_bucket_copies_its_items_onto_the_list(self):
        bucket = PackingBucket.objects.create(name='Sommerurlaub', color_hex='#ffcc00')
        PackingBucketItem.objects.create(bucket=bucket, text='Sonnencreme')
        PackingBucketItem.objects.create(bucket=bucket, text='Badehose')
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)

        response = self.client.post(f'/api/packing-lists/{packing_list.id}/add-bucket/', {'bucket_id': bucket.id}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(PackingList.objects.get(pk=packing_list.id).items.values_list('text', flat=True)),
            {'Sonnencreme', 'Badehose'},
        )

    def test_a_bucket_cannot_be_added_twice_to_the_same_list(self):
        bucket = PackingBucket.objects.create(name='Sommerurlaub')
        PackingBucketItem.objects.create(bucket=bucket, text='Sonnencreme')
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        self.client.post(f'/api/packing-lists/{packing_list.id}/add-bucket/', {'bucket_id': bucket.id}, format='json')

        response = self.client.post(f'/api/packing-lists/{packing_list.id}/add-bucket/', {'bucket_id': bucket.id}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(packing_list.items.count(), 1)

    def test_toggle_archived_on_a_packing_list(self):
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)

        archived = self.client.post(f'/api/packing-lists/{packing_list.id}/toggle-archived/')
        self.assertEqual(archived.status_code, 200)
        self.assertTrue(archived.data['is_archived'])

        unarchived = self.client.post(f'/api/packing-lists/{packing_list.id}/toggle-archived/')
        self.assertFalse(unarchived.data['is_archived'])

    def test_copy_creates_a_new_list_with_the_items_unpacked(self):
        source = PackingList.objects.create(name='Sommerurlaub 2025', start_date=self.today, end_date=self.today)
        PackingListItem.objects.create(packing_list=source, text='Sonnencreme', is_packed=True)
        PackingListItem.objects.create(packing_list=source, text='Badehose', is_packed=False)

        response = self.client.post(f'/api/packing-lists/{source.id}/copy/', {
            'name': 'Sommerurlaub 2026', 'start_date': self.today, 'end_date': self.today + timedelta(days=7),
            'participant_ids': [self.tim.id],
        }, format='json')

        self.assertEqual(response.status_code, 201)
        new_list = PackingList.objects.get(pk=response.data['id'])
        self.assertNotEqual(new_list.id, source.id)
        self.assertEqual(sorted(new_list.items.values_list('text', flat=True)), ['Badehose', 'Sonnencreme'])
        self.assertFalse(new_list.items.filter(is_packed=True).exists())
        # The source list is untouched.
        self.assertTrue(source.items.filter(text='Sonnencreme', is_packed=True).exists())

    def test_copy_requires_at_least_one_participant(self):
        source = PackingList.objects.create(name='Sommerurlaub 2025', start_date=self.today, end_date=self.today)

        response = self.client.post(f'/api/packing-lists/{source.id}/copy/', {
            'name': 'Sommerurlaub 2026', 'start_date': self.today, 'end_date': self.today, 'participant_ids': [],
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(PackingList.objects.count(), 1)

    def test_copy_does_not_carry_over_added_bucket_history(self):
        bucket = PackingBucket.objects.create(name='Sommerurlaub')
        PackingBucketItem.objects.create(bucket=bucket, text='Sonnencreme')
        source = PackingList.objects.create(name='Sommerurlaub 2025', start_date=self.today, end_date=self.today)
        self.client.post(f'/api/packing-lists/{source.id}/add-bucket/', {'bucket_id': bucket.id}, format='json')

        response = self.client.post(f'/api/packing-lists/{source.id}/copy/', {
            'name': 'Sommerurlaub 2026', 'start_date': self.today, 'end_date': self.today,
            'participant_ids': [self.tim.id],
        }, format='json')

        self.assertEqual(response.status_code, 201)
        new_list = PackingList.objects.get(pk=response.data['id'])
        self.assertEqual(list(new_list.added_buckets.all()), [])
        # So the same bucket can still be added to the copy without a 400.
        add_again = self.client.post(f'/api/packing-lists/{new_list.id}/add-bucket/', {'bucket_id': bucket.id}, format='json')
        self.assertEqual(add_again.status_code, 200)

    def test_add_bucket_skips_items_that_duplicate_an_existing_item_by_name(self):
        bucket = PackingBucket.objects.create(name='Sommerurlaub')
        PackingBucketItem.objects.create(bucket=bucket, text='sonnencreme')
        PackingBucketItem.objects.create(bucket=bucket, text='Badehose')
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        PackingListItem.objects.create(packing_list=packing_list, text='Sonnencreme')

        response = self.client.post(f'/api/packing-lists/{packing_list.id}/add-bucket/', {'bucket_id': bucket.id}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            sorted(packing_list.items.values_list('text', flat=True)), ['Badehose', 'Sonnencreme'],
        )

    def test_cannot_add_two_items_with_the_same_name_case_insensitive(self):
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        PackingListItem.objects.create(packing_list=packing_list, text='Sonnencreme')

        response = self.client.post('/api/packing-items/', {'packing_list': packing_list.id, 'text': 'sonnencreme '}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(packing_list.items.count(), 1)

    def test_cannot_rename_an_item_to_duplicate_another_items_name(self):
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        PackingListItem.objects.create(packing_list=packing_list, text='Sonnencreme')
        towel = PackingListItem.objects.create(packing_list=packing_list, text='Towel')

        response = self.client.patch(f'/api/packing-items/{towel.id}/', {'text': 'Sonnencreme'}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_editing_a_bucket_afterward_does_not_change_lists_it_was_already_added_to(self):
        bucket = PackingBucket.objects.create(name='Sommerurlaub')
        PackingBucketItem.objects.create(bucket=bucket, text='Sonnencreme')
        packing_list = PackingList.objects.create(name='Beach week', start_date=self.today, end_date=self.today)
        self.client.post(f'/api/packing-lists/{packing_list.id}/add-bucket/', {'bucket_id': bucket.id}, format='json')

        PackingBucketItem.objects.create(bucket=bucket, text='Badehose')

        self.assertEqual(list(packing_list.items.values_list('text', flat=True)), ['Sonnencreme'])

    def test_bucket_items_are_shared_household_config_not_scoped_to_a_user(self):
        bucket = PackingBucket.objects.create(name='Übernachten')
        PackingBucketItem.objects.create(bucket=bucket, text='Kulturbeutel')
        self.client.force_authenticate(user=self.anna)

        response = self.client.get('/api/packing-buckets/')

        self.assertEqual([b['name'] for b in response.data['results']], ['Übernachten'])

    def test_bucket_item_create_and_delete(self):
        bucket = PackingBucket.objects.create(name='Sommerurlaub')

        # create() always returns a list -- see PackingBucketItemViewSet's
        # fan-out docstring (one request can produce several rows).
        created = self.client.post('/api/packing-bucket-items/', {'bucket': bucket.id, 'text': 'Sonnencreme'}, format='json')
        self.assertEqual(created.status_code, 201)
        self.assertEqual(len(created.data), 1)

        deleted = self.client.delete(f"/api/packing-bucket-items/{created.data[0]['id']}/")
        self.assertEqual(deleted.status_code, 204)


class PackingItemQuantityAndAssigneeTests(TestCase):
    """quantity + assigned_to on PackingListItem/PackingBucketItem (one row
    per person, or one shared unassigned row), the fan-out of a plural
    assignee_ids into one create() per person, and the "person isn't on
    this trip" confirm-or-409 flow shared by item create/update and
    PackingListViewSet.add_bucket (see _non_participant_conflict)."""

    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw')
        self.anna = User.objects.create_user(username='anna', password='pw')
        self.eva = User.objects.create_user(username='eva', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)
        self.today = dj_timezone.localdate()
        self.trip = PackingList.objects.create(name='Skiurlaub', start_date=self.today, end_date=self.today)
        PackingListParticipant.objects.create(packing_list=self.trip, user=self.tim)
        PackingListParticipant.objects.create(packing_list=self.trip, user=self.anna)

    def test_create_item_with_quantity_and_a_participant_assignee(self):
        response = self.client.post('/api/packing-items/', {
            'packing_list': self.trip.id, 'text': 'Unterhemden', 'quantity': 5, 'assignee_ids': [self.tim.id],
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['quantity'], 5)
        self.assertEqual(response.data[0]['assigned_to']['id'], self.tim.id)

    def test_create_item_for_two_people_fans_out_into_two_rows(self):
        response = self.client.post('/api/packing-items/', {
            'packing_list': self.trip.id, 'text': 'Schlafanzug', 'quantity': 1,
            'assignee_ids': [self.tim.id, self.anna.id],
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.data), 2)
        rows = PackingListItem.objects.filter(packing_list=self.trip, text='Schlafanzug')
        self.assertEqual(sorted(r.assigned_to_id for r in rows), sorted([self.tim.id, self.anna.id]))

    def test_create_item_with_no_assignee_is_a_single_shared_row(self):
        response = self.client.post('/api/packing-items/', {
            'packing_list': self.trip.id, 'text': 'Kofferwaage',
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.data), 1)
        self.assertIsNone(response.data[0]['assigned_to'])

    def test_same_text_for_a_different_person_is_allowed(self):
        PackingListItem.objects.create(packing_list=self.trip, text='Schlafanzug', assigned_to=self.tim)

        response = self.client.post('/api/packing-items/', {
            'packing_list': self.trip.id, 'text': 'Schlafanzug', 'assignee_ids': [self.anna.id],
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(PackingListItem.objects.filter(packing_list=self.trip, text='Schlafanzug').count(), 2)

    def test_same_text_for_the_same_person_is_rejected(self):
        PackingListItem.objects.create(packing_list=self.trip, text='Schlafanzug', assigned_to=self.tim)

        response = self.client.post('/api/packing-items/', {
            'packing_list': self.trip.id, 'text': 'schlafanzug ', 'assignee_ids': [self.tim.id],
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(PackingListItem.objects.filter(packing_list=self.trip, text='Schlafanzug').count(), 1)

    def test_adding_for_two_people_where_one_already_has_it_only_creates_the_missing_one(self):
        PackingListItem.objects.create(packing_list=self.trip, text='Schlafanzug', assigned_to=self.tim)

        response = self.client.post('/api/packing-items/', {
            'packing_list': self.trip.id, 'text': 'Schlafanzug', 'assignee_ids': [self.tim.id, self.anna.id],
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['assigned_to']['id'], self.anna.id)
        self.assertEqual(PackingListItem.objects.filter(packing_list=self.trip, text='Schlafanzug').count(), 2)

    def test_create_item_assigned_to_a_non_participant_returns_409(self):
        response = self.client.post('/api/packing-items/', {
            'packing_list': self.trip.id, 'text': 'Schlafanzug', 'assignee_ids': [self.eva.id],
        }, format='json')

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['non_participants'], [{'id': self.eva.id, 'username': 'eva'}])
        self.assertFalse(PackingListItem.objects.filter(text='Schlafanzug').exists())

    def test_confirming_creates_the_item_with_the_assignment_kept(self):
        response = self.client.post('/api/packing-items/', {
            'packing_list': self.trip.id, 'text': 'Schlafanzug', 'assignee_ids': [self.eva.id],
            'confirm_non_participants': True,
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data[0]['assigned_to']['id'], self.eva.id)
        # Confirming alone, without add_to_trip, does NOT make Eva a participant.
        self.assertFalse(PackingListParticipant.objects.filter(packing_list=self.trip, user=self.eva).exists())

    def test_confirming_with_add_to_trip_also_adds_the_participant(self):
        response = self.client.post('/api/packing-items/', {
            'packing_list': self.trip.id, 'text': 'Schlafanzug', 'assignee_ids': [self.eva.id],
            'confirm_non_participants': True, 'add_to_trip': [self.eva.id],
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertTrue(PackingListParticipant.objects.filter(packing_list=self.trip, user=self.eva).exists())

    def test_updating_an_items_assignee_to_a_non_participant_also_returns_409(self):
        item = PackingListItem.objects.create(packing_list=self.trip, text='Handtuch')

        response = self.client.patch(f'/api/packing-items/{item.id}/', {'assigned_to_id': self.eva.id}, format='json')

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['non_participants'], [{'id': self.eva.id, 'username': 'eva'}])
        item.refresh_from_db()
        self.assertIsNone(item.assigned_to_id)

    def test_updating_quantity_alone_does_not_trigger_the_participant_check(self):
        item = PackingListItem.objects.create(packing_list=self.trip, text='Handtuch', assigned_to=self.tim)

        response = self.client.patch(f'/api/packing-items/{item.id}/', {'quantity': 2}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['quantity'], 2)

    def test_cannot_update_an_item_to_duplicate_another_rows_text_and_assignee(self):
        PackingListItem.objects.create(packing_list=self.trip, text='Handtuch', assigned_to=self.tim)
        other = PackingListItem.objects.create(packing_list=self.trip, text='Sonnencreme', assigned_to=self.tim)

        response = self.client.patch(f'/api/packing-items/{other.id}/', {'text': 'Handtuch'}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_can_update_an_item_to_the_same_text_as_another_persons_row(self):
        PackingListItem.objects.create(packing_list=self.trip, text='Handtuch', assigned_to=self.tim)
        other = PackingListItem.objects.create(packing_list=self.trip, text='Sonnencreme', assigned_to=self.anna)

        response = self.client.patch(f'/api/packing-items/{other.id}/', {'text': 'Handtuch'}, format='json')

        self.assertEqual(response.status_code, 200)

    def test_add_bucket_with_a_non_participant_assignee_returns_409_and_adds_nothing(self):
        bucket = PackingBucket.objects.create(name='Winterkoffer')
        PackingBucketItem.objects.create(bucket=bucket, text='Schlafanzug', assigned_to=self.eva)

        response = self.client.post(f'/api/packing-lists/{self.trip.id}/add-bucket/', {'bucket_id': bucket.id}, format='json')

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['non_participants'], [{'id': self.eva.id, 'username': 'eva'}])
        self.assertFalse(self.trip.items.exists())
        self.assertFalse(self.trip.added_buckets.filter(pk=bucket.pk).exists())

    def test_add_bucket_confirmed_with_add_to_trip_adds_the_item_and_the_participant(self):
        bucket = PackingBucket.objects.create(name='Winterkoffer')
        PackingBucketItem.objects.create(bucket=bucket, text='Schlafanzug', assigned_to=self.eva)

        response = self.client.post(f'/api/packing-lists/{self.trip.id}/add-bucket/', {
            'bucket_id': bucket.id, 'confirm_non_participants': True, 'add_to_trip': [self.eva.id],
        }, format='json')

        self.assertEqual(response.status_code, 200)
        created_item = self.trip.items.get(text='Schlafanzug')
        self.assertEqual(created_item.assigned_to_id, self.eva.id)
        self.assertTrue(PackingListParticipant.objects.filter(packing_list=self.trip, user=self.eva).exists())

    def test_add_bucket_merges_quantity_into_an_existing_item_with_the_same_name_and_assignee(self):
        existing = PackingListItem.objects.create(packing_list=self.trip, text='Sonnencreme', quantity=1, assigned_to=self.tim)
        bucket = PackingBucket.objects.create(name='Sommerkoffer')
        PackingBucketItem.objects.create(bucket=bucket, text='sonnencreme', quantity=2, assigned_to=self.tim)

        response = self.client.post(f'/api/packing-lists/{self.trip.id}/add-bucket/', {'bucket_id': bucket.id}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.trip.items.count(), 1)
        existing.refresh_from_db()
        self.assertEqual(existing.quantity, 3)

    def test_add_bucket_creates_a_separate_row_for_a_different_assignee_with_the_same_name(self):
        PackingListItem.objects.create(packing_list=self.trip, text='Sonnencreme', quantity=1, assigned_to=self.tim)
        bucket = PackingBucket.objects.create(name='Sommerkoffer')
        PackingBucketItem.objects.create(bucket=bucket, text='sonnencreme', quantity=2, assigned_to=self.anna)

        response = self.client.post(f'/api/packing-lists/{self.trip.id}/add-bucket/', {'bucket_id': bucket.id}, format='json')

        self.assertEqual(response.status_code, 200)
        rows = self.trip.items.filter(text__iexact='Sonnencreme')
        self.assertEqual(rows.count(), 2)
        self.assertEqual({r.assigned_to_id: r.quantity for r in rows}, {self.tim.id: 1, self.anna.id: 2})

    def test_copy_carries_quantity_and_unassigns_a_person_not_on_the_new_trip(self):
        PackingListParticipant.objects.create(packing_list=self.trip, user=self.eva)
        PackingListItem.objects.create(packing_list=self.trip, text='Schlafanzug', quantity=1, assigned_to=self.eva)

        response = self.client.post(f'/api/packing-lists/{self.trip.id}/copy/', {
            'name': 'Skiurlaub 2027', 'start_date': self.today, 'end_date': self.today,
            'participant_ids': [self.tim.id, self.anna.id],  # no Eva this time
        }, format='json')

        self.assertEqual(response.status_code, 201)
        new_item = PackingList.objects.get(pk=response.data['id']).items.get(text='Schlafanzug')
        self.assertEqual(new_item.quantity, 1)
        self.assertIsNone(new_item.assigned_to_id)


class AnalyticsTests(TestCase):
    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw')
        self.anna = User.objects.create_user(username='anna', password='pw')
        HouseholdMember.objects.create(user=self.tim, color_hex='#111111')
        HouseholdMember.objects.create(user=self.anna, color_hex='#222222')
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)
        self.today = dj_timezone.localdate()

    def _task(self, days_ago, assigned_to, status='done'):
        day = self.today - timedelta(days=days_ago)
        return HouseholdTaskInstance.objects.create(
            standalone_title='Task', occurrence_date=day, scheduled_date=day,
            assigned_to=assigned_to, status=status,
        )

    # -- tasks --

    def test_task_stats_overall_and_per_member_excludes_backlog_and_skipped(self):
        self._task(1, self.tim, status='done')
        self._task(2, self.tim, status='pending')
        self._task(3, self.anna, status='done')
        self._task(4, self.anna, status='skipped')  # excluded from both sides
        HouseholdTaskInstance.objects.create(
            standalone_title='Backlogged', occurrence_date=self.today, scheduled_date=self.today,
            assigned_to=self.tim, status='pending', is_in_backlog=True,
        )  # excluded: no day yet

        stats = analytics_service.task_stats(self.today - timedelta(days=7), self.today)

        self.assertEqual(stats['overall'], {'total': 3, 'done': 2, 'rate': 2 / 3})
        by_username = {m['username']: m for m in stats['by_member']}
        self.assertEqual(by_username['tim']['total'], 2)
        self.assertEqual(by_username['tim']['done'], 1)
        self.assertEqual(by_username['anna']['total'], 1)
        self.assertEqual(by_username['anna']['done'], 1)
        self.assertEqual(by_username['tim']['color_hex'], '#111111')

    def test_task_stats_credits_assignee_else_whoever_ticked_it_off(self):
        # Regression: unassigned done tasks (e.g. an unclaimed cook task)
        # counted for nobody, so the members' done counts didn't add up.
        unassigned = self._task(1, None)
        HouseholdTaskEvent.objects.create(task_instance=unassigned, event_type='completed', actor=self.anna)
        # Assigned: stays with the assignee, whoever ticked it off in the app.
        tims_ticked_by_anna = self._task(2, self.tim)
        HouseholdTaskEvent.objects.create(task_instance=tims_ticked_by_anna, event_type='completed', actor=self.anna)
        redone = self._task(3, None)
        HouseholdTaskEvent.objects.create(task_instance=redone, event_type='completed', actor=self.anna)
        HouseholdTaskEvent.objects.create(task_instance=redone, event_type='reopened', actor=self.tim)
        HouseholdTaskEvent.objects.create(task_instance=redone, event_type='completed', actor=self.tim)  # latest wins
        self._task(4, self.tim, status='pending')

        stats = analytics_service.task_stats(self.today - timedelta(days=7), self.today)

        by_username = {m['username']: m for m in stats['by_member']}
        self.assertEqual(stats['overall']['done'], 3)
        self.assertEqual((by_username['tim']['done'], by_username['anna']['done']), (2, 1))
        self.assertEqual(sum(m['done'] for m in stats['by_member']), stats['overall']['done'])
        self.assertEqual((by_username['tim']['total'], by_username['anna']['total']), (2, 0))  # assigned

    def test_task_stats_respects_the_date_range(self):
        self._task(1, self.tim, status='done')
        self._task(40, self.tim, status='done')  # outside the range below

        stats = analytics_service.task_stats(self.today - timedelta(days=7), self.today)
        self.assertEqual(stats['overall']['total'], 1)

    def test_task_stats_on_time_trend_stays_weekly_even_over_a_long_range(self):
        # Same week: one on-time, one late.
        monday = self.today - timedelta(days=self.today.weekday())
        on_time = HouseholdTaskInstance.objects.create(
            standalone_title='On time', occurrence_date=monday, scheduled_date=monday,
            assigned_to=self.tim, status='done', completed_at=dj_timezone.now().replace(
                year=monday.year, month=monday.month, day=monday.day,
            ),
        )
        late = HouseholdTaskInstance.objects.create(
            standalone_title='Late', occurrence_date=monday, scheduled_date=monday,
            assigned_to=self.tim, status='done', completed_at=dj_timezone.now().replace(
                year=monday.year, month=monday.month, day=monday.day,
            ) + timedelta(days=3),
        )
        still_pending = HouseholdTaskInstance.objects.create(
            standalone_title='Pending', occurrence_date=monday, scheduled_date=monday,
            assigned_to=self.tim, status='pending',
        )

        # A 200-day range would use monthly buckets for every other trend.
        stats = analytics_service.task_stats(self.today - timedelta(days=200), self.today)

        week_point = next(p for p in stats['on_time_trend'] if p['bucket'] == monday.isoformat())
        self.assertEqual(week_point['rate'], 1 / 3)  # on_time / (on_time + late + pending)

    # -- meals --

    def test_meal_stats_top_recipes_and_weekly_trend(self):
        pasta = Recipe.objects.create(title='Pasta', servings=2, created_by=self.tim)
        salad = Recipe.objects.create(title='Salad', servings=2, created_by=self.tim)
        MealEvent.objects.create(recipe=pasta, date_cooked=self.today - timedelta(days=1))
        MealEvent.objects.create(recipe=pasta, date_cooked=self.today - timedelta(days=8))
        MealEvent.objects.create(recipe=salad, date_cooked=self.today - timedelta(days=2))

        stats = analytics_service.meal_stats(self.today - timedelta(days=30), self.today)

        self.assertEqual(stats['top_recipes'][0], {'recipe_id': pasta.id, 'title': 'Pasta', 'count': 2})
        self.assertEqual(sum(point['count'] for point in stats['trend']), 3)
        self.assertEqual(stats['granularity'], 'week')

    def test_meal_stats_top_labels_count_each_cooked_meal_per_label(self):
        quick = Label.objects.create(name_de='Testschnell', name_en='Testquick', color_hex='#ff9900')
        healthy = Label.objects.create(name_de='Testgesund', color_hex='#00aa00')
        pasta = Recipe.objects.create(title='Pasta', servings=2, created_by=self.tim)
        pasta.labels.set([quick, healthy])
        salad = Recipe.objects.create(title='Salad', servings=2, created_by=self.tim)
        salad.labels.set([healthy])
        plain = Recipe.objects.create(title='Plain', servings=2, created_by=self.tim)  # no label: not counted
        for recipe in (pasta, pasta, salad, plain):
            MealEvent.objects.create(recipe=recipe, date_cooked=self.today - timedelta(days=1))
        MealEvent.objects.create(recipe=salad, date_cooked=self.today - timedelta(days=60))  # outside the range

        stats = analytics_service.meal_stats(self.today - timedelta(days=30), self.today)

        self.assertEqual(stats['top_labels'], [
            {'label_id': healthy.id, 'name_de': 'Testgesund', 'name_en': '', 'color_hex': '#00aa00', 'count': 3},
            {'label_id': quick.id, 'name_de': 'Testschnell', 'name_en': 'Testquick', 'color_hex': '#ff9900', 'count': 2},
        ])

    def test_meal_stats_switches_to_monthly_buckets_over_a_long_range(self):
        recipe = Recipe.objects.create(title='Pasta', servings=2, created_by=self.tim)
        MealEvent.objects.create(recipe=recipe, date_cooked=self.today)

        stats = analytics_service.meal_stats(self.today - timedelta(days=200), self.today)

        self.assertEqual(stats['granularity'], 'month')

    # -- purchases --

    def test_purchase_stats_groups_by_name_case_insensitively(self):
        PurchaseRecord.objects.create(title='Milk', purchased_on=self.today)
        PurchaseRecord.objects.create(title='milk', purchased_on=self.today - timedelta(days=1))
        PurchaseRecord.objects.create(title='Bread', purchased_on=self.today)

        stats = analytics_service.purchase_stats(self.today - timedelta(days=7), self.today)

        top = {item['title'].lower(): item['count'] for item in stats['top_items']}
        self.assertEqual(top['milk'], 2)
        self.assertEqual(top['bread'], 1)

    # -- vouchers --

    def test_voucher_stats_active_total_excludes_archived_and_valueless(self):
        Voucher.objects.create(title='Active', total_value=Decimal('50.00'), remaining_balance=Decimal('30.00'))
        Voucher.objects.create(
            title='Archived', total_value=Decimal('20.00'), remaining_balance=Decimal('0.00'), is_archived=True,
        )
        Voucher.objects.create(title='No value gift')  # total_value None -- excluded

        stats = analytics_service.voucher_stats(self.today - timedelta(days=7), self.today)

        self.assertEqual(stats['active_totals'], [{'currency': 'EUR', 'total': 30.0}])

    def test_voucher_stats_redeemed_trend_grouped_by_currency(self):
        eur_voucher = Voucher.objects.create(title='EUR gift', currency='EUR', total_value=Decimal('50.00'), remaining_balance=Decimal('20.00'))
        usd_voucher = Voucher.objects.create(title='USD gift', currency='USD', total_value=Decimal('50.00'), remaining_balance=Decimal('40.00'))
        VoucherRedemption.objects.create(voucher=eur_voucher, redeemed_on=self.today, amount_used=Decimal('30.00'), remaining_after=Decimal('20.00'))
        VoucherRedemption.objects.create(voucher=usd_voucher, redeemed_on=self.today, amount_used=Decimal('10.00'), remaining_after=Decimal('40.00'))

        stats = analytics_service.voucher_stats(self.today - timedelta(days=7), self.today)

        self.assertEqual(len(stats['trend']), 1)
        totals = {t['currency']: t['total'] for t in stats['trend'][0]['totals']}
        self.assertEqual(totals, {'EUR': 30.0, 'USD': 10.0})

    # -- endpoint --

    def test_analytics_endpoint_returns_all_four_sections(self):
        response = self.client.get(f'/api/analytics/?start={self.today - timedelta(days=7)}&end={self.today}')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.data.keys()), {'tasks', 'meals', 'purchases', 'vouchers'})

    def test_analytics_endpoint_works_with_no_range_for_all_time(self):
        response = self.client.get('/api/analytics/')

        self.assertEqual(response.status_code, 200)


class ServiceStatusTests(TestCase):
    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)

    @override_settings(EMAIL_HOST='', VAPID_PUBLIC_KEY='', VAPID_PRIVATE_KEY='', ANTHROPIC_API_KEY='', OPENAI_API_KEY='')
    def test_reports_unconfigured_when_env_vars_are_blank(self):
        response = self.client.get('/api/service-status/')

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['email']['configured'])
        self.assertIsNone(response.data['email']['host'])
        self.assertFalse(response.data['web_push']['configured'])
        self.assertFalse(response.data['shopping_categorization']['configured'])
        self.assertFalse(response.data['social_import']['configured'])

    @override_settings(EMAIL_HOST='smtp-relay.brevo.com', VAPID_PUBLIC_KEY='pub', VAPID_PRIVATE_KEY='priv', ANTHROPIC_API_KEY='key', OPENAI_API_KEY='key')
    def test_reports_configured_when_env_vars_are_set(self):
        response = self.client.get('/api/service-status/')

        self.assertTrue(response.data['email']['configured'])
        self.assertEqual(response.data['email']['host'], 'smtp-relay.brevo.com')
        self.assertTrue(response.data['web_push']['configured'])
        self.assertTrue(response.data['shopping_categorization']['configured'])
        self.assertTrue(response.data['social_import']['configured'])
        self.assertIn('ffmpeg_available', response.data['social_import'])

    def test_requires_authentication(self):
        anon_client = APIClient()

        response = anon_client.get('/api/service-status/')

        self.assertEqual(response.status_code, 401)


class GoogleCalendarLinkTests(TestCase):
    """API-level: status/settings singleton, the OAuth connect/callback
    handshake, and the read-only events endpoint. See GoogleCalendarSyncTests
    for the sync() service logic itself."""

    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)

    def test_load_returns_the_same_singleton(self):
        self.assertEqual(GoogleCalendarLink.load().pk, GoogleCalendarLink.load().pk)

    def test_status_endpoint_reflects_disconnected_by_default(self):
        response = self.client.get('/api/google-calendar/')

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['is_connected'])

    def test_patch_toggles_sync_enabled(self):
        response = self.client.patch('/api/google-calendar/', {'sync_enabled': False}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertFalse(GoogleCalendarLink.load().sync_enabled)

    def test_delete_disconnects_and_clears_cached_events(self):
        link = GoogleCalendarLink.load()
        link.refresh_token = 'sometoken'
        link.save()
        CalendarEvent.objects.create(
            link=link, external_event_id='e1', title='Trip',
            start_datetime=dj_timezone.now(), end_datetime=dj_timezone.now(),
        )

        response = self.client.delete('/api/google-calendar/')

        self.assertEqual(response.status_code, 200)
        link.refresh_from_db()
        self.assertFalse(link.is_connected)
        self.assertEqual(link.events.count(), 0)

    def test_patch_changes_calendar_id(self):
        link = GoogleCalendarLink.load()
        link.refresh_token = 'sometoken'
        link.save()

        response = self.client.patch('/api/google-calendar/', {'calendar_id': 'work@group.calendar.google.com'}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(GoogleCalendarLink.load().calendar_id, 'work@group.calendar.google.com')

    def test_calendar_list_requires_connection(self):
        response = self.client.get('/api/google-calendar/calendars/')

        self.assertEqual(response.status_code, 400)

    @patch.object(google_calendar_service, 'list_calendars')
    def test_calendar_list_returns_googles_calendars(self, mock_list):
        link = GoogleCalendarLink.load()
        link.refresh_token = 'sometoken'
        link.save()
        mock_list.return_value = [
            {'id': 'primary', 'summary': 'tim@gmail.com', 'primary': True},
            {'id': 'work@group.calendar.google.com', 'summary': 'Work', 'primary': False},
        ]

        response = self.client.get('/api/google-calendar/calendars/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 2)

    def test_sync_now_requires_connection(self):
        response = self.client.post('/api/google-calendar/sync-now/')

        self.assertEqual(response.status_code, 400)

    @patch.object(google_calendar_service, 'sync')
    def test_sync_now_returns_the_synced_count(self, mock_sync):
        link = GoogleCalendarLink.load()
        link.refresh_token = 'sometoken'
        link.save()
        mock_sync.return_value = 5

        response = self.client.post('/api/google-calendar/sync-now/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['synced'], 5)

    def test_connect_url_requires_authentication(self):
        anon_client = APIClient()

        response = anon_client.get('/api/google-calendar/connect-url/')

        self.assertEqual(response.status_code, 401)

    @override_settings(GOOGLE_CLIENT_ID='test-client-id')
    def test_connect_url_contains_client_id_and_a_state(self):
        response = self.client.get('/api/google-calendar/connect-url/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('client_id=test-client-id', response.data['url'])
        self.assertIn('state=', response.data['url'])

    def test_callback_without_a_valid_state_redirects_with_error(self):
        response = self.client.get('/api/google-calendar/callback/?state=bogus&code=abc')

        self.assertEqual(response.status_code, 302)
        self.assertIn('google_calendar=error', response.url)
        self.assertFalse(GoogleCalendarLink.load().is_connected)

    @patch.object(google_calendar_service, 'sync')
    @patch.object(google_calendar_service, 'exchange_code')
    def test_callback_with_a_valid_state_saves_the_refresh_token(self, mock_exchange, mock_sync):
        mock_exchange.return_value = {'refresh_token': 'brand-new-token', 'access_token': 'a'}
        state = self.client.get('/api/google-calendar/connect-url/').data['url'].split('state=')[1]

        response = self.client.get(f'/api/google-calendar/callback/?state={state}&code=abc')

        self.assertEqual(response.status_code, 302)
        self.assertIn('google_calendar=connected', response.url)
        link = GoogleCalendarLink.load()
        self.assertEqual(link.refresh_token, 'brand-new-token')
        self.assertTrue(link.sync_enabled)

    @patch.object(google_calendar_service, 'sync')
    @patch.object(google_calendar_service, 'exchange_code')
    def test_callback_triggers_an_immediate_sync(self, mock_exchange, mock_sync):
        # So the overlay is populated right away instead of waiting up to
        # 15 minutes for the next cron tick.
        mock_exchange.return_value = {'refresh_token': 'brand-new-token'}
        state = self.client.get('/api/google-calendar/connect-url/').data['url'].split('state=')[1]

        self.client.get(f'/api/google-calendar/callback/?state={state}&code=abc')

        mock_sync.assert_called_once()

    @patch.object(google_calendar_service, 'sync')
    @patch.object(google_calendar_service, 'exchange_code')
    def test_callback_still_reports_success_if_the_immediate_sync_fails(self, mock_exchange, mock_sync):
        # The connection itself already succeeded -- a sync hiccup right
        # after shouldn't turn that into an error; cron picks it up later.
        mock_exchange.return_value = {'refresh_token': 'brand-new-token'}
        mock_sync.side_effect = Exception('network blip')
        state = self.client.get('/api/google-calendar/connect-url/').data['url'].split('state=')[1]

        response = self.client.get(f'/api/google-calendar/callback/?state={state}&code=abc')

        self.assertIn('google_calendar=connected', response.url)
        self.assertTrue(GoogleCalendarLink.load().is_connected)

    @patch.object(google_calendar_service, 'exchange_code')
    def test_callback_without_a_refresh_token_redirects_with_error(self, mock_exchange):
        # Google only returns a refresh_token on first consent unless
        # prompt=consent forces it -- if that's ever missing, don't silently
        # "connect" with nothing to sync from.
        mock_exchange.return_value = {'access_token': 'a'}
        state = self.client.get('/api/google-calendar/connect-url/').data['url'].split('state=')[1]

        response = self.client.get(f'/api/google-calendar/callback/?state={state}&code=abc')

        self.assertIn('google_calendar=error', response.url)
        self.assertFalse(GoogleCalendarLink.load().is_connected)

    def test_state_is_single_use(self):
        state = self.client.get('/api/google-calendar/connect-url/').data['url'].split('state=')[1]
        with patch.object(google_calendar_service, 'exchange_code', return_value={'refresh_token': 't'}), \
                patch.object(google_calendar_service, 'sync'):
            self.client.get(f'/api/google-calendar/callback/?state={state}&code=abc')

        second = self.client.get(f'/api/google-calendar/callback/?state={state}&code=abc')

        self.assertIn('google_calendar=error', second.url)

    def test_calendar_events_filtered_by_date_range(self):
        link = GoogleCalendarLink.load()
        in_range = CalendarEvent.objects.create(
            link=link, external_event_id='in', title='In range',
            start_datetime=dj_timezone.make_aware(dj_timezone.datetime(2026, 6, 10, 9, 0)),
            end_datetime=dj_timezone.make_aware(dj_timezone.datetime(2026, 6, 10, 10, 0)),
        )
        CalendarEvent.objects.create(
            link=link, external_event_id='out', title='Out of range',
            start_datetime=dj_timezone.make_aware(dj_timezone.datetime(2026, 7, 1, 9, 0)),
            end_datetime=dj_timezone.make_aware(dj_timezone.datetime(2026, 7, 1, 10, 0)),
        )

        response = self.client.get('/api/calendar-events/?start=2026-06-01&end=2026-06-30')

        self.assertEqual([e['id'] for e in response.data['results']], [in_range.id])


class GoogleCalendarSyncTests(TestCase):
    """The sync() service function -- filtering (cancelled/declined),
    all-day parsing, and replacing the previous window's snapshot."""

    def _events_response(self, items):
        response = type('R', (), {})()
        response.raise_for_status = lambda: None
        response.json = lambda: {'items': items}
        return response

    def _token_response(self, access_token='new-access-token'):
        response = type('R', (), {})()
        response.status_code = 200
        response.raise_for_status = lambda: None
        response.json = lambda: {'access_token': access_token}
        return response

    def test_sync_returns_none_when_not_connected(self):
        self.assertIsNone(google_calendar_service.sync())

    def test_sync_returns_none_when_disabled(self):
        link = GoogleCalendarLink.load()
        link.refresh_token = 'token'
        link.sync_enabled = False
        link.save()

        self.assertIsNone(google_calendar_service.sync())

    @patch('household.services.google_calendar.requests.get')
    @patch('household.services.google_calendar.requests.post')
    def test_sync_filters_cancelled_and_declined_events(self, mock_post, mock_get):
        link = GoogleCalendarLink.load()
        link.refresh_token = 'token'
        link.save()
        mock_post.return_value = self._token_response()
        mock_get.return_value = self._events_response([
            {
                'id': 'kept', 'summary': 'Kept event', 'status': 'confirmed',
                'start': {'dateTime': '2026-06-10T09:00:00+02:00'}, 'end': {'dateTime': '2026-06-10T10:00:00+02:00'},
            },
            {
                'id': 'cancelled', 'summary': 'Cancelled event', 'status': 'cancelled',
                'start': {'dateTime': '2026-06-11T09:00:00+02:00'}, 'end': {'dateTime': '2026-06-11T10:00:00+02:00'},
            },
            {
                'id': 'declined', 'summary': 'Declined event', 'status': 'confirmed',
                'start': {'dateTime': '2026-06-12T09:00:00+02:00'}, 'end': {'dateTime': '2026-06-12T10:00:00+02:00'},
                'attendees': [{'self': True, 'responseStatus': 'declined'}],
            },
            {
                'id': 'tentative', 'summary': 'Tentative event', 'status': 'confirmed',
                'start': {'dateTime': '2026-06-13T09:00:00+02:00'}, 'end': {'dateTime': '2026-06-13T10:00:00+02:00'},
                'attendees': [{'self': True, 'responseStatus': 'tentative'}],
            },
        ])

        count = google_calendar_service.sync()

        self.assertEqual(count, 2)
        self.assertEqual(
            set(CalendarEvent.objects.values_list('external_event_id', flat=True)), {'kept', 'tentative'},
        )
        link.refresh_from_db()
        self.assertIsNotNone(link.last_synced_at)

    @patch('household.services.google_calendar.requests.get')
    @patch('household.services.google_calendar.requests.post')
    def test_sync_parses_all_day_events(self, mock_post, mock_get):
        link = GoogleCalendarLink.load()
        link.refresh_token = 'token'
        link.save()
        mock_post.return_value = self._token_response()
        mock_get.return_value = self._events_response([
            {
                'id': 'trip', 'summary': 'Weekend trip', 'status': 'confirmed',
                'start': {'date': '2026-06-20'}, 'end': {'date': '2026-06-22'},
            },
        ])

        google_calendar_service.sync()

        event = CalendarEvent.objects.get(external_event_id='trip')
        self.assertTrue(event.is_all_day)

    @patch('household.services.google_calendar.requests.get')
    @patch('household.services.google_calendar.requests.post')
    def test_sync_removes_events_no_longer_returned(self, mock_post, mock_get):
        link = GoogleCalendarLink.load()
        link.refresh_token = 'token'
        link.save()
        CalendarEvent.objects.create(
            link=link, external_event_id='stale', title='Removed on Google',
            start_datetime=dj_timezone.now(), end_datetime=dj_timezone.now() + timedelta(hours=1),
        )
        mock_post.return_value = self._token_response()
        mock_get.return_value = self._events_response([])

        google_calendar_service.sync()

        self.assertFalse(CalendarEvent.objects.filter(external_event_id='stale').exists())

    def _colors_response(self):
        response = type('R', (), {})()
        response.raise_for_status = lambda: None
        response.json = lambda: {'event': {'11': {'background': '#dc2127'}}}
        return response

    def _calendar_response(self, background_color='#7986cb'):
        response = type('R', (), {})()
        response.raise_for_status = lambda: None
        response.json = lambda: {'backgroundColor': background_color}
        return response

    @patch('household.services.google_calendar.requests.get')
    @patch('household.services.google_calendar.requests.post')
    def test_sync_resolves_event_color_from_colorid(self, mock_post, mock_get):
        link = GoogleCalendarLink.load()
        link.refresh_token = 'token'
        link.save()
        mock_post.return_value = self._token_response()
        mock_get.side_effect = [
            self._events_response([
                {
                    'id': 'red', 'summary': 'Tomato-colored event', 'status': 'confirmed', 'colorId': '11',
                    'start': {'dateTime': '2026-06-10T09:00:00+02:00'}, 'end': {'dateTime': '2026-06-10T10:00:00+02:00'},
                },
                {
                    'id': 'default', 'summary': 'Uses the calendar default', 'status': 'confirmed',
                    'start': {'dateTime': '2026-06-11T09:00:00+02:00'}, 'end': {'dateTime': '2026-06-11T10:00:00+02:00'},
                },
            ]),
            self._colors_response(),
            self._calendar_response(),
        ]

        google_calendar_service.sync()

        self.assertEqual(CalendarEvent.objects.get(external_event_id='red').color_hex, '#dc2127')
        self.assertEqual(CalendarEvent.objects.get(external_event_id='default').color_hex, '#7986cb')

    @patch('household.services.google_calendar.requests.get')
    @patch('household.services.google_calendar.requests.post')
    def test_sync_survives_a_colors_lookup_failure(self, mock_post, mock_get):
        # Colors are a nice-to-have -- a hiccup fetching them shouldn't
        # break the sync of the events themselves.
        link = GoogleCalendarLink.load()
        link.refresh_token = 'token'
        link.save()
        mock_post.return_value = self._token_response()
        mock_get.side_effect = [
            self._events_response([
                {
                    'id': 'e1', 'summary': 'Still synced', 'status': 'confirmed',
                    'start': {'dateTime': '2026-06-10T09:00:00+02:00'}, 'end': {'dateTime': '2026-06-10T10:00:00+02:00'},
                },
            ]),
            Exception('colors endpoint down'),
        ]

        count = google_calendar_service.sync()

        self.assertEqual(count, 1)
        self.assertEqual(CalendarEvent.objects.get(external_event_id='e1').color_hex, '')


class GoogleCalendarSyncFailureTests(TestCase):
    """A failing sync is recorded on the link (and cleared again on
    success), and send_notifications turns a lasting outage into one
    calendar_sync_failed heads-up per outage."""

    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw', email='tim@example.com')
        self.anna = User.objects.create_user(username='anna', password='pw', email='anna@example.com')
        HouseholdMember.objects.create(user=self.tim, role='member')
        HouseholdMember.objects.create(user=self.anna, role='member')
        self.link = GoogleCalendarLink.load()
        self.link.refresh_token = 'token'
        self.link.save()

    def _response(self, status_code, payload):
        response = requests.Response()
        response.status_code = status_code
        response._content = json.dumps(payload).encode()
        return response

    def _fail_with_invalid_grant(self):
        with patch('household.services.google_calendar.requests.post',
                   return_value=self._response(400, {'error': 'invalid_grant'})):
            with self.assertRaises(google_calendar_service.SyncError) as ctx:
                google_calendar_service.sync()
        return ctx.exception

    def _fail_with_network_error(self):
        with patch('household.services.google_calendar.requests.post',
                   side_effect=requests.ConnectionError('no route')):
            with self.assertRaises(google_calendar_service.SyncError):
                google_calendar_service.sync()

    def _succeed(self):
        with patch('household.services.google_calendar.requests.post',
                   return_value=self._response(200, {'access_token': 'a'})), \
                patch('household.services.google_calendar.requests.get',
                      return_value=self._response(200, {'items': []})):
            google_calendar_service.sync()

    def test_invalid_grant_is_recorded_as_needing_a_reconnect(self):
        error = self._fail_with_invalid_grant()

        self.assertEqual(error.code, 'invalid_grant')
        self.link.refresh_from_db()
        self.assertEqual(self.link.consecutive_failures, 1)
        self.assertIsNotNone(self.link.failing_since)
        self.assertTrue(self.link.needs_reconnect)

    def test_failing_since_keeps_the_start_of_the_outage(self):
        self._fail_with_network_error()
        first = GoogleCalendarLink.load().failing_since
        self._fail_with_network_error()

        self.link.refresh_from_db()
        self.assertEqual(self.link.failing_since, first)
        self.assertEqual(self.link.consecutive_failures, 2)
        self.assertEqual(self.link.last_error, 'network')

    def test_a_successful_sync_clears_the_failure_state(self):
        self._fail_with_network_error()
        self._succeed()

        self.link.refresh_from_db()
        self.assertEqual(self.link.consecutive_failures, 0)
        self.assertIsNone(self.link.failing_since)
        self.assertEqual(self.link.last_error, '')
        self.assertIsNotNone(self.link.last_synced_at)

    def test_the_cron_command_logs_one_line_instead_of_crashing(self):
        err = StringIO()
        with patch('household.services.google_calendar.requests.post',
                   return_value=self._response(400, {'error': 'invalid_grant'})):
            call_command('sync_google_calendar', stdout=StringIO(), stderr=err)

        self.assertIn('Sync failed: invalid_grant', err.getvalue())

    def test_invalid_grant_notifies_the_household_once(self):
        from django.core import mail
        self._fail_with_invalid_grant()

        call_command('send_notifications', stdout=StringIO())
        self._fail_with_invalid_grant()
        call_command('send_notifications', stdout=StringIO())

        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['anna@example.com', 'tim@example.com'])
        self.assertEqual(mail.outbox[0].subject, 'Google Kalender-Sync funktioniert nicht')
        self.assertIn('neu verbinden', mail.outbox[0].body)

    def test_a_single_network_blip_does_not_notify(self):
        from django.core import mail
        self._fail_with_network_error()

        call_command('send_notifications', stdout=StringIO())

        self.assertEqual(mail.outbox, [])

    def test_a_lasting_network_outage_notifies(self):
        from django.core import mail
        self._fail_with_network_error()
        self._fail_with_network_error()

        call_command('send_notifications', stdout=StringIO())

        self.assertEqual(len(mail.outbox), 2)
        self.assertIn('nicht mehr synchronisiert', mail.outbox[0].body)

    def test_a_new_outage_after_recovery_notifies_again(self):
        from django.core import mail
        self._fail_with_invalid_grant()
        call_command('send_notifications', stdout=StringIO())
        self._succeed()
        self._fail_with_invalid_grant()
        call_command('send_notifications', stdout=StringIO())

        self.assertEqual(len(mail.outbox), 4)

    @patch.object(google_calendar_service, 'sync')
    @patch.object(google_calendar_service, 'exchange_code', return_value={'refresh_token': 'fresh'})
    def test_reconnecting_ends_the_outage(self, _exchange, _sync):
        # sync() itself is mocked here, so the outage is set up by hand.
        self.link.consecutive_failures = 3
        self.link.failing_since = dj_timezone.now()
        self.link.last_error = 'invalid_grant'
        self.link.save()
        cache.set('gcal_oauth_state:s', True)

        self.client.get('/api/google-calendar/callback/?state=s&code=c')

        self.link.refresh_from_db()
        self.assertIsNone(self.link.failing_since)
        self.assertFalse(self.link.needs_reconnect)


class IngredientCategorizationTests(TestCase):
    """Shopping list thematic clustering -- see PLANNING.md item E. The
    starter IngredientCategory rows come from migration 0034, already
    present in the test database."""

    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)

    def test_dictionary_match(self):
        category = categorization_service.categorize_text('Tomaten')

        self.assertEqual(category.name_de, 'Obst & Gemüse')

    @override_settings(ANTHROPIC_API_KEY='')
    def test_no_match_without_an_api_key_returns_none(self):
        # Explicitly blank -- the LLM fallback must be skipped entirely, not
        # attempted and fail (and not accidentally hit the real API if a dev
        # .env happens to have a real key set).
        category = categorization_service.categorize_text('Xyzzyfrobnicator')

        self.assertIsNone(category)

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_categorization.requests.post')
    def test_llm_fallback_when_dictionary_misses(self, mock_post):
        response = type('R', (), {})()
        response.raise_for_status = lambda: None
        response.json = lambda: {'content': [{'type': 'text', 'text': 'Drogerie & Haushalt'}]}
        mock_post.return_value = response

        category = categorization_service.categorize_text('Wunderbatterie 9000')

        self.assertEqual(category.name_de, 'Drogerie & Haushalt')

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_categorization.requests.post')
    def test_llm_request_sends_no_temperature_and_skips_thinking_blocks(self, mock_post):
        # Haiku 5.5 rejects `temperature` with a 400, and thinks adaptively,
        # so the answer can come after an (empty) thinking block.
        response = type('R', (), {})()
        response.raise_for_status = lambda: None
        response.json = lambda: {'content': [
            {'type': 'thinking', 'thinking': ''},
            {'type': 'text', 'text': 'Drogerie & Haushalt'},
        ]}
        mock_post.return_value = response

        category = categorization_service.categorize_text('Xyzzyfrobnicator')

        self.assertEqual(category.name_de, 'Drogerie & Haushalt')
        self.assertNotIn('temperature', mock_post.call_args.kwargs['json'])

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_categorization.requests.post')
    def test_llm_response_outside_the_known_categories_is_ignored(self, mock_post):
        response = type('R', (), {})()
        response.raise_for_status = lambda: None
        response.json = lambda: {'content': [{'type': 'text', 'text': 'Not a real category'}]}
        mock_post.return_value = response

        category = categorization_service.categorize_text('Something weird')

        self.assertIsNone(category)

    def test_categorize_ingredient_sets_category_once(self):
        ingredient = Ingredient.objects.create(name='Apfel')

        categorization_service.categorize_ingredient(ingredient)

        self.assertEqual(ingredient.category.name_de, 'Obst & Gemüse')

    def test_categorize_ingredient_never_overwrites_an_existing_category(self):
        other = IngredientCategory.objects.get(name_de='Sonstiges')
        ingredient = Ingredient.objects.create(name='Apfel', category=other)

        categorization_service.categorize_ingredient(ingredient)

        ingredient.refresh_from_db()
        self.assertEqual(ingredient.category, other)

    def test_shopping_item_inherits_category_from_its_linked_ingredient(self):
        produce = IngredientCategory.objects.get(name_de='Obst & Gemüse')
        ingredient = Ingredient.objects.create(name='Ananas', category=produce)
        shopping_list = ShoppingList.objects.create(name='Liste')
        item = ShoppingListItem.objects.create(shopping_list=shopping_list, title='Ananas', ingredient=ingredient)

        categorization_service.categorize_shopping_item(item)

        self.assertEqual(item.category, produce)

    def test_shopping_item_without_an_ingredient_link_categorizes_its_own_title(self):
        shopping_list = ShoppingList.objects.create(name='Liste')
        item = ShoppingListItem.objects.create(shopping_list=shopping_list, title='Batterien')

        categorization_service.categorize_shopping_item(item)

        self.assertEqual(item.category.name_de, 'Drogerie & Haushalt')

    def test_recipe_ingredient_creation_via_api_gets_categorized(self):
        response = self.client.post('/api/recipes/', {
            'title': 'Apfelkuchen', 'servings': 4,
            'ingredients': [{'ingredient_name': 'Apfel', 'quantity': 3, 'unit': None, 'note': ''}],
        }, format='json')

        self.assertEqual(response.status_code, 201)
        ingredient = Ingredient.objects.get(name__iexact='Apfel')
        self.assertEqual(ingredient.category.name_de, 'Obst & Gemüse')

    def test_manual_ingredient_creation_via_api_gets_categorized(self):
        response = self.client.post('/api/ingredients/', {'name': 'Banane'}, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['category'], IngredientCategory.objects.get(name_de='Obst & Gemüse').id)

    def test_manual_ingredient_creation_respects_an_explicit_category(self):
        sonstiges = IngredientCategory.objects.get(name_de='Sonstiges')

        response = self.client.post('/api/ingredients/', {'name': 'Banane', 'category': sonstiges.id}, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['category'], sonstiges.id)

    def test_shopping_item_creation_via_api_gets_categorized(self):
        shopping_list = ShoppingList.objects.create(name='Liste')

        response = self.client.post('/api/shopping/', {'shopping_list': shopping_list.id, 'title': 'Milch'}, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['category'], IngredientCategory.objects.get(name_de='Milchprodukte & Eier').id)

    def test_shopping_item_creation_via_api_creates_and_links_an_ingredient(self):
        # So the name+category are remembered for next time (surfaced in
        # Recipes' config ingredient list), not re-resolved on every add.
        shopping_list = ShoppingList.objects.create(name='Liste')

        response = self.client.post('/api/shopping/', {'shopping_list': shopping_list.id, 'title': 'Nussmus'}, format='json')

        self.assertEqual(response.status_code, 201)
        ingredient = Ingredient.objects.get(name__iexact='Nussmus')
        self.assertEqual(response.data['ingredient'], ingredient.id)
        self.assertEqual(ingredient.category.name_de, 'Konserven & Trockenwaren')
        self.assertEqual(response.data['category'], ingredient.category_id)

    def test_shopping_item_creation_reuses_an_existing_ingredient_case_insensitively(self):
        existing = Ingredient.objects.create(name='Milch')
        shopping_list = ShoppingList.objects.create(name='Liste')

        response = self.client.post('/api/shopping/', {'shopping_list': shopping_list.id, 'title': 'milch'}, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['ingredient'], existing.id)
        self.assertEqual(Ingredient.objects.filter(name__iexact='milch').count(), 1)

    def test_categorize_products_command_backfills_existing_rows(self):
        from django.core.management import call_command

        ingredient = Ingredient.objects.create(name='Karotte')
        shopping_list = ShoppingList.objects.create(name='Liste')
        item = ShoppingListItem.objects.create(shopping_list=shopping_list, title='Gurke')

        call_command('categorize_products')

        ingredient.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(ingredient.category.name_de, 'Obst & Gemüse')
        self.assertEqual(item.category.name_de, 'Obst & Gemüse')


class JobHealthTests(TestCase):
    """Cron job health tracking (services/jobs.py): recording runs, deriving a
    status, and the one-time job_failing notification per outage."""

    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw', email='tim@example.com')
        HouseholdMember.objects.create(user=self.tim, role='member')

    def _fail(self, name, error='boom'):
        with self.assertRaises(RuntimeError):
            with jobs_service.track_job(name):
                raise RuntimeError(error)

    def test_track_job_records_success_and_failure(self):
        with jobs_service.track_job('send_notifications'):
            pass
        row = JobRun.objects.get(name='send_notifications')
        self.assertIsNotNone(row.last_succeeded_at)

        self._fail('send_notifications', 'db locked')
        self._fail('send_notifications', 'db locked again')
        row.refresh_from_db()
        first_failure = row.failing_since
        self.assertEqual((row.consecutive_failures, row.last_error), (2, 'db locked again'))
        self.assertIsNotNone(first_failure)

        with jobs_service.track_job('send_notifications'):
            pass
        row.refresh_from_db()
        self.assertEqual((row.consecutive_failures, row.failing_since, row.last_error), (0, None, ''))

    def test_explicit_fail_marks_the_run_failed_without_raising(self):
        with jobs_service.track_job('send_notifications') as run:
            run.fail('invalid_grant')

        self.assertEqual(JobRun.objects.get(name='send_notifications').last_error, 'invalid_grant')

    @override_settings(BACKUP_DIR='')
    def test_status_disabled_never_ok_stale_failing(self):
        statuses = {i['name']: i['status'] for i in jobs_service.all_job_statuses()}
        self.assertEqual(statuses, {
            'send_notifications': 'never', 'sync_google_calendar': 'disabled', 'backup_db': 'disabled',
        })

        with jobs_service.track_job('send_notifications'):
            pass
        self.assertEqual(jobs_service.job_status('send_notifications')['status'], 'ok')

        later = dj_timezone.now() + timedelta(minutes=46)  # > 3 x 15 min without success
        self.assertEqual(jobs_service.job_status('send_notifications', now=later)['status'], 'stale')

        self._fail('send_notifications')
        self.assertEqual(jobs_service.job_status('send_notifications')['status'], 'failing')

    @override_settings(BACKUP_DIR='/mnt/nas')
    def test_a_failed_backup_notifies_once_per_outage(self):
        from django.core import mail
        self._fail('backup_db', 'NAS not mounted')

        call_command('send_notifications', stdout=StringIO())
        call_command('send_notifications', stdout=StringIO())

        sent = [m for m in mail.outbox if 'Backup' in m.subject]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].subject, 'Hintergrund-Job läuft nicht: Nächtliches Backup')
        self.assertIn('NAS not mounted', sent[0].body)

        with jobs_service.track_job('backup_db'):
            pass
        self._fail('backup_db', 'NAS not mounted')  # a new outage notifies again
        call_command('send_notifications', stdout=StringIO())
        self.assertEqual(len([m for m in mail.outbox if 'Backup' in m.subject]), 2)

    def test_a_single_failure_of_a_15_minute_job_does_not_notify(self):
        self._fail('send_notifications')

        self.assertEqual(jobs_service.jobs_needing_attention(), [])

    def test_a_job_that_stopped_running_is_reported_as_stale(self):
        with jobs_service.track_job('send_notifications'):
            pass

        later = dj_timezone.now() + timedelta(hours=2)
        troubled = jobs_service.jobs_needing_attention(now=later)

        self.assertEqual([(info['name'], info['status']) for info, _ in troubled], [('send_notifications', 'stale')])

    def test_calendar_failures_are_left_to_their_own_notification(self):
        link = GoogleCalendarLink.load()
        link.refresh_token = 'token'
        link.save()
        for _ in range(3):
            with jobs_service.track_job('sync_google_calendar') as run:
                run.fail('invalid_grant')

        self.assertEqual(jobs_service.job_status('sync_google_calendar')['status'], 'failing')
        self.assertEqual(jobs_service.jobs_needing_attention(), [])

    @override_settings(ANTHROPIC_API_KEY='')
    @patch('household.services.google_calendar.requests.post')
    def test_the_calendar_command_records_its_failures(self, mock_post):
        link = GoogleCalendarLink.load()
        link.refresh_token = 'token'
        link.save()
        response = requests.Response()
        response.status_code = 400
        response._content = json.dumps({'error': 'invalid_grant'}).encode()
        mock_post.return_value = response

        call_command('sync_google_calendar', stdout=StringIO(), stderr=StringIO())

        self.assertEqual(JobRun.objects.get(name='sync_google_calendar').last_error, 'invalid_grant')

    def test_service_status_lists_every_job(self):
        client = APIClient()
        client.force_authenticate(user=self.tim)

        jobs = client.get('/api/service-status/').data['jobs']

        self.assertEqual([j['name'] for j in jobs], ['send_notifications', 'sync_google_calendar', 'backup_db'])
        self.assertTrue(all('status' in j and 'last_succeeded_at' in j for j in jobs))


class IngredientUnitPredictionTests(TestCase):
    """Preferred-unit prediction for new ingredients (services/ingredient_units.py).
    Units come from the seed migration; the Claude call is always mocked."""

    def setUp(self):
        self.gram = UnitOfMeasure.objects.get(abbreviation_de='g')
        self.piece = UnitOfMeasure.objects.get(abbreviation_de='Stk')

    def _reply(self, mock_post, text):
        response = type('R', (), {})()
        response.raise_for_status = lambda: None
        response.json = lambda: {
            'content': [{'type': 'thinking', 'thinking': ''}, {'type': 'text', 'text': text}],
            'usage': {'input_tokens': 10, 'output_tokens': 2},
        }
        mock_post.return_value = response

    @override_settings(ANTHROPIC_API_KEY='')
    def test_without_an_api_key_nothing_is_predicted(self):
        ingredient = Ingredient.objects.create(name='Mehl')

        self.assertIsNone(units_service.assign_preferred_unit(ingredient))
        ingredient.refresh_from_db()
        self.assertIsNone(ingredient.preferred_unit)

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_units.requests.post')
    def test_reply_is_matched_by_name_or_abbreviation_and_saved(self, mock_post):
        flour = Ingredient.objects.create(name='Mehl')
        onion = Ingredient.objects.create(name='Zwiebel')

        self._reply(mock_post, 'Gramm')
        units_service.assign_preferred_unit(flour)
        self._reply(mock_post, 'Stk.')
        units_service.assign_preferred_unit(onion)

        flour.refresh_from_db()
        onion.refresh_from_db()
        self.assertEqual((flour.preferred_unit, onion.preferred_unit), (self.gram, self.piece))
        self.assertEqual(ApiUsageRecord.objects.filter(feature='ingredient_unit').count(), 2)

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_units.requests.post')
    def test_no_fitting_unit_or_unknown_reply_leaves_it_empty(self, mock_post):
        ingredient = Ingredient.objects.create(name='Fotos drucken')
        for reply in ('keine', 'Fass'):
            self._reply(mock_post, reply)
            self.assertIsNone(units_service.assign_preferred_unit(ingredient))

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_units.requests.post')
    def test_prompt_carries_household_examples_and_recipe_usage(self, mock_post):
        Ingredient.objects.create(name='Feta', preferred_unit=self.gram)
        target = Ingredient.objects.create(name='Hartkäse')
        recipe = Recipe.objects.create(title='Auflauf')
        RecipeIngredient.objects.create(recipe=recipe, ingredient=target, unit=self.gram)
        self._reply(mock_post, 'Gramm')

        units_service.assign_preferred_unit(target)

        body = mock_post.call_args.kwargs['json']
        self.assertIn('Feta -> Gramm', body['system'])
        self.assertIn('Gramm (1x)', body['messages'][0]['content'])
        self.assertNotIn('temperature', body)

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_units.requests.post')
    def test_a_chosen_unit_is_never_overwritten(self, mock_post):
        ingredient = Ingredient.objects.create(name='Butter', preferred_unit=self.piece)

        units_service.assign_preferred_unit(ingredient)

        mock_post.assert_not_called()


class IngredientEnrichmentTests(TestCase):
    """New catalogue entries get category, unit and kind from at most ONE
    Claude call (services/ingredient_enrichment.py). The call is mocked."""

    def setUp(self):
        self.gram = UnitOfMeasure.objects.get(abbreviation_de='g')
        self.piece = UnitOfMeasure.objects.get(abbreviation_de='Stk')
        self.user = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.shopping_list = ShoppingList.objects.first()

    def _reply(self, mock_post, payload):
        response = type('R', (), {})()
        response.raise_for_status = lambda: None
        response.json = lambda: {
            'content': [{'type': 'thinking', 'thinking': ''}, {'type': 'text', 'text': json.dumps(payload)}],
            'usage': {'input_tokens': 10, 'output_tokens': 5},
        }
        mock_post.return_value = response

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_enrichment.requests.post')
    def test_a_new_shopping_item_costs_one_call_for_category_unit_and_kind(self, mock_post):
        self._reply(mock_post, {'category': 'Drogerie & Haushalt', 'unit': 'Packung', 'kind': 'article'})

        self.client.post('/api/shopping/', {'shopping_list': self.shopping_list.id, 'title': 'Spülmaschinentabs'}, format='json')

        self.assertEqual(mock_post.call_count, 1)
        ingredient = Ingredient.objects.get(name='Spülmaschinentabs')
        self.assertEqual((ingredient.kind, ingredient.category.name_de, ingredient.preferred_unit.name_de),
                         ('article', 'Drogerie & Haushalt', 'Packung'))
        self.assertIn('"kind"', mock_post.call_args.kwargs['json']['messages'][0]['content'])
        self.assertEqual(ApiUsageRecord.objects.filter(feature='ingredient_enrichment').count(), 1)

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_enrichment.requests.post')
    def test_recipe_ingredients_are_never_asked_for_their_kind(self, mock_post):
        self._reply(mock_post, {'category': 'Konserven & Trockenwaren', 'unit': 'Gramm'})

        self.client.post('/api/recipes/', {
            'title': 'Salat', 'servings': 2, 'ingredients': [{'ingredient_name': 'Quinoa', 'quantity': 100}],
        }, format='json')

        quinoa = Ingredient.objects.get(name='Quinoa')
        self.assertEqual((quinoa.kind, quinoa.preferred_unit), ('ingredient', self.gram))
        self.assertNotIn('"kind"', mock_post.call_args.kwargs['json']['messages'][0]['content'])

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_enrichment.requests.post')
    def test_dictionary_category_is_free_and_a_chosen_unit_is_kept(self, mock_post):
        self._reply(mock_post, {'unit': 'Gramm'})

        self.client.post('/api/ingredients/', {'name': 'Tomaten', 'preferred_unit': self.piece.id}, format='json')

        tomatoes = Ingredient.objects.get(name='Tomaten')
        self.assertEqual((tomatoes.category.name_de, tomatoes.preferred_unit), ('Obst & Gemüse', self.piece))
        mock_post.assert_not_called()  # dictionary hit + unit picked by hand: nothing left to ask

    @override_settings(ANTHROPIC_API_KEY='')
    def test_an_article_used_in_a_recipe_becomes_an_ingredient(self):
        Ingredient.objects.create(name='Puderzucker', kind='article')

        self.client.post('/api/recipes/', {
            'title': 'Waffeln', 'servings': 2, 'ingredients': [{'ingredient_name': 'puderzucker', 'quantity': 10}],
        }, format='json')

        self.assertEqual(Ingredient.objects.get(name='Puderzucker').kind, 'ingredient')

    @override_settings(ANTHROPIC_API_KEY='')
    def test_ingredient_list_can_be_filtered_by_kind(self):
        Ingredient.objects.create(name='Hafer', kind='ingredient')
        Ingredient.objects.create(name='Handseife', kind='article')

        names = [i['name'] for i in self.client.get('/api/ingredients/', {'kind': 'article'}).data['results']]

        self.assertIn('Handseife', names)
        self.assertNotIn('Hafer', names)

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_enrichment.requests.post')
    def test_classify_command_dry_run_saves_nothing(self, mock_post):
        Ingredient.objects.create(name='WC-Stein')
        self._reply(mock_post, {'kind': 'article'})

        out = StringIO()
        call_command('classify_ingredients', '--dry-run', stdout=out)

        self.assertIn('WC-Stein: ingredient -> article', out.getvalue())
        self.assertEqual(Ingredient.objects.get(name='WC-Stein').kind, 'ingredient')
        call_command('classify_ingredients', stdout=StringIO())
        self.assertEqual(Ingredient.objects.get(name='WC-Stein').kind, 'article')


class RecipeImportServiceTests(TestCase):
    """The extraction functions themselves -- services/recipe_import.py."""

    def _claude_response(self, payload):
        response = type('R', (), {})()
        response.status_code = 200
        response.json = lambda: {'content': [{'type': 'text', 'text': json.dumps(payload)}]}
        return response

    @override_settings(ANTHROPIC_API_KEY='')
    def test_extract_from_images_without_api_key_raises(self):
        with self.assertRaises(recipe_import_service.RecipeImportError):
            recipe_import_service.extract_from_images([{'media_type': 'image/jpeg', 'data': 'abc'}])

    def test_extract_from_images_requires_at_least_one_image(self):
        with self.assertRaises(recipe_import_service.RecipeImportError):
            recipe_import_service.extract_from_images([])

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.recipe_import.requests.post')
    def test_extract_from_images_returns_a_draft(self, mock_post):
        mock_post.return_value = self._claude_response({
            'title': 'Apfelkuchen', 'servings': 8, 'prep_time': 20, 'cook_time': 45,
            'instructions': 'Mix and bake.', 'ingredient_lines': ['500 g Mehl', '3 Äpfel'],
        })

        draft = recipe_import_service.extract_from_images([{'media_type': 'image/jpeg', 'data': 'abc'}])

        self.assertEqual(draft['title'], 'Apfelkuchen')
        self.assertEqual(draft['ingredient_lines'], ['500 g Mehl', '3 Äpfel'])
        self.assertEqual(draft['source_type'], 'photo')

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.recipe_import.requests.post')
    def test_extract_from_text_strips_markdown_fences(self, mock_post):
        response = type('R', (), {})()
        response.status_code = 200
        response.json = lambda: {'content': [{'type': 'text', 'text': '```json\n{"title": "Pasta"}\n```'}]}
        mock_post.return_value = response

        draft = recipe_import_service.extract_from_text('some caption text')

        self.assertEqual(draft['title'], 'Pasta')
        self.assertEqual(draft['source_type'], 'text')

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.recipe_import.requests.post')
    def test_extraction_sends_no_temperature_and_skips_thinking_blocks(self, mock_post):
        response = type('R', (), {})()
        response.status_code = 200
        response.json = lambda: {'content': [
            {'type': 'thinking', 'thinking': ''},
            {'type': 'text', 'text': '{"title": "Pasta"}'},
        ]}
        mock_post.return_value = response

        draft = recipe_import_service.extract_from_text('some caption text')

        self.assertEqual(draft['title'], 'Pasta')
        self.assertNotIn('temperature', mock_post.call_args.kwargs['json'])

    def test_extract_from_text_requires_nonempty_text(self):
        with self.assertRaises(recipe_import_service.RecipeImportError):
            recipe_import_service.extract_from_text('   ')

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.recipe_import.requests.post')
    def test_claude_error_response_raises_import_error(self, mock_post):
        response = type('R', (), {})()
        response.status_code = 529
        mock_post.return_value = response

        with self.assertRaises(recipe_import_service.RecipeImportError):
            recipe_import_service.extract_from_text('some text')

    @patch('household.services.recipe_import.requests.get')
    def test_extract_from_url_reads_jsonld_recipe_without_calling_claude(self, mock_get):
        html = '''
        <html><head>
        <script type="application/ld+json">
        {"@type": "Recipe", "name": "Spaghetti", "recipeYield": "4 servings",
         "prepTime": "PT10M", "cookTime": "PT20M",
         "recipeIngredient": ["400 g Spaghetti", "2 Knoblauchzehen"],
         "recipeInstructions": ["Boil water.", "Cook pasta."]}
        </script>
        </head><body></body></html>
        '''
        response = type('R', (), {})()
        response.status_code = 200
        response.text = html
        response.raise_for_status = lambda: None
        mock_get.return_value = response

        draft = recipe_import_service.extract_from_url('https://example.com/spaghetti')

        self.assertEqual(draft['title'], 'Spaghetti')
        self.assertEqual(draft['servings'], 4)
        self.assertEqual(draft['prep_time'], 10)
        self.assertEqual(draft['cook_time'], 20)
        self.assertEqual(draft['ingredient_lines'], ['400 g Spaghetti', '2 Knoblauchzehen'])
        self.assertIn('Boil water.', draft['instructions'])
        self.assertEqual(draft['source_type'], 'website')

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.recipe_import.requests.post')
    @patch('household.services.recipe_import.requests.get')
    def test_extract_from_url_falls_back_to_claude_without_jsonld(self, mock_get, mock_post):
        get_response = type('R', (), {})()
        get_response.status_code = 200
        get_response.text = '<html><body><p>Some recipe blog post with no structured data.</p></body></html>'
        get_response.raise_for_status = lambda: None
        mock_get.return_value = get_response
        mock_post.return_value = self._claude_response({'title': 'Blog Recipe', 'ingredient_lines': ['1 Zwiebel']})

        draft = recipe_import_service.extract_from_url('https://example.com/no-jsonld')

        self.assertEqual(draft['title'], 'Blog Recipe')
        self.assertEqual(draft['source_type'], 'website')

    @patch('household.services.recipe_import.requests.get')
    def test_extract_from_url_raises_on_unreachable_page(self, mock_get):
        mock_get.side_effect = recipe_import_service.requests.RequestException('boom')

        with self.assertRaises(recipe_import_service.RecipeImportError):
            recipe_import_service.extract_from_url('https://example.com/down')

    def test_iso8601_duration_parsing(self):
        self.assertEqual(recipe_import_service._iso8601_duration_to_minutes('PT30M'), 30)
        self.assertEqual(recipe_import_service._iso8601_duration_to_minutes('PT1H15M'), 75)
        self.assertEqual(recipe_import_service._iso8601_duration_to_minutes('PT2H'), 120)
        self.assertIsNone(recipe_import_service._iso8601_duration_to_minutes(None))
        self.assertIsNone(recipe_import_service._iso8601_duration_to_minutes('not a duration'))


class SocialRecipeImportServiceTests(TestCase):
    """services/social_recipe_import.py -- yt-dlp + Whisper, mocked throughout
    (no real network/video download in tests)."""

    @override_settings(OPENAI_API_KEY='')
    def test_requires_openai_key(self):
        with self.assertRaises(social_recipe_import.SocialImportError):
            social_recipe_import.extract_from_social_url('https://instagram.com/reel/xyz')

    @override_settings(OPENAI_API_KEY='test-key')
    @patch('household.services.social_recipe_import.ffmpeg_available', return_value=False)
    def test_requires_ffmpeg(self, mock_ffmpeg):
        with self.assertRaises(social_recipe_import.SocialImportError):
            social_recipe_import.extract_from_social_url('https://instagram.com/reel/xyz')

    @override_settings(OPENAI_API_KEY='test-key')
    @patch('household.services.social_recipe_import.ffmpeg_available', return_value=True)
    def test_requires_nonempty_url(self, mock_ffmpeg):
        with self.assertRaises(social_recipe_import.SocialImportError):
            social_recipe_import.extract_from_social_url('   ')

    @patch('yt_dlp.YoutubeDL')
    def test_download_audio_raises_social_import_error_on_download_failure(self, mock_cls):
        import yt_dlp
        instance = MagicMock()
        instance.extract_info.side_effect = yt_dlp.utils.DownloadError('private video')
        mock_cls.return_value.__enter__.return_value = instance

        with tempfile.TemporaryDirectory() as workdir:
            with self.assertRaises(social_recipe_import.SocialImportError):
                social_recipe_import._download_audio('https://instagram.com/reel/xyz', workdir)

    @patch('yt_dlp.YoutubeDL')
    def test_download_audio_raises_if_no_audio_file_produced(self, mock_cls):
        instance = MagicMock()
        instance.extract_info.return_value = {'title': 'Reel'}
        mock_cls.return_value.__enter__.return_value = instance

        with tempfile.TemporaryDirectory() as workdir:
            with self.assertRaises(social_recipe_import.SocialImportError):
                social_recipe_import._download_audio('https://instagram.com/reel/xyz', workdir)

    @patch('yt_dlp.YoutubeDL')
    def test_download_audio_returns_path_and_metadata(self, mock_cls):
        instance = MagicMock()
        with tempfile.TemporaryDirectory() as workdir:
            def fake_extract_info(url, download):
                with open(os.path.join(workdir, 'audio.mp3'), 'wb') as f:
                    f.write(b'fake-audio')
                return {'title': 'My Reel', 'description': 'A tasty soup'}
            instance.extract_info.side_effect = fake_extract_info
            mock_cls.return_value.__enter__.return_value = instance

            path, info = social_recipe_import._download_audio('https://instagram.com/reel/xyz', workdir)

            self.assertTrue(os.path.exists(path))
            self.assertEqual(info['title'], 'My Reel')

    @patch('household.services.social_recipe_import.requests.post')
    def test_transcribe_returns_text(self, mock_post):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {'text': 'two eggs and some flour'}
        mock_post.return_value = response

        fd, path = tempfile.mkstemp(suffix='.mp3')
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(b'fake-audio')
            text = social_recipe_import._transcribe(path)
        finally:
            os.remove(path)

        self.assertEqual(text, 'two eggs and some flour')

    @patch('household.services.social_recipe_import.requests.post')
    def test_transcribe_raises_on_error_response(self, mock_post):
        response = MagicMock()
        response.status_code = 500
        mock_post.return_value = response

        fd, path = tempfile.mkstemp(suffix='.mp3')
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(b'fake-audio')
            with self.assertRaises(social_recipe_import.SocialImportError):
                social_recipe_import._transcribe(path)
        finally:
            os.remove(path)

    @override_settings(OPENAI_API_KEY='test-key')
    @patch('household.services.social_recipe_import.ffmpeg_available', return_value=True)
    @patch('household.services.recipe_import.extract_from_text')
    @patch('household.services.social_recipe_import._transcribe')
    @patch('household.services.social_recipe_import._download_audio')
    def test_extract_from_social_url_combines_caption_and_transcript(
        self, mock_download, mock_transcribe, mock_extract_text, mock_ffmpeg,
    ):
        mock_download.return_value = ('/tmp/audio.mp3', {'description': 'A tasty soup', 'title': 'Reel title'})
        mock_transcribe.return_value = 'two eggs and some flour'
        mock_extract_text.return_value = {'title': 'Suppe', 'ingredient_lines': ['2 Eier']}

        draft = social_recipe_import.extract_from_social_url('https://instagram.com/reel/xyz')

        self.assertEqual(draft['source_type'], 'social')
        self.assertEqual(draft['source'], 'https://instagram.com/reel/xyz')
        combined_text = mock_extract_text.call_args[0][0]
        self.assertIn('A tasty soup', combined_text)
        self.assertIn('two eggs and some flour', combined_text)

    @override_settings(OPENAI_API_KEY='test-key')
    @patch('household.services.social_recipe_import.ffmpeg_available', return_value=True)
    @patch('household.services.social_recipe_import._transcribe')
    @patch('household.services.social_recipe_import._download_audio')
    def test_extract_from_social_url_raises_if_no_text_found(self, mock_download, mock_transcribe, mock_ffmpeg):
        mock_download.return_value = ('/tmp/audio.mp3', {})
        mock_transcribe.return_value = ''

        with self.assertRaises(social_recipe_import.SocialImportError):
            social_recipe_import.extract_from_social_url('https://instagram.com/reel/xyz')


class RecipeImportViewTests(TestCase):
    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)

    def test_requires_authentication(self):
        anon_client = APIClient()

        response = anon_client.post('/api/recipes/import/', {'mode': 'text', 'text': 'x'}, format='json')

        self.assertEqual(response.status_code, 401)

    def test_invalid_mode_returns_400(self):
        response = self.client.post('/api/recipes/import/', {'mode': 'carrier-pigeon'}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_photo_mode_without_images_returns_400(self):
        response = self.client.post('/api/recipes/import/', {'mode': 'photo', 'images': []}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_photo_mode_over_the_limit_returns_400(self):
        images = [{'media_type': 'image/jpeg', 'data': 'xx'}] * 4
        response = self.client.post('/api/recipes/import/', {'mode': 'photo', 'images': images}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('3', response.data['detail'])

    @override_settings(ANTHROPIC_API_KEY='')
    def test_text_mode_without_api_key_returns_400_with_a_helpful_message(self):
        response = self.client.post('/api/recipes/import/', {'mode': 'text', 'text': 'some caption'}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('ANTHROPIC_API_KEY', response.data['detail'])

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.recipe_import.requests.post')
    def test_text_mode_resolves_category_guess_to_an_id(self, mock_post):
        lunch, _ = MealTimeCategory.objects.get_or_create(name_de='Mittagessen', defaults={'name_en': 'Lunch'})
        response_obj = type('R', (), {})()
        response_obj.status_code = 200
        response_obj.json = lambda: {'content': [{'type': 'text', 'text': json.dumps({
            'title': 'Suppe', 'ingredient_lines': ['1 L Brühe'], 'category_guess': 'Mittagessen',
        })}]}
        mock_post.return_value = response_obj

        response = self.client.post('/api/recipes/import/', {'mode': 'text', 'text': 'Suppe caption'}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['category_id'], lunch.id)
        self.assertNotIn('category_guess', response.data)

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.recipe_import.requests.post')
    def test_unmatched_category_guess_becomes_null(self, mock_post):
        response_obj = type('R', (), {})()
        response_obj.status_code = 200
        response_obj.json = lambda: {'content': [{'type': 'text', 'text': json.dumps({
            'title': 'Suppe', 'ingredient_lines': [], 'category_guess': 'Nonexistent Category',
        })}]}
        mock_post.return_value = response_obj

        response = self.client.post('/api/recipes/import/', {'mode': 'text', 'text': 'x'}, format='json')

        self.assertIsNone(response.data['category_id'])

    @patch('household.services.recipe_import.requests.get')
    def test_url_mode_sets_source_to_the_given_url(self, mock_get):
        html = '''
        <script type="application/ld+json">
        {"@type": "Recipe", "name": "Salat", "recipeIngredient": ["Salat"]}
        </script>
        '''
        response_obj = type('R', (), {})()
        response_obj.status_code = 200
        response_obj.text = html
        response_obj.raise_for_status = lambda: None
        mock_get.return_value = response_obj

        response = self.client.post('/api/recipes/import/', {'mode': 'url', 'url': 'https://example.com/salat'}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['source'], 'https://example.com/salat')
        self.assertEqual(response.data['title'], 'Salat')

    def test_social_mode_without_url_returns_400(self):
        response = self.client.post('/api/recipes/import/', {'mode': 'social'}, format='json')

        self.assertEqual(response.status_code, 400)

    @patch('household.services.social_recipe_import.extract_from_social_url')
    def test_social_mode_returns_draft(self, mock_extract):
        mock_extract.return_value = {
            'title': 'Suppe', 'ingredient_lines': ['2 Eier'], 'category_guess': None,
            'source_type': 'social', 'source': 'https://instagram.com/reel/xyz',
        }

        response = self.client.post(
            '/api/recipes/import/', {'mode': 'social', 'url': 'https://instagram.com/reel/xyz'}, format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['source_type'], 'social')
        mock_extract.assert_called_once_with('https://instagram.com/reel/xyz')

    @patch('household.services.social_recipe_import.extract_from_social_url')
    def test_social_mode_propagates_social_import_error_as_400(self, mock_extract):
        mock_extract.side_effect = social_recipe_import.SocialImportError('no OPENAI_API_KEY set')

        response = self.client.post(
            '/api/recipes/import/', {'mode': 'social', 'url': 'https://instagram.com/reel/xyz'}, format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('OPENAI_API_KEY', response.data['detail'])


# WEEKLY_REPORT_WEEKDAY patched to an impossible weekday so these tests don't
# start sending "backup OK" mails when the suite happens to run on a Sunday.
# TransactionTestCase, not TestCase: SQLite's backup API waits forever on the
# write lock TestCase's wrapping transaction holds (cron runs never have one open).
@patch('household.management.commands.backup_db.WEEKLY_REPORT_WEEKDAY', 99)
class BackupDbCommandTests(TransactionTestCase):
    def setUp(self):
        from pathlib import Path
        self.backup_dir = Path(tempfile.mkdtemp())
        (self.backup_dir / '.husehold-backup-target').touch()
        self.media_dir = Path(tempfile.mkdtemp())
        (self.media_dir / 'avatars').mkdir()
        (self.media_dir / 'avatars' / 'tim.jpg').write_bytes(b'jpeg')
        self.settings_override = override_settings(
            BACKUP_DIR=str(self.backup_dir), BACKUP_KEEP=7, MEDIA_ROOT=str(self.media_dir),
            BACKUP_ALERT_EMAILS=['tim@example.com'],
        )
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)

        self.user = User.objects.create_user(username='tim', password='pw')
        HouseholdMember.objects.create(user=self.user, role='admin')

    def _run(self, *args):
        from django.core.management import call_command
        call_command('backup_db', *args, stdout=io.StringIO(), stderr=io.StringIO())

    def _archives(self):
        return sorted(p.name for p in self.backup_dir.glob('husehold-*.tar.gz'))

    def _fake_backup(self, stem, total_rows):
        (self.backup_dir / f'{stem}.tar.gz').write_bytes(b'old')
        (self.backup_dir / f'{stem}.json').write_text(json.dumps({'name': f'{stem}.tar.gz', 'total_rows': total_rows}))

    def test_writes_archive_with_db_snapshot_and_media(self):
        import sqlite3
        import tarfile
        from django.core import mail

        self._run()

        archives = self._archives()
        self.assertEqual(len(archives), 1)
        extract_dir = tempfile.mkdtemp()
        with tarfile.open(self.backup_dir / archives[0]) as tar:
            self.assertIn('media/avatars/tim.jpg', tar.getnames())
            tar.extract('db.sqlite3', extract_dir)
        db = sqlite3.connect(os.path.join(extract_dir, 'db.sqlite3'))
        self.assertEqual(db.execute("SELECT username FROM auth_user").fetchall(), [('tim',)])
        db.close()

        manifest = json.loads((self.backup_dir / archives[0].replace('.tar.gz', '.json')).read_text())
        self.assertGreater(manifest['total_rows'], 0)
        self.assertEqual(mail.outbox, [])  # no mail on an ordinary night

    def test_missing_marker_fails_and_alerts(self):
        from django.core import mail
        from django.core.management.base import CommandError

        (self.backup_dir / '.husehold-backup-target').unlink()

        with self.assertRaises(CommandError):
            self._run()

        self.assertEqual(self._archives(), [])
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('FAILED', mail.outbox[0].subject)
        self.assertIn('not mounted', mail.outbox[0].body)

    def test_empty_db_fails_and_keeps_existing_backups(self):
        from django.core import mail
        from django.core.management.base import CommandError

        for day in range(1, 8):
            self._fake_backup(f'husehold-2000-01-0{day}_030000', total_rows=1)
        HouseholdMember.objects.all().delete()
        User.objects.all().delete()

        with self.assertRaises(CommandError):
            self._run()

        self.assertEqual(len(self._archives()), 7)
        self.assertIn('looks empty', mail.outbox[0].body)

    def test_sharp_shrink_fails_unless_forced(self):
        from django.core import mail
        from django.core.management.base import CommandError

        self._fake_backup('husehold-2000-01-01_030000', total_rows=10_000)

        with self.assertRaises(CommandError):
            self._run()
        self.assertEqual(len(self._archives()), 1)
        self.assertIn('data loss', mail.outbox[0].body)

        self._run('--force')
        self.assertEqual(len(self._archives()), 2)

    def test_keeps_only_newest_backups(self):
        for day in range(1, 9):
            self._fake_backup(f'husehold-2000-01-0{day}_030000', total_rows=1)

        self._run()

        archives = self._archives()
        self.assertEqual(len(archives), 7)
        self.assertNotIn('husehold-2000-01-01_030000.tar.gz', archives)
        self.assertNotIn('husehold-2000-01-02_030000.tar.gz', archives)
        self.assertFalse((self.backup_dir / 'husehold-2000-01-01_030000.json').exists())
        self.assertTrue(archives[-1] > 'husehold-2000')  # the new one is among them

    def test_report_flag_sends_ok_summary(self):
        from django.core import mail

        self._run('--report')

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, '[HUSEHOLD] Backup OK')
        self.assertEqual(mail.outbox[0].to, ['tim@example.com'])
        self.assertIn('Backups kept (1)', mail.outbox[0].body)


class ApiUsageTests(TestCase):
    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)

    def test_claude_cost_uses_per_million_prices(self):
        # 100K input (still the normal rate) at $0.10/M + 1M output at $0.50/M
        self.assertEqual(api_usage_service.claude_cost('claude-haiku-5-5', 100_000, 1_000_000), Decimal('0.51'))

    def test_claude_cost_uses_long_prompt_rate_above_100k_input(self):
        cost = api_usage_service.claude_cost('claude-haiku-5-5', 200_000, 1_000)
        # 200K * $0.50/M + 1K * $2.50/M
        self.assertEqual(cost, Decimal('0.1025'))

    def test_unknown_model_is_recorded_at_zero_cost(self):
        api_usage_service.record_claude_call('recipe_import', 'claude-unknown', {'usage': {'input_tokens': 10, 'output_tokens': 5}})

        record = ApiUsageRecord.objects.get()
        self.assertEqual(record.cost_usd, 0)
        self.assertEqual(record.input_tokens, 10)

    def test_whisper_cost_is_per_minute(self):
        self.assertEqual(api_usage_service.whisper_cost('whisper-1', 90), Decimal('0.009'))

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.recipe_import.requests.post')
    def test_recipe_import_records_usage(self, mock_post):
        response = type('R', (), {})()
        response.status_code = 200
        response.json = lambda: {
            'content': [{'type': 'text', 'text': '{"title": "Pasta"}'}],
            'usage': {'input_tokens': 1000, 'output_tokens': 200},
        }
        mock_post.return_value = response

        recipe_import_service.extract_from_text('some caption text')

        record = ApiUsageRecord.objects.get()
        self.assertEqual((record.provider, record.feature), ('anthropic', 'recipe_import'))
        self.assertEqual(record.cost_usd, Decimal('0.0002'))  # 1000*0.10/M + 200*0.50/M

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.recipe_import.requests.post')
    def test_failed_recipe_import_records_nothing(self, mock_post):
        response = type('R', (), {})()
        response.status_code = 529
        mock_post.return_value = response

        with self.assertRaises(recipe_import_service.RecipeImportError):
            recipe_import_service.extract_from_text('some caption text')

        self.assertFalse(ApiUsageRecord.objects.exists())

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_categorization.requests.post')
    def test_llm_categorization_records_usage(self, mock_post):
        response = type('R', (), {})()
        response.raise_for_status = lambda: None
        response.json = lambda: {
            'content': [{'type': 'text', 'text': 'Sonstiges'}],
            'usage': {'input_tokens': 50, 'output_tokens': 3},
        }
        mock_post.return_value = response

        categorization_service.categorize_text('Xyzzyfrobnicator')

        self.assertEqual(ApiUsageRecord.objects.get().feature, 'ingredient_categorization')

    @patch('household.services.social_recipe_import.requests.post')
    def test_transcription_records_audio_duration(self, mock_post):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {'text': 'two eggs', 'duration': 60.0}
        mock_post.return_value = response

        fd, path = tempfile.mkstemp(suffix='.mp3')
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(b'fake-audio')
            social_recipe_import._transcribe(path, fallback_duration=999)
        finally:
            os.remove(path)

        record = ApiUsageRecord.objects.get()
        self.assertEqual((record.provider, record.audio_seconds), ('openai', 60.0))
        self.assertEqual(record.cost_usd, Decimal('0.006'))
        self.assertEqual(mock_post.call_args.kwargs['data']['response_format'], 'verbose_json')

    @patch('household.services.social_recipe_import.requests.post')
    def test_transcription_falls_back_to_video_duration(self, mock_post):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {'text': 'two eggs'}
        mock_post.return_value = response

        fd, path = tempfile.mkstemp(suffix='.mp3')
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(b'fake-audio')
            social_recipe_import._transcribe(path, fallback_duration=30)
        finally:
            os.remove(path)

        self.assertEqual(ApiUsageRecord.objects.get().audio_seconds, 30.0)

    def test_usage_endpoint_sums_this_month_and_total_per_provider(self):
        old = ApiUsageRecord.objects.create(provider='anthropic', feature='recipe_import', model='m', cost_usd=Decimal('1.5'))
        ApiUsageRecord.objects.filter(pk=old.pk).update(created_at=dj_timezone.now() - timedelta(days=40))
        ApiUsageRecord.objects.create(provider='anthropic', feature='recipe_import', model='m', cost_usd=Decimal('0.25'))
        ApiUsageRecord.objects.create(provider='openai', feature='video_transcription', model='whisper-1', cost_usd=Decimal('0.006'))

        response = self.client.get('/api/api-usage/')

        self.assertEqual(response.status_code, 200)
        by_provider = {p['provider']: p for p in response.data['providers']}
        self.assertEqual(Decimal(by_provider['anthropic']['this_month']['cost_usd']), Decimal('0.25'))
        self.assertEqual(by_provider['anthropic']['this_month']['calls'], 1)
        self.assertEqual(Decimal(by_provider['anthropic']['total']['cost_usd']), Decimal('1.75'))
        self.assertEqual(by_provider['anthropic']['total']['calls'], 2)
        self.assertEqual(Decimal(by_provider['openai']['total']['cost_usd']), Decimal('0.006'))
        self.assertIsNotNone(response.data['tracking_since'])

    def test_backfilled_spend_adds_cost_but_not_calls(self):
        ApiUsageRecord.objects.create(
            provider='anthropic', feature=ApiUsageRecord.BACKFILL_FEATURE, model='claude-haiku-4-5', cost_usd=Decimal('0.01'),
        )
        ApiUsageRecord.objects.create(provider='anthropic', feature='recipe_import', model='m', cost_usd=Decimal('0.0002'))

        response = self.client.get('/api/api-usage/')

        anthropic = next(p for p in response.data['providers'] if p['provider'] == 'anthropic')
        self.assertEqual(anthropic['total']['cost_usd'], '0.010200')
        self.assertEqual(anthropic['total']['calls'], 1)

    def test_usage_endpoint_with_no_records(self):
        response = self.client.get('/api/api-usage/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([p['total']['calls'] for p in response.data['providers']], [0, 0])
        self.assertIsNone(response.data['tracking_since'])

    def test_usage_endpoint_requires_login(self):
        self.assertEqual(APIClient().get('/api/api-usage/').status_code, 401)


class IngredientMergeTests(TestCase):
    """Merging duplicate ingredients and the aliases it leaves behind --
    services/ingredient_merge.py and the /ingredients/merge/ endpoint."""

    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)
        self.piece = UnitOfMeasure.objects.get(name_de='Stück')
        self.clove = UnitOfMeasure.objects.get(name_de='Zehe')
        self.gram = UnitOfMeasure.objects.get(name_de='Gramm')
        self.recipe = Recipe.objects.create(title='Suppe', servings=2)

    def _line(self, ingredient, **kwargs):
        return RecipeIngredient.objects.create(recipe=self.recipe, ingredient=ingredient, **kwargs)

    def _merge(self, keep, members, **body):
        return self.client.post('/api/ingredients/merge/', {
            'keep_id': keep.id,
            'members': [{'id': m.id, **extra} for m, extra in members],
            **body,
        }, format='json')

    def test_merge_moves_recipe_lines_notes_units_and_creates_aliases(self):
        keep = Ingredient.objects.create(name='Knoblauch')
        variant = Ingredient.objects.create(name='Zehe/n Knoblauch, fein gehackt')
        keep_line = self._line(keep, quantity=1, unit=self.piece)
        moved_line = self._line(variant, quantity=2)

        response = self._merge(keep, [(keep, {}), (variant, {'note': 'fein gehackt', 'unit': self.clove.id})],
                               preferred_unit=self.clove.id)

        self.assertEqual(response.status_code, 200)
        moved_line.refresh_from_db()
        self.assertEqual(moved_line.ingredient, keep)
        self.assertEqual(moved_line.note, 'fein gehackt')
        self.assertEqual(moved_line.unit, self.clove)
        keep_line.refresh_from_db()
        self.assertEqual(keep_line.unit, self.piece)  # an existing unit is never overwritten
        self.assertFalse(Ingredient.objects.filter(pk=variant.pk).exists())
        keep.refresh_from_db()
        self.assertEqual(keep.preferred_unit, self.clove)
        self.assertEqual(list(keep.aliases.values_list('name', flat=True)), ['Zehe/n Knoblauch, fein gehackt'])
        self.assertEqual(response.data['aliases'], [{'id': keep.aliases.get().id, 'name': 'Zehe/n Knoblauch, fein gehackt'}])

    def test_merge_prepends_note_to_an_existing_one_without_repeating_it(self):
        keep = Ingredient.objects.create(name='Zwiebel')
        a = Ingredient.objects.create(name='Zwiebel(n), in Ringe geschnitten')
        b = Ingredient.objects.create(name='Zwiebel, fein gehackt')
        line_a = self._line(a, note='rot')
        line_b = self._line(b, note='fein gehackt')

        self._merge(keep, [(a, {'note': 'in Ringe geschnitten'}), (b, {'note': 'fein gehackt'})])

        line_a.refresh_from_db()
        line_b.refresh_from_db()
        self.assertEqual(line_a.note, 'in Ringe geschnitten, rot')
        self.assertEqual(line_b.note, 'fein gehackt')

    def test_merge_can_rename_and_keeps_old_name_as_alias(self):
        keep = Ingredient.objects.create(name='Hokkaido-Kürbis')
        other = Ingredient.objects.create(name='Hokkaidokürbis(se) (netto gewogen), gewürfelt')

        response = self._merge(keep, [(keep, {}), (other, {'note': 'gewürfelt'})], name='Hokkaidokürbis')

        self.assertEqual(response.status_code, 200)
        keep.refresh_from_db()
        self.assertEqual(keep.name, 'Hokkaidokürbis')
        self.assertEqual(
            sorted(keep.aliases.values_list('name', flat=True)),
            ['Hokkaido-Kürbis', 'Hokkaidokürbis(se) (netto gewogen), gewürfelt'],
        )

    def test_single_ingredient_cleanup_moves_note_into_its_lines(self):
        ingredient = Ingredient.objects.create(name='Pck. Gnocchi (aus dem Kühlregal)')
        line = self._line(ingredient, quantity=1)
        pack = UnitOfMeasure.objects.get(name_de='Packung')

        self._merge(ingredient, [(ingredient, {'note': 'aus dem Kühlregal', 'unit': pack.id})], name='Gnocchi')

        line.refresh_from_db()
        self.assertEqual((line.ingredient.name, line.note, line.unit), ('Gnocchi', 'aus dem Kühlregal', pack))

    def test_merge_moves_shopping_items_purchase_history_and_existing_aliases(self):
        keep = Ingredient.objects.create(name='Zwiebel')
        other = Ingredient.objects.create(name='Zwiebeln')
        IngredientAlias.objects.create(ingredient=other, name='Zwiebeln (rot)')
        shopping_list = ShoppingList.objects.create(name='Einkauf')
        item = ShoppingListItem.objects.create(shopping_list=shopping_list, title='Zwiebeln', ingredient=other)
        record = PurchaseRecord.objects.create(title='Zwiebeln', ingredient=other)

        self._merge(keep, [(other, {})])

        item.refresh_from_db()
        record.refresh_from_db()
        self.assertEqual((item.ingredient, record.ingredient), (keep, keep))
        self.assertEqual(sorted(keep.aliases.values_list('name', flat=True)), ['Zwiebeln', 'Zwiebeln (rot)'])

    def test_merge_inherits_category_when_the_kept_one_has_none(self):
        category = IngredientCategory.objects.first()
        keep = Ingredient.objects.create(name='Xyzzy')
        other = Ingredient.objects.create(name='Xyzzys', category=category)

        self._merge(keep, [(other, {})])

        keep.refresh_from_db()
        self.assertEqual(keep.category, category)

    def test_rename_to_a_name_taken_by_another_ingredient_fails_and_changes_nothing(self):
        keep = Ingredient.objects.create(name='Zwiebel')
        other = Ingredient.objects.create(name='Zwiebeln')
        Ingredient.objects.create(name='Lauch')
        line = self._line(other)

        response = self._merge(keep, [(other, {'note': 'gehackt'})], name='Lauch')

        self.assertEqual(response.status_code, 400)
        line.refresh_from_db()
        self.assertEqual((line.ingredient, line.note), (other, ''))
        self.assertTrue(Ingredient.objects.filter(pk=other.pk).exists())

    def test_merge_rejects_unknown_ids(self):
        keep = Ingredient.objects.create(name='Zwiebel')
        other = Ingredient.objects.create(name='Zwiebeln')

        self.assertEqual(self._merge(keep, [(other, {})], keep_id=other.id + 1000).status_code, 400)
        response = self.client.post('/api/ingredients/merge/', {
            'keep_id': keep.id, 'members': [{'id': keep.id}, {'id': 999999}],
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_alias_resolves_when_a_recipe_uses_the_old_spelling(self):
        keep = Ingredient.objects.create(name='Zwiebel')
        other = Ingredient.objects.create(name='Zwiebel(n)')
        self._merge(keep, [(other, {})])

        response = self.client.post('/api/recipes/', {
            'title': 'Zwiebelkuchen', 'servings': 4,
            'ingredients': [{'ingredient_name': 'zwiebel(n)', 'quantity': '3', 'unit': None, 'note': ''}],
        }, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['ingredients'][0]['ingredient'], keep.id)
        self.assertEqual(response.data['ingredients'][0]['ingredient_aliases'], ['Zwiebel(n)'])
        self.assertEqual(Ingredient.objects.filter(name__icontains='zwiebel').count(), 1)

    def test_ingredient_name_cannot_take_another_ingredients_alias(self):
        keep = Ingredient.objects.create(name='Zwiebel')
        IngredientAlias.objects.create(ingredient=keep, name='Zwiebeln')

        response = self.client.post('/api/ingredients/', {'name': 'zwiebeln'}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_renaming_to_own_alias_swaps_name_and_alias(self):
        keep = Ingredient.objects.create(name='Zwiebel')
        IngredientAlias.objects.create(ingredient=keep, name='Zwiebeln')

        response = self.client.patch(f'/api/ingredients/{keep.id}/', {'name': 'Zwiebeln'}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([a.name for a in keep.aliases.all()], ['Zwiebel'])

    def test_renaming_keeps_the_old_name_as_alias(self):
        tomatoes = Ingredient.objects.create(name='Tomaten')
        self._line(tomatoes)

        self.client.patch(f'/api/ingredients/{tomatoes.id}/', {'name': 'Strauchtomaten'}, format='json')
        recipe = self.client.get(f'/api/recipes/{self.recipe.id}/').data

        self.assertEqual([a.name for a in tomatoes.aliases.all()], ['Tomaten'])
        self.assertEqual(recipe['ingredients'][0]['ingredient_name'], 'Strauchtomaten')  # renamed in every recipe
        self.assertIn('Tomaten', recipe['ingredients'][0]['ingredient_aliases'])  # still highlighted in step text

    def test_changing_only_the_case_adds_no_alias(self):
        onion = Ingredient.objects.create(name='zwiebel')

        self.client.patch(f'/api/ingredients/{onion.id}/', {'name': 'Zwiebel'}, format='json')

        self.assertFalse(onion.aliases.exists())

    @override_settings(ANTHROPIC_API_KEY='')
    def test_the_old_name_still_finds_the_renamed_ingredient(self):
        tomatoes = Ingredient.objects.create(name='Tomaten')
        self.client.patch(f'/api/ingredients/{tomatoes.id}/', {'name': 'Strauchtomaten'}, format='json')

        self.client.post('/api/recipes/', {
            'title': 'Salat', 'servings': 2, 'ingredients': [{'ingredient_name': 'tomaten', 'quantity': 2}],
        }, format='json')

        self.assertFalse(Ingredient.objects.filter(name__iexact='tomaten').exists())  # no duplicate created
        self.assertEqual(RecipeIngredient.objects.filter(ingredient=tomatoes).count(), 1)

    def test_ingredient_list_includes_preferred_unit_aliases_and_recipe_count_and_searches_aliases(self):
        keep = Ingredient.objects.create(name='Knoblauch', preferred_unit=self.clove)
        IngredientAlias.objects.create(ingredient=keep, name='Zehe/n Knoblauch')
        IngredientAlias.objects.create(ingredient=keep, name='Knoblauchzehen')
        self._line(keep)

        response = self.client.get('/api/ingredients/', {'q': 'zehe'})

        self.assertEqual(len(response.data['results']), 1)
        row = response.data['results'][0]
        self.assertEqual((row['preferred_unit'], row['recipe_count']), (self.clove.id, 1))
        self.assertEqual(sorted(a['name'] for a in row['aliases']), ['Knoblauchzehen', 'Zehe/n Knoblauch'])

    def test_ingredient_recipes_lists_each_recipe_once_a_to_z(self):
        garlic = Ingredient.objects.create(name='Knoblauch')
        other = Ingredient.objects.create(name='Salz')
        self.recipe.title = 'zucchini-Pfanne'
        self.recipe.save()
        self._line(garlic)
        self._line(garlic, note='für die Soße')  # used twice in one recipe -> listed once
        apple = Recipe.objects.create(title='Aioli', created_by=self.recipe.created_by)
        RecipeIngredient.objects.create(recipe=apple, ingredient=garlic)
        unrelated = Recipe.objects.create(title='Brot', created_by=self.recipe.created_by)
        RecipeIngredient.objects.create(recipe=unrelated, ingredient=other)

        response = self.client.get(f'/api/ingredients/{garlic.id}/recipes/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [
            {'id': apple.id, 'title': 'Aioli'}, {'id': self.recipe.id, 'title': 'zucchini-Pfanne'},
        ])

    def test_alias_can_be_deleted(self):
        keep = Ingredient.objects.create(name='Zwiebel')
        alias = IngredientAlias.objects.create(ingredient=keep, name='Zwiebeln')

        self.assertEqual(self.client.delete(f'/api/ingredient-aliases/{alias.id}/').status_code, 204)
        self.assertFalse(IngredientAlias.objects.exists())


class IngredientDuplicateSuggestionTests(TestCase):
    """services/ingredient_dedup.py -- Claude's answer is only a proposal;
    these check it's validated against the database before reaching the UI."""

    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)
        self.zwiebel = Ingredient.objects.create(name='Zwiebel')
        self.zwiebeln = Ingredient.objects.create(name='Zwiebel(n), in Ringe geschnitten')
        self.knoblauch = Ingredient.objects.create(name='Zehe(n) Knoblauch')
        self.lauch = Ingredient.objects.create(name='Lauch')
        recipe = Recipe.objects.create(title='Suppe', servings=2)
        RecipeIngredient.objects.create(recipe=recipe, ingredient=self.zwiebeln)

    def _claude_answer(self, mock_post, groups):
        response = type('R', (), {})()
        response.status_code = 200
        response.json = lambda: {
            'content': [{'type': 'thinking', 'thinking': ''}, {'type': 'text', 'text': json.dumps({'groups': groups})}],
            'stop_reason': 'end_turn',
            'usage': {'input_tokens': 7000, 'output_tokens': 15000},
        }
        mock_post.return_value = response

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_dedup.requests.post')
    def test_suggestions_are_validated_and_enriched(self, mock_post):
        self._claude_answer(mock_post, [
            {'keep_id': self.zwiebel.id, 'name': 'Zwiebel', 'preferred_unit': 'Stück', 'members': [
                {'id': self.zwiebel.id, 'note': '', 'unit': None},
                {'id': self.zwiebeln.id, 'note': 'in Ringe geschnitten', 'unit': None},
                {'id': 999999, 'note': '', 'unit': None},  # unknown -> dropped
            ]},
            {'keep_id': self.knoblauch.id, 'name': 'Knoblauch', 'preferred_unit': 'Zehe', 'members': [
                {'id': self.knoblauch.id, 'note': '', 'unit': 'Zehe'},
            ]},
            # Nothing would change -> dropped.
            {'keep_id': self.lauch.id, 'name': 'Lauch', 'preferred_unit': None, 'members': [
                {'id': self.lauch.id, 'note': '', 'unit': None},
            ]},
            # Re-uses an id from the first group -> dropped.
            {'keep_id': self.zwiebel.id, 'name': 'Zwiebeln', 'preferred_unit': None, 'members': [
                {'id': self.zwiebel.id, 'note': '', 'unit': None},
            ]},
        ])

        response = self.client.post('/api/ingredients/duplicate-suggestions/')

        self.assertEqual(response.status_code, 200)
        suggestions = response.data['suggestions']
        self.assertEqual([s['name'] for s in suggestions], ['Zwiebel', 'Knoblauch'])  # real duplicates first
        zwiebel = suggestions[0]
        self.assertEqual(zwiebel['preferred_unit'], UnitOfMeasure.objects.get(name_de='Stück').id)
        self.assertEqual([m['id'] for m in zwiebel['members']], [self.zwiebel.id, self.zwiebeln.id])
        self.assertEqual(zwiebel['members'][1]['recipe_count'], 1)
        self.assertEqual(suggestions[1]['members'][0]['unit'], UnitOfMeasure.objects.get(name_de='Zehe').id)
        self.assertEqual(ApiUsageRecord.objects.get().feature, 'ingredient_dedup')
        body = mock_post.call_args.kwargs['json']
        self.assertEqual(body['output_config']['format']['type'], 'json_schema')
        self.assertIn(f'{self.zwiebeln.id} | Zwiebel(n), in Ringe geschnitten | 1', body['messages'][0]['content'])

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_dedup.requests.post')
    def test_existing_ingredient_with_the_clean_name_is_folded_in(self, mock_post):
        self._claude_answer(mock_post, [
            {'keep_id': self.zwiebeln.id, 'name': 'Zwiebel', 'preferred_unit': None, 'members': [
                {'id': self.zwiebeln.id, 'note': 'in Ringe geschnitten', 'unit': None},
            ]},
        ])

        suggestions = self.client.post('/api/ingredients/duplicate-suggestions/').data['suggestions']

        self.assertEqual(sorted(m['id'] for m in suggestions[0]['members']), sorted([self.zwiebel.id, self.zwiebeln.id]))

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_dedup.requests.post')
    def test_dismissed_groups_are_not_suggested_again(self, mock_post):
        group = {'keep_id': self.zwiebel.id, 'name': 'Zwiebel', 'preferred_unit': None, 'members': [
            {'id': self.zwiebeln.id, 'note': 'in Ringe geschnitten', 'unit': None},
            {'id': self.zwiebel.id, 'note': '', 'unit': None},
        ]}
        self._claude_answer(mock_post, [group])

        dismiss = self.client.post('/api/ingredients/dismiss-suggestion/', {'ids': [self.zwiebeln.id, self.zwiebel.id]}, format='json')
        response = self.client.post('/api/ingredients/duplicate-suggestions/')

        self.assertEqual(dismiss.status_code, 204)
        self.assertEqual(response.data['suggestions'], [])

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_dedup.requests.post')
    def test_cut_off_answer_is_a_clear_error(self, mock_post):
        response = type('R', (), {})()
        response.status_code = 200
        response.json = lambda: {'content': [{'type': 'text', 'text': '{"groups": ['}], 'stop_reason': 'max_tokens', 'usage': {}}
        mock_post.return_value = response

        result = self.client.post('/api/ingredients/duplicate-suggestions/')

        self.assertEqual(result.status_code, 502)
        self.assertIn('cut off', result.data['detail'])

    @override_settings(ANTHROPIC_API_KEY='')
    def test_without_api_key(self):
        result = self.client.post('/api/ingredients/duplicate-suggestions/')

        self.assertEqual(result.status_code, 502)
        self.assertIn('ANTHROPIC_API_KEY', result.data['detail'])


class IngredientCleanupTests(TestCase):
    """Amounts and unit words that were part of an ingredient name, and the
    three suggestion kinds -- see services/ingredient_merge.py / ingredient_dedup.py."""

    def setUp(self):
        self.tim = User.objects.create_user(username='tim', password='pw')
        self.client = APIClient()
        self.client.force_authenticate(user=self.tim)
        self.ml = UnitOfMeasure.objects.get(name_de='Milliliter')
        self.recipe = Recipe.objects.create(title='Porridge', servings=1)

    def _merge(self, body):
        return self.client.post('/api/ingredients/merge/', body, format='json')

    def test_single_number_from_the_name_becomes_the_line_quantity(self):
        ingredient = Ingredient.objects.create(name='2 Kuhmilch')
        line = RecipeIngredient.objects.create(recipe=self.recipe, ingredient=ingredient)
        with_amount = RecipeIngredient.objects.create(recipe=self.recipe, ingredient=ingredient, quantity=Decimal('5'))

        self._merge({'keep_id': ingredient.id, 'name': 'Kuhmilch', 'members': [{'id': ingredient.id, 'quantity': '2'}]})

        line.refresh_from_db()
        with_amount.refresh_from_db()
        self.assertEqual(line.quantity, Decimal('2'))
        self.assertEqual(with_amount.quantity, Decimal('5'))  # an existing amount wins

    def test_range_from_the_name_is_kept_as_note(self):
        ingredient = Ingredient.objects.create(name='250-300 ml Mandelmilch (ungesüßt)')
        line = RecipeIngredient.objects.create(recipe=self.recipe, ingredient=ingredient)

        self._merge({'keep_id': ingredient.id, 'name': 'Mandelmilch', 'members': [
            {'id': ingredient.id, 'quantity': '250-300', 'unit': self.ml.id, 'note': 'ungesüßt'},
        ]})

        line.refresh_from_db()
        self.assertEqual((line.quantity, line.unit), (None, self.ml))
        self.assertEqual(line.note, '250-300 ml, ungesüßt')

    def test_unknown_unit_word_creates_the_unit(self):
        ingredient = Ingredient.objects.create(name='Tasse Quinoa')
        line = RecipeIngredient.objects.create(recipe=self.recipe, ingredient=ingredient, quantity=1)

        response = self._merge({'keep_id': ingredient.id, 'name': 'Quinoa', 'preferred_new_unit': 'Tasse', 'members': [
            {'id': ingredient.id, 'new_unit': 'Tasse'},
        ]})

        self.assertEqual(response.status_code, 200)
        cup = UnitOfMeasure.objects.get(name_de='Tasse')
        line.refresh_from_db()
        self.assertEqual((line.ingredient.name, line.unit), ('Quinoa', cup))
        self.assertEqual(response.data['preferred_unit'], cup.id)

    def test_new_unit_reuses_an_existing_one_case_insensitively(self):
        ingredient = Ingredient.objects.create(name='Zehe Knoblauch')
        clove = UnitOfMeasure.objects.get(name_de='Zehe')
        clove.abbreviation_de = 'Zh'
        clove.save()
        count = UnitOfMeasure.objects.count()

        self._merge({'keep_id': ingredient.id, 'name': 'Knoblauch', 'members': [{'id': ingredient.id, 'new_unit': 'zehe'}],
                     'preferred_new_unit': 'Zh'})

        self.assertEqual(UnitOfMeasure.objects.count(), count)
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.preferred_unit, clove)

    @override_settings(ANTHROPIC_API_KEY='test-key')
    @patch('household.services.ingredient_dedup.requests.post')
    def test_suggestion_kinds_and_new_units(self, mock_post):
        milk = Ingredient.objects.create(name='Mandelmilch (ungesüßt)')
        quinoa = Ingredient.objects.create(name='Tasse Quinoa')
        a = Ingredient.objects.create(name='Zwiebel')
        b = Ingredient.objects.create(name='Zwiebeln')
        groups = [
            {'keep_id': quinoa.id, 'name': 'Quinoa', 'preferred_unit': 'Tasse', 'members': [
                {'id': quinoa.id, 'note': '', 'quantity': '', 'unit': 'Tasse'}]},
            {'keep_id': milk.id, 'name': 'Mandelmilch', 'preferred_unit': 'Milliliter', 'members': [
                {'id': milk.id, 'note': 'ungesüßt', 'quantity': '', 'unit': None}]},
            {'keep_id': a.id, 'name': 'Zwiebel', 'preferred_unit': 'Stk', 'members': [
                {'id': a.id, 'note': '', 'quantity': '', 'unit': None},
                {'id': b.id, 'note': '', 'quantity': '', 'unit': None}]},
        ]
        response = type('R', (), {})()
        response.status_code = 200
        response.json = lambda: {'content': [{'type': 'text', 'text': json.dumps({'groups': groups})}],
                                 'stop_reason': 'end_turn', 'usage': {}}
        mock_post.return_value = response

        suggestions = self.client.post('/api/ingredients/duplicate-suggestions/').data['suggestions']

        self.assertEqual([(s['kind'], s['name']) for s in suggestions],
                         [('duplicate', 'Zwiebel'), ('name', 'Mandelmilch'), ('unit', 'Quinoa')])
        quinoa_suggestion = suggestions[2]
        self.assertEqual((quinoa_suggestion['preferred_unit'], quinoa_suggestion['preferred_new_unit']), (None, 'Tasse'))
        self.assertEqual((quinoa_suggestion['members'][0]['unit'], quinoa_suggestion['members'][0]['new_unit']), (None, 'Tasse'))
        self.assertEqual(suggestions[0]['preferred_unit'], UnitOfMeasure.objects.get(name_de='Stück').id)
