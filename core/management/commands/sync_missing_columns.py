from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import connection


class Command(BaseCommand):
    help = "Add any missing model columns to existing database tables."

    def handle(self, *args, **options):
        with connection.cursor() as cursor:
            existing_tables = set(connection.introspection.table_names(cursor))
            table_columns = {}
            for table in existing_tables:
                try:
                    desc = connection.introspection.get_table_description(cursor, table)
                    table_columns[table] = {col.name for col in desc}
                except Exception:
                    table_columns[table] = set()

        added_count = 0
        for model in apps.get_models():
            if not model._meta.managed:
                continue
            table = model._meta.db_table
            if table not in existing_tables:
                continue

            existing_cols = table_columns.get(table, set())
            for field in model._meta.local_fields:
                col = field.column
                if not col or col in existing_cols or field.primary_key:
                    continue

                if not field.null and not field.has_default():
                    self.stdout.write(
                        self.style.WARNING(
                            f"Skipped {table}.{col}: NOT NULL without default."
                        )
                    )
                    continue

                with connection.schema_editor() as schema_editor:
                    schema_editor.add_field(model, field)
                existing_cols.add(col)
                added_count += 1
                self.stdout.write(self.style.SUCCESS(f"Added missing column: {table}.{col}"))

        self.stdout.write(f"sync_missing_columns complete. Added {added_count} column(s).")
