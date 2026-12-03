import secrets
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import mixins, viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from django.contrib.auth.models import User
from django.conf import settings as django_settings
from django.core.cache import cache
from django.db.models import Count, ProtectedError, Q, Sum
from django.db.models.functions import Lower
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse
from .models import (
    HouseholdMember, HouseholdSettings, ShoppingList, ShoppingListItem, Recipe,
    HouseholdTaskDefinition, HouseholdTaskInstance, HouseholdTaskEvent,
    NotificationPreference, PushSubscription, Voucher, VoucherRedemption,
    UnitOfMeasure, Ingredient, IngredientCategory, Label, MealTimeCategory, RecipeRating, MealEvent, PurchaseRecord, CookingPlanConfig, CookingPlanEntry,
    PackingList, PackingListParticipant, PackingListItem, PackingBucket, PackingBucketItem,
    GoogleCalendarLink, CalendarEvent, ApiUsageRecord, IngredientAlias, DismissedDuplicateSuggestion,
)
from .serializers import (
    UserSerializer, HouseholdMemberSerializer, HouseholdSettingsSerializer,
    ShoppingListSerializer, ShoppingListItemSerializer, get_or_create_ingredient,
    RecipeSerializer,
    UnitOfMeasureSerializer, IngredientSerializer, IngredientCategorySerializer, LabelSerializer, MealTimeCategorySerializer,
    MealEventSerializer, PurchaseRecordSerializer, CookingPlanConfigSerializer, CookingPlanEntrySerializer,
    HouseholdTaskDefinitionSerializer, HouseholdTaskInstanceSerializer,
    NotificationPreferenceSerializer, PushSubscriptionSerializer,
    VoucherSerializer,
    PackingListSerializer, PackingListParticipantSerializer, PackingListItemSerializer,
    PackingBucketSerializer, PackingBucketItemSerializer,
    GoogleCalendarLinkSerializer, CalendarEventSerializer, IngredientMergeSerializer,
)
from .services.task_generation import generate_instances_for_range, monday_of_week_as_datetime
from .services import ingredient_dedup, ingredient_merge
from .services.cooking_suggestions import build_suggestions
from .services.analytics import build_analytics
from .services.cooking_shopping import add_lines_to_list, dish as shopping_dish, free_dish
from .services.ingredient_categorization import categorize_shopping_item
from .services.ingredient_enrichment import enrich_ingredient
from .services import jobs as jobs_service
from .services import recipe_import as recipe_import_service
from .services import social_recipe_import
from .services.cooking_tasks import (
    finalize_range, follow_snooze, get_cooking_entry, leftovers_out_of_order, log_cooked, restore_after_unsnooze,
    sync_entry_date, sync_task_from_entry, undo_cooked,
)
from .services import google_calendar


def _monday_of_week(day):
    return day - timedelta(days=day.weekday())


def _next_week_monday(from_date):
    """The Monday of the week *after* from_date's week -- used by snooze to
    push an instance into next week's backlog regardless of which day of
    the current week it's snoozed from."""
    return _monday_of_week(from_date) + timedelta(days=7)

class HouseholdSettingsView(APIView):
    """Singleton (pk=1) -- created on first access. No list/create/delete;
    just get the current settings or patch them."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        settings_obj, _ = HouseholdSettings.objects.get_or_create(pk=1)
        return Response(HouseholdSettingsSerializer(settings_obj).data)

    def patch(self, request):
        settings_obj, _ = HouseholdSettings.objects.get_or_create(pk=1)
        serializer = HouseholdSettingsSerializer(settings_obj, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save(updated_by=request.user)
        return Response(serializer.data)

class NotificationPreferencesView(APIView):
    """All fixed notification types for the current user, each with its
    email/push toggles -- missing rows are created on the fly (defaulting
    both channels on) rather than requiring a seed migration whenever a new
    type is added to NotificationPreference.NOTIFICATION_TYPE_CHOICES."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        existing = {
            pref.notification_type: pref
            for pref in NotificationPreference.objects.filter(user=request.user)
        }
        for type_code, _ in NotificationPreference.NOTIFICATION_TYPE_CHOICES:
            if type_code not in existing:
                existing[type_code] = NotificationPreference.objects.create(
                    user=request.user, notification_type=type_code,
                )
        ordered = [existing[code] for code, _ in NotificationPreference.NOTIFICATION_TYPE_CHOICES]
        return Response(NotificationPreferenceSerializer(ordered, many=True).data)

    def patch(self, request):
        """Body: [{ notification_type, email_enabled, push_enabled }, ...] --
        updates each by type, ignoring any type not already present for this user."""
        for item in request.data:
            NotificationPreference.objects.filter(
                user=request.user, notification_type=item.get('notification_type'),
            ).update(
                email_enabled=item.get('email_enabled', True),
                push_enabled=item.get('push_enabled', True),
            )
        return self.get(request)

class PushSubscriptionViewSet(viewsets.ModelViewSet):
    """A device registers itself here after granting browser push permission
    (see frontend Settings page + public/sw.js). Scoped to the current user
    only -- there's no admin/cross-user view of subscriptions."""
    serializer_class = PushSubscriptionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return PushSubscription.objects.filter(user=self.request.user)

    def create(self, request, *args, **kwargs):
        # Re-subscribing the same browser sends the same endpoint again --
        # update its keys in place instead of erroring on the unique constraint.
        existing = PushSubscription.objects.filter(endpoint=request.data.get('endpoint')).first()
        if existing:
            serializer = self.get_serializer(existing, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save(user=request.user)
            return Response(serializer.data)
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

class VapidPublicKeyView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response({'public_key': django_settings.VAPID_PUBLIC_KEY})

class ServiceStatusView(APIView):
    """Read-only configuration status for the optional external services
    set up via backend/.env -- Settings shows this so it's visible without
    SSHing in, but never exposes the secret values themselves (only
    booleans, plus the SMTP host, which isn't sensitive)."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response({
            'email': {
                'configured': bool(django_settings.EMAIL_HOST),
                'host': django_settings.EMAIL_HOST or None,
            },
            'web_push': {
                'configured': bool(django_settings.VAPID_PUBLIC_KEY and django_settings.VAPID_PRIVATE_KEY),
            },
            'shopping_categorization': {
                'configured': bool(django_settings.ANTHROPIC_API_KEY),
            },
            'social_import': {
                'configured': bool(django_settings.OPENAI_API_KEY),
                'ffmpeg_available': social_recipe_import.ffmpeg_available(),
            },
            # Health of the cron jobs (services/jobs.py): status ok / failing /
            # stale / never / disabled, last success, current failure.
            'jobs': [
                {key: info[key] for key in ('name', 'status', 'last_succeeded_at', 'failing_since', 'last_error')}
                for info in jobs_service.all_job_statuses()
            ],
        })

class ApiUsageView(APIView):
    """Estimated spend on the external AI APIs (see ApiUsageRecord), per
    provider, for the current calendar month and in total. Costs are
    decimal strings in USD so the frontend doesn't round them twice."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        now = timezone.localtime()
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

        def totals(queryset):
            # Backfilled rows (spend from before tracking existed) add cost
            # but aren't single calls, so they don't count toward `calls`.
            agg = queryset.aggregate(
                cost=Sum('cost_usd'),
                calls=Count('id', filter=~Q(feature=ApiUsageRecord.BACKFILL_FEATURE)),
            )
            # SQLite sums decimals as floats -- round back to the stored precision.
            cost = Decimal(agg['cost'] or 0).quantize(Decimal('0.000001'))
            return {'cost_usd': str(cost), 'calls': agg['calls']}

        providers = []
        for provider, _label in ApiUsageRecord.PROVIDER_CHOICES:
            records = ApiUsageRecord.objects.filter(provider=provider)
            providers.append({
                'provider': provider,
                'this_month': totals(records.filter(created_at__gte=month_start)),
                'total': totals(records),
            })
        first = ApiUsageRecord.objects.order_by('created_at').first()
        return Response({
            'providers': providers,
            'tracking_since': first.created_at if first else None,
        })

class TestEmailNotificationView(APIView):
    """Settings page 'send test email' button -- lets you confirm SMTP is
    configured correctly without waiting for a real task to come due."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        from .services.notifications import send_test_email
        if not request.user.email:
            return Response({'detail': 'Your account has no email address set.'}, status=status.HTTP_400_BAD_REQUEST)
        if send_test_email(request.user):
            return Response({'detail': 'Test email sent.'})
        return Response({'detail': 'Failed to send -- check server logs.'}, status=status.HTTP_502_BAD_GATEWAY)

class TestPushNotificationView(APIView):
    """Settings page 'send test push' button -- same idea as TestEmailNotificationView."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        from .services.notifications import send_test_push
        if not PushSubscription.objects.filter(user=request.user).exists():
            return Response({'detail': 'No push subscription registered on this device yet.'}, status=status.HTTP_400_BAD_REQUEST)
        if send_test_push(request.user):
            return Response({'detail': 'Test push sent.'})
        return Response({'detail': 'Failed to send -- check server logs.'}, status=status.HTTP_502_BAD_GATEWAY)

class UserViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated]

    @action(detail=False, methods=['get'])
    def me(self, request):
        serializer = self.get_serializer(request.user)
        return Response(serializer.data)

