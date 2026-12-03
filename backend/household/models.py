from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models.functions import Lower
from django.contrib.auth.models import User
from django.utils import timezone

from .mixins import AuditableMixin

# Task/category icons: either a curated key ("cleaning", "produce") or any
# Phosphor icon name ("Vacuum") picked in the UI; the frontend renders unknown
# names with a fallback icon, so only the shape is checked here.
icon_name_validator = RegexValidator(
    r'^[A-Za-z][A-Za-z0-9]*$', 'Icon must be a curated key or a Phosphor icon name.',
)

class HouseholdMember(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    role = models.CharField(max_length=50, choices=[
        ('admin', 'Admin'),
        ('member', 'Member'),
    ], default='member')
    color_hex = models.CharField(
        max_length=7, default='#5b7a5e',
        help_text="Used to color this member's cards in the weekly household plan view.",
    )
    avatar = models.ImageField(upload_to='avatars/', null=True, blank=True)
    # Language of emails/push notifications -- independent of the UI language
    # (which lives in the browser); German by default.
    notification_language = models.CharField(
        max_length=2, choices=[('de', 'Deutsch'), ('en', 'English')], default='de',
    )
    joined_date = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username} ({self.role})"

class HouseholdSettings(AuditableMixin):
    """Singleton (always pk=1) -- household-wide settings like its display
    name and timezone, editable from Settings by any member. The timezone
    is activated per-request by household.middleware.HouseholdTimezoneMiddleware
    rather than being a static Django setting, since the household -- not
    the server -- is what a "today"/"overdue" comparison should follow."""
    household_name = models.CharField(max_length=100, default='Our Household')
    timezone = models.CharField(max_length=50, default='Europe/Berlin')

    def __str__(self):
        return self.household_name

class UnitOfMeasure(AuditableMixin):
    """A plain label (g, EL, Stk, ...) -- deliberately no conversion between
    units, see PLANNING.md 2b. Seeded by migration 0018, editable in config."""
    # German is the primary (required) language; English is an optional
    # translation and the UI falls back to German when it's blank.
    name_de = models.CharField(max_length=50, unique=True)
    name_en = models.CharField(max_length=50, blank=True)
    abbreviation_de = models.CharField(max_length=20, blank=True)
    abbreviation_en = models.CharField(max_length=20, blank=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'name_de']

    def __str__(self):
        return self.abbreviation_de or self.name_de


class IngredientCategory(AuditableMixin):
    """Thematic clustering for the shopping list (Gemüse, Obst, Tiefkühl,
    ...) -- sort_order mirrors how a typical supermarket is laid out, so the
    shopping list can walk the store in one pass instead of back and forth.
    See services/ingredient_categorization.py for how items land in one."""
    name_de = models.CharField(max_length=50)
    name_en = models.CharField(max_length=50, blank=True)
    sort_order = models.PositiveIntegerField(default=0)
    icon = models.CharField(max_length=50, validators=[icon_name_validator], default='other')
    color_hex = models.CharField(max_length=7, default='#9e9e9e')

    class Meta:
        ordering = ['sort_order', 'name_de']
        verbose_name_plural = 'ingredient categories'
        constraints = [
            models.UniqueConstraint(Lower('name_de'), name='unique_ingredient_category_name_ci'),
        ]

    def __str__(self):
        return self.name_de


class Ingredient(AuditableMixin):
    """Shared ingredient catalogue. Created on the fly when a recipe (or
    shopping list item) names an ingredient that doesn't exist yet -- matched
    case-insensitively so "Zwiebel" and "zwiebel" don't become two rows."""
    name = models.CharField(max_length=100)
    # For staples like water or salt that shouldn't clutter a generated
    # shopping list. Consumed by the Cooking Plan's send-to-shopping-list step.
    default_excluded_from_shopping_list = models.BooleanField(default=False)
    # Auto-assigned on creation (dictionary, then an LLM fallback for
    # anything unrecognized) -- always correctable by hand afterward.
    category = models.ForeignKey(
        IngredientCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='ingredients',
    )
    # Pre-selected when the ingredient is entered into a recipe or shopping
    # list without a unit (always overridable) -- units belong here, not in
    # the name ("Knoblauch" + Zehe, not "Zehe(n) Knoblauch").
    preferred_unit = models.ForeignKey(
        UnitOfMeasure, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    # Every shopping list item gets a catalogue entry too (so its category/
    # unit are remembered), which mixes household goods and errands ("WC-Stein",
    # "Fotos drucken") into the ingredients. `kind` tells them apart: recipe
    # suggestions and the config's ingredient list show only ingredients.
    # Set automatically (services/ingredient_enrichment.py), correctable.
    KIND_INGREDIENT = 'ingredient'
    KIND_ARTICLE = 'article'
    KIND_CHOICES = [(KIND_INGREDIENT, 'Ingredient'), (KIND_ARTICLE, 'Shopping article')]
    kind = models.CharField(max_length=12, choices=KIND_CHOICES, default=KIND_INGREDIENT)

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(Lower('name'), name='unique_ingredient_name_ci'),
        ]

    def __str__(self):
        return self.name


