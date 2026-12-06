import uuid
from calendar import monthrange
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.models import Group
from django.db import IntegrityError, transaction
from django.db.models import F
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .forms import (
    CATALOG_DUPLICATE_NAME,
    CategoryForm,
    DayForm,
    FamilyMemberForm,
    IncomeTypeForm,
    OperationCreateForm,
    OperationEditForm,
    PaymentMethodForm,
    PeriodForm,
    VersionForm,
)
from .members import FAMILY_GROUP, enroll_member, family_required
from .models import Category, Operation, PaymentMethod
from .planning import planned_operations
from .reporting import summarize

NOUNS = {
    Operation.Kind.EXPENSE: "расход",
    Operation.Kind.INCOME: "доход",
    Operation.Kind.REFUND: "возврат",
}


def journal_url(day):
    return f"{reverse('ledger:expense-list')}?date={day.isoformat()}"


def journal_day(query):
    today = timezone.localdate()
    form = DayForm(query or None, initial={"date": today})
    day = form.cleaned_data["date"] if form.is_valid() else today
    return form, day


def operations_with_catalogs():
    return Operation.objects.select_related("category__parent", "income_type", "payment_method")


@never_cache
@family_required
@require_safe
def expense_list(request):
    date_form, day = journal_day(request.GET)
    records = list(operations_with_catalogs().filter(date=day))
    totals = summarize(records)
    return render(
        request,
        "ledger/expense_list.html",
        {
            "date_form": date_form,
            "day": day,
            "operations": records,
            "plans": planned_operations(day, day),
            "total": totals["expenses"],
            "totals": totals,
        },
    )


@never_cache
@family_required
@require_http_methods(["GET", "POST"])
def operation_create(request, kind=Operation.Kind.EXPENSE):
    _, day = journal_day(request.GET)
    fixed_date = timezone.localdate() if kind == Operation.Kind.REFUND else None
    if request.method == "POST":
        form = OperationCreateForm(request.POST, kind=kind, fixed_date=fixed_date)
        if form.is_valid():
            record, created = Operation.objects.get_or_create(
                submission_id=form.cleaned_data["submission_id"],
                defaults=form.operation_data(),
            )
            if created:
                messages.success(request, "Операция добавлена.")
            else:
                messages.info(request, "Эта операция уже была сохранена.")
            return redirect(journal_url(record.date))
    else:
        form = OperationCreateForm(
            kind=kind,
            fixed_date=fixed_date,
            initial={"date": day, "submission_id": uuid.uuid4()},
        )
    return render(
        request,
        "ledger/expense_form.html",
        {"form": form, "title": f"Добавить {NOUNS[kind]}", "back_url": journal_url(day)},
    )


@never_cache
@family_required
@require_http_methods(["GET", "POST"])
def expense_edit(request, pk):
    records = operations_with_catalogs()
    record = records.filter(pk=pk).first()
    kind = record.kind if record else request.POST.get("operation_kind", Operation.Kind.EXPENSE)
    if kind not in NOUNS:
        kind = Operation.Kind.EXPENSE
    status = 200
    latest = None

    if request.method == "GET":
        if record is None:
            raise Http404
        form = OperationEditForm(
            kind=kind,
            record=record,
            initial={
                "date": record.date,
                "amount": record.amount,
                "category": record.category_id,
                "income_type": record.income_type_id,
                "payment_method": record.payment_method_id,
                "comment": record.comment,
                "version": record.version,
            },
        )
    else:
        form = OperationEditForm(request.POST, kind=kind, record=record)
        if record is None:
            status = 409
        elif form.is_valid():
            updated = Operation.objects.filter(pk=pk, version=form.cleaned_data["version"]).update(
                **form.operation_data(),
                version=F("version") + 1,
            )
            if updated:
                messages.success(request, "Изменения сохранены.")
                return redirect(journal_url(form.cleaned_data["date"]))

            latest = records.filter(pk=pk).first()
            status = 409
            if latest is not None:
                retry_data = request.POST.copy()
                retry_data["version"] = latest.version
                form = OperationEditForm(retry_data, kind=kind, record=latest)
            else:
                record = None

    day = record.date if record is not None else timezone.localdate()
    return render(
        request,
        "ledger/expense_form.html",
        {
            "form": form,
            "title": f"Изменить {NOUNS[kind]}",
            "back_url": journal_url(day),
            "latest": latest,
            "gone": record is None,
        },
        status=status,
    )


