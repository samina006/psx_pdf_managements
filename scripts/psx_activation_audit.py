"""Session 05A: consistent SQLite backup and migrations on a restored COPY only.

Never migrates the configured application database. Backup artifacts contain
private application data and belong in the ignored backups directory, not Git.
"""
import argparse
import copy
from contextlib import closing
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def write_json(path, value):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')


def readonly(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
    db.execute('PRAGMA query_only=ON')
    return db


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def inventory(db):
    """No row contents are exported: compare sorted cryptographic row digests."""
    result = {}
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    for table in tables:
        hashes = []
        for row in db.execute('SELECT * FROM ' + quote(table)):
            encoded = json.dumps(row, separators=(',', ':'), ensure_ascii=True,
                                 default=lambda v: {'blob_hex': bytes(v).hex()}).encode()
            hashes.append(hashlib.sha256(encoded).digest())
        hashes.sort()
        result[table] = dict(count=len(hashes), rows_sha256=hashlib.sha256(b''.join(hashes)).hexdigest(),
            columns=[list(r) for r in db.execute('PRAGMA table_info(' + quote(table) + ')')],
            foreign_keys=[list(r) for r in db.execute('PRAGMA foreign_key_list(' + quote(table) + ')')],
            indexes=[list(r) for r in db.execute('PRAGMA index_list(' + quote(table) + ')')])
    schema = [list(r) for r in db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type,name")]
    return dict(tables=result, schema=schema,
                integrity=[r[0] for r in db.execute('PRAGMA integrity_check')],
                foreign_key_violations=[list(r) for r in db.execute('PRAGMA foreign_key_check')])


def media_inventory(root):
    return {p.relative_to(root).as_posix(): dict(bytes=p.stat().st_size, sha256=digest(p))
            for p in sorted(root.rglob('*')) if p.is_file()} if root.exists() else {}


def configured():
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'pdf_managements.settings')
    import django
    django.setup()
    from django.conf import settings
    config = settings.DATABASES['default']
    if config['ENGINE'] != 'django.db.backends.sqlite3':
        raise RuntimeError('This audited workflow supports SQLite only; use a separately reviewed consistent dump for another engine')
    source = Path(config['NAME']).resolve()
    if not source.is_file():
        raise RuntimeError('Configured SQLite source must already exist')
    return settings, source


def migration_review(config, source):
    from django.db import connections
    from django.db.migrations.executor import MigrationExecutor
    ro_config = copy.deepcopy(config)
    ro_config['NAME'] = source.as_uri() + '?mode=ro'
    ro_config['OPTIONS'] = dict(ro_config.get('OPTIONS', {}), uri=True)
    connections.databases['psx_readonly_audit'] = ro_config
    wrapper = connections['psx_readonly_audit']
    try:
        wrapper.ensure_connection()
        wrapper.connection.execute('PRAGMA query_only=ON')
        executor = MigrationExecutor(wrapper)
        executor.loader.check_consistent_history(wrapper)
        targets = executor.loader.graph.leaf_nodes()
        pending = executor.migration_plan(targets)
        migrations = []
        for key, migration in sorted(executor.loader.disk_migrations.items()):
            migrations.append(dict(app=key[0], name=key[1], applied=key in executor.loader.applied_migrations,
                dependencies=[list(d) for d in migration.dependencies],
                operations=[type(op).__name__ for op in migration.operations]))
        return dict(history_consistent=True, leaf_targets=[list(t) for t in targets],
                    pending=[dict(app=m.app_label, name=m.name, backwards=backwards,
                                  operations=[type(op).__name__ for op in m.operations]) for m,backwards in pending],
                    migrations=migrations)
    finally:
        wrapper.close()


def backup():
    settings, source = configured()
    stamp = datetime.now(timezone(timedelta(hours=5))).strftime('%Y%m%dT%H%M%S_%f_PKT')
    directory = ROOT / 'backups' / 'psx-session05a' / stamp
    media_root = Path(settings.MEDIA_ROOT).resolve()
    if directory.resolve().is_relative_to(media_root):
        raise RuntimeError('Backups must remain outside uploaded media')
    directory.mkdir(parents=True, exist_ok=False)
    original_hash = digest(source)
    migration = migration_review(settings.DATABASES['default'], source)
    files = media_inventory(media_root)
    destination = directory / 'database.sqlite3'
    destination.touch(exist_ok=False)
    with closing(readonly(source)) as source_db:
        source_db.execute('BEGIN')
        baseline = inventory(source_db)
        references = []
        for table in ('scraper_pdfdocument', 'scraper_generatedreport'):
            if table in baseline['tables']:
                for pk, name in source_db.execute('SELECT id,file FROM '+quote(table)+' ORDER BY id'):
                    path = (media_root / name).resolve() if name else None
                    references.append(dict(table=table, id=pk, file=name,
                        exists=bool(path and path.is_file()), inside_media=bool(path and path.is_relative_to(media_root))))
        with closing(sqlite3.connect(destination)) as target:
            source_db.backup(target, pages=256, sleep=0.05)
        source_db.rollback()
    with closing(readonly(destination)) as db:
        captured = inventory(db)
    if captured != baseline:
        raise RuntimeError('Backup logical/schema verification failed; no migrations permitted')
    if baseline['integrity'] != ['ok'] or baseline['foreign_key_violations']:
        raise RuntimeError('Source/backup integrity issue; no migrations permitted')
    if digest(source) != original_hash or media_inventory(media_root) != files:
        raise RuntimeError('Source database/media changed during backup; capture again before activation')
    write_json(directory/'inspection.json', dict(engine=settings.DATABASES['default']['ENGINE'], source=str(source),
        media_root=str(media_root), original_sha256=original_hash, database=baseline,
        migration_review=migration, media_files=files, file_references=references))
    write_json(directory/'backup-verification.json', dict(backup=str(destination), bytes=destination.stat().st_size,
        sha256=digest(destination), source_sha256=original_hash, schema_and_all_table_fingerprints_equal=True,
        integrity=captured['integrity'], foreign_key_violations=captured['foreign_key_violations'],
        media_file_count=len(files), missing_references=[r for r in references if not r['exists']],
        original_database_unchanged=True, media_unchanged=True))
    print(json.dumps(dict(directory=str(directory), backup_sha256=digest(destination),
        table_counts={k:v['count'] for k,v in baseline['tables'].items()}, pending=migration['pending'],
        media_files=len(files), missing_references=sum(not r['exists'] for r in references)), indent=2))


def rehearse(directory):
    settings, source = configured()
    directory = directory.resolve()
    allowed = (ROOT/'backups'/'psx-session05a').resolve()
    if not directory.is_relative_to(allowed):
        raise RuntimeError('Rehearsal must use a Session 05A backup directory')
    verification = json.loads((directory/'backup-verification.json').read_text())
    inspection = json.loads((directory/'inspection.json').read_text())
    archive = directory/'database.sqlite3'
    restored = directory/'restored-rehearsal.sqlite3'
    if archive.resolve() == source or restored.resolve() == source or digest(archive) != verification['sha256']:
        raise RuntimeError('Unsafe target or changed backup')
    restored.touch(exist_ok=False)
    with closing(readonly(archive)) as src, closing(sqlite3.connect(restored)) as dst:
        src.backup(dst, pages=256, sleep=0.05)
    with closing(readonly(restored)) as db:
        before = inventory(db)
    if before != inspection['database']:
        raise RuntimeError('Restore verification failed')
    # Replace the connection configuration ONLY in this process, before any ORM
    # migration command. Guards below reject the configured application path.
    from django.db import connections
    connections.close_all()
    target_config = copy.deepcopy(settings.DATABASES['default'])
    target_config['NAME'] = str(restored)
    target_config['OPTIONS'] = {}
    connections.databases['default'] = target_config
    connection = connections['default']
    connection.settings_dict.update(target_config)
    if Path(connection.settings_dict['NAME']).resolve() != restored or restored == source:
        raise RuntimeError('Rehearsal connection target mismatch')
    from django.core.management import call_command
    from django.db.migrations.executor import MigrationExecutor
    executor = MigrationExecutor(connection)
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
    allowed_ops = {'CreateModel','AddField','AddIndex','AddConstraint'}
    if any(backwards or m.app_label != 'scraper' or m.name not in ('0010_common_market_data','0011_psx_import_publication') or
           any(type(op).__name__ not in allowed_ops for op in m.operations) for m,backwards in plan):
        raise RuntimeError('Unexpected pending migration operations; manual review required')
    plan_output = io.StringIO()
    call_command('migrate', plan=True, stdout=plan_output, no_color=True)
    (directory/'migration-plan.txt').write_text(plan_output.getvalue(), encoding='utf-8')
    sql = ''
    for migration, backwards in plan:
        output = io.StringIO()
        call_command('sqlmigrate', migration.app_label, migration.name, stdout=output, no_color=True)
        sql += output.getvalue() + '\n'
    with (directory/'migration.sql').open('x', encoding='utf-8') as stream:
        stream.write(sql)
    drops = re.findall(r'DROP TABLE\s+"([^"]+)"', sql, flags=re.I)
    legacy_drops = sorted(set(drops) & set(before['tables']))
    if legacy_drops or re.search(r'\b(?:DELETE FROM|DROP COLUMN|TRUNCATE)\b', sql, re.I):
        raise RuntimeError('Potentially destructive legacy/data SQL requires review')
    output = io.StringIO()
    call_command('migrate', interactive=False, stdout=output, no_color=True)
    with (directory/'rehearsal-migrate.txt').open('x', encoding='utf-8') as stream:
        stream.write(output.getvalue())
    with closing(readonly(restored)) as db:
        after = inventory(db)
    differences = {}
    schema_after = {(r[0], r[1]): r for r in after['schema']}
    schema_differences = [r[1] for r in before['schema'] if schema_after.get((r[0], r[1])) != r]
    for table, original in before['tables'].items():
        if table in ('django_migrations','django_content_type','auth_permission','sqlite_sequence'):
            continue
        if after['tables'].get(table) != original:
            differences[table] = 'Existing table fingerprint/count/definition changed'
    # Django post_migrate legitimately adds content types and model permissions;
    # every original row in those tables must still be byte-for-byte present.
    preserved_metadata = {}
    with closing(readonly(archive)) as src, closing(readonly(restored)) as dst:
        for table in ('django_migrations','django_content_type','auth_permission'):
            old_rows = set(src.execute('SELECT * FROM '+quote(table)))
            new_rows = set(dst.execute('SELECT * FROM '+quote(table)))
            preserved_metadata[table] = old_rows <= new_rows
    from scraper.market_queries import MarketQuery
    query = MarketQuery()
    check_output = io.StringIO()
    call_command('check', stdout=check_output, no_color=True)
    executor = MigrationExecutor(connection)
    remaining = executor.migration_plan(executor.loader.graph.leaf_nodes())
    new_tables = ['scraper_marketsnapshot','scraper_marketrecord','scraper_psximportattempt']
    original_unchanged = digest(source) == inspection['original_sha256']
    media_unchanged = media_inventory(Path(inspection['media_root'])) == inspection['media_files']
    result = dict(restored_database=str(restored), restore_verified_before_migration=True,
        migration_success=True, pending_after=[m.name for m,b in remaining], legacy_table_differences=differences,
        legacy_schema_differences=schema_differences,
        existing_metadata_rows_preserved=preserved_metadata, integrity=after['integrity'],
        foreign_key_violations=after['foreign_key_violations'],
        new_table_counts={t:after['tables'][t]['count'] for t in new_tables},
        new_tables={t:after['tables'][t] for t in new_tables},
        table_counts_after={t:v['count'] for t,v in after['tables'].items()},
        schema_ready=query.ready, published_dates=[d.isoformat() for d in query.dates],
        sqlite_rebuild_drop_targets=sorted(set(drops)), legacy_drop_targets=legacy_drops,
        django_check=check_output.getvalue(), original_database_unchanged=original_unchanged,
        media_unchanged=media_unchanged, backup_sha256_after=digest(archive))
    write_json(directory/'rehearsal-verification.json', result)
    if (differences or schema_differences or not all(preserved_metadata.values()) or after['integrity'] != ['ok'] or
        after['foreign_key_violations'] or remaining or not original_unchanged or not media_unchanged):
        raise RuntimeError('Rehearsal preservation checks failed; inspect verification artifact')
    print(json.dumps({k:v for k,v in result.items() if k not in ('new_tables','table_counts_after')}, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['backup','rehearse'])
    parser.add_argument('--directory', type=Path)
    args = parser.parse_args()
    if args.action == 'backup':
        backup()
    elif args.directory:
        rehearse(args.directory)
    else:
        parser.error('rehearse requires --directory')
