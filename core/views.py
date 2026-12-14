from importlib.resources import files

from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.http import FileResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from .mail import merge_threads
from .models import MergeRequest


def htmx(request):
    asset = files("django_htmx").joinpath("static/django_htmx/htmx.min.js")
    return FileResponse(asset.open("rb"), content_type="text/javascript")


@login_required
@require_POST
@transaction.atomic
def confirm(request, pk):
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(11001)")
    pair = get_object_or_404(MergeRequest, pk=pk)
    candidates = (pair.left, pair.right)
    for keep in candidates:
        if str(keep.pk) == request.POST.get("keep") and (
            keep.client_id or not any(t.client_id for t in candidates)
        ):
            merge_threads(keep.pk, {pair.left_id, pair.right_id} - {keep.pk})
            return redirect("thread", pk=keep.pk)
    return HttpResponseBadRequest()