class HouseholdMemberViewSet(viewsets.ModelViewSet):
    queryset = HouseholdMember.objects.all()
    serializer_class = HouseholdMemberSerializer
    permission_classes = [permissions.IsAuthenticated]

    @action(detail=False, methods=['get'])
    def me(self, request):
        member = HouseholdMember.objects.filter(user=request.user).first()
        if member is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(HouseholdMemberSerializer(member, context={'request': request}).data)

    @action(detail=True, methods=['delete'], url_path='avatar')
    def delete_avatar(self, request, pk=None):
        member = self.get_object()
        member.avatar.delete(save=True)
        return Response(HouseholdMemberSerializer(member, context={'request': request}).data)

def _visible_shopping_lists(user):
    """An empty visible_to means "everyone"; otherwise only listed members."""
    return ShoppingList.objects.filter(Q(visible_to__isnull=True) | Q(visible_to=user)).distinct()

class ShoppingListViewSet(viewsets.ModelViewSet):
    serializer_class = ShoppingListSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return _visible_shopping_lists(self.request.user)

    def _ensure_creator_can_see(self, shopping_list):
        # A restricted list that excluded its own editor would vanish from
        # their view on the next fetch.
        if shopping_list.visible_to.exists():
            shopping_list.visible_to.add(self.request.user)

    def perform_create(self, serializer):
        shopping_list = serializer.save(created_by=self.request.user, updated_by=self.request.user)
        self._ensure_creator_can_see(shopping_list)

    def perform_update(self, serializer):
        shopping_list = serializer.save(updated_by=self.request.user)
        self._ensure_creator_can_see(shopping_list)

    @action(detail=True, methods=['post'], url_path='add-ingredients')
    def add_ingredients(self, request, pk=None):
        """Body: {lines: [{ingredient, title, quantity, unit}, ...], entries?: [id, ...]}
        -- the ingredients the user ticked in the cooking plan / recipe dialog.
        Same ingredient + unit is merged into one item (see cooking_shopping).
        `entries` (optional) are the cooking-plan dishes these lines came from
        -- stamped as added so the shopping-preview dialog can show "already
        on the list" instead of silently offering to add them again."""
        lines = request.data.get('lines')
        if not isinstance(lines, list):
            return Response({'detail': 'lines must be a list.'}, status=status.HTTP_400_BAD_REQUEST)
        result = add_lines_to_list(self.get_object(), lines, request.user)
        entry_ids = request.data.get('entries')
        if isinstance(entry_ids, list) and entry_ids:
            CookingPlanEntry.objects.filter(id__in=entry_ids).update(shopping_added_at=timezone.now())
        return Response(result)

    @action(detail=True, methods=['post'], url_path='clear-completed')
    def clear_completed(self, request, pk=None):
        deleted, _ = self.get_object().items.filter(is_completed=True).delete()
        return Response({'deleted': deleted})

class ShoppingListItemViewSet(viewsets.ModelViewSet):
    serializer_class = ShoppingListItemSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = ShoppingListItem.objects.filter(
            shopping_list__in=_visible_shopping_lists(self.request.user),
        ).select_related('unit', 'created_by')
        list_id = self.request.query_params.get('list')
        if list_id:
            queryset = queryset.filter(shopping_list_id=list_id)
        return queryset

    def _sync_purchase_record(self, item, was_completed, purchased_on=None):
        """Ticking an item off logs a purchase; un-ticking it takes that
        record back. Deleting the item later leaves the record alone.
        `purchased_on` is the day it was actually ticked off when that
        happened offline and is only synced now."""
        if item.is_completed and not was_completed:
            PurchaseRecord.objects.create(
                title=item.title, quantity=item.quantity, unit=item.unit, ingredient=item.ingredient,
                shopping_list=item.shopping_list, list_name=item.shopping_list.name, purchased_by=self.request.user, item=item,
                **({'purchased_on': purchased_on} if purchased_on else {}),
            )
        elif was_completed and not item.is_completed:
            item.purchase_records.all().delete()

    def perform_update(self, serializer):
        was_completed = serializer.instance.is_completed
        item = serializer.save()
        self._sync_purchase_record(item, was_completed)

    def create(self, request, *args, **kwargs):
        # An offline add replayed after its first attempt did reach the server
        # (connection dropped before the answer): hand back that item.
        client_uuid = request.data.get('client_uuid')
        if client_uuid:
            existing = self.get_queryset().filter(client_uuid=client_uuid).first()
            if existing is not None:
                return Response(self.get_serializer(existing).data, status=status.HTTP_200_OK)
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        extra = {'created_by': self.request.user}
        # Link to (or create) a catalogue ingredient for the typed name, same
        # free-text-to-catalogue behaviour as recipe ingredient entry -- this
        # is what lets the category resolved here (dictionary or LLM) be
        # remembered for next time, and show up for correction in the
        # Recipes config's ingredient list, instead of being re-resolved (and
        # re-billed, for the LLM fallback) on every future add of the same item.
        if not serializer.validated_data.get('ingredient'):
            extra['ingredient'] = get_or_create_ingredient(serializer.validated_data['title'], self.request.user)
        item = serializer.save(**extra)
        self._sync_purchase_record(item, was_completed=False)
        categorize_shopping_item(item)

    @action(detail=False, methods=['post'])
    def toggle_completed(self, request):
        item = self.get_queryset().filter(id=request.data.get('id')).first()
        if item is None:
            return Response({'error': 'Item not found'}, status=status.HTTP_404_NOT_FOUND)
        was_completed = item.is_completed
        # `completed` sets the state explicitly -- what the app sends, so a
        # tick synced late (offline) can never undo the other person's tick
        # the way a blind toggle would. Without it: plain toggle (old clients).
        completed = request.data.get('completed')
        item.is_completed = (not was_completed) if completed is None else bool(completed)
        item.save()
        self._sync_purchase_record(item, was_completed, _ticked_on(request.data.get('completed_at')))
        return Response(ShoppingListItemSerializer(item, context={'request': request}).data)