@never_cache
@family_required
@require_http_methods(["GET", "POST"])
def expense_delete(request, pk):
    records = operations_with_catalogs()
    record = records.filter(pk=pk).first()
    status = 200
    conflict = False

    if request.method == "GET":
        if record is None:
            raise Http404
        form = VersionForm(initial={"version": record.version})
    else:
        form = VersionForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                current = Operation.objects.select_for_update().filter(pk=pk).first()
                if current is not None and current.version == form.cleaned_data["version"]:
                    current.delete()
                    messages.success(request, "Операция удалена.")
                    return redirect(journal_url(current.date))

            record = records.filter(pk=pk).first()
            status = 409
            conflict = True
            if record is not None:
                form = VersionForm(initial={"version": record.version})

    day = record.date if record is not None else timezone.localdate()
    return render(
        request,
        "ledger/expense_delete.html",
        {
            "record": record,
            "form": form,
            "conflict": conflict,
            "back_url": journal_url(day),
        },
        status=status,
    )


@never_cache
@family_required
@require_safe
def report(request):
    today = timezone.localdate()
    initial = {
        "first": today.replace(day=1),
        "last": today.replace(day=monthrange(today.year, today.month)[1]),
    }
    form = PeriodForm(request.GET or None, initial=initial)
    if form.is_bound and not form.is_valid():
        totals = None
    else:
        period = form.cleaned_data if form.is_bound else initial
        totals = summarize(
            operations_with_catalogs().filter(date__range=(period["first"], period["last"]))
        )
    return render(request, "ledger/report.html", {"form": form, "totals": totals})


CATALOGS = {
    "categories": {
        "title": "Категории расходов",
        "description": "Основные категории и подкатегории",
        "item_label": "категорию",
        "new_label": "Новая категория",
        "name_label": "Название категории",
        "form": CategoryForm,
    },
    "payments": {
        "title": "Платёжные средства",
        "description": "Карты и наличные",
        "item_label": "платёжное средство",
        "new_label": "Новое платёжное средство",
        "name_label": "Название платёжного средства",
        "kinds": PaymentMethod.Kind.choices,
        "form": PaymentMethodForm,
    },
    "incomes": {
        "title": "Виды доходов",
        "description": "Зарплата, премии и другие поступления",
        "item_label": "вид дохода",
        "new_label": "Новый вид дохода",
        "name_label": "Название вида дохода",
        "form": IncomeTypeForm,
    },
}


def catalog_list_url(catalog, *, query="", focus=None):
    url = reverse("ledger:catalog-list", args=[catalog])
    filters = {"q": query} if query else {}
    if focus is not None and catalog == "categories":
        filters["category"] = focus
    if filters:
        url += f"?{urlencode(filters)}"
    if focus is not None:
        anchor = "category" if catalog == "categories" else "catalog-item"
        url += f"#{anchor}-{focus}"
    return url


def catalog_query(request):
    return request.GET.get("q", "").strip()[:200]


def catalog_search_text(value):
    return value.casefold().replace("ё", "е")


@never_cache
@family_required
@require_http_methods(["GET", "HEAD", "POST"])
def catalogs(request):
    if request.method == "POST":
        return catalog_item(request, "payments")
    expanded_category = request.GET.get("category", "")
    if expanded_category.isascii() and expanded_category.isdecimal():
        return redirect(catalog_list_url("categories", focus=expanded_category))
    return render(request, "ledger/catalogs.html", {"catalogs": CATALOGS})


@never_cache
@family_required
@require_safe
def catalog_list(request, catalog):
    definition = CATALOGS.get(catalog)
    if definition is None:
        raise Http404
    query = catalog_query(request)
    words = catalog_search_text(query).split()

    def matches(name):
        normalized = catalog_search_text(name)
        return all(word in normalized for word in words)

    roots = []
    if catalog == "categories":
        expanded_category = request.GET.get("category", "")
        roots = list(Category.objects.filter(parent__isnull=True).prefetch_related("children"))
        items = []
        for category in roots:
            children = [child for child in category.children.all() if matches(f"{category.name} {child.name}")]
            if children or matches(category.name):
                items.append({
                    "category": category,
                    "children": children,
                    "expanded": bool(query) or str(category.pk) == expanded_category,
                })
    else:
        model = definition["form"]._meta.model
        items = [item for item in model.objects.all() if matches(item.name)]

    return render(request, "ledger/catalog_list.html", {
        "catalog": catalog,
        "catalogs": CATALOGS,
        "definition": definition,
        "items": items,
        "roots": roots,
        "query": query,
    })


def save_catalog_form(form):
    try:
        with transaction.atomic():
            return form.save()
    except IntegrityError as error:
        constraint = getattr(getattr(error.__cause__, "diag", None), "constraint_name", None)
        if constraint in {"unique_root_category", "unique_subcategory"}:
            form.add_error("name", CategoryForm.duplicate_name_message)
        elif constraint in {"ledger_paymentmethod_name_key", "ledger_incometype_name_key"}:
            form.add_error("name", CATALOG_DUPLICATE_NAME)
        else:
            raise
        return None


