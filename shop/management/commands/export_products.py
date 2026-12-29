"""Write chosen products to one file that append_products can add to another database."""
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from shop import product_pack
from shop.models import Product


class Command(BaseCommand):
    help = 'Write the given products to a pack: export_products ID [ID ...] -o product_packs/name.json'

    def add_arguments(self, parser):
        parser.add_argument('ids', nargs='+', help='product_id of each product (the last part of its web address)')
        parser.add_argument('-o', '--output', required=True, type=Path)

    def handle(self, *args, **options):
        found = Product.objects.in_bulk(options['ids'])
        missing = [i for i in options['ids'] if i not in found]
        if missing:
            raise CommandError('No such product: ' + ', '.join(missing))
        pack = product_pack.dump([found[i] for i in dict.fromkeys(options['ids'])])
        options['output'].parent.mkdir(parents=True, exist_ok=True)
        options['output'].write_text(json.dumps(pack, cls=product_pack.Encoder, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        self.stdout.write(self.style.SUCCESS(f'{len(pack["products"])} product(s) -> {options["output"]}'))
