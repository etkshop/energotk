from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [("core", "0014_business")]
    operations = [
        migrations.AddField(
            model_name="message",
            name="imported_at",
            field=models.DateTimeField(default=timezone.now, editable=False),
        )
    ]
