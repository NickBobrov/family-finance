from django import forms
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from .forms import FamilyMemberForm
from .members import FAMILY_GROUP, enroll_member, family_admin_required, member_role
from .models import AuditEvent, FamilyMember


class InviteForm(FamilyMemberForm):
    role = forms.ChoiceField(label="Роль", choices=FamilyMember.Role.choices, initial=FamilyMember.Role.EDITOR, required=False)


class AccessForm(forms.Form):
    role = forms.ChoiceField(label="Роль", choices=FamilyMember.Role.choices)
    active = forms.BooleanField(label="Может войти в приложение", required=False)
    previous_role = forms.ChoiceField(choices=FamilyMember.Role.choices, widget=forms.HiddenInput)
    previous_active = forms.BooleanField(required=False, widget=forms.HiddenInput)


def memberships():
    return FamilyMember.objects.filter(user__groups__name=FAMILY_GROUP).select_related("user")


def lock_administration(actor):
    group = Group.objects.select_for_update().get(name=FAMILY_GROUP)
    if member_role(actor) != FamilyMember.Role.ADMIN:
        raise PermissionDenied
    return group


def access_snapshot(member):
    return {"Роль": member.get_role_display(), "Доступ": "Разрешён" if member.user.is_active else "Приостановлен"}


@never_cache
@family_admin_required
@require_safe
def members(request):
    return render(request, "ledger/members.html", {"members": memberships().order_by("user__username")})


@never_cache
@family_admin_required
@require_http_methods(["GET", "POST"])
def member_create(request):
    form = InviteForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        with transaction.atomic():
            group = lock_administration(request.user)
            if form.is_valid():
                user = enroll_member(form, group, form.cleaned_data["role"] or FamilyMember.Role.EDITOR)
                AuditEvent.objects.create(
                    actor=request.user, action=AuditEvent.Action.MEMBER_CREATED,
                    subject=user.get_username(), after=access_snapshot(user.budget_membership),
                )
                messages.success(request, "Участник добавлен.")
                return redirect("ledger:members")
    return render(request, "ledger/member_form.html", {"form": form, "title": "Добавить участника"})


@never_cache
@family_admin_required
@require_http_methods(["GET", "POST"])
def member_access(request, pk):
    member = get_object_or_404(memberships(), pk=pk)
    initial = {
        "role": member.role, "active": member.user.is_active,
        "previous_role": member.role, "previous_active": member.user.is_active,
    }
    form = AccessForm(request.POST if request.method == "POST" else None, initial=initial)
    status = 200
    if form.is_valid():
        with transaction.atomic():
            lock_administration(request.user)
            member = get_object_or_404(memberships(), pk=pk)
            data = form.cleaned_data
            previous = (data["previous_role"], data["previous_active"])
            current = (member.role, member.user.is_active)
            proposed = (data["role"], data["active"])
            removes_admin = current == (FamilyMember.Role.ADMIN, True) and proposed != current
            if previous != current:
                retry = request.POST.copy()
                retry.update(previous_role=member.role, previous_active=str(member.user.is_active))
                form = AccessForm(retry)
                form.add_error(None, f"Доступ уже изменён. Текущая роль — {member.get_role_display()}.")
                status = 409
            elif removes_admin and not memberships().filter(role=FamilyMember.Role.ADMIN, user__is_active=True).exclude(pk=pk).exists():
                form.add_error("role", "В семье должен остаться хотя бы один администратор с доступом.")
            else:
                if proposed != current:
                    before = access_snapshot(member)
                    member.role, member.user.is_active = proposed
                    member.save(update_fields=["role"])
                    member.user.save(update_fields=["is_active"])
                    AuditEvent.objects.create(
                        actor=request.user, action=AuditEvent.Action.MEMBER_UPDATED,
                        subject=member.user.get_username(), before=before, after=access_snapshot(member),
                    )
                messages.success(request, "Доступ участника сохранён.")
                return redirect("ledger:members")
    return render(request, "ledger/member_form.html", {
        "form": form, "title": f"Доступ · {member.user.get_username()}",
    }, status=status)


@never_cache
@family_admin_required
@require_http_methods(["GET", "POST"])
def member_password(request, pk):
    member = get_object_or_404(memberships(), pk=pk)
    form = SetPasswordForm(member.user, request.POST if request.method == "POST" else None)
    if form.is_valid():
        with transaction.atomic():
            lock_administration(request.user)
            user = form.save()
            AuditEvent.objects.create(actor=request.user, action=AuditEvent.Action.PASSWORD_CHANGED, subject=user.get_username())
        if user.pk == request.user.pk:
            update_session_auth_hash(request, user)
        messages.success(request, "Пароль обновлён. Участник может войти с новым паролем.")
        return redirect("ledger:members")
    return render(request, "ledger/member_form.html", {
        "form": form, "title": f"Новый пароль · {member.user.get_username()}",
    })
