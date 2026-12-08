from django import forms

from .forms import amount_field, date_field, payment_method_field
from .models import PaymentMethod
from .reporting import ZERO


class PaymentBalanceForm(forms.Form):
    revision = forms.CharField(widget=forms.HiddenInput, max_length=64)
    submission_id = forms.UUIDField(widget=forms.HiddenInput)
    credit_limit = forms.DecimalField(
        label="Кредитный лимит, ₽", max_digits=12, decimal_places=2, min_value=ZERO,
        localize=True, widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "0,00"}),
    )
    amount = forms.DecimalField(
        label="Текущий остаток, ₽", max_digits=12, decimal_places=2,
        localize=True, widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "0,00"}),
    )

    def __init__(self, *args, method, **kwargs):
        super().__init__(*args, **kwargs)
        if method.kind == PaymentMethod.Kind.CREDIT:
            self.fields["amount"].label = "Доступно на карте, ₽"
            self.fields["amount"].help_text = "При долге выше лимита укажите сумму превышения со знаком минус."
        else:
            self.fields.pop("credit_limit")


class TransferForm(forms.Form):
    date = date_field()
    source = payment_method_field()
    destination = payment_method_field()
    amount = amount_field()
    comment = forms.CharField(
        label="Комментарий", max_length=250, required=False, widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["source"].label = "Откуда"
        self.fields["destination"].label = "Куда"
        for field in ("source", "destination"):
            self.fields[field].queryset = PaymentMethod.objects.all()

    def clean(self):
        data = super().clean()
        if data.get("source") and data.get("source") == data.get("destination"):
            self.add_error("destination", "Выберите другое платёжное средство.")
        return data

    def transfer_data(self):
        return {key: self.cleaned_data[key] for key in ("date", "source", "destination", "amount", "comment")}


class TransferCreateForm(TransferForm):
    submission_id = forms.UUIDField(widget=forms.HiddenInput)


class TransferEditForm(TransferForm):
    version = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
