from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction

FAMILY_GROUP = "Участники семейного бюджета"


def family_required(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.groups.filter(name=FAMILY_GROUP).exists():
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapped


@transaction.atomic
def enroll_member(form, group):
    user = form.save()
    user.groups.add(group)
    return user