class IngredientAlias(models.Model):
    """An alternative spelling that resolves to an ingredient -- created
    from the old names when duplicates are merged, so a later import writing
    "Zwiebel(n)" lands on "Zwiebel" instead of re-creating the duplicate
    (see get_or_create_ingredient), and so the recipe view can highlight
    those spellings in the instructions too. A name is either an ingredient
    or an alias, never both."""
    ingredient = models.ForeignKey(Ingredient, on_delete=models.CASCADE, related_name='aliases')
    name = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'ingredient aliases'
        constraints = [
            models.UniqueConstraint(Lower('name'), name='unique_ingredient_alias_name_ci'),
        ]

    def __str__(self):
        return f"{self.name} -> {self.ingredient.name}"


class DismissedDuplicateSuggestion(models.Model):
    """A duplicate-ingredient suggestion the user rejected ("these really
    are different"), keyed by the sorted member ids -- so the AI check
    doesn't keep proposing the same group. A group with a different set of
    members is a new suggestion and shows up again."""
    member_ids = models.CharField(max_length=500, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @staticmethod
    def key_for(ids):
        return ','.join(str(i) for i in sorted(set(ids)))

    def __str__(self):
        return self.member_ids


class Label(AuditableMixin):
    name_de = models.CharField(max_length=50)
    name_en = models.CharField(max_length=50, blank=True)
    color_hex = models.CharField(max_length=7, default='#5b7a5e')

    class Meta:
        ordering = ['name_de']
        constraints = [
            models.UniqueConstraint(Lower('name_de'), name='unique_label_name_ci'),
        ]

    def __str__(self):
        return self.name_de


class MealTimeCategory(AuditableMixin):
    """Breakfast / lunch / dinner / dessert... A recipe can belong to several.
    The Cooking Plan will rank recipes independently per category."""
    name_de = models.CharField(max_length=50)
    name_en = models.CharField(max_length=50, blank=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'name_de']
        verbose_name_plural = 'meal time categories'
        constraints = [
            models.UniqueConstraint(Lower('name_de'), name='unique_meal_category_name_ci'),
        ]

    def __str__(self):
        return self.name_de


class Recipe(models.Model):
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    instructions = models.TextField(blank=True)
    prep_time = models.IntegerField(help_text="Preparation time in minutes", null=True, blank=True)
    cook_time = models.IntegerField(help_text="Cooking time in minutes", null=True, blank=True)
    servings = models.PositiveIntegerField(default=1)
    SOURCE_TYPE_CHOICES = [
        ('manual', 'Manual'), ('website', 'Website'), ('photo', 'Photo'), ('text', 'Pasted text'),
        ('social', 'Social media'),
    ]
    # Free text (a link, or "Rezept von Mama") -- source_type is a separate,
    # user-set flag for how it was added, not derived from the text itself.
    source = models.CharField(max_length=500, blank=True)
    source_type = models.CharField(max_length=20, choices=SOURCE_TYPE_CHOICES, default='manual')
    notes = models.TextField(blank=True)
    categories = models.ManyToManyField(MealTimeCategory, blank=True, related_name='recipes')
    labels = models.ManyToManyField(Label, blank=True, related_name='recipes')
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.title


class RecipeIngredient(models.Model):
    recipe = models.ForeignKey(Recipe, on_delete=models.CASCADE, related_name='ingredients')
    ingredient = models.ForeignKey(Ingredient, on_delete=models.PROTECT, related_name='recipe_lines')
    # Blank for "to taste" / "a pinch" style lines with no amount.
    quantity = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    unit = models.ForeignKey(UnitOfMeasure, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    note = models.CharField(max_length=200, blank=True, help_text='e.g. "finely chopped"')
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'id']

    def __str__(self):
        return f"{self.quantity or ''} {self.unit or ''} {self.ingredient}".strip()


class RecipeRating(models.Model):
    recipe = models.ForeignKey(Recipe, on_delete=models.CASCADE, related_name='ratings')
    rated_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+')
    score = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['recipe', 'rated_by'], name='one_rating_per_user_per_recipe'),
        ]

    def __str__(self):
        return f"{self.recipe.title}: {self.score}/5 by {self.rated_by.username}"


