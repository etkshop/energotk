from django.db import models


class Draft(models.Model):
    sender = models.EmailField(blank=True)
    reply = models.ForeignKey("core.Message", null=True, on_delete=models.PROTECT)
    recipient = models.CharField(max_length=2000, blank=True)
    subject = models.CharField(max_length=255, blank=True)
    body = models.TextField(blank=True)
    revision = models.PositiveIntegerField(default=0)
    due = models.DateTimeField(null=True)
    status = models.CharField(
        max_length=12,
        default="draft",
        choices=[
            ("draft", "Черновик"),
            ("queued", "В очереди"),
            ("sending", "Отправляется"),
            ("sent", "Отправлено в тестовый файл"),
            ("unknown", "Результат неизвестен — требуется проверка"),
        ],
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["reply"],
                condition=~models.Q(status="sent"),
                name="one_active_reply",
            )
        ]


class Upload(models.Model):
    draft = models.ForeignKey(Draft, models.CASCADE)
    name = models.TextField()
    data = models.BinaryField()
