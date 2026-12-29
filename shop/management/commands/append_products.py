"""Add the products in a pack. Products already in the database are left alone, so running it twice is safe."""
import json
import sys

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from shop import product_pack


class Command(BaseCommand):
    help = 'Add the products in a pack made by export_products. Existing products are never changed.'

    def add_arguments(self, parser):
        parser.add_argument('file', help='The pack, or - to read it from standard input')
        parser.add_argument('--dry-run', action='store_true', help='Show what would be added without saving it')

    def handle(self, *args, **options):
        try:
            if options['file'] == '-':
                pack = json.load(sys.stdin)
            else:
                with open(options['file'], encoding='utf-8') as f:
                    pack = json.load(f)
        except (OSError, ValueError) as e:
            raise CommandError(f"Can't read the pack: {e}")
        try:
            with transaction.atomic():
                added, skipped, created = product_pack.append(pack)
                if options['dry_run']:
                    transaction.set_rollback(True)
        except product_pack.PackError as e:
            raise CommandError(f'Nothing was added. {e}')
        for name in created:
            self.stdout.write(f'New {name}')
        for pid in added:
            self.stdout.write(self.style.SUCCESS(f'Added {pid}'))
        for pid in skipped:
            self.stdout.write(self.style.WARNING(f'Already there, left alone: {pid}'))
        self.stdout.write(f'{len(added)} added, {len(skipped)} skipped' + (' [dry run, nothing saved]' if options['dry_run'] else ''))