class MealEvent(models.Model):
    """One time a recipe was actually cooked. The Cooking Plan will derive
    "not cooked in a while" and its ranking from these rows, and a plan entry
    will later be marked fulfilled by one."""
    recipe = models.ForeignKey(Recipe, on_delete=models.CASCADE, related_name='meal_events')
    date_cooked = models.DateField(default=timezone.localdate)
    servings_made = models.PositiveIntegerField(default=1)
    logged_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date_cooked', '-id']

    def __str__(self):
        return f"{self.recipe.title} on {self.date_cooked}"


class CookingPlanConfig(AuditableMixin):
    """Singleton (always pk=1, use CookingPlanConfig.load()) -- tuning knobs for
    the recipe suggestions in the Cooking Plan, plus which meal types the
    weekly plan grid shows. See household.services.cooking_suggestions."""
    top_rating_percentile = models.PositiveSmallIntegerField(
        default=30, validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text='The best-rated N% of recipes form the "best rated" suggestions.',
    )
    uncooked_threshold_days = models.PositiveIntegerField(
        default=21, help_text='Recipes not cooked for at least this many days count as "not cooked in a while".',
    )
    rating_weight = models.FloatField(default=0.7, validators=[MinValueValidator(0)])
    neglect_weight = models.FloatField(default=0.3, validators=[MinValueValidator(0)])
    craving_count = models.PositiveSmallIntegerField(default=5, help_text='How many "craving" suggestions to show.')
    long_ago_count = models.PositiveSmallIntegerField(default=10, help_text='How many "not cooked in a while" suggestions to show.')
    random_count = models.PositiveSmallIntegerField(default=3, help_text='How many random suggestions to show before the rest.')
    planned_meal_categories = models.ManyToManyField(
        MealTimeCategory, blank=True, related_name='+',
        help_text='The meals shown as rows in the weekly plan (e.g. lunch and dinner).',
    )

    @classmethod
    def load(cls):
        config, created = cls.objects.get_or_create(pk=1)
        if created:
            config.planned_meal_categories.set(
                MealTimeCategory.objects.filter(name_de__in=['Mittagessen', 'Abendessen']),
            )
        return config

    def __str__(self):
        return 'Cooking plan settings'