def _ticked_on(value):
    """The household-local day of an offline tick's client timestamp (ISO
    datetime), for its purchase record -- or None (use today) when missing,
    unparseable, in the future, or implausibly old (> 7 days)."""
    moment = parse_datetime(str(value)) if value else None
    if moment is None:
        return None
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment)
    now = timezone.now()
    if moment > now or moment < now - timedelta(days=7):
        return None
    return timezone.localtime(moment).date()


class PurchaseRecordViewSet(viewsets.ReadOnlyModelViewSet):
    """Shopping history. Filter with ?list=<id>, ?q= (name), ?start=&end= (inclusive).
    Records are created/removed by ticking items off, never edited directly."""
    serializer_class = PurchaseRecordSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = PurchaseRecord.objects.select_related('purchased_by')
        params = self.request.query_params
        if params.get('list'):
            queryset = queryset.filter(shopping_list_id=params['list'])
        if params.get('q'):
            queryset = queryset.filter(title__icontains=params['q'])
        if params.get('start'):
            queryset = queryset.filter(purchased_on__gte=params['start'])
        if params.get('end'):
            queryset = queryset.filter(purchased_on__lte=params['end'])
        return queryset

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """Most-bought items, grouped case-insensitively by name: how often,
        when last, and the quantity/unit of the latest purchase (handy for
        re-adding). ?limit= caps the list (default 20)."""
        try:
            limit = max(1, min(int(request.query_params.get('limit', 20)), 100))
        except ValueError:
            limit = 20
        groups = {}
        for record in self.get_queryset():  # newest first, so the first hit per name is the latest
            entry = groups.setdefault(record.title.strip().lower(), {
                'title': record.title, 'count': 0, 'last_purchased': record.purchased_on,
                'quantity': record.quantity, 'unit': record.unit_id,
            })
            entry['count'] += 1
        ranked = sorted(groups.values(), key=lambda e: (-e['count'], e['title'].lower()))[:limit]
        return Response(ranked)

class ProtectedDeleteMixin:
    """Deleting a unit/ingredient that recipes still reference raises
    ProtectedError -- surface that as a 409 the UI can explain instead of a 500."""

    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response(
                {'detail': 'This is still in use and cannot be deleted.'},
                status=status.HTTP_409_CONFLICT,
            )

class AuditedConfigViewSet(ProtectedDeleteMixin, viewsets.ModelViewSet):
    """Shared base for the small config-editable lookup tables."""
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user, updated_by=self.request.user)

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

class UnitOfMeasureViewSet(AuditedConfigViewSet):
    queryset = UnitOfMeasure.objects.all()
    serializer_class = UnitOfMeasureSerializer

class LabelViewSet(AuditedConfigViewSet):
    queryset = Label.objects.all()
    serializer_class = LabelSerializer

class MealTimeCategoryViewSet(AuditedConfigViewSet):
    queryset = MealTimeCategory.objects.all()
    serializer_class = MealTimeCategorySerializer

class IngredientViewSet(AuditedConfigViewSet):
    serializer_class = IngredientSerializer

    def get_queryset(self):
        queryset = Ingredient.objects.annotate(recipe_count=Count('recipe_lines', distinct=True)).prefetch_related('aliases')
        kind = self.request.query_params.get('kind')
        if kind:
            queryset = queryset.filter(kind=kind)
        q = self.request.query_params.get('q')
        if q:
            # Searching finds an ingredient by any of its alternative names too.
            queryset = queryset.filter(Q(name__icontains=q) | Q(aliases__name__icontains=q)).distinct()
        # Stable ordering so paginated pages neither skip nor repeat entries.
        return queryset.order_by('name', 'id')

    def perform_create(self, serializer):
        super().perform_create(serializer)
        # Fills only what the person didn't pick themselves (category, unit);
        # the kind comes from the form (default: ingredient).
        enrich_ingredient(serializer.instance)

    @action(detail=True, methods=['get'])
    def recipes(self, request, pk=None):
        """The recipes this ingredient is used in -- just id + title, A-Z --
        for the config list to show (and link to) where it's used. Loaded on
        demand per ingredient rather than embedded in the (paginated) list."""
        ingredient = self.get_object()
        recipes = (
            Recipe.objects.filter(ingredients__ingredient=ingredient).distinct()
            .order_by(Lower('title'), 'id').values('id', 'title')
        )
        return Response(list(recipes))

    @action(detail=False, methods=['post'], url_path='duplicate-suggestions')
    def duplicate_suggestions(self, request):
        """AI-suggested merge/cleanup groups (one Claude call, see
        services/ingredient_dedup.py). Changes nothing by itself."""
        try:
            suggestions = ingredient_dedup.suggest_duplicates()
        except ingredient_dedup.DedupError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({'suggestions': suggestions})

    @action(detail=False, methods=['post'])
    def merge(self, request):
        """Body: {keep_id, name, preferred_unit, preferred_new_unit,
        members: [{id, note, quantity, unit, new_unit}]}
        -- see services/ingredient_merge.py."""
        serializer = IngredientMergeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        # The kept ingredient is always part of the merge, listed or not.
        if data['keep_id'] not in [m['id'] for m in data['members']]:
            data['members'].append({'id': data['keep_id'], 'note': '', 'unit': None, 'new_unit': '', 'quantity': ''})
        ingredients = Ingredient.objects.in_bulk([m['id'] for m in data['members']])
        if len(ingredients) != len(data['members']):
            return Response({'detail': 'Some of these ingredients no longer exist. Please search again.'}, status=status.HTTP_400_BAD_REQUEST)
        members = [
            {
                'ingredient': ingredients[m['id']], 'note': m.get('note', ''), 'unit': m.get('unit'),
                'new_unit': m.get('new_unit', ''), 'quantity': m.get('quantity', ''),
            }
            for m in data['members']
        ]
        kwargs = {'preferred_unit': data['preferred_unit']} if 'preferred_unit' in data else {}
        try:
            kept = ingredient_merge.merge_ingredients(
                ingredients[data['keep_id']], members, name=data.get('name'), user=request.user,
                preferred_new_unit=data.get('preferred_new_unit', ''), **kwargs,
            )
        except ingredient_merge.MergeError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(IngredientSerializer(self.get_queryset().get(pk=kept.pk)).data)

    @action(detail=False, methods=['post'], url_path='dismiss-suggestion')
    def dismiss_suggestion(self, request):
        """Body: {ids: [...]} -- don't suggest this exact group again."""
        ids = request.data.get('ids')
        if not isinstance(ids, list) or not ids or not all(isinstance(i, int) for i in ids):
            return Response({'detail': 'ids must be a non-empty list of ingredient ids.'}, status=status.HTTP_400_BAD_REQUEST)
        DismissedDuplicateSuggestion.objects.get_or_create(member_ids=DismissedDuplicateSuggestion.key_for(ids))
        return Response(status=status.HTTP_204_NO_CONTENT)

