import csv
import re
from io import StringIO
from zipfile import BadZipFile, ZipFile

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from .assistant import analyze, lookup
from .mailboxes import mail_forms
from .models import Invoice, Preferences, RegionAssignment, UIState, User
from .reports import label


def lines(title):
    return forms.CharField(
        label=title, required=False, widget=forms.Textarea(attrs={"rows": 3})
    )


def clock(title):
    return forms.RegexField(
        r"^(?:[01]\d|2[0-3]):[0-5]\d$",
        label=title,
        widget=forms.TimeInput(attrs={"type": "time"}),
    )


class Options(forms.Form):
    skus = lines("Артикулы ЧЗ · по одному в строке")
    csv = forms.FileField(
        label="Добавить из первого столбца CSV или XLSX", required=False
    )
    domains = lines("Домены ТК · по одному в строке")
    template = lines("Шаблон ответа · {клиент}, {счёт}, {сумма}")
    followup = lines("Шаблон напоминания · {клиент}, {счёт}, {сумма}")
    days = forms.IntegerField(
        label="Личный порог без оплаты, дней", min_value=1, max_value=3650
    )
    digest = clock("Дайджест")
    start = clock("Не беспокоить с")
    end = clock("До")

    def clean_domains(self):
        value = self.cleaned_data["domains"].lower()
        if any(
            not re.fullmatch(r"[\w-]+(?:\.[\w-]+)+", d.strip())
            for d in value.splitlines()
            if d.strip()
        ):
            raise forms.ValidationError("Укажите домены без протокола и пути.")
        return value

    def clean_csv(self):
        file = self.cleaned_data["csv"]
        if not file:
            return []
        try:
            if file.size > 2000000:
                raise ValueError
            if file.name.lower().endswith(".xlsx"):
                with ZipFile(file) as z:
                    if sum(i.file_size for i in z.infolist()) > 10000000:
                        raise ValueError
                rows = load_workbook(file, read_only=True, data_only=True).active.values
            else:
                rows = csv.reader(
                    StringIO(file.read().decode("utf-8-sig").replace(";", ","))
                )
            return [
                str(row[0]).strip()
                for row in rows
                if row
                and row[0] is not None
                and str(row[0]).casefold() not in ("артикул", "sku")
            ]
        except (
            ValueError,
            BadZipFile,
            InvalidFileException,
            KeyError,
            csv.Error,
        ) as exc:
            raise forms.ValidationError(
                "Проверьте CSV UTF-8 или XLSX до 2 МБ."
            ) from exc


@login_required
def options(request, embedded=False):
    config, _ = Preferences.objects.get_or_create(pk=1)
    state, _ = UIState.objects.get_or_create(user=request.user)
    defaults = dict(template="", followup="", skus="", domains="")
    defaults.update(config.data)
    defaults.update(
        days=state.state.get("days", 3),
        digest=state.state.get("digest", "09:00"),
        start=state.state.get("start", "00:00"),
        end=state.state.get("end", "00:00"),
    )
    check = "check" in request.POST
    if check:
        check = bool(
            analyze({1: "Тест"}, lambda: None, mock=True)["reply"]
            and lookup("0000000001", mock=True)["kpp"]
        )
    form = Options(
        None if check else request.POST or None, request.FILES or None, initial=defaults
    )
    regions = []
    for user in User.objects.filter(is_active=True).order_by("pk"):
        key = f"user{user.pk}"
        form.fields[key] = lines(label(user))
        regions.append(form[key])
    if embedded:
        for field in regions:
            field.label = "Регионы · " + field.label
            field.field.label = field.label
        return form
    if not check and form.is_valid():
        values = form.cleaned_data
        seen = set()
        for field in regions:
            for region in values[field.name].casefold().splitlines():
                if region.strip() and region.strip() in seen:
                    form.add_error(None, "Регион указан несколько раз.")
                    return render(
                        request,
                        "options.html",
                        dict(form=form, regions=regions, servers=mail_forms()),
                    )
                seen.add(region.strip())
        for field in regions:
            user_id = int(field.name[4:])
            assigned = RegionAssignment.objects.filter(user_id=user_id)
            desired = {v.strip() for v in values[field.name].splitlines() if v.strip()}
            assigned.exclude(region__in=desired).delete()
            for region in desired:
                RegionAssignment.objects.get_or_create(user_id=user_id, region=region)
        items = values["skus"].splitlines() + values.pop("csv")
        values["skus"] = "\n".join(dict.fromkeys(i.strip() for i in items if i.strip()))
        state.state.update(
            {k: values.pop(k) for k in ("days", "digest", "start", "end")}
        )
        state.save()
        config.data = values
        config.save()
        return redirect(
            "/settings/" if "business" in request.POST else "/legacy/settings/?saved=1"
        )
    return render(
        request,
        "options.html",
        dict(
            form=form,
            regions=regions,
            servers=mail_forms(),
            check=check,
            saved="saved" in request.GET,
            ai=bool(settings.AI_API_KEY),
            dadata=bool(settings.DADATA_TOKEN),
        ),
    )


def templates(item):
    data = Preferences.objects.filter(pk=1).values_list("data", flat=True).first() or {}
    fields = {}
    if item.reply_id:
        thread = item.reply.thread
        bills = list(Invoice.current().filter(thread=thread)[:2])
        if len(bills) == 1:
            bill = bills[0]
            fields.update(счёт=bill.number, сумма=bill.total, клиент=bill.buyer)
        if thread.client:
            fields["клиент"] = thread.client.name

    def fill(match):
        value = fields.get(match[1])
        return str(value) if value is not None and value != "" else match[0]

    return {
        title: re.sub(r"\{(клиент|счёт|сумма)\}", fill, data[key])
        for key, title in [("template", "Ответ"), ("followup", "Напоминание")]
        if data.get(key)
    }
