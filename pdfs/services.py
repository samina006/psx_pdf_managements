import logging
from decimal import Decimal

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from scraper.models import ComparisonResult

from .models import AlertHistory, AlertSetting, ClientCompany, CompanySettings, WatchlistEntry


logger = logging.getLogger(__name__)


def dispatch_market_alerts(pdf_document):
    """Create isolated client alerts after processing; email errors never abort processing."""
    comparisons = list(
        ComparisonResult.objects.filter(current_pdf=pdf_document, status="EXISTING")
        .exclude(previous_price__isnull=True)
        .exclude(current_price__isnull=True)
    )
    if not comparisons:
        return 0

    created_count = 0
    for company in ClientCompany.objects.filter(user__is_active=True).select_related("user"):
        try:
            company_settings = company.settings
        except CompanySettings.DoesNotExist:
            continue

        settings_by_type = {
            item.alert_type: item
            for item in company.alert_settings.filter(enabled=True)
        }
        price_setting = settings_by_type.get(AlertSetting.PRICE_CHANGE)
        watchlist_setting = settings_by_type.get(AlertSetting.WATCHLIST_MOVEMENT)
        watchlist_symbols = set(
            WatchlistEntry.objects.filter(company=company).values_list("symbol", flat=True)
        )
        volume_setting = settings_by_type.get(AlertSetting.VOLUME_MOVEMENT)
        previous_pdf = comparisons[0].previous_pdf if comparisons else None
        previous_volumes = {
            item.symbol: item.volume
            for item in previous_pdf.extracted_companies.only("symbol", "volume")
        } if previous_pdf else {}
        current_volumes = {
            item.symbol: item.volume
            for item in pdf_document.extracted_companies.only("symbol", "volume")
        }

        for comparison in comparisons:
            previous_price = comparison.previous_price
            current_price = comparison.current_price
            if previous_price in (None, Decimal("0")) or current_price is None:
                continue
            change_percent = ((current_price - previous_price) / previous_price) * Decimal("100")
            setting = None
            alert_type = None
            if (
                watchlist_setting
                and company_settings.watchlist_alerts
                and comparison.symbol in watchlist_symbols
                and abs(change_percent) >= watchlist_setting.threshold
            ):
                setting = watchlist_setting
                alert_type = AlertSetting.WATCHLIST_MOVEMENT
            elif price_setting and abs(change_percent) >= price_setting.threshold:
                setting = price_setting
                alert_type = AlertSetting.PRICE_CHANGE
            elif volume_setting:
                previous_volume = previous_volumes.get(comparison.symbol)
                current_volume = current_volumes.get(comparison.symbol)
                if previous_volume not in (None, 0) and current_volume is not None:
                    volume_change = (
                        (Decimal(current_volume) - Decimal(previous_volume))
                        / Decimal(previous_volume)
                    ) * Decimal("100")
                    if abs(volume_change) >= volume_setting.threshold:
                        setting = volume_setting
                        alert_type = AlertSetting.VOLUME_MOVEMENT
                        change_percent = volume_change
            if setting is None:
                continue

            if alert_type == AlertSetting.VOLUME_MOVEMENT:
                message = (
                    f"{comparison.symbol} ({comparison.company_name}) volume moved from "
                    f"{previous_volumes.get(comparison.symbol):,} to {current_volumes.get(comparison.symbol):,} "
                    f"({change_percent:+.2f}%)."
                )
            else:
                message = (
                    f"{comparison.symbol} ({comparison.company_name}) moved from "
                    f"PKR {previous_price:.2f} to PKR {current_price:.2f} "
                    f"({change_percent:+.2f}%)."
                )
            alert = AlertHistory.objects.create(
                company=company,
                alert_type=alert_type,
                symbol=comparison.symbol,
                message=message,
                triggered_value=change_percent,
                threshold=setting.threshold,
                email_status=AlertHistory.EMAIL_PENDING,
            )
            created_count += 1

            recipient = company.user.email.strip()
            if not company_settings.email_notifications or not recipient:
                alert.email_status = AlertHistory.EMAIL_SKIPPED
                alert.save(update_fields=["email_status"])
                continue
            try:
                send_mail(
                    subject=f"PSX Market Alert - {comparison.symbol}",
                    message=message,
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    recipient_list=[recipient],
                    fail_silently=False,
                )
                alert.email_status = AlertHistory.EMAIL_SENT
                alert.sent_at = timezone.now()
                alert.save(update_fields=["email_status", "sent_at"])
            except Exception as exc:
                logger.exception("Alert email failed for client company %s", company.pk)
                alert.email_status = AlertHistory.EMAIL_FAILED
                alert.email_error = f"{type(exc).__name__}: delivery failed"
                alert.save(update_fields=["email_status", "email_error"])
    return created_count
