"""Manual PSX import input; dates follow Pakistan's market calendar timezone."""
from django import forms

from scraper.psx_downloader import market_date

MAX_FORM_BYTES = 16384


class PSXImportDateForm(forms.Form):
    market_date = forms.DateField(input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = market_date()
        self.fields['market_date'].initial = today
        self.fields['market_date'].widget.attrs['max'] = today.isoformat()

    def clean_market_date(self):
        value = self.cleaned_data['market_date']
        if value > market_date():
            raise forms.ValidationError('Future market dates cannot be imported.')
        return value


class PSXImportConfirmationForm(PSXImportDateForm):
    preview_token = forms.CharField(max_length=2048, widget=forms.HiddenInput)
    accept_partial = forms.BooleanField(required=True,
        label='Publish only verified eligible rows; I accept the displayed coverage limitations.')
