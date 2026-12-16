from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('catalogue', '0025_vente_gros')]

    operations = [
        migrations.CreateModel(
            name='VenteGrosConfig',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('minimum_parfums', models.PositiveIntegerField(default=10)),
                ('minimum_huiles', models.PositiveIntegerField(default=36, help_text='Nombre total de flacons, toutes tailles et essences confondues (3 douzaines = 36).')),
                ('minimum_essences_ml', models.PositiveIntegerField(default=5000, help_text='Volume total minimal d’essences en vrac, en millilitres (5 L = 5000 ml).')),
                ('autoriser_panier_mixte', models.BooleanField(default=False, help_text='Autorise les produits en gros et les achats simples dans un même panier.')),
                ('date_modification', models.DateTimeField(auto_now=True)),
            ],
            options={'verbose_name': 'Configuration des ventes en gros', 'verbose_name_plural': 'Configuration des ventes en gros'},
        ),
    ]
