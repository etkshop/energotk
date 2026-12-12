from django.db import connection, transaction


def actor(get_response):
    @transaction.atomic
    def middleware(request):
        if request.user.is_authenticated:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('app.actor', %s, true)", [str(request.user.pk)]
                )
        response = get_response(request)
        if response.status_code >= 500:
            transaction.set_rollback(True)
        return response

    return middleware
