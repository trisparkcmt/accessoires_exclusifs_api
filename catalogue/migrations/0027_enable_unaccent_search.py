from django.db import migrations


def enable_unaccent(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        with schema_editor.connection.cursor() as cursor:
            cursor.execute('CREATE EXTENSION IF NOT EXISTS unaccent')


class Migration(migrations.Migration):
    dependencies = [('catalogue', '0026_vente_gros_config')]

    operations = [migrations.RunPython(enable_unaccent, migrations.RunPython.noop)]
