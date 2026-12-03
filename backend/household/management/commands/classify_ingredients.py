from django.core.management.base import BaseCommand

from household.models import Ingredient
from household.services.ingredient_enrichment import classify_kind


class Command(BaseCommand):
    help = (
        "Classifies catalogue entries used in no recipe as ingredient or shopping "
        "article (one Claude call each). Entries used in a recipe are always "
        "ingredients and are skipped. New entries are classified on creation -- "
        "this is the one-off backfill. --dry-run only prints the proposals."
    )

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Print the proposals without saving them.')

    def handle(self, *args, dry_run=False, **options):
        changes, unchanged, unknown = [], 0, []
        candidates = Ingredient.objects.filter(recipe_lines__isnull=True).distinct().order_by('name')
        for ingredient in candidates:
            kind = classify_kind(ingredient)
            if kind is None:
                unknown.append(ingredient.name)
            elif kind == ingredient.kind:
                unchanged += 1
            else:
                changes.append((ingredient.name, ingredient.kind, kind))
                if not dry_run:
                    ingredient.kind = kind
                    ingredient.save(update_fields=['kind'])
        for name, old, new in changes:
            self.stdout.write(f'{name}: {old} -> {new}')
        verb = 'would change' if dry_run else 'changed'
        self.stdout.write(self.style.SUCCESS(
            f'{len(candidates)} checked: {verb} {len(changes)}, {unchanged} already right, {len(unknown)} no answer.'
        ))
        if unknown:
            self.stdout.write('No answer for: ' + ', '.join(unknown))