class CookingPlanEntry(models.Model):
    """One planned meal on a day. A 'cook' entry is a dish that actually gets
    cooked -- it owns exactly one HouseholdTaskInstance (created when the
    week's plan is finalized) so it shows up in the household plan, can be
    assigned there, and ticking it off logs the MealEvent. A 'leftovers' entry
    ("Reste von ...") re-uses an earlier cook entry's dish on another
    day/meal: no task, no extra shopping."""
    KIND_CHOICES = [
        ('cook', 'Cook'),
        ('leftovers', 'Leftovers'),
        ('free', 'Free dish (no recipe)'),
    ]

    date = models.DateField()
    meal_category = models.ForeignKey(MealTimeCategory, on_delete=models.PROTECT, related_name='plan_entries')
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default='cook')
    # Null only for a 'free' dish (a ready meal, takeaway...) -- it has just a title.
    recipe = models.ForeignKey(Recipe, on_delete=models.CASCADE, null=True, blank=True, related_name='plan_entries')
    title = models.CharField(max_length=200, blank=True, help_text='Only for free dishes without a recipe.')
    # Only for leftovers. Deleting the dish deletes the leftovers of it.
    source_entry = models.ForeignKey(
        'self', on_delete=models.CASCADE, null=True, blank=True, related_name='leftover_entries',
    )
    servings = models.PositiveIntegerField(default=2)
    notes = models.CharField(max_length=200, blank=True)
    # Set when this dish's ingredients (or its free-dish name) were sent to a
    # shopping list -- lets the shopping-preview dialog show "already on the
    # list" instead of silently offering to add it again every time the plan
    # is finalized. Not cleared on re-add; only ever moves forward.
    shopping_added_at = models.DateTimeField(null=True, blank=True)
    # CASCADE on purpose: deleting the cook task from the household plan takes
    # the dish out of the meal plan too ("one entry = one task").
    task_instance = models.OneToOneField(
        'HouseholdTaskInstance', on_delete=models.CASCADE, null=True, blank=True, related_name='cooking_entry',
    )
    # Set when the task is ticked off; lets "undo" remove exactly that event.
    meal_event = models.ForeignKey(MealEvent, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['date', 'meal_category__sort_order', 'id']
        verbose_name_plural = 'cooking plan entries'

    @property
    def display_title(self):
        return self.recipe.title if self.recipe_id else self.title

    def __str__(self):
        return f"{self.date} {self.meal_category}: {self.display_title}"


class ShoppingList(AuditableMixin):
    name = models.CharField(max_length=100)
    # The list the Cooking Plan writes into by default. At most one is the
    # favorite -- enforced in save() rather than a DB constraint so flipping
    # the flag on a new list atomically un-flags the old one.
    is_favorite_for_cooking_plan = models.BooleanField(default=False)
    # Empty means "visible to every member" -- with 2 users, restricting is
    # the exception (e.g. a private gift-ideas list), not the default.
    visible_to = models.ManyToManyField(User, blank=True, related_name='visible_shopping_lists')

    class Meta:
        ordering = ['-is_favorite_for_cooking_plan', 'name']

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.is_favorite_for_cooking_plan:
            ShoppingList.objects.exclude(pk=self.pk).filter(
                is_favorite_for_cooking_plan=True,
            ).update(is_favorite_for_cooking_plan=False)

    def __str__(self):
        return self.name


class ShoppingListItem(models.Model):
    SOURCE_CHOICES = [
        ('manual', 'Manual'),
        ('cooking_plan', 'Cooking plan'),
    ]

    shopping_list = models.ForeignKey(ShoppingList, on_delete=models.CASCADE, related_name='items')
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    quantity = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    unit = models.ForeignKey(UnitOfMeasure, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    ingredient = models.ForeignKey(Ingredient, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    # Auto-assigned on creation -- copied from the linked ingredient's own
    # category when there is one, else categorized directly from the typed
    # title (covers non-food items like "Batterien" that never get an
    # Ingredient row of their own). See services/ingredient_categorization.py.
    category = models.ForeignKey(IngredientCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default='manual')
    is_completed = models.BooleanField(default=False)
    # Set by the app when it adds an item (offline-capable shopping list): a
    # create replayed after a dropped connection carries the same id, so the
    # server returns the existing item instead of adding a duplicate.
    client_uuid = models.UUIDField(null=True, blank=True, unique=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['is_completed', '-created_at']

    def __str__(self):
        return self.title

class PurchaseRecord(models.Model):
    """One purchase, logged when a shopping list item is ticked off. A
    snapshot (title/quantity/list name are copied) so the history survives the
    item being deleted or the completed items being cleared; `item` only
    exists to undo the record if the tick is taken back."""
    title = models.CharField(max_length=200)
    quantity = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    unit = models.ForeignKey(UnitOfMeasure, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    ingredient = models.ForeignKey(Ingredient, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    # The list is what history is browsed by; list_name is a snapshot for
    # display if the list is later renamed or deleted (shopping_list -> NULL).
    shopping_list = models.ForeignKey(ShoppingList, on_delete=models.SET_NULL, null=True, blank=True, related_name='purchase_records')
    list_name = models.CharField(max_length=100, blank=True)
    purchased_on = models.DateField(default=timezone.localdate)
    # Precise timestamp, separate from purchased_on (a date the user can pick
    # when logging a cooked-without-shopping-list meal) -- used by
    # send_notifications' "shopping was just done" digest to find purchases
    # from the last 15 minutes.
    created_at = models.DateTimeField(auto_now_add=True)
    purchased_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    item = models.ForeignKey(ShoppingListItem, on_delete=models.SET_NULL, null=True, blank=True, related_name='purchase_records')

    class Meta:
        ordering = ['-purchased_on', '-id']

    def __str__(self):
        return f"{self.title} on {self.purchased_on}"


class HouseholdTaskDefinition(AuditableMixin):
    """A recurring task template. Expanded into HouseholdTaskInstance rows by
    household.services.task_generation, using recurrence_rule as an RFC 5545
    RRULE string (see dateutil.rrule.rrulestr) rather than bespoke interval
    fields -- this is what makes "first Monday of the month" free to support.
    """
    SYSTEM_ACTION_CHOICES = [
        ('none', 'None'),
        ('weekly_household_planning', 'Weekly household planning'),
        ('weekly_meal_planning', 'Weekly meal planning'),
        ('cook_meal', 'Cook a planned meal'),
    ]

    ASSIGNMENT_MODE_CHOICES = [
        ('fixed', 'Fixed member'),
        ('alternating', 'Alternate between members'),
        ('none', 'Decide during planning'),
    ]

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    icon = models.CharField(max_length=50, validators=[icon_name_validator], default='other')
    starts_on = models.DateField(help_text="Anchor date the recurrence rule is expanded from.")
    recurrence_rule = models.CharField(
        max_length=500,
        help_text="RFC 5545 RRULE string, e.g. FREQ=WEEKLY;BYDAY=MO or FREQ=MONTHLY;BYDAY=1MO",
    )
    has_preferred_day = models.BooleanField(
        default=True,
        help_text="If false, occurrences land in the backlog (no day) until dragged onto one during planning.",
    )
    assignment_mode = models.CharField(max_length=15, choices=ASSIGNMENT_MODE_CHOICES, default='none')
    default_assignee = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='default_assigned_task_definitions',
        help_text="Only used when assignment_mode is 'fixed'.",
    )
    system_action = models.CharField(max_length=30, choices=SYSTEM_ACTION_CHOICES, default='none')
    reminder_time = models.TimeField(
        null=True, blank=True,
        help_text="Time of day this recurs at -- currently only surfaced for the weekly planning reminder; not yet wired to notifications.",
    )

    class Meta:
        ordering = ['title']

    def __str__(self):
        return self.title


class HouseholdTaskInstance(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('done', 'Done'),
        ('skipped', 'Skipped'),
        ('snoozed', 'Snoozed'),
    ]

    # Nullable so a one-off task (created via the "+" button, not from any
    # recurring definition) can be a plain HouseholdTaskInstance too --
    # standalone_title/standalone_icon carry its identity in that case.
    definition = models.ForeignKey(
        HouseholdTaskDefinition, on_delete=models.CASCADE, null=True, blank=True, related_name='instances',
    )
    standalone_title = models.CharField(max_length=200, blank=True)
    standalone_icon = models.CharField(max_length=50, validators=[icon_name_validator], blank=True)
    # Copied from definition.system_action at creation time (by generation
    # or by the snooze copy below) rather than looked up live through
    # definition -- a snooze copy has definition=None, so without its own
    # copy of this the frontend couldn't tell a snoozed "weekly planning"
    # task apart from a plain standalone one, and would show its raw stored
    # (English) title instead of translating it.
    system_action = models.CharField(
        max_length=30, choices=HouseholdTaskDefinition.SYSTEM_ACTION_CHOICES, default='none',
    )
    # Set only on a snooze copy, pointing back at the instance it was
    # snoozed from -- lets reopen() clean up the copy if the original
    # snooze gets undone, instead of leaving an orphaned copy behind.
    origin_instance = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True, related_name='snoozed_copies',
    )

    # occurrence_date is the date the recurrence rule actually computed for
    # this occurrence, and never changes -- it's what get_or_create() in
    # task_generation keys on, so that dragging an instance to a different
    # scheduled_date (postpone) doesn't leave its "natural" slot looking
    # unfulfilled and get a fresh duplicate generated into it later.
    # scheduled_date is the mutable, displayed date and is what postpone/
    # snooze actually change.
    occurrence_date = models.DateField()
    scheduled_date = models.DateField()
    is_in_backlog = models.BooleanField(
        default=False,
        help_text="Shown in the backlog lane (no day yet) instead of under scheduled_date's weekday.",
    )

    assigned_to = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='task_instances')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='pending')
    completed_at = models.DateTimeField(null=True, blank=True)
    # Only set for standalone (one-off) tasks, via perform_create -- instances
    # generated from a recurring definition are created by the recurrence
    # engine itself (task_generation.generate_instances_for_range), not a
    # specific user action, so this is left blank for those.
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_task_instances',
    )
    # Not auto_now_add: for auto-generated instances (recurring occurrences,
    # snooze copies), task_generation/views explicitly set this to the
    # Monday of the instance's own week rather than the real moment the row
    # was inserted -- "created" should reflect which week's batch a task
    # belongs to, not when someone happened to load the calendar. Manually
    # created (standalone, via the "+" button) instances just get the
    # real current moment, which is what the default gives them.
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['scheduled_date']
        unique_together = ('definition', 'occurrence_date')

    def __str__(self):
        title = self.definition.title if self.definition else self.standalone_title
        return f"{title} - {self.scheduled_date}"


class Voucher(AuditableMixin):
    """A gift/store voucher -- monetary (total_value set, redeemed down to 0
    over time via VoucherRedemption) or non-monetary (total_value left blank,
    e.g. a dinner invitation -- just used once and archived). Independent of
    every other domain, see PLANNING.md 2e."""
    title = models.CharField(max_length=200)
    received_from = models.CharField(max_length=200, blank=True)
    location = models.CharField(max_length=200, blank=True)
    currency = models.CharField(max_length=3, default='EUR')
    total_value = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    # Kept in sync by VoucherViewSet.redeem() as redemptions are logged, so
    # the UI can show a current balance without replaying the redemption log.
    remaining_balance = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    valid_until = models.DateField(null=True, blank=True)
    # Set automatically once remaining_balance hits 0 (or immediately, for a
    # non-monetary voucher's single redemption) -- see VoucherViewSet.redeem().
    is_archived = models.BooleanField(default=False)

    class Meta:
        ordering = ['valid_until']

    def __str__(self):
        return self.title


class VoucherRedemption(models.Model):
    voucher = models.ForeignKey(Voucher, on_delete=models.CASCADE, related_name='redemptions')
    redeemed_on = models.DateField(default=timezone.localdate)
    # Both blank for a non-monetary voucher's single "mark used" entry --
    # there's no balance to log a before/after snapshot of.
    amount_used = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    remaining_after = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    logged_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ['-redeemed_on', '-id']

    def __str__(self):
        return f"{self.voucher.title} - {self.redeemed_on}"


class PackingList(models.Model):
    """A packing list for a trip -- one flat checklist shared by all its
    participants (not split per person). Independent of every other domain,
    see PLANNING.md 2d. Name, dates and at least one participant are required
    up front (see PackingListViewSet.perform_create)."""
    name = models.CharField(max_length=200)
    start_date = models.DateField()
    end_date = models.DateField()
    # Which buckets have already been added, so a bucket can't be added twice
    # to the same list -- the items it copied in are independent afterward
    # (see PackingBucket's docstring), this is just a one-time-add guard.
    added_buckets = models.ManyToManyField('PackingBucket', blank=True, related_name='+')
    # Manual archive, same convention as Voucher -- independent of the
    # upcoming/past date split, toggled via PackingListViewSet.toggle_archived.
    is_archived = models.BooleanField(default=False)

    class Meta:
        ordering = ['-start_date']

    def __str__(self):
        return self.name


class PackingListParticipant(models.Model):
    packing_list = models.ForeignKey(PackingList, on_delete=models.CASCADE, related_name='participants')
    user = models.ForeignKey(User, on_delete=models.CASCADE)

    class Meta:
        unique_together = ('packing_list', 'user')

    def __str__(self):
        return f"{self.user.username} @ {self.packing_list.name}"


class PackingListItem(models.Model):
    """One row per person who needs their own copy of an item -- "Schlafanzug"
    for Tim and "Schlafanzug" for Eva are two separate rows (same text,
    different assigned_to), each individually packable and with its own
    quantity, rather than one row naming two people. A shared item nobody
    specific needs their own copy of (e.g. a single shared luggage scale)
    is one row with assigned_to left blank. Adding the same text for several
    people at once (the "individual item" checkboxes in the UI) fans out
    into one PackingListItemViewSet.create() call per person rather than
    one call naming several -- see that view for the fan-out and the
    per-(text, assigned_to) duplicate check this implies."""
    packing_list = models.ForeignKey(PackingList, on_delete=models.CASCADE, related_name='items')
    text = models.CharField(max_length=200)
    # Optional headcount, e.g. "5" for "5x Unterhemden" -- the unit/noun is
    # just part of the free-text name, there's no separate unit field.
    quantity = models.PositiveIntegerField(null=True, blank=True)
    is_packed = models.BooleanField(default=False)
    # Blank means "for the whole trip" (shared, nobody specific) -- not
    # restricted to this list's own PackingListParticipants, since an item
    # can be assigned to any household member, including one not (yet) on
    # the trip. See PackingListItemViewSet's non-participant confirmation flow.
    assigned_to = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='packing_list_item_assignments',
    )

    class Meta:
        ordering = ['id']

    def __str__(self):
        return self.text


