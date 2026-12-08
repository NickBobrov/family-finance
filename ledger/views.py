from urllib.parse import urlencode

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .forms import (
    CATALOG_DUPLICATE_NAME,
    CategoryForm,
    IncomeTypeForm,
    PaymentMethodForm,
)
from .members import EDIT_ROLES, family_edit_required, family_required
from .models import Category, PaymentBalance, PaymentMethod, PaymentTransfer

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


def catalog_list_url(catalog, *, query="", focus=None, confirm_delete=None):
    url = reverse("ledger:catalog-list", args=[catalog])
    filters = {"q": query} if query else {}
    if focus is not None and catalog == "categories":
        filters["category"] = focus
    if confirm_delete is not None:
        filters["confirm_delete"] = confirm_delete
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
    model = definition["form"]._meta.model
    confirmation = request.GET.get("confirm_delete", "")
    target = None
    if request.family_role in EDIT_ROLES and confirmation.isascii() and confirmation.isdecimal() and len(confirmation) <= 19:
        target = model.objects.filter(pk=confirmation).first()
    delete_target = target.pk if target is not None else None

    def matches(name):
        normalized = catalog_search_text(name)
        return all(word in normalized for word in words)

    roots = []
    if catalog == "categories":
        expanded_category = request.GET.get("category", "")
        roots = list(Category.objects.filter(parent__isnull=True).prefetch_related("children"))
        items = []
        for category in roots:
            children = [
                child for child in category.children.all()
                if child.pk == delete_target or matches(f"{category.name} {child.name}")
            ]
            if children or category.pk == delete_target or matches(category.name):
                items.append({
                    "category": category,
                    "children": children,
                    "expanded": bool(query) or str(category.pk) == expanded_category,
                })
    else:
        items = [item for item in model.objects.all() if item.pk == delete_target or matches(item.name)]

    return render(request, "ledger/catalog_list.html", {
        "catalog": catalog,
        "catalogs": CATALOGS,
        "definition": definition,
        "items": items,
        "roots": roots,
        "query": query,
        "delete_target": delete_target,
        "delete_dependencies": catalog_dependencies(target) if target is not None else [],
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
    context = {"item": record, "catalog": catalog, "definition": CATALOGS[catalog], "query": catalog_query(request)}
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
@family_edit_required
@require_POST
@transaction.atomic
def catalog_inline_save(request, catalog, pk=None):
    definition = CATALOGS.get(catalog)
    if definition is None:
        raise Http404
    form_class = definition["form"]
    model = form_class._meta.model
    record = model.objects.select_for_update().filter(pk=pk).first() if pk is not None else None
    if pk is not None and record is None:
        return JsonResponse({"field": "name", "message": "Эта запись уже удалена."}, status=404)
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
@family_edit_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def catalog_item(request, catalog, pk=None, parent_pk=None):
    definition = CATALOGS.get(catalog)
    if definition is None:
        raise Http404
    form_class = definition["form"]
    label = definition["item_label"]
    records = form_class._meta.model.objects.all()
    if pk is not None and request.method == "POST":
        records = records.select_for_update()
    record = get_object_or_404(records, pk=pk) if pk is not None else None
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


def catalog_dependencies(record):
    relations = [
        ("Операции в журнале", record.operation_set.all()),
        ("Плановые правила", record.planrule_set.all()),
    ]
    if isinstance(record, Category):
        relations.extend([
            ("Подкатегории", record.children.all()),
            ("Лимиты по категориям", record.categorylimit_set.all()),
        ])
    elif isinstance(record, PaymentMethod):
        relations.extend([
            ("Остатки", PaymentBalance.objects.filter(payment_method=record)),
            ("Переводы", PaymentTransfer.objects.filter(Q(source=record) | Q(destination=record))),
        ])
    return [label for label, rows in relations if rows.exists()]


@never_cache
@family_edit_required
@require_http_methods(["GET", "HEAD", "POST"])
def catalog_delete(request, catalog, pk):
    definition = CATALOGS.get(catalog)
    if definition is None:
        raise Http404
    records = definition["form"]._meta.model.objects.all()
    query = catalog_query(request)
    as_json = request.headers.get("Accept") == "application/json"
    conflict = ""
    if request.method == "POST":
        try:
            with transaction.atomic():
                record = records.select_for_update().filter(pk=pk).first()
                parent_id = getattr(record, "parent_id", None)
                if record is not None:
                    if request.POST.get("revision") == record.revision:
                        record.delete()
                    else:
                        conflict = "Другой участник изменил запись. Проверьте её перед удалением."
        except ProtectedError:
            conflict = "У записи есть связанные данные."
        except IntegrityError as error:
            if getattr(error.__cause__, "sqlstate", None) != "23503":
                raise
            conflict = "Появились связанные данные. Проверьте запись перед удалением."
        else:
            if not conflict:
                message = "Запись удалена." if record is not None else "Запись уже удалена."
                if as_json:
                    return JsonResponse({"deleted": True, "message": message})
                messages.add_message(request, messages.SUCCESS if record is not None else messages.INFO, message)
                return redirect(catalog_list_url(catalog, query=query, focus=parent_id))

    record = records.filter(pk=pk).first()
    if record is None:
        message = "Запись уже удалена."
        if as_json:
            return JsonResponse({"deleted": True, "message": message})
        messages.info(request, message)
        return redirect(catalog_list_url(catalog, query=query))
    parent_id = getattr(record, "parent_id", None)
    if not as_json:
        if conflict:
            messages.warning(request, conflict)
        return redirect(catalog_list_url(catalog, query=query, focus=parent_id or pk, confirm_delete=pk))

    title = f"Удалить {'подкатегорию' if parent_id else definition['item_label']}"
    status = 409 if request.method == "POST" else 200
    return JsonResponse({
        "title": title,
        "name": str(record),
        "revision": record.revision,
        "dependencies": catalog_dependencies(record),
        "message": conflict,
    }, status=status)
