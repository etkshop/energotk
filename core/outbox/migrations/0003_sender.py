from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("outbox", "0002_phase_a")]
    operations = [
        migrations.AddField(
            model_name="draft",
            name="sender",
            field=models.EmailField(blank=True, max_length=254),
        )
    ]
