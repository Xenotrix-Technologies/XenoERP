from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import connection, models
from django.utils import timezone


def _temporary_default(field):
    if isinstance(field, models.DateTimeField) and (field.auto_now or field.auto_now_add):
        return timezone.now
    if isinstance(field, models.DateField) and (field.auto_now or field.auto_now_add):
        return timezone.localdate
    if isinstance(field, (models.CharField, models.TextField)) and field.blank:
        return ""
    if isinstance(field, models.BooleanField):
        return False
    return models.NOT_PROVIDED


class Command(BaseCommand):
    help = "Non-destructively create missing tables/M2M tables and add missing columns."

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

        created_tables = 0
        added_count = 0

        for model in apps.get_models():
            if not model._meta.managed:
                continue
            table = model._meta.db_table

            if table not in existing_tables:
                with connection.schema_editor() as schema_editor:
                    schema_editor.create_model(model)
                existing_tables.add(table)
                table_columns[table] = {
                    f.column for f in model._meta.local_fields if f.column
                }
                created_tables += 1
                self.stdout.write(self.style.SUCCESS(f"Created missing table: {table}"))
                continue

            existing_cols = table_columns.get(table, set())
            for field in model._meta.local_fields:
                col = field.column
                if not col or col in existing_cols or field.primary_key:
                    continue

                used_temp_default = False
                if not field.null and not field.has_default():
                    temp_default = _temporary_default(field)
                    if temp_default is models.NOT_PROVIDED:
                        self.stdout.write(
                            self.style.WARNING(
                                f"Skipped {table}.{col}: NOT NULL without default."
                            )
                        )
                        continue
                    field.default = temp_default
                    used_temp_default = True

                try:
                    with connection.schema_editor() as schema_editor:
                        schema_editor.add_field(model, field)
                finally:
                    if used_temp_default:
                        field.default = models.NOT_PROVIDED

                existing_cols.add(col)
                added_count += 1
                self.stdout.write(self.style.SUCCESS(f"Added missing column: {table}.{col}"))

        for model in apps.get_models():
            if not model._meta.managed:
                continue
            for m2m in model._meta.local_many_to_many:
                through = m2m.remote_field.through
                if through is None or not through._meta.auto_created:
                    continue
                m2m_table = through._meta.db_table
                if m2m_table not in existing_tables:
                    with connection.schema_editor() as schema_editor:
                        schema_editor.create_model(through)
                    existing_tables.add(m2m_table)
                    created_tables += 1
                    self.stdout.write(self.style.SUCCESS(f"Created missing M2M table: {m2m_table}"))

        self.stdout.write(
            f"sync_missing_columns complete. Created {created_tables} table(s), added {added_count} column(s)."
        )
