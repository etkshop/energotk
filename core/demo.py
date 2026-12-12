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


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def demo(request):
    if request.method == "POST":
        row, flag, active = (request.POST.get(k) for k in ("row", "flag", "active"))
        if (
            row not in {str(i) for i in range(1, len(ROWS) + 1)}
            or flag not in FLAGS
            or active not in ("0", "1")
        ):
            return HttpResponseBadRequest()
        state, _ = UIState.objects.select_for_update().get_or_create(user=request.user)
        marks = state.state.setdefault("demo", initial())
        values = set(marks.get(row, []))
        if active == "1":
            values.add(flag)
        else:
            values.discard(flag)
        marks[row] = sorted(values)
        state.save(update_fields=["state"])
        return JsonResponse({"flags": marks[row]})
    state = UIState.objects.filter(user=request.user).first()
    marks = state.state.get("demo", initial()) if state else initial()
    return render(
        request, "demo.html", dict(rows=ROWS, flags=FLAGS, queues=QUEUES, marks=marks)
    )
