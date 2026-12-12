from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from .models import UIState

QUEUES = ["Новые заявки", "Жду ответа", "Оплачено без ТК", "Без оплаты", "Без УПД"]
FLAGS = {
    "star": "Важно",
    "wait": "Жду ответа",
    "bell": "Напомнить",
    "done": "Обработано",
}
ROWS = [
    (
        "Анна Морозова",
        "Север Проект",
        "Кабель для нового объекта",
        "11:42",
        0,
        "Добрый день!\n\nПодскажите, есть ли в наличии 250 м кабеля ВВГнг 3×2,5? Нужна поставка одной партией до конца недели.\n\nПришлите, пожалуйста, предложение с учётом доставки в Казань.",
    ),
    (
        "Илья Волков",
        "Линия",
        "Доставка по счёту № 1024",
        "11:18",
        2,
        "Оплату перечислили сегодня утром. Уточните, пожалуйста, какие варианты доставки доступны.",
    ),
    (
        "Дарья Белова",
        "Спектр",
        "Уточнение комплектации щита",
        "10:56",
        1,
        "Уточню количество модулей у инженера и вернусь с ответом после обеда.",
    ),
    (
        "Олег Орлов",
        "Вектор",
        "Согласование счёта № 1017",
        "10:21",
        3,
        "Передали документы в бухгалтерию. Сообщим, как только платёж уйдёт.",
    ),
    (
        "Вера Соколова",
        "Контур",
        "Документы по отгрузке",
        "09:48",
        4,
        "Груз получили. Пришлите, пожалуйста, закрывающие документы.",
    ),
    (
        "Егор Лапин",
        "Маяк",
        "Запрос цены на светильники",
        "09:15",
        0,
        "Интересуют 48 светильников для склада. Какие сроки поставки?",
    ),
    (
        "Юлия Зорина",
        "Атлас",
        "Самовывоз со склада",
        "08:40",
        1,
        "Проверим график водителя и подтвердим время приезда.",
    ),
]


def initial():
    return {str(i): ["wait"] for i, row in enumerate(ROWS, 1) if row[4] == 1}


LATEST = {str(i): f"message-{i}" for i in range(1, len(ROWS) + 1)}


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def demo(request):
    state, _ = UIState.objects.select_for_update().get_or_create(user=request.user)
    marks = state.state.setdefault("demo", initial())
    bells = set(state.state.get("bells", []))
    seen = state.state.setdefault("demo_latest", {})
    changed = False
    for row, message in LATEST.items():
        flags = marks.get(row, [])
        if "bell" in flags:
            bells.add(seen.get(row, message))
            flags.remove("bell")
            changed = True
        if seen.get(row) != message:
            if row in seen:
                marks[row] = sorted(set(flags) - {"wait", "done"})
            seen[row] = message
            changed = True
    if request.method == "POST":
        row, flag, active = (request.POST.get(k) for k in ("row", "flag", "active"))
        if row not in LATEST or flag not in FLAGS or active not in ("0", "1"):
            return HttpResponseBadRequest()
        values = set(marks.get(row, []))
        target, key = (bells, LATEST[row]) if flag == "bell" else (values, flag)
        if active == "1":
            target.add(key)
        else:
            target.discard(key)
        marks[row] = sorted(values)
        changed = True
    if changed:
        state.state["bells"] = sorted(bells)
        state.save(update_fields=["state"])
    display = {k: list(v) for k, v in marks.items()}
    for key, message in LATEST.items():
        if message in bells:
            display.setdefault(key, []).append("bell")
    if request.method == "POST":
        return JsonResponse({"flags": display[row]})
    return render(
        request, "demo.html", dict(rows=ROWS, flags=FLAGS, queues=QUEUES, marks=display)
    )
