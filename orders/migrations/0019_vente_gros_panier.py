import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('catalogue', '0026_vente_gros_config'),
        ('orders', '0018_alter_rapport_caisse_reste_en_caisse_decimal'),
    ]

    operations = [
        migrations.AddField(
            model_name='panierligneparfum', name='vente_gros',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='panierligneproduitfiniessence', name='vente_gros',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='commandeligneparfum', name='vente_gros',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='commandeproduitfiniessence', name='vente_gros',
            field=models.BooleanField(default=False),
        ),
        migrations.CreateModel(
            name='PanierLigneFormatGrosEssence',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('quantite', models.IntegerField(default=1, validators=[django.core.validators.MinValueValidator(1)])),
                ('prix_unitaire_snapshot', models.DecimalField(decimal_places=2, max_digits=12)),
                ('sous_total', models.DecimalField(decimal_places=2, max_digits=12)),
                ('format_gros', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='lignes_panier', to='catalogue.formatgrosessence')),
                ('panier', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='lignes_formats_gros_essence', to='orders.panier')),
            ],
            options={'db_table': 'panier_ligne_format_gros_essence'},
        ),
        migrations.CreateModel(
            name='CommandeLigneFormatGrosEssence',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('nom_snapshot', models.CharField(max_length=200)),
                ('volume_ml_snapshot', models.PositiveIntegerField()),
                ('quantite', models.IntegerField(validators=[django.core.validators.MinValueValidator(1)])),
                ('prix_unitaire_snapshot', models.DecimalField(decimal_places=2, max_digits=12)),
                ('prix_achat_total_snapshot', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('sous_total', models.DecimalField(decimal_places=2, max_digits=12)),
                ('mouvement_stock_genere', models.BooleanField(default=False)),
                ('commande', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='lignes_formats_gros_essence', to='orders.commande')),
                ('format_gros', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='lignes_commande', to='catalogue.formatgrosessence')),
            ],
            options={'db_table': 'commande_ligne_format_gros_essence'},
        ),
        migrations.AddConstraint(
            model_name='panierligneformatgrosessence',
            constraint=models.UniqueConstraint(fields=('panier', 'format_gros'), name='uniq_panier_format_gros_essence'),
        ),
    ]
