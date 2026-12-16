from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('laboratoire', '0007_add_ia_conversation_summary'),
    ]

    operations = [
        migrations.AddField(
            model_name='iaconversation',
            name='state',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
