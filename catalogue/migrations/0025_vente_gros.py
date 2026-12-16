import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('catalogue', '0024_accessoire_video_diffuseurparfum_video'),
        ('contenttypes', '0002_remove_content_type_name'),
    ]

    operations = [
        migrations.CreateModel(
            name='FormatGrosEssence',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('nom', models.CharField(blank=True, max_length=100)),
                ('volume_ml', models.PositiveIntegerField(validators=[django.core.validators.MinValueValidator(1)])),
                ('prix_unitaire', models.DecimalField(decimal_places=2, max_digits=12, validators=[django.core.validators.MinValueValidator(0.01)])),
                ('marge_minimale_pct', models.DecimalField(decimal_places=2, default=20, max_digits=5, validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(99)])),
                ('actif', models.BooleanField(default=True)),
                ('date_creation', models.DateTimeField(auto_now_add=True)),
                ('essence', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='formats_gros', to='catalogue.essence')),
            ],
            options={'ordering': ['essence__nom', 'volume_ml']},
        ),
        migrations.CreateModel(
            name='PalierPrixGros',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('object_id', models.PositiveIntegerField()),
                ('quantite_min', models.PositiveIntegerField(validators=[django.core.validators.MinValueValidator(2)])),
                ('prix_unitaire', models.DecimalField(decimal_places=2, max_digits=12, validators=[django.core.validators.MinValueValidator(0.01)])),
                ('marge_minimale_pct', models.DecimalField(decimal_places=2, default=20, max_digits=5, validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(99)])),
                ('actif', models.BooleanField(default=True)),
                ('date_creation', models.DateTimeField(auto_now_add=True)),
                ('content_type', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='contenttypes.contenttype')),
            ],
            options={'ordering': ['content_type_id', 'object_id', 'quantite_min']},
        ),
        migrations.AddConstraint(
            model_name='formatgrosessence',
            constraint=models.UniqueConstraint(fields=('essence', 'volume_ml'), name='uniq_format_gros_essence_volume'),
        ),
        migrations.AddConstraint(
            model_name='palierprixgros',
            constraint=models.UniqueConstraint(fields=('content_type', 'object_id', 'quantite_min'), name='uniq_palier_gros_produit_quantite'),
        ),
    ]
