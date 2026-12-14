from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path

from statements.views import review

from . import assistant, business, mailboxes, preferences, queues, reports
from .cards import invoices, pdf
from .demo import demo
from .mail_ui import flag, inbox, options, part, quill
from .outbox.views import drafts, editor
from .views import confirm, htmx

urlpatterns = [
    path("mail/<int:pk>/company/", business.resolve_company),
    path("unpaid/", business.late),
    path("remind/<int:pk>/", business.remind),
    path("clients/<int:pk>/contacts/", business.contacts),
    path("mail/settings/", options),
    path("mail/<int:letter>/", inbox),
    path("mail/<int:pk>/flag/", flag),
    path("part/<int:pk>/", part),
    *[
        path("assets/" + asset, quill, {"asset": asset})
        for asset in ("quill.js", "quill.snow.css")
    ],
    path("assets/htmx.min.js", htmx),
    path("settings/mail/<int:index>/<str:protocol>/", mailboxes.configure),
    path("settings/", options),
    path("legacy/settings/", preferences.options),
    path("presence/<int:pk>/", reports.heartbeat),
    *[
        path(f"reports/{kind}/", reports.report, {"kind": kind})
        for kind in ("funnel", "conversion", "response-time")
    ],
    path("assistant/<int:pk>/", assistant.assistant),
    path("clients/", assistant.clients),
    path("clients/<int:pk>/", assistant.clients, name="client"),
    path("pdf/<int:pk>/", pdf, name="pdf"),
    path("queues/", queues.update),
    path("digest/", queues.digest),
    path("alerts/", queues.alerts),
    path("invoices/", invoices, name="invoices"),
    path("invoices/<int:pk>/", invoices, name="invoice"),
    path("demo/", demo, name="demo"),
    path("merge/<int:pk>/", confirm, name="merge"),
    path("login/", LoginView.as_view(template_name="login.html")),
    path("statements/", review, name="statements"),
    path("logout/", LogoutView.as_view()),
    path("", inbox),
    path("thread/<int:pk>/", inbox, name="thread"),
    path("drafts/", drafts),
    path("drafts/<int:pk>/", editor, name="editor"),
]
