from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction

from .models import FamilyMember

FAMILY_GROUP = "Участники семейного бюджета"
EDIT_ROLES = {FamilyMember.Role.ADMIN, FamilyMember.Role.EDITOR}


def member_role(user):
    return FamilyMember.objects.filter(
        user=user, user__is_active=True, user__groups__name=FAMILY_GROUP,
    ).values_list("role", flat=True).first()


def family_access(roles):
    def decorate(view):
        @login_required
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            request.family_role = member_role(request.user)
            if request.family_role not in roles:
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return wrapped
    return decorate


family_required = family_access(FamilyMember.Role.values)
family_edit_required = family_access(EDIT_ROLES)
family_admin_required = family_access({FamilyMember.Role.ADMIN})


@transaction.atomic
def enroll_member(form, group, role=FamilyMember.Role.ADMIN):
    user = form.save()
    user.groups.add(group)
    FamilyMember.objects.create(user=user, role=role)
    return user
