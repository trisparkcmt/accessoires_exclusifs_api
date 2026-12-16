from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('laboratoire', '0009_parfumpersonnalise_couleur_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='CouleurParfum',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('nom', models.CharField(blank=True, max_length=80)),
                ('code_hex', models.CharField(help_text='Format attendu : #RRGGBB', max_length=7, unique=True)),
                ('actif', models.BooleanField(default=True)),
                ('date_creation', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'verbose_name': 'Couleur de parfum',
                'verbose_name_plural': 'Couleurs de parfum',
                'ordering': ['nom', 'code_hex'],
            },
        ),
    ]
