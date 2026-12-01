from django.core.management.base import BaseCommand

from household.models import Ingredient
from household.services.ingredient_units import assign_preferred_unit, predict_unit


class Command(BaseCommand):
    help = (
        "Predicts a preferred unit (via Claude) for every ingredient that has "
        "none yet. New ingredients get one automatically when created -- this "
        "is the one-off backfill for the existing catalogue. --dry-run only "
        "prints the proposals."
    )

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Print the predictions without saving them.')

    def handle(self, *args, dry_run=False, **options):
        assigned, skipped = 0, []
        for ingredient in Ingredient.objects.filter(preferred_unit__isnull=True).order_by('name'):
            unit = predict_unit(ingredient) if dry_run else assign_preferred_unit(ingredient)
            if unit:
                assigned += 1
                self.stdout.write(f'{ingredient.name} -> {unit.name_de}')
            else:
                skipped.append(ingredient.name)
        verb = 'would set' if dry_run else 'set'
        self.stdout.write(self.style.SUCCESS(f'{verb} {assigned} unit(s); no unit for {len(skipped)}:'))
        self.stdout.write(', '.join(skipped))
