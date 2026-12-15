"""Explicit operator command; defaults to SQL-free dry-run."""
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from scraper.psx_downloader import MAX_DOWNLOAD_BYTES, PSXError
from scraper.psx_import import import_psx_market_summary


class Command(BaseCommand):
    help = 'Validate/plan PSX market-summary import; --commit enables writes, --publish-partial explicitly enables verified partial rows.'
    requires_migrations_checks = False

    def add_arguments(self, parser):
        parser.add_argument('--date', required=True, help='Market date YYYY-MM-DD')
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--dry-run', action='store_true', help='Plan only (the default); no SQL')
        mode.add_argument('--commit', action='store_true', help='Persist only after separately applying required migrations')
        parser.add_argument('--publish-partial', action='store_true', help='Explicitly make verified rows eligible despite incomplete coverage')
        parser.add_argument('--fixture', type=Path, help='Read an exact local source archive instead of downloading')

    def handle(self, *args, **options):
        try:
            payload = None
            if options['fixture']:
                with options['fixture'].open('rb') as stream:
                    payload = stream.read(MAX_DOWNLOAD_BYTES + 1)
            result = import_psx_market_summary(options['date'], payload=payload,
                commit=options['commit'], publish_partial=options['publish_partial'])
        except DatabaseError as exc:
            raise CommandError('Database operation failed; ensure reviewed migrations are applied on the intended database. No automatic migration/retry: ' + str(exc)) from exc
        except (PSXError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result.summary(), indent=2))
        if not result.success:
            raise CommandError('PSX import blocked: ' + ', '.join(result.reason_codes))
