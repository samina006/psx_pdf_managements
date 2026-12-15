"""Explicit historical backfill; dry run by default."""
import json
from dataclasses import asdict
from django.core.management.base import BaseCommand
from scraper.market_data import backfill_processed_pdfs


class Command(BaseCommand):
    help = "Backfill processed PDFs into common market data; defaults to dry run"

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--dry-run", action="store_true")
        group.add_argument("--apply", action="store_true", help="Explicitly write common snapshots and rows")

    def handle(self, *args, **options):
        report = backfill_processed_pdfs(dry_run=not options["apply"])
        self.stdout.write(json.dumps(asdict(report), indent=2))
