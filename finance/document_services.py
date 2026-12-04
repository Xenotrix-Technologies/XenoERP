import io
import re
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction
from django.utils import timezone


def _q2(val):
    return Decimal(str(val or '0.00')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _current_period_year(reset_mode, today=None):
    today = today or timezone.now().date()
    if reset_mode == 'financial_year':
        # Indian Financial Year: April 1 to March 31
        return today.year if today.month >= 4 else today.year - 1
    return today.year


def allocate_document_number(organization, doc_type='quotation'):
    """
    Concurrency-safe sequential document number generator.
    Never reuses deleted or cancelled document numbers.
    """
    from finance.models import DocumentSettings, Quotation
    from projects.models import Agreement

    with transaction.atomic():
        settings_obj, _ = DocumentSettings.objects.select_for_update().get_or_create(
            organization=organization,
            defaults={'company_name': organization.name or 'Xenotrix Technologies'}
        )
        reset_mode = getattr(settings_obj, 'numbering_reset', 'calendar_year') or 'calendar_year'
        period_year = _current_period_year(reset_mode)

        if reset_mode in ('calendar_year', 'financial_year'):
            if settings_obj.last_reset_year and settings_obj.last_reset_year != period_year:
                settings_obj.next_quotation_number = 1
                settings_obj.next_agreement_number = 1
            if settings_obj.last_reset_year != period_year:
                settings_obj.last_reset_year = period_year

        if doc_type == 'quotation':
            prefix = (settings_obj.quotation_prefix or 'XT-QT').strip().rstrip('/-')
            seq = max(1, int(settings_obj.next_quotation_number or 1))
            sep = '/' if '/' in prefix else '-'
            candidate = f"{prefix}{sep}{period_year}{sep}{seq:04d}"
            while Quotation.objects.filter(quotation_number=candidate).exists():
                seq += 1
                candidate = f"{prefix}{sep}{period_year}{sep}{seq:04d}"
            settings_obj.next_quotation_number = seq + 1
            settings_obj.save(update_fields=['next_quotation_number', 'last_reset_year', 'updated_at'])
            return candidate

        prefix = (settings_obj.agreement_prefix or 'XT-AGR').strip().rstrip('/-')
        seq = max(1, int(settings_obj.next_agreement_number or 1))
        sep = '/' if '/' in prefix else '-'
        candidate = f"{prefix}{sep}{period_year}{sep}{seq:04d}"
        while Agreement.objects.filter(agreement_number=candidate).exists():
            seq += 1
            candidate = f"{prefix}{sep}{period_year}{sep}{seq:04d}"
        settings_obj.next_agreement_number = seq + 1
        settings_obj.save(update_fields=['next_agreement_number', 'last_reset_year', 'updated_at'])
        return candidate


def recalculate_quotation_totals_v2(quotation):
    """
    Decimal-safe quotation calculation supporting item/overall discounts,
    tax-exclusive vs tax-inclusive pricing, CGST+SGST vs IGST, and additional charges.
    """
    items = quotation.items.filter(is_optional=False)

    subtotal = Decimal('0.00')
    item_discount_sum = Decimal('0.00')
    item_tax_sum = Decimal('0.00')
    one_time = Decimal('0.00')
    monthly = Decimal('0.00')
    yearly = Decimal('0.00')

    tax_mode = getattr(quotation, 'tax_mode', 'exclusive') or 'exclusive'

    for item in items:
        qty = Decimal(str(item.quantity or '1.00'))
        price = Decimal(str(item.unit_price or '0.00'))
        disc_val = Decimal(str(item.discount or '0.00'))
        tax_pct = Decimal(str(item.tax_rate or '0.00'))

        line_base = _q2(qty * price)
        if getattr(item, 'discount_type', 'fixed') in ['percentage', 'percent'] and disc_val > 0:
            line_disc = _q2((line_base * disc_val) / Decimal('100.00'))
        else:
            line_disc = _q2(disc_val)

        line_after_disc = max(Decimal('0.00'), line_base - line_disc)

        if tax_mode == 'inclusive' and tax_pct > 0:
            divisor = Decimal('1.00') + (tax_pct / Decimal('100.00'))
            pre_tax = _q2(line_after_disc / divisor)
            line_tax = _q2(line_after_disc - pre_tax)
            line_total = line_after_disc
        else:
            line_tax = _q2((line_after_disc * tax_pct) / Decimal('100.00'))
            line_total = _q2(line_after_disc + line_tax)

        item.line_total = line_total
        item.save(update_fields=['line_total'])

        subtotal += line_base
        item_discount_sum += line_disc
        item_tax_sum += line_tax

        ptype = (item.pricing_type or 'fixed').lower()
        if ptype == 'monthly':
            monthly += line_total
        elif ptype == 'yearly':
            yearly += line_total
        else:
            one_time += line_total

    for pkg in quotation.packages.all():
        pkg_price = _q2(pkg.price or '0.00')
        freq = (pkg.billing_frequency or '').lower()
        if freq == 'monthly':
            monthly += pkg_price
        elif freq == 'yearly':
            yearly += pkg_price
        else:
            one_time += pkg_price
        subtotal += pkg_price

    q_disc_type = quotation.discount_type or 'fixed'
    q_disc_rate = Decimal(str(quotation.discount_rate or '0.00'))
    q_disc_amt = Decimal(str(quotation.discount_amount or '0.00'))

    if q_disc_type in ['percentage', 'percent'] and q_disc_rate > 0:
        overall_disc = _q2(((subtotal - item_discount_sum) * q_disc_rate) / Decimal('100.00'))
        total_discount = item_discount_sum + max(Decimal('0.00'), overall_disc)
    elif q_disc_amt > 0:
        total_discount = max(item_discount_sum, _q2(q_disc_amt))
    else:
        total_discount = item_discount_sum

    taxable_amount = max(Decimal('0.00'), subtotal - total_discount)
    q_tax_rate = Decimal(str(quotation.tax_rate or '0.00'))

    if q_tax_rate > 0:
        if tax_mode == 'inclusive':
            divisor = Decimal('1.00') + (q_tax_rate / Decimal('100.00'))
            pre_tax = _q2(taxable_amount / divisor)
            total_tax = _q2(taxable_amount - pre_tax)
        else:
            total_tax = _q2((taxable_amount * q_tax_rate) / Decimal('100.00'))
    else:
        total_tax = item_tax_sum

    gst_type = getattr(quotation, 'gst_type', 'none') or 'none'
    if gst_type == 'cgst_sgst':
        half_tax = _q2(total_tax / Decimal('2.00'))
        quotation.cgst_amount = half_tax
        quotation.sgst_amount = _q2(total_tax - half_tax)
        quotation.igst_amount = Decimal('0.00')
    elif gst_type == 'igst':
        quotation.cgst_amount = Decimal('0.00')
        quotation.sgst_amount = Decimal('0.00')
        quotation.igst_amount = total_tax
    else:
        quotation.cgst_amount = Decimal('0.00')
        quotation.sgst_amount = Decimal('0.00')
        quotation.igst_amount = Decimal('0.00')

    add_charges = _q2(getattr(quotation, 'additional_charges', 0) or 0)
    if tax_mode == 'inclusive':
        grand_total = max(Decimal('0.00'), _q2(taxable_amount + add_charges))
    else:
        grand_total = max(Decimal('0.00'), _q2(taxable_amount + total_tax + add_charges))

    quotation.subtotal = _q2(subtotal)
    quotation.discount_amount = _q2(total_discount)
    quotation.tax_amount = _q2(total_tax)
    quotation.grand_total = grand_total
    quotation.one_time_total = _q2(one_time)
    quotation.monthly_recurring_total = _q2(monthly)
    quotation.yearly_recurring_total = _q2(yearly)
    quotation.save()

    for stage in quotation.payment_stages.all():
        if stage.percentage and stage.percentage > 0:
            stage.amount = _q2((grand_total * Decimal(str(stage.percentage))) / Decimal('100.00'))
            stage.save(update_fields=['amount'])

    return quotation


VARIABLE_PATTERN = re.compile(r'\{\{\s*([a-zA-Z0-9_]+)\s*\}\}')


def validate_template_variables(text, context_dict):
    """Return list of unresolved {{variable}} names if any are missing from context_dict."""
    if not text:
        return []
    found = set(VARIABLE_PATTERN.findall(text))
    missing = [var for var in sorted(found) if context_dict.get(var) in (None, '')]
    return missing


def render_document_variables(text, context_dict):
    """Replace {{variable}} placeholders with values from context_dict."""
    if not text:
        return ''
    def _repl(match):
        key = match.group(1)
        val = context_dict.get(key)
        return str(val) if val is not None else match.group(0)
    return VARIABLE_PATTERN.sub(_repl, text)


def build_document_variable_context(doc_settings, quotation=None, agreement=None):
    ctx = {
        'company_name': (doc_settings.legal_name or doc_settings.company_name) if doc_settings else 'Xenotrix Technologies',
        'company_address': doc_settings.address if doc_settings else '',
        'company_email': doc_settings.email if doc_settings else '',
        'company_phone': doc_settings.phone if doc_settings else '',
    }
    if quotation:
        ctx.update({
            'client_name': quotation.client_name,
            'client_company': quotation.company_name or quotation.client_name,
            'client_email': quotation.email or '',
            'client_address': quotation.address or '',
            'quotation_number': quotation.quotation_number,
            'quotation_date': quotation.date.strftime('%Y-%m-%d') if quotation.date else '',
            'quotation_expiry': quotation.valid_until.strftime('%Y-%m-%d') if quotation.valid_until else '',
            'project_name': quotation.project.title if quotation.project else quotation.project_title,
            'total_amount': f"{quotation.subtotal:.2f}",
            'tax_amount': f"{quotation.tax_amount:.2f}",
            'grand_total': f"{quotation.grand_total:.2f}",
            'payment_terms': quotation.payment_terms_summary or '',
        })
    if agreement:
        ctx.update({
            'client_name': agreement.client_name,
            'client_company': agreement.company_name or agreement.client_name,
            'client_email': agreement.client_email or '',
            'client_address': agreement.client_address or '',
            'agreement_number': agreement.agreement_number,
            'project_name': agreement.project.title if agreement.project else (agreement.project_name or ''),
            'project_start_date': agreement.start_date.strftime('%Y-%m-%d') if agreement.start_date else '',
            'project_end_date': agreement.end_date.strftime('%Y-%m-%d') if agreement.end_date else '',
            'grand_total': f"{agreement.total_value:.2f}",
            'total_amount': f"{agreement.total_value:.2f}",
            'payment_terms': agreement.payment_terms_text or agreement.payment_cycle or '',
        })
    return ctx


def generate_pdf_bytes(html_string):
    """Render an HTML string to PDF bytes using xhtml2pdf."""
    from xhtml2pdf import pisa
    buffer = io.BytesIO()
    pisa_status = pisa.CreatePDF(io.StringIO(html_string), dest=buffer, encoding='utf-8')
    if pisa_status.err:
        return None
    return buffer.getvalue()
