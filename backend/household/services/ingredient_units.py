"""Predicting an ingredient's preferred unit (Ingredient.preferred_unit --
pre-selected when it's added to a recipe or shopping list without a unit),
the same way ingredient_categorization.py fills in the category: one small
Claude call per new ingredient, never overwriting a unit someone chose.

The prompt carries the household's own choices so far as examples (so
"Knoblauch" gets Zehe and "Milch" ml the way they'd pick it) and, as a
hint, the units the ingredient already has in their recipes.
"""
from collections import Counter

import requests
from django.conf import settings

from ..models import Ingredient, UnitOfMeasure
from .api_usage import record_claude_call
from .claude import response_text

CLAUDE_MODEL = 'claude-haiku-5-5'
FEATURE = 'ingredient_unit'
# Enough examples to show the household's style without bloating each call.
MAX_EXAMPLES = 40
NO_UNIT = 'keine'


def _unit_label(unit):
    return f'{unit.name_de} ({unit.abbreviation_de})' if unit.abbreviation_de else unit.name_de


def _examples(exclude_id):
    rows = (
        Ingredient.objects.filter(preferred_unit__isnull=False).exclude(id=exclude_id)
        .select_related('preferred_unit').order_by('name')[:MAX_EXAMPLES]
    )
    return [f'{i.name} -> {i.preferred_unit.name_de}' for i in rows]


def _recipe_usage(ingredient):
    counts = Counter(
        ingredient.recipe_lines.filter(unit__isnull=False).values_list('unit__name_de', flat=True)
    )
    return ', '.join(f'{name} ({n}x)' for name, n in counts.most_common())


def _match_unit(text, units):
    answer = text.strip().strip('."\'').lower()
    for unit in units:
        if answer in {unit.name_de.lower(), (unit.abbreviation_de or '').lower()} - {''}:
            return unit
    return None


def predict_unit(ingredient):
    """The UnitOfMeasure Claude picks for this ingredient, or None (no API
    key, no units configured, the API failed, or no unit fits -- e.g. a
    non-food item that ended up in the catalogue)."""
    units = list(UnitOfMeasure.objects.all())
    if not settings.ANTHROPIC_API_KEY or not units:
        return None
    examples = _examples(ingredient.id)
    usage = _recipe_usage(ingredient)
    system = (
        'You pick the default unit for an ingredient in a German household app. The unit is '
        'pre-selected whenever the ingredient is added to a recipe or a shopping list without a unit, '
        'so choose the one this household would most naturally use for it.\n'
        f'Available units: {", ".join(_unit_label(u) for u in units)}.\n'
        + (f'Choices this household already made:\n' + '\n'.join(examples) + '\n' if examples else '')
        + f'Reply with exactly one unit name from the list (e.g. "Gramm"), nothing else. '
        f'Reply "{NO_UNIT}" if no unit fits, e.g. for a non-food item.'
    )
    user = f'Zutat: {ingredient.name}' + (f'\nIn ihren Rezepten bisher mit: {usage}' if usage else '')
    try:
        response = requests.post(
            'https://api.anthropic.com/v1/messages',
            headers={
                'x-api-key': settings.ANTHROPIC_API_KEY,
                'anthropic-version': '2023-06-01',
                'content-type': 'application/json',
            },
            json={
                'model': CLAUDE_MODEL,
                # A one-word answer; the headroom is for adaptive thinking,
                # kept short with low effort -- this is a simple lookup.
                'max_tokens': 256,
                'output_config': {'effort': 'low'},
                'system': system,
                'messages': [{'role': 'user', 'content': user}],
            },
            timeout=15,
        )
        response.raise_for_status()
        data = response.json()
        record_claude_call(FEATURE, CLAUDE_MODEL, data)
        return _match_unit(response_text(data), units)
    except Exception:
        return None


def assign_preferred_unit(ingredient):
    """Sets ingredient.preferred_unit if it isn't set yet. No-op otherwise --
    never overwrites a unit someone (or a previous run) already chose.
    Returns the unit it set, or None."""
    if ingredient.preferred_unit_id is not None:
        return None
    unit = predict_unit(ingredient)
    if unit:
        ingredient.preferred_unit = unit
        ingredient.save(update_fields=['preferred_unit'])
    return unit
