from django import forms

from .models import MarketDataSourcePriority


class MarketDataSourcePriorityForm(forms.Form):
    priority = forms.ChoiceField(
        choices=MarketDataSourcePriority.Priority.choices,
        widget=forms.RadioSelect,
        required=True,
    )
