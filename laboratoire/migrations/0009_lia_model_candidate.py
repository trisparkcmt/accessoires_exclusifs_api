from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('laboratoire', '0008_iaconversation_state'),
        ('laboratoire', '0010_couleurparfum'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='LIAModelCandidate',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('status', models.CharField(choices=[('pending', 'À valider'), ('active', 'Actif'), ('superseded', 'Remplacé'), ('rejected', 'Rejeté'), ('rolled_back', 'Annulé par retour arrière'), ('expired', 'Expiré')], db_index=True, default='pending', max_length=20)),
                ('model_payload', models.JSONField(blank=True, default=dict)),
                ('training_stats', models.JSONField(blank=True, default=dict)),
                ('evaluation_report', models.JSONField(blank=True, default=dict)),
                ('review_note', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('reviewed_at', models.DateTimeField(blank=True, null=True)),
                ('deployed_at', models.DateTimeField(blank=True, null=True)),
                ('rolled_back_at', models.DateTimeField(blank=True, null=True)),
                ('backup_path', models.CharField(blank=True, max_length=500)),
                ('previous_candidate', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='replacement_candidates', to='laboratoire.liamodelcandidate')),
                ('reviewed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='lia_model_reviews', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Modèle candidat de Lia',
                'verbose_name_plural': 'Modèles candidats de Lia',
                'db_table': 'lia_model_candidate',
                'ordering': ['-created_at'],
            },
        ),
    ]
