from django.urls import path

from . import plan_views, views
from .models import Operation

app_name = "ledger"

urlpatterns = [
    path("", views.expense_list, name="expense-list"),
    path("expenses/add/", views.operation_create, name="expense-create"),
    path("incomes/add/", views.operation_create, {"kind": Operation.Kind.INCOME}, name="income-create"),
    path("refunds/add/", views.operation_create, {"kind": Operation.Kind.REFUND}, name="refund-create"),
    path("expenses/<int:pk>/edit/", views.expense_edit, name="expense-edit"),
    path("expenses/<int:pk>/delete/", views.expense_delete, name="expense-delete"),
    path("catalogs/", views.catalogs, name="catalogs"),
    path("catalogs/<str:catalog>/", views.catalog_list, name="catalog-list"),
    path("catalogs/categories/tree/add/", views.catalog_inline_save, {"catalog": "categories"}, name="category-tree-create"),
    path("catalogs/categories/<int:pk>/tree/", views.catalog_inline_save, {"catalog": "categories"}, name="category-tree-edit"),
    path("catalogs/<str:catalog>/inline/add/", views.catalog_inline_save, name="catalog-inline-create"),
    path("catalogs/<str:catalog>/<int:pk>/inline/", views.catalog_inline_save, name="catalog-inline-edit"),
    path("catalogs/categories/<int:parent_pk>/children/add/", views.catalog_item, {"catalog": "categories"}, name="catalog-add-child"),
    path("catalogs/<str:catalog>/add/", views.catalog_item, name="catalog-create"),
    path("catalogs/<str:catalog>/<int:pk>/edit/", views.catalog_item, name="catalog-edit"),
    path("plans/", plan_views.plan_list, name="plan-list"),
    path("plans/add/", plan_views.plan_create, name="plan-create"),
    path("plans/<int:rule_pk>/edit/", plan_views.plan_edit, name="plan-edit"),
    path("plans/<int:rule_pk>/stop/", plan_views.plan_stop, name="plan-stop"),
    path("plans/<int:rule_pk>/<str:slot>/confirm/", plan_views.plan_confirm, name="plan-confirm"),
    path("plans/<int:rule_pk>/<str:slot>/skip/", plan_views.plan_skip, name="plan-skip"),
    path("calendar/", plan_views.calendar, name="calendar"),
    path("reports/", views.report, name="report"),
    path("members/", views.members, name="members"),
    path("members/add/", views.member_create, name="member-create"),
]
