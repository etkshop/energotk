from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0012_phase_a")]
    operations = [
        migrations.AddField(
            model_name="message",
            name="mime_loaded",
            field=models.BooleanField(default=False),
        )
    ]