class IngredientAliasViewSet(mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """Only deleting: aliases are created by merges, and listed on their
    ingredient (IngredientSerializer.aliases)."""
    queryset = IngredientAlias.objects.all()
    permission_classes = [permissions.IsAuthenticated]

class IngredientCategoryViewSet(AuditedConfigViewSet):
    queryset = IngredientCategory.objects.all()
    serializer_class = IngredientCategorySerializer

class RecipeViewSet(viewsets.ModelViewSet):
    serializer_class = RecipeSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = Recipe.objects.prefetch_related(
            'ingredients__ingredient__aliases', 'ingredients__unit', 'ratings__rated_by', 'labels', 'categories', 'meal_events__logged_by',
        ).select_related('created_by')
        params = self.request.query_params
        q = params.get('q')
        if q:
            queryset = queryset.filter(Q(title__icontains=q) | Q(ingredients__ingredient__name__icontains=q)).distinct()
        if params.get('label'):
            queryset = queryset.filter(labels__id=params['label'])
        if params.get('category'):
            queryset = queryset.filter(categories__id=params['category'])
        return queryset

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def perform_destroy(self, instance):
        # The dish's still-open cook tasks would otherwise be left behind in
        # the household plan pointing at a recipe that no longer exists.
        HouseholdTaskInstance.objects.filter(cooking_entry__recipe=instance, status='pending').delete()
        instance.delete()

    @action(detail=True, methods=['get'], url_path='shopping-lines')
    def shopping_lines(self, request, pk=None):
        """The recipe's ingredients scaled to ?servings= (default: its own),
        in the same shape as one dish of the cooking plan's shopping preview."""
        recipe = self.get_object()
        servings = request.query_params.get('servings', '')
        servings = int(servings) if servings.isdigit() and int(servings) > 0 else recipe.servings
        return Response(shopping_dish(f'recipe-{recipe.id}', recipe, servings))

    @action(detail=True, methods=['post', 'delete'])
    def rate(self, request, pk=None):
        """One rating per (recipe, user): POST {score: 1-5} sets or changes
        the caller's own rating, DELETE clears it."""
        recipe = self.get_object()
        if request.method == 'DELETE':
            RecipeRating.objects.filter(recipe=recipe, rated_by=request.user).delete()
        else:
            try:
                score = int(request.data.get('score'))
            except (TypeError, ValueError):
                score = None
            if score is None or not 1 <= score <= 5:
                return Response({'detail': 'score must be an integer from 1 to 5.'}, status=status.HTTP_400_BAD_REQUEST)
            RecipeRating.objects.update_or_create(
                recipe=recipe, rated_by=request.user, defaults={'score': score},
            )
        recipe = self.get_queryset().get(pk=recipe.pk)
        return Response(RecipeSerializer(recipe, context={'request': request}).data)

class RecipeImportView(APIView):
    """POST {mode: 'photo'|'text'|'url'|'social', images?, text?, url?} --
    extracts a recipe draft and hands it straight back, never saving
    anything. The frontend pre-fills the normal RecipeForm with the draft
    for review; saving still goes through the ordinary RecipeViewSet
    create. See services/recipe_import.py and services/social_recipe_import.py
    ('social' = Instagram/TikTok/etc. video link, transcribed via Whisper)."""
    permission_classes = [permissions.IsAuthenticated]
    MAX_PHOTOS = 3

    def post(self, request):
        mode = request.data.get('mode')
        try:
            if mode == 'photo':
                images = request.data.get('images') or []
                if not isinstance(images, list) or not images:
                    return Response({'detail': 'No images provided.'}, status=status.HTTP_400_BAD_REQUEST)
                if len(images) > self.MAX_PHOTOS:
                    return Response(
                        {'detail': f'Up to {self.MAX_PHOTOS} photos per recipe.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                draft = recipe_import_service.extract_from_images(images)
            elif mode == 'text':
                draft = recipe_import_service.extract_from_text(request.data.get('text', ''))
            elif mode == 'url':
                url = (request.data.get('url') or '').strip()
                if not url:
                    return Response({'detail': 'No URL provided.'}, status=status.HTTP_400_BAD_REQUEST)
                draft = recipe_import_service.extract_from_url(url)
                draft['source'] = url
            elif mode == 'social':
                url = (request.data.get('url') or '').strip()
                if not url:
                    return Response({'detail': 'No URL provided.'}, status=status.HTTP_400_BAD_REQUEST)
                draft = social_recipe_import.extract_from_social_url(url)
            else:
                return Response({'detail': 'mode must be photo, text, url, or social.'}, status=status.HTTP_400_BAD_REQUEST)
        except (recipe_import_service.RecipeImportError, social_recipe_import.SocialImportError) as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if draft.get('category_guess'):
            category = MealTimeCategory.objects.filter(name_de=draft['category_guess']).first()
            draft['category_id'] = category.id if category else None
        else:
            draft['category_id'] = None
        draft.pop('category_guess', None)
        return Response(draft)

class CookingPlanConfigView(APIView):
    """Singleton (pk=1), like HouseholdSettingsView: get or patch."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response(CookingPlanConfigSerializer(CookingPlanConfig.load()).data)

    def patch(self, request):
        config = CookingPlanConfig.load()
        serializer = CookingPlanConfigSerializer(config, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save(updated_by=request.user)
        return Response(serializer.data)

class CookingSuggestionsView(APIView):
    """GET ?meal=<category id>[&exclude=1,2,3][&seed=n] -- the five suggestion
    buckets for one meal type (see services.cooking_suggestions). Without a
    seed the random bucket is re-rolled on every call."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        meal = request.query_params.get('meal', '')
        if not meal.isdigit() or not MealTimeCategory.objects.filter(pk=int(meal)).exists():
            return Response({'detail': 'meal must be the id of a meal category.'}, status=status.HTTP_400_BAD_REQUEST)
        exclude = [int(x) for x in request.query_params.get('exclude', '').split(',') if x.strip().isdigit()]
        return Response(build_suggestions(int(meal), exclude, seed=request.query_params.get('seed')))

class AnalyticsView(APIView):
    """GET ?start=&end= (inclusive, either or both omittable for an open
    range) -- household stats across tasks, meals, purchases and vouchers.
    See services.analytics for the actual queries."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        start = parse_date(request.query_params.get('start') or '')
        end = parse_date(request.query_params.get('end') or '')
        return Response(build_analytics(start, end))

class CookingPlanEntryViewSet(viewsets.ModelViewSet):
    """The weekly meal plan. Filter with ?start=&end= (inclusive days).
    Entries whose cook task was skipped are left out -- skipping takes the
    dish out of the plan, undoing the skip brings it back."""
    serializer_class = CookingPlanEntrySerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = CookingPlanEntry.objects.select_related(
            'recipe', 'meal_category', 'source_entry__recipe', 'task_instance__assigned_to__householdmember',
            'source_entry__task_instance__assigned_to__householdmember',
        ).exclude(task_instance__status='skipped')
        start = parse_date(self.request.query_params.get('start') or '')
        end = parse_date(self.request.query_params.get('end') or '')
        if start:
            queryset = queryset.filter(date__gte=start)
        if end:
            queryset = queryset.filter(date__lte=end)
        return queryset

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        entry = serializer.save()
        if entry.kind in ('cook', 'free'):
            # Leftovers always show the same dish as their source.
            entry.leftover_entries.update(recipe=entry.recipe, title=entry.title)
        sync_task_from_entry(entry)

    def perform_destroy(self, instance):
        task = instance.task_instance
        instance.delete()
        # A cooked dish keeps its (done) task as history; an open one goes with the entry.
        if task is not None and task.status == 'pending':
            task.delete()

    def _range(self, request):
        source = request.data if request.method == 'POST' else request.query_params
        start, end = parse_date(source.get('start') or ''), parse_date(source.get('end') or '')
        return start, end

    @action(detail=False, methods=['post'])
    def finalize(self, request):
        """Creates the cook task for every cook entry in the range that has
        none yet -- the "planning is done" step that puts the dishes into the
        household plan, where they can be assigned."""
        start, end = self._range(request)
        if not start or not end:
            return Response({'detail': 'start and end are required.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'created': finalize_range(start, end, request.user)})

    @action(detail=False, methods=['get'], url_path='shopping-preview')
    def shopping_preview(self, request):
        """One block per dish still to be cooked in the range, its ingredients
        scaled to the planned servings, for the "add to shopping list" step."""
        start, end = self._range(request)
        if not start or not end:
            return Response({'detail': 'start and end are required.'}, status=status.HTTP_400_BAD_REQUEST)
        entries = self.get_queryset().filter(
            kind__in=('cook', 'free'), meal_event__isnull=True, date__gte=start, date__lte=end,
        ).exclude(task_instance__status='done').prefetch_related('recipe__ingredients__ingredient')
        dishes = []
        for entry in entries:
            extra = {
                'entry': entry.id, 'date': entry.date.isoformat(), 'meal_category': entry.meal_category_id,
                'meal_category_name_de': entry.meal_category.name_de, 'meal_category_name_en': entry.meal_category.name_en,
                'already_added': entry.shopping_added_at is not None,
            }
            if entry.recipe_id:
                dishes.append(shopping_dish(f'entry-{entry.id}', entry.recipe, entry.servings, **extra))
            else:
                # A ready meal etc.: its name goes on the list as it is.
                dishes.append(free_dish(f'entry-{entry.id}', entry.title, entry.servings, **extra))
        return Response(dishes)

class MealEventViewSet(viewsets.ModelViewSet):
    """Log of recipes actually cooked. Filter with ?recipe=<id>, ?date=<day>
    (what was cooked that day) or ?start=&end= (a range, inclusive).
    Entries are created or deleted, not edited -- a wrong one is re-logged."""
    serializer_class = MealEventSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ['get', 'post', 'delete', 'head', 'options']

    def get_queryset(self):
        queryset = MealEvent.objects.select_related('recipe', 'logged_by')
        params = self.request.query_params
        if params.get('recipe'):
            queryset = queryset.filter(recipe_id=params['recipe'])
        if params.get('date'):
            queryset = queryset.filter(date_cooked=params['date'])
        if params.get('start'):
            queryset = queryset.filter(date_cooked__gte=params['start'])
        if params.get('end'):
            queryset = queryset.filter(date_cooked__lte=params['end'])
        return queryset

    def perform_create(self, serializer):
        serializer.save(logged_by=self.request.user)

class VoucherViewSet(viewsets.ModelViewSet):
    queryset = Voucher.objects.all()
    serializer_class = VoucherSerializer
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        serializer.save(
            created_by=self.request.user, updated_by=self.request.user,
            remaining_balance=serializer.validated_data.get('total_value'),
        )

    def perform_update(self, serializer):
        # The frontend only lets total_value be edited before the first
        # redemption (when remaining_balance == total_value already), so
        # keep them in sync here too rather than leaving a stale balance
        # behind after an edit.
        extra = {'updated_by': self.request.user}
        if 'total_value' in serializer.validated_data:
            extra['remaining_balance'] = serializer.validated_data['total_value']
        serializer.save(**extra)

    @action(detail=True, methods=['post'])
    def redeem(self, request, pk=None):
        """Logs a VoucherRedemption. For a valued voucher, amount_used is
        required and decrements remaining_balance, auto-archiving once it
        reaches 0. For a valueless voucher (a gift with no total_value),
        there's no balance to decrement -- logging any redemption at all
        marks it used and archives it immediately."""
        voucher = self.get_object()

        if voucher.total_value is not None:
            try:
                amount_used = Decimal(str(request.data.get('amount_used')))
            except (InvalidOperation, TypeError):
                return Response({'detail': 'amount_used is required for a valued voucher.'}, status=status.HTTP_400_BAD_REQUEST)
            if amount_used <= 0 or amount_used > voucher.remaining_balance:
                return Response(
                    {'detail': 'Amount must be greater than 0 and not exceed the remaining balance.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            voucher.remaining_balance -= amount_used
            remaining_after = voucher.remaining_balance
            if voucher.remaining_balance <= 0:
                voucher.is_archived = True
        else:
            amount_used = None
            remaining_after = None
            voucher.is_archived = True

        voucher.save()
        VoucherRedemption.objects.create(
            voucher=voucher, amount_used=amount_used, remaining_after=remaining_after, logged_by=request.user,
        )
        return Response(VoucherSerializer(voucher).data)

    @action(detail=True, methods=['post'], url_path='toggle-archived')
    def toggle_archived(self, request, pk=None):
        """Manual archive/unarchive -- e.g. filing away an expired-but-unused
        voucher, or undoing an accidental redeem."""
        voucher = self.get_object()
        voucher.is_archived = not voucher.is_archived
        voucher.save()
        return Response(VoucherSerializer(voucher).data)

def _non_participant_conflict(request, packing_list, assignee_ids):
    """Shared by PackingListItemViewSet (create/update) and
    PackingListViewSet.add_bucket: returns a 409 Response listing anyone in
    assignee_ids who isn't a participant of packing_list, unless the request
    already carries confirm_non_participants=true -- in which case any ids
    in add_to_trip are granted a PackingListParticipant row and None is
    returned so the caller proceeds. Returns None outright if there's
    nothing to confirm. See PLANNING.md for the full assign-and-confirm flow."""
    assignee_ids = set(assignee_ids)
    if not assignee_ids:
        return None
    if request.data.get('confirm_non_participants'):
        for user_id in request.data.get('add_to_trip') or []:
            PackingListParticipant.objects.get_or_create(packing_list=packing_list, user_id=user_id)
        return None
    participant_ids = set(packing_list.participants.values_list('user_id', flat=True))
    missing_ids = assignee_ids - participant_ids
    if not missing_ids:
        return None
    missing_users = User.objects.filter(id__in=missing_ids)
    return Response(
        {'non_participants': [{'id': u.id, 'username': u.username} for u in missing_users]},
        status=status.HTTP_409_CONFLICT,
    )

class PackingListViewSet(viewsets.ModelViewSet):
    queryset = PackingList.objects.all()
    serializer_class = PackingListSerializer
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        participant_ids = self.request.data.get('participant_ids') or []
        if not participant_ids:
            raise DRFValidationError({'participant_ids': 'At least one participant is required.'})
        packing_list = serializer.save()
        for user_id in participant_ids:
            PackingListParticipant.objects.create(packing_list=packing_list, user_id=user_id)

    def perform_update(self, serializer):
        """participant_ids is optional here (unlike create) -- omitting it
        leaves participants untouched, e.g. a plain PATCH from elsewhere.
        The edit form always sends the full set, synced to match exactly."""
        has_participant_ids = 'participant_ids' in self.request.data
        participant_ids = set(self.request.data.get('participant_ids') or [])
        if has_participant_ids and not participant_ids:
            raise DRFValidationError({'participant_ids': 'At least one participant is required.'})
        packing_list = serializer.save()
        if not has_participant_ids:
            return
        current_ids = set(packing_list.participants.values_list('user_id', flat=True))
        for user_id in participant_ids - current_ids:
            PackingListParticipant.objects.create(packing_list=packing_list, user_id=user_id)
        packing_list.participants.filter(user_id__in=current_ids - participant_ids).delete()

    @action(detail=True, methods=['post'])
    def copy(self, request, pk=None):
        """Creates a new packing list, its items copied from this one (all
        unpacked -- it's a new trip). Name/dates/participants are chosen
        fresh in the create modal, same validation as a normal create;
        bucket-add history does not carry over, so any bucket -- even one
        already reflected in the copied items -- can still be added to the
        new list."""
        source = self.get_object()
        participant_ids = request.data.get('participant_ids') or []
        if not participant_ids:
            raise DRFValidationError({'participant_ids': 'At least one participant is required.'})
        participant_id_set = {int(x) for x in participant_ids}
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_list = serializer.save()
        for user_id in participant_id_set:
            PackingListParticipant.objects.create(packing_list=new_list, user_id=user_id)
        # An item assigned to someone who isn't a participant of the NEW
        # list is carried over unassigned rather than dropped entirely --
        # unlike add_bucket/direct item edits, copying a whole list was
        # never part of the "warn about a missing person" flow Tim asked
        # for, so this stays simple instead of running the same
        # confirm-dialog round trip for an action that wasn't in scope for it.
        for item in source.items.all():
            carried_assigned_to_id = item.assigned_to_id if item.assigned_to_id in participant_id_set else None
            PackingListItem.objects.create(
                packing_list=new_list, text=item.text, quantity=item.quantity, assigned_to_id=carried_assigned_to_id,
            )
        return Response(self.get_serializer(new_list).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='add-participant')
    def add_participant(self, request, pk=None):
        packing_list = self.get_object()
        PackingListParticipant.objects.get_or_create(packing_list=packing_list, user_id=request.data.get('user_id'))
        return Response(PackingListSerializer(packing_list).data)

    @action(detail=True, methods=['post'], url_path='remove-participant')
    def remove_participant(self, request, pk=None):
        packing_list = self.get_object()
        PackingListParticipant.objects.filter(packing_list=packing_list, user_id=request.data.get('user_id')).delete()
        return Response(PackingListSerializer(packing_list).data)

    @action(detail=True, methods=['post'], url_path='add-bucket')
    def add_bucket(self, request, pk=None):
        """Copies a PackingBucket's items onto this list as a one-time batch
        -- a snapshot, not a live link (see PackingBucket's docstring). A
        bucket can only be added once per list. A bucket item whose
        (text, assigned_to) pair already exists on the list (text matched
        case-insensitively) merges into the existing row (quantities
        summed) instead of duplicating it -- a different person with the
        same item name is a different row, not a merge target. If any
        bucket item is assigned to someone who isn't a participant of this
        list, the request is rejected with 409 and the list of missing
        people -- resubmit with confirm_non_participants=true (and
        optionally add_to_trip: [user_id, ...]) to proceed anyway, same
        flow as PackingListItemViewSet. See PLANNING.md for the full design."""
        packing_list = self.get_object()
        bucket = get_object_or_404(PackingBucket, pk=request.data.get('bucket_id'))
        if packing_list.added_buckets.filter(pk=bucket.pk).exists():
            raise DRFValidationError({'bucket_id': 'This bucket has already been added to this list.'})

        bucket_items = list(bucket.items.all())
        conflict = _non_participant_conflict(
            request, packing_list,
            assignee_ids={item.assigned_to_id for item in bucket_items if item.assigned_to_id},
        )
        if conflict:
            return conflict

        existing_by_key = {(item.text.strip().lower(), item.assigned_to_id): item for item in packing_list.items.all()}
        for bucket_item in bucket_items:
            key = (bucket_item.text.strip().lower(), bucket_item.assigned_to_id)
            existing = existing_by_key.get(key)
            if existing:
                if bucket_item.quantity is not None:
                    existing.quantity = (existing.quantity or 0) + bucket_item.quantity
                    existing.save(update_fields=['quantity'])
            else:
                new_item = PackingListItem.objects.create(
                    packing_list=packing_list, text=bucket_item.text, quantity=bucket_item.quantity,
                    assigned_to_id=bucket_item.assigned_to_id,
                )
                existing_by_key[key] = new_item
        packing_list.added_buckets.add(bucket)
        return Response(PackingListSerializer(packing_list).data)

    @action(detail=True, methods=['post'], url_path='toggle-archived')
    def toggle_archived(self, request, pk=None):
        packing_list = self.get_object()
        packing_list.is_archived = not packing_list.is_archived
        packing_list.save()
        return Response(PackingListSerializer(packing_list).data)

class PackingListItemViewSet(viewsets.ModelViewSet):
    """create/update are fully overridden (not just perform_create/
    perform_update) because assigning someone who isn't a participant of
    the list needs to short-circuit with a 409 instead of the normal
    201/200 -- see _non_participant_conflict. create() additionally fans a
    plural assignee_ids out into one row per person (see PackingListItem's
    docstring for why) instead of creating one row naming several people."""
    serializer_class = PackingListItemSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = PackingListItem.objects.all()
        list_id = self.request.query_params.get('list')
        if list_id:
            queryset = queryset.filter(packing_list_id=list_id)
        return queryset

    def create(self, request, *args, **kwargs):
        packing_list = get_object_or_404(PackingList, pk=request.data.get('packing_list'))
        assignee_ids = request.data.get('assignee_ids') or []
        conflict = _non_participant_conflict(request, packing_list, set(assignee_ids))
        if conflict:
            return conflict

        # None means "shared, nobody specific" -- one row either way.
        targets = assignee_ids if assignee_ids else [None]
        created = []
        for target in targets:
            serializer = self.get_serializer(data={**request.data, 'assigned_to_id': target})
            serializer.is_valid(raise_exception=True)
            text = serializer.validated_data['text'].strip()
            if packing_list.items.filter(text__iexact=text, assigned_to_id=target).exists():
                continue  # this specific person (or the shared slot) already has it -- not an error, just nothing new to add
            created.append(serializer.save())

        if not created:
            raise DRFValidationError({'text': 'This item is already on the list.'})
        return Response(self.get_serializer(created, many=True).data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)

        assigned_to_changing = 'assigned_to' in serializer.validated_data
        effective_text = serializer.validated_data.get('text', instance.text).strip()
        effective_assigned_to = serializer.validated_data.get('assigned_to', instance.assigned_to)
        effective_assigned_to_id = effective_assigned_to.id if effective_assigned_to else None

        if instance.packing_list.items.exclude(pk=instance.pk).filter(
            text__iexact=effective_text, assigned_to_id=effective_assigned_to_id,
        ).exists():
            raise DRFValidationError({'text': 'This item is already on the list.'})

        if assigned_to_changing and effective_assigned_to_id is not None:
            conflict = _non_participant_conflict(request, instance.packing_list, {effective_assigned_to_id})
            if conflict:
                return conflict

        serializer.save()
        return Response(serializer.data)

class PackingBucketViewSet(viewsets.ModelViewSet):
    queryset = PackingBucket.objects.all()
    serializer_class = PackingBucketSerializer
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user, updated_by=self.request.user)

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

class PackingBucketItemViewSet(viewsets.ModelViewSet):
    """create() fans a plural assignee_ids out into one row per person, same
    as PackingListItemViewSet -- but no duplicate or participant check at
    all, since a bucket has no trip context (see PackingBucketItem)."""
    serializer_class = PackingBucketItemSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = PackingBucketItem.objects.all()
        bucket_id = self.request.query_params.get('bucket')
        if bucket_id:
            queryset = queryset.filter(bucket_id=bucket_id)
        return queryset

    def create(self, request, *args, **kwargs):
        assignee_ids = request.data.get('assignee_ids') or []
        targets = assignee_ids if assignee_ids else [None]
        created = []
        for target in targets:
            serializer = self.get_serializer(data={**request.data, 'assigned_to_id': target})
            serializer.is_valid(raise_exception=True)
            created.append(serializer.save())
        return Response(self.get_serializer(created, many=True).data, status=status.HTTP_201_CREATED)

class GoogleCalendarLinkView(APIView):
    """Singleton status/settings -- get, toggle sync_enabled, or disconnect
    (clears the stored refresh token and the cached events)."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response(GoogleCalendarLinkSerializer(GoogleCalendarLink.load()).data)

    def patch(self, request):
        link = GoogleCalendarLink.load()
        serializer = GoogleCalendarLinkSerializer(link, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def delete(self, request):
        link = GoogleCalendarLink.load()
        link.refresh_token = ''
        link.clear_failure_state()
        link.save(update_fields=['refresh_token', 'consecutive_failures', 'failing_since', 'last_error'])
        link.events.all().delete()
        return Response(GoogleCalendarLinkSerializer(link).data)

class GoogleCalendarCalendarListView(APIView):
    """The connected account's own list of calendars, for Settings to offer
    a picker instead of always syncing 'primary'."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        link = GoogleCalendarLink.load()
        if not link.is_connected:
            return Response({'detail': 'Not connected.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            calendars = google_calendar.list_calendars(link)
        except Exception:
            return Response({'detail': 'Could not load calendars from Google.'}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(calendars)

class GoogleCalendarSyncNowView(APIView):
    """Manual "sync now" -- e.g. right after switching which calendar is
    connected, instead of waiting for the next cron tick."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        link = GoogleCalendarLink.load()
        if not link.is_connected:
            return Response({'detail': 'Not connected.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            count = google_calendar.sync()
        except Exception:
            return Response({'detail': 'Sync failed.'}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({'synced': count})

class GoogleCalendarConnectUrlView(APIView):
    """Builds the Google consent-screen URL for the frontend to navigate to
    -- a real top-level redirect, not a fetch, since an OAuth flow can't
    carry our JWT header. The one-time `state`, cached server-side, is how
    the callback below -- which arrives as a plain, unauthenticated browser
    navigation from Google -- gets verified as legitimate rather than
    needing its own auth."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        state = secrets.token_urlsafe(24)
        cache.set(f'gcal_oauth_state:{state}', True, timeout=600)
        redirect_uri = request.build_absolute_uri(reverse('google-calendar-callback'))
        return Response({'url': google_calendar.build_authorize_url(redirect_uri, state)})

class GoogleCalendarCallbackView(APIView):
    """Google redirects here after its consent screen. Deliberately
    unauthenticated (a browser navigation carries no Authorization header)
    -- the one-time `state` from GoogleCalendarConnectUrlView is the actual
    guard against a forged callback."""
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        settings_url = f'{django_settings.FRONTEND_URL}/settings'
        state = request.query_params.get('state')
        code = request.query_params.get('code')
        if not state or not code or not cache.get(f'gcal_oauth_state:{state}'):
            return HttpResponseRedirect(f'{settings_url}?google_calendar=error')
        cache.delete(f'gcal_oauth_state:{state}')
        redirect_uri = request.build_absolute_uri(reverse('google-calendar-callback'))
        try:
            tokens = google_calendar.exchange_code(code, redirect_uri)
            refresh_token = tokens.get('refresh_token')
            if not refresh_token:
                raise ValueError('Google did not return a refresh token.')
        except Exception:
            return HttpResponseRedirect(f'{settings_url}?google_calendar=error')
        link = GoogleCalendarLink.load()
        link.refresh_token = refresh_token
        link.sync_enabled = True
        # A fresh token ends the previous outage, whatever it was -- if the
        # sync below fails anyway, that's a new outage (and a new heads-up).
        link.clear_failure_state()
        link.save(update_fields=['refresh_token', 'sync_enabled', 'consecutive_failures', 'failing_since', 'last_error'])
        try:
            # Best-effort: the overlay is populated immediately instead of
            # waiting up to 15 minutes for the next cron tick. A failure here
            # doesn't undo the (already successful) connection -- cron will
            # just pick it up on its own next run.
            google_calendar.sync()
        except Exception:
            pass
        return HttpResponseRedirect(f'{settings_url}?google_calendar=connected')

class CalendarEventViewSet(viewsets.ReadOnlyModelViewSet):
    """?start=&end= (inclusive ISO dates) -- the overlay for a given week,
    read from the sync cache only; never calls Google directly."""
    serializer_class = CalendarEventSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = CalendarEvent.objects.all()
        start = parse_date(self.request.query_params.get('start', ''))
        end = parse_date(self.request.query_params.get('end', ''))
        if start:
            queryset = queryset.filter(end_datetime__date__gte=start)
        if end:
            queryset = queryset.filter(start_datetime__date__lte=end)
        return queryset

class HouseholdTaskDefinitionViewSet(viewsets.ModelViewSet):
    queryset = HouseholdTaskDefinition.objects.all()
    serializer_class = HouseholdTaskDefinitionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user, updated_by=self.request.user)

    def perform_update(self, serializer):
        serializer.save(updated_by=self.request.user)

    def destroy(self, request, *args, **kwargs):
        definition = self.get_object()
        instance_count = definition.instances.count()
        confirmed = request.query_params.get('confirm') == 'true'
        if instance_count > 0 and not confirmed:
            return Response(
                {
                    'requires_confirmation': True,
                    'instance_count': instance_count,
                    'detail': f'This recurring task has {instance_count} scheduled occurrence(s). '
                              'Pass ?confirm=true to delete it and all of them.',
                },
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)

class HouseholdTaskInstanceViewSet(viewsets.ModelViewSet):
    queryset = HouseholdTaskInstance.objects.all()
    serializer_class = HouseholdTaskInstanceSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset().select_related('cooking_entry')
        start = parse_date(self.request.query_params.get('start') or '')
        end = parse_date(self.request.query_params.get('end') or '')
        if start and end:
            generate_instances_for_range(start, end)
            queryset = queryset.filter(scheduled_date__gte=start, scheduled_date__lte=end)
        return queryset

    def perform_create(self, serializer):
        # One-off tasks (no definition): occurrence_date has no real
        # recurrence to anchor to, so it's just set equal to scheduled_date.
        scheduled_date = serializer.validated_data.get('scheduled_date')
        serializer.save(occurrence_date=scheduled_date, created_by=self.request.user)

    @action(detail=True, methods=['post'])
    def reassign(self, request, pk=None):
        instance = self.get_object()
        instance.assigned_to_id = request.data.get('assigned_to')
        instance.save()
        HouseholdTaskEvent.objects.create(task_instance=instance, event_type='reassigned', actor=request.user)
        return Response(HouseholdTaskInstanceSerializer(instance).data)

    @action(detail=True, methods=['post'])
    def snooze(self, request, pk=None):
        """Freezes this occurrence in place -- status=snoozed, it stays on
        its original day as a greyed-out marker -- and creates a separate,
        fully-open copy in next week's backlog carrying the same title/
        icon/assignee. The copy is detached from any recurring definition
        (definition=None) so it can never collide with that definition's
        own next natural occurrence; a 'snoozed' event on the copy lets the
        frontend show it was carried over without treating it as resolved."""
        instance = self.get_object()
        instance.status = 'snoozed'
        instance.save()
        HouseholdTaskEvent.objects.create(task_instance=instance, event_type='snoozed', actor=request.user)

        title = instance.definition.title if instance.definition else instance.standalone_title
        icon = instance.definition.icon if instance.definition else instance.standalone_icon
        next_date = _next_week_monday(instance.scheduled_date)
        copy = HouseholdTaskInstance.objects.create(
            standalone_title=title,
            standalone_icon=icon,
            system_action=instance.system_action,
            occurrence_date=next_date,
            scheduled_date=next_date,
            is_in_backlog=True,
            assigned_to=instance.assigned_to,
            created_at=monday_of_week_as_datetime(next_date),
            origin_instance=instance,
        )
        HouseholdTaskEvent.objects.create(task_instance=copy, event_type='snoozed', actor=request.user)
        follow_snooze(instance, copy)

        return Response(HouseholdTaskInstanceSerializer(instance).data)

    @action(detail=True, methods=['post'])
    def skip(self, request, pk=None):
        """Skip just this occurrence (status only -- does not move it).
        For alternating tasks, the next occurrence stays with the same
        person instead of rotating (see _resolve_assignee) -- this covers
        that at generation time, but if the next occurrence was *already*
        generated before this skip happened (e.g. weekly planning mode
        generates several weeks in one go), it would have been resolved
        under the old rotation. Correct it retroactively here too."""
        instance = self.get_object()
        instance.status = 'skipped'
        instance.save()
        HouseholdTaskEvent.objects.create(task_instance=instance, event_type='skipped', actor=request.user)

        definition = instance.definition
        if definition and definition.assignment_mode == 'alternating':
            next_instance = definition.instances.filter(
                occurrence_date__gt=instance.occurrence_date, status='pending',
            ).order_by('occurrence_date', 'id').first()
            if next_instance and next_instance.assigned_to_id != instance.assigned_to_id:
                next_instance.assigned_to = instance.assigned_to
                next_instance.save()

        return Response(HouseholdTaskInstanceSerializer(instance).data)

    @action(detail=True, methods=['post'])
    def postpone(self, request, pk=None):
        """Drag-and-drop to a specific day (is_in_backlog defaults to False),
        or drag back into the backlog lane by passing is_in_backlog=true
        with no scheduled_date change. Only scheduled_date/is_in_backlog
        change -- occurrence_date stays put so the original slot doesn't
        get regenerated as a duplicate."""
        instance = self.get_object()
        entry = get_cooking_entry(instance)
        if entry is not None and not request.data.get('is_in_backlog', False):
            new_date = parse_date(str(request.data.get('scheduled_date') or '')) or instance.scheduled_date
            if leftovers_out_of_order(entry, new_date, entry.meal_category):
                return Response({'leftovers': 'Leftovers of this dish would come before it.'},
                                status=status.HTTP_400_BAD_REQUEST)
        instance.scheduled_date = request.data.get('scheduled_date', instance.scheduled_date)
        instance.is_in_backlog = bool(request.data.get('is_in_backlog', False))
        instance.save()
        HouseholdTaskEvent.objects.create(task_instance=instance, event_type='postponed', actor=request.user)
        sync_entry_date(instance)
        return Response(HouseholdTaskInstanceSerializer(instance).data)

    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        instance = self.get_object()
        instance.status = 'done'
        instance.completed_at = timezone.now()
        instance.save()
        HouseholdTaskEvent.objects.create(task_instance=instance, event_type='completed', actor=request.user)
        log_cooked(instance, request.user)
        return Response(HouseholdTaskInstanceSerializer(instance).data)

    @action(detail=True, methods=['post'])
    def reopen(self, request, pk=None):
        """Undo done/skipped/snoozed -- back to a plain open item. Undoing a
        snooze also removes the copy it created in next week's backlog, as
        long as that copy hasn't been touched since (still pending and
        still sitting in the backlog) -- otherwise it'd be left behind
        forever, which is exactly the bug this fixes."""
        instance = self.get_object()
        undo_cooked(instance)
        if instance.status == 'snoozed':
            restore_after_unsnooze(instance)
            instance.snoozed_copies.filter(status='pending', is_in_backlog=True).delete()
        instance.status = 'pending'
        instance.completed_at = None
        if instance.is_in_backlog:
            instance.is_in_backlog = False
            instance.scheduled_date = instance.occurrence_date
        instance.save()
        HouseholdTaskEvent.objects.create(task_instance=instance, event_type='reopened', actor=request.user)
        return Response(HouseholdTaskInstanceSerializer(instance).data)