class PackingBucket(AuditableMixin):
    """A reusable, household-shared template (e.g. "Sommerurlaub") -- its
    items get copied as a batch onto a PackingList via
    PackingListViewSet.add_bucket(). A one-time snapshot, not a live link:
    editing the bucket afterward never touches lists it was already added to."""
    name = models.CharField(max_length=200)
    color_hex = models.CharField(max_length=7, default='#5b7a5e')

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class PackingBucketItem(models.Model):
    bucket = models.ForeignKey(PackingBucket, on_delete=models.CASCADE, related_name='items')
    text = models.CharField(max_length=200)
    # Same meaning as PackingListItem.quantity/assigned_to -- copied onto the
    # PackingListItem a bucket item becomes when the bucket is added to a
    # list (see PackingListViewSet.add_bucket). No participant concept here
    # at all (a bucket has no trip context), so assigning a bucket item is
    # always free, unchecked -- the non-participant confirm only ever
    # triggers once the bucket is added to an actual list.
    quantity = models.PositiveIntegerField(null=True, blank=True)
    assigned_to = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='packing_bucket_item_assignments',
    )

    class Meta:
        ordering = ['id']

    def __str__(self):
        return self.text


class NotificationPreference(models.Model):
    """Per-user, per-type opt-in for each delivery channel. Rows are created
    on demand (get_or_create) the first time a type is looked up for a user,
    defaulting both channels to on, rather than seeding them eagerly -- see
    household.services.notifications."""
    NOTIFICATION_TYPE_CHOICES = [
        ('task_due_today', 'Task due today'),
        ('task_overdue', 'Task overdue'),
        ('household_planning_due', 'Weekly household planning due'),
        ('meal_planning_due', 'Weekly meal planning due'),
        ('cooking_today', 'Cooking today'),
        ('voucher_expiring_soon', 'Voucher expiring soon'),
        ('packing_trip_tomorrow', 'Packing trip starting tomorrow'),
        ('shopping_purchased', 'Shopping purchased'),
        ('shopping_items_added', 'New shopping list items'),
        ('calendar_sync_failed', 'Google Calendar sync failing'),
        ('job_failing', 'Background job failing or not running'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notification_preferences')
    notification_type = models.CharField(max_length=30, choices=NOTIFICATION_TYPE_CHOICES)
    email_enabled = models.BooleanField(default=True)
    push_enabled = models.BooleanField(default=True)

    class Meta:
        unique_together = ('user', 'notification_type')
        ordering = ['notification_type']

    def __str__(self):
        return f"{self.user.username} - {self.notification_type}"


class PushSubscription(models.Model):
    """One row per browser/device that has granted push permission and
    registered via the Web Push API (see frontend public/sw.js). endpoint is
    unique per browser install, so re-subscribing the same device just
    updates its keys instead of creating a duplicate."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='push_subscriptions')
    device_label = models.CharField(max_length=100, blank=True)
    endpoint = models.URLField(max_length=500, unique=True)
    p256dh_key = models.CharField(max_length=200)
    auth_key = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.user.username} - {self.device_label or self.endpoint[:40]}"


class NotificationLog(models.Model):
    """Records that a specific notification has already gone out, so the
    periodic cron command (send_notifications) never double-sends across
    runs. Task-based types (task_due_today, ...) dedup on task_instance;
    types with no task instance (voucher_expiring_soon, packing_trip_tomorrow)
    dedup on reference_key instead (e.g. "voucher:12") -- exactly one of the
    two is set per row, enforced by the two conditional unique constraints
    below rather than a single column that would need to double as both."""
    CHANNEL_CHOICES = [('email', 'Email'), ('push', 'Push')]

    task_instance = models.ForeignKey(
        'HouseholdTaskInstance', on_delete=models.CASCADE, related_name='notification_logs', null=True, blank=True,
    )
    reference_key = models.CharField(max_length=100, blank=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notification_logs')
    notification_type = models.CharField(max_length=30, choices=NotificationPreference.NOTIFICATION_TYPE_CHOICES)
    channel = models.CharField(max_length=10, choices=CHANNEL_CHOICES)
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['task_instance', 'user', 'notification_type', 'channel'],
                condition=models.Q(task_instance__isnull=False),
                name='unique_task_notification',
            ),
            models.UniqueConstraint(
                fields=['reference_key', 'user', 'notification_type', 'channel'],
                condition=~models.Q(reference_key=''),
                name='unique_reference_notification',
            ),
        ]

    def __str__(self):
        target = f'instance {self.task_instance_id}' if self.task_instance_id else self.reference_key
        return f"{self.notification_type}/{self.channel} -> {self.user.username} for {target}"


class HouseholdTaskEvent(models.Model):
    EVENT_TYPE_CHOICES = [
        ('created', 'Created'),
        ('reassigned', 'Reassigned'),
        ('snoozed', 'Snoozed to backlog'),
        ('skipped', 'Skipped this occurrence'),
        ('postponed', 'Postponed'),
        ('completed', 'Completed'),
        ('reopened', 'Reopened (undo)'),
    ]

    task_instance = models.ForeignKey(HouseholdTaskInstance, on_delete=models.CASCADE, related_name='events')
    event_type = models.CharField(max_length=15, choices=EVENT_TYPE_CHOICES)
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        return f"{self.task_instance} - {self.event_type}"


class GoogleCalendarLink(AuditableMixin):
    """Singleton (pk=1, use .load()) -- one Google Calendar connected on
    behalf of the whole household, not per-member (config here has no
    per-user ownership, same as everywhere else -- see PLANNING.md 2a/6C).
    Read-only, one-way: never written back to Google. The access token is
    re-derived from refresh_token on each sync run rather than cached,
    since sync only runs every 15 minutes -- one extra refresh call per run
    is cheap and avoids tracking a separate expiry."""
    calendar_id = models.CharField(max_length=255, default='primary')
    refresh_token = models.CharField(max_length=512, blank=True)
    sync_enabled = models.BooleanField(default=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    # Failure tracking (see services/google_calendar.sync) -- all reset on
    # the next successful run. failing_since marks the start of the current
    # outage and doubles as the dedup key for the one-time
    # calendar_sync_failed notification, so each new outage notifies again.
    consecutive_failures = models.PositiveIntegerField(default=0)
    failing_since = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=50, blank=True)

    @classmethod
    def load(cls):
        link, _ = cls.objects.get_or_create(pk=1)
        return link

    @property
    def is_connected(self):
        return bool(self.refresh_token)

    @property
    def needs_reconnect(self):
        """Google rejected the refresh token -- retrying won't help, only
        going through the consent screen again will."""
        return self.last_error == 'invalid_grant'

    def clear_failure_state(self):
        self.consecutive_failures = 0
        self.failing_since = None
        self.last_error = ''

    def __str__(self):
        return 'Google Calendar link'


class JobRun(models.Model):
    """Health record of one cron-driven management command (send_notifications,
    sync_google_calendar, backup_db -- see services/jobs.py), one row per job,
    written by the job itself on every run. Lets Settings show when each job
    last succeeded, and send_notifications warn the household when one keeps
    failing or has stopped running altogether -- the calendar sync once failed
    silently for six weeks."""
    name = models.CharField(max_length=40, unique=True)
    last_started_at = models.DateTimeField(null=True, blank=True)
    last_succeeded_at = models.DateTimeField(null=True, blank=True)
    # Start of the current run of failures (None while healthy) -- also the
    # dedup key for the one-time "job failing" notification per outage.
    failing_since = models.DateTimeField(null=True, blank=True)
    consecutive_failures = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return self.name


class CalendarEvent(models.Model):
    """Read-only mirror of the linked Google Calendar's events within a
    rolling sync window (see services/google_calendar.py) -- rebuilt each
    sync run, never written back to Google. Rendered as an overlay in the
    weekly household plan view."""
    link = models.ForeignKey(GoogleCalendarLink, on_delete=models.CASCADE, related_name='events')
    external_event_id = models.CharField(max_length=255)
    title = models.CharField(max_length=500, blank=True)
    start_datetime = models.DateTimeField()
    end_datetime = models.DateTimeField()
    is_all_day = models.BooleanField(default=False)
    # From the event's own colorId if set, else the calendar's default color
    # -- blank if Google's colors couldn't be fetched for some reason, in
    # which case the overlay falls back to a plain neutral style.
    color_hex = models.CharField(max_length=7, blank=True)

    class Meta:
        ordering = ['start_datetime']
        unique_together = ('link', 'external_event_id')

    def __str__(self):
        return self.title or self.external_event_id


class ApiUsageRecord(models.Model):
    """One billed call to an external AI API (Claude, OpenAI Whisper), with
    its estimated cost -- Settings sums these up to show how much has been
    spent. Self-counted from each response's usage data rather than read
    from the providers' cost APIs, which need an org-admin key (too much
    power to keep on the Pi) and lag by hours. It's an estimate: prices come
    from services/api_usage.py and calls made with the same keys outside
    this app aren't counted."""
    PROVIDER_CHOICES = [('anthropic', 'Anthropic'), ('openai', 'OpenAI')]
    # Rows entered by hand for spend from before tracking existed (one row
    # per provider, cost only) -- summed into the cost, not counted as calls.
    BACKFILL_FEATURE = 'manual_backfill'

    provider = models.CharField(max_length=20, choices=PROVIDER_CHOICES)
    feature = models.CharField(max_length=40)
    model = models.CharField(max_length=60)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    audio_seconds = models.FloatField(null=True, blank=True)
    cost_usd = models.DecimalField(max_digits=12, decimal_places=6)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.provider}/{self.feature} {self.model}: ${self.cost_usd}"