def category_tree_fragments(request, category, context, *, created):
    parent_changed = category.parent_id and request.POST.get("tree_parent", "") != str(category.parent_id)
    if not created and not parent_changed:
        return {}
    context["category"] = category
    context["roots"] = Category.objects.filter(parent__isnull=True)
    if created and category.parent_id:
        return {"row_html": render_to_string("ledger/category_tree_leaf.html", context, request=request)}
    context["branch"] = {
        "category": category.parent if parent_changed else category,
        "children": [category] if parent_changed else [],
        "expanded": bool(parent_changed),
    }
    fragment = render_to_string("ledger/category_tree_branch.html", context, request=request)
    return {"branch_html" if parent_changed else "row_html": fragment}


def catalog_inline_response(request, catalog, record, status=200):
    state = {"id": record.pk, "name": record.name, "active": record.active, "revision": record.revision}
    context = {"item": record, "catalog": catalog, "definition": CATALOGS[catalog]}
    created = status == 201
    if catalog == "categories":
        state["parent_id"] = record.parent_id
        state["parent_name"] = record.parent.name if record.parent_id else ""
        result = {"category": state, **category_tree_fragments(request, record, context, created=created)}
    else:
        if catalog == "payments":
            state["kind"] = record.kind
        result = {"record": state}
        if created:
            result["row_html"] = render_to_string("ledger/catalog_inline_item.html", context, request=request)
    if status == 409:
        result["message"] = f"Запись изменил другой участник. Сейчас сохранено «{record.name}»."
    return JsonResponse(result, status=status)


@never_cache
@family_required
@require_POST
@transaction.atomic
def catalog_inline_save(request, catalog, pk=None):
    definition = CATALOGS.get(catalog)
    if definition is None:
        raise Http404
    form_class = definition["form"]
    model = form_class._meta.model
    record = get_object_or_404(model.objects.select_for_update(), pk=pk) if pk is not None else None
    current_revision = record.revision if record else ""
    form = form_class(request.POST, instance=record)
    if form.is_valid():
        if record and request.POST.get("revision") != current_revision:
            if form.instance.revision == current_revision:
                return catalog_inline_response(request, catalog, record)
            record.refresh_from_db()
            return catalog_inline_response(request, catalog, record, status=409)
        saved = save_catalog_form(form)
        if saved is not None:
            return catalog_inline_response(request, catalog, saved, status=201 if pk is None else 200)
    field, errors = next(iter(form.errors.items()))
    return JsonResponse({"field": field, "message": str(errors[0])}, status=400)


@never_cache
@family_required
@require_http_methods(["GET", "POST"])
def catalog_item(request, catalog, pk=None, parent_pk=None):
    definition = CATALOGS.get(catalog)
    if definition is None:
        raise Http404
    form_class = definition["form"]
    label = definition["item_label"]
    record = get_object_or_404(form_class._meta.model, pk=pk) if pk is not None else None
    initial = None
    changing_parent = False
    focus = pk
    if catalog == "categories":
        if parent_pk is not None:
            parent = get_object_or_404(Category, pk=parent_pk, parent__isnull=True)
            initial = {"parent": parent.pk}
        if record:
            parent_pk = record.parent_id or record.pk
            changing_parent = bool(record.parent_id)
        if changing_parent or initial:
            label = "подкатегорию"
        focus = parent_pk
    back_url = catalog_list_url(catalog, query=catalog_query(request), focus=focus)

    form = form_class(
        request.POST if request.method == "POST" else None,
        instance=record,
        initial=initial,
    )
    if form.is_valid():
        saved = save_catalog_form(form)
        if saved is not None:
            messages.success(request, "Изменения сохранены.")
            focus = (saved.parent_id or saved.pk) if catalog == "categories" else saved.pk
            return redirect(catalog_list_url(catalog, focus=focus))
    action = "Изменить" if record else "Добавить"
    return render(
        request,
        "ledger/catalog_item.html",
        {
            "catalog": catalog,
            "definition": definition,
            "form": form,
            "title": f"{action} {label}",
            "back_url": back_url,
            "changing_parent": changing_parent,
        },
    )


@never_cache
@family_required
@require_safe
def members(request):
    group = Group.objects.get(name=FAMILY_GROUP)
    return render(
        request,
        "ledger/members.html",
        {"members": group.user_set.order_by("username")},
    )


@never_cache
@family_required
@require_http_methods(["GET", "POST"])
def member_create(request):
    form = FamilyMemberForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        enroll_member(form, Group.objects.get(name=FAMILY_GROUP))
        messages.success(request, "Участник добавлен.")
        return redirect("ledger:members")
    return render(request, "ledger/member_form.html", {"form": form})
