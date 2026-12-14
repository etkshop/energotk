from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0016_inn_review")]
    operations = [
        migrations.AddField(
            model_name="message", name="sender_name", field=models.TextField(blank=True)
        )
    ]
