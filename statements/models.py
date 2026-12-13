from django.db import models

from core.models import Invoice, Payment, User


class StatementRow(models.Model):
    payment = models.OneToOneField(Payment, models.CASCADE)
    payer = models.TextField()
    reference = models.TextField(blank=True)
    origin = models.TextField(blank=True)


class Rejection(models.Model):
    payment = models.ForeignKey(Payment, models.CASCADE)
    invoice = models.ForeignKey(Invoice, models.PROTECT)
    user = models.ForeignKey(User, models.PROTECT)

    class Meta:
        unique_together = ("payment", "invoice")


class PossibleDuplicate(models.Model):
    original = models.ForeignKey(StatementRow, models.PROTECT)
    origin = models.TextField(unique=True)
    decision = models.TextField(blank=True)
