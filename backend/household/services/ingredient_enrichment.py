"""Filling in a new catalogue entry's category, preferred unit and kind
(ingredient vs. shopping article) with at most ONE Claude call -- replaces
the separate category (ingredient_categorization) and unit
(ingredient_units) calls at creation time, which cost two round trips (~1 s
extra) for every new, unknown shopping item.

- Category: the free offline dictionary first; Claude only if it misses.
- Unit: Claude, with the household's existing choices as examples and the
  ingredient's recipe usage as a hint (same prompt material as
  ingredient_units.py).
- Kind: asked only for entries created from a shopping list item; anything
  created from a recipe is an ingredient by definition.
Never overwrites what's already set. Without an API key, only the
dictionary category is applied.
"""
import json
import re

import requests
from django.conf import settings

from ..models import Ingredient, IngredientCategory, UnitOfMeasure
from .api_usage import record_claude_call
from .claude import response_text
from .ingredient_categorization import _dictionary_lookup
from .ingredient_units import NO_UNIT, _examples, _match_unit, _recipe_usage, _unit_label

CLAUDE_MODEL = 'claude-haiku-5-5'
FEATURE = 'ingredient_enrichment'


def _parse_json(text):
    """The first {...} object in the reply (tolerates code fences/prose)."""
    match = re.search(r'\{.*\}', text, re.DOTALL)
    if not match:
        return {}
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _ask_claude(ingredient, want_category, want_unit, want_kind, categories, units):
    parts = [
        'You help maintain the shared catalogue of a German household app: groceries for recipes '
        'and shopping lists, but also household goods and errands that only ever appear on a shopping list.',
        f'Entry: "{ingredient.name}"',
    ]
    keys = []
    if want_category:
        parts.append(f'"category": exactly one of {json.dumps([c.name_de for c in categories], ensure_ascii=False)}.')
        keys.append('category')
    if want_unit:
        examples = _examples(ingredient.id)
        usage = _recipe_usage(ingredient)
        parts.append(
            f'"unit": the default unit this household would use, exactly one of '
            f'{json.dumps([_unit_label(u) for u in units], ensure_ascii=False)} (name only, e.g. "Gramm"), '
            f'or "{NO_UNIT}" if none fits.'
            + (' Their choices so far: ' + '; '.join(examples) + '.' if examples else '')
            + (f' In their recipes it is used with: {usage}.' if usage else '')
        )
        keys.append('unit')
    if want_kind:
        parts.append(
            '"kind": "ingredient" for anything you cook or eat with (food, drinks, spices), '
            '"article" for everything else (household goods, toiletries, cleaning supplies, errands).'
        )
        keys.append('kind')
    parts.append(f'Reply with only a JSON object with the keys {json.dumps(keys)}, nothing else.')

    response = requests.post(
        'https://api.anthropic.com/v1/messages',
        headers={
            'x-api-key': settings.ANTHROPIC_API_KEY,
            'anthropic-version': '2023-06-01',
            'content-type': 'application/json',
        },
        json={
            'model': CLAUDE_MODEL,
            # A tiny JSON answer; the headroom is for adaptive thinking, kept
            # short with low effort -- this is a simple lookup.
            'max_tokens': 300,
            'output_config': {'effort': 'low'},
            'messages': [{'role': 'user', 'content': '\n'.join(parts)}],
        },
        timeout=15,
    )
    response.raise_for_status()
    data = response.json()
    record_claude_call(FEATURE, CLAUDE_MODEL, data)
    return _parse_json(response_text(data))


def enrich_ingredient(ingredient, ask_kind=False):
    """Fills in whatever is still missing on `ingredient` (category, preferred
    unit, and -- if `ask_kind` -- kind), saving only the fields it changed.
    Returns the list of changed field names."""
    changed = []
    categories = list(IngredientCategory.objects.all())
    units = list(UnitOfMeasure.objects.all())

    want_category = ingredient.category_id is None and bool(categories)
    if want_category:
        name = _dictionary_lookup(ingredient.name)
        category = next((c for c in categories if c.name_de == name), None) if name else None
        if category:
            ingredient.category = category
            changed.append('category')
            want_category = False
    want_unit = ingredient.preferred_unit_id is None and bool(units)

    if settings.ANTHROPIC_API_KEY and (want_category or want_unit or ask_kind):
        try:
            answer = _ask_claude(ingredient, want_category, want_unit, ask_kind, categories, units)
        except Exception:
            answer = {}
        if want_category:
            category = next((c for c in categories if c.name_de == answer.get('category')), None)
            if category:
                ingredient.category = category
                changed.append('category')
        if want_unit and isinstance(answer.get('unit'), str):
            unit = _match_unit(answer['unit'], units)
            if unit:
                ingredient.preferred_unit = unit
                changed.append('preferred_unit')
        if ask_kind and answer.get('kind') in (Ingredient.KIND_INGREDIENT, Ingredient.KIND_ARTICLE):
            if answer['kind'] != ingredient.kind:
                ingredient.kind = answer['kind']
                changed.append('kind')

    if changed:
        ingredient.save(update_fields=changed)
    return changed


def classify_kind(ingredient):
    """Ingredient vs. shopping article for an existing entry (one Claude call,
    nothing saved) -- the backfill in `manage.py classify_ingredients`.
    None if Claude isn't configured or gave no usable answer."""
    if not settings.ANTHROPIC_API_KEY:
        return None
    try:
        answer = _ask_claude(ingredient, False, False, True, [], [])
    except Exception:
        return None
    kind = answer.get('kind')
    return kind if kind in (Ingredient.KIND_INGREDIENT, Ingredient.KIND_ARTICLE) else None
