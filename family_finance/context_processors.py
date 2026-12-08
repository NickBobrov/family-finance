from . import __version__


def app_version(request):
    return {"app_version": __version__}


def budget_permissions(request):
    from ledger.members import EDIT_ROLES
    from ledger.models import FamilyMember

    role = getattr(request, "family_role", None)
    return {"can_edit": role in EDIT_ROLES, "can_admin": role == FamilyMember.Role.ADMIN}
