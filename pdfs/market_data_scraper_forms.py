from django import forms

from .models import MarketDataSourcePriority
from scraper.psx_downloader import MAX_DOWNLOAD_BYTES, PSXError, market_date


class MarketDataSourcePriorityForm(forms.Form):
    priority = forms.ChoiceField(
        choices=MarketDataSourcePriority.Priority.choices,
        widget=forms.RadioSelect,
        required=True,
    )


class PSXArchiveUploadForm(forms.Form):
    market_date = forms.DateField(
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    archive = forms.FileField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = market_date()
        self.fields["market_date"].initial = today
        self.fields["market_date"].widget.attrs["max"] = today.isoformat()

    def clean_market_date(self):
        value = self.cleaned_data["market_date"]
        if value > market_date():
            raise forms.ValidationError("Future market dates cannot be imported.")
        return value

    def clean_archive(self):
        archive = self.cleaned_data["archive"]
        name = archive.name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if not name.lower().endswith(".z"):
            raise forms.ValidationError("Only an official PSX .Z archive is allowed.")
        if archive.size <= 0:
            raise forms.ValidationError("The selected PSX archive is empty.")
        if archive.size > MAX_DOWNLOAD_BYTES:
            raise forms.ValidationError("The PSX archive exceeds the 5 MB size limit.")
        try:
            header = archive.read(4)
            archive.seek(0)
        except OSError as exc:
            raise forms.ValidationError("The PSX archive could not be read.") from exc
        if not (header.startswith(b"PK\x03\x04") or header.startswith(b"\x1f\x8b")):
            raise forms.ValidationError("The selected file is not a recognized PSX archive.")
        return archive
