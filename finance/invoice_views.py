import json
import datetime
from django.utils import timezone
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.db import transaction
from django.db.models import Sum, Count, Q

from core.models import Organization, UserProfile
from core.permissions import page_permission_required
from core.utils import get_or_create_dynamic_statuses, log_audit_event
from leads.models import Lead
from .models import Invoice, InvoiceItem, InvoiceStatus, InvoicePayment, Income, FinancePaymentMethod


def _generate_invoice_number(organization, invoice_date=None):
    """Generate a unique invoice number formatted as INV-YYYYMMDD<6-digit sequence>."""
    if isinstance(invoice_date, str) and invoice_date:
        try:
            invoice_date = datetime.date.fromisoformat(invoice_date[:10])
        except ValueError:
            invoice_date = None
    date_obj = invoice_date or timezone.localdate()
    seq = Invoice.objects.filter(organization=organization).count() + 1
    while True:
        candidate = f"INV-{date_obj.strftime('%Y%m%d')}{seq:06d}"
        if not Invoice.objects.filter(invoice_number=candidate).exists():
            return candidate
        seq += 1


def get_user_profile(user):
    profile = UserProfile.objects.filter(user=user).first()
    if not profile:
        org = Organization.objects.first()
        if not org:
            org = Organization.objects.create(name='Xenotrix Technologies')
        profile = UserProfile.objects.create(user=user, organization=org)
    elif not profile.organization:
        org = Organization.objects.first()
        if not org:
            org = Organization.objects.create(name='Xenotrix Technologies')
        profile.organization = org
        profile.save(update_fields=['organization'])
    return profile


def get_invoice_stats(organization):
    invoices = Invoice.objects.filter(organization=organization)
    active_invoices = invoices.exclude(status__iexact='Cancelled')
    total_invoices = invoices.count()
    paid_invoices = active_invoices.filter(status__iexact='Paid').count()
    pending_invoices = active_invoices.filter(
        Q(status__iexact='Pending') | Q(status__iexact='Draft') | Q(status__iexact='Partial') | Q(status__iexact='Unpaid')
    ).count()
    overdue_invoices = active_invoices.filter(status__iexact='Overdue').count()

    total_amount = float(active_invoices.aggregate(total=Sum('grand_total'))['total'] or 0.00)

    paid_amount = 0.0
    pending_amount = 0.0
    overdue_amount = 0.0

    for inv in active_invoices:
        st = inv.status.strip().lower() if inv.status else ''
        if st == 'paid':
            paid_amount += float(inv.amount_paid if inv.amount_paid > 0 else inv.grand_total)
        else:
            paid_amount += float(inv.amount_paid or 0.0)
            due = float(inv.balance_due) if (inv.balance_due > 0 or inv.amount_paid > 0) else float(inv.grand_total)
            pending_amount += max(0.0, due)
            if st == 'overdue':
                overdue_amount += max(0.0, due)

    return {
        'total': total_invoices,
        'paid': paid_invoices,
        'pending': pending_invoices,
        'overdue': overdue_invoices,
        'total_amount': f"{total_amount:.2f}",
        'paid_amount': f"{paid_amount:.2f}",
        'pending_amount': f"{pending_amount:.2f}",
        'overdue_amount': f"{overdue_amount:.2f}",
    }


@login_required
@page_permission_required('finance_invoices')
def invoice_dashboard(request):
    user_profile = get_user_profile(request.user)
    organization = user_profile.organization
    
    invoices = Invoice.objects.filter(organization=organization).select_related('lead', 'project').order_by('-invoice_date')
    stats = get_invoice_stats(organization)
    
    current_month = timezone.now().month
    current_year = timezone.now().year
    monthly_revenue = Income.objects.filter(
        organization=organization, is_deleted=False, date__year=current_year, date__month=current_month
    ).aggregate(total=Sum('amount'))['total'] or 0.00
    invoice_statuses = get_or_create_dynamic_statuses(organization, 'invoices', InvoiceStatus)
    
    context = {
        'invoices': invoices,
        'total_invoices': stats['total'],
        'paid_invoices': stats['paid'],
        'pending_invoices': stats['pending'],
        'overdue_invoices': stats['overdue'],
        'total_amount': stats['total_amount'],
        'paid_amount': stats['paid_amount'],
        'pending_amount': stats['pending_amount'],
        'overdue_amount': stats['overdue_amount'],
        'monthly_revenue': monthly_revenue,
        'profile': user_profile,
        'invoice_statuses': invoice_statuses,
    }
    return render(request, 'finance/invoice_dashboard.html', context)


@login_required
@page_permission_required('finance_invoices')
def invoice_create(request):
    user_profile = get_user_profile(request.user)
    organization = user_profile.organization
    if request.method == 'POST' and not request.user.is_superuser and not user_profile.check_edit_permission('finance_invoices'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            raw_status = data.get('status')
            status_val = raw_status.strip() if raw_status else 'Pending'

            items, subtotal, total_tax, total_discount, extra_disc, ship, grand_total = _compute_invoice_totals(data)

            amount_paid = float(data.get('amount_paid') or 0)
            if status_val.lower() == 'cancelled':
                balance_due = 0.0
                initial_amount_paid = 0.0
            elif status_val.lower() == 'paid':
                if amount_paid == 0:
                    amount_paid = grand_total
                balance_due = 0.0
                initial_amount_paid = 0.0
            else:
                balance_due = max(0.0, round(grand_total - amount_paid, 2))
                if amount_paid > 0 and balance_due > 0 and status_val.lower() == 'pending':
                    status_val = 'Partial'
                initial_amount_paid = amount_paid

            lead_obj = None
            lead_id_val = data.get('lead_id')
            if lead_id_val:
                lead_obj = Lead.objects.filter(id=lead_id_val, organization=organization).first()
            if not lead_obj:
                cust_name = (data.get('customer_name') or '').strip()
                comp_name = (data.get('company_name') or '').strip()
                lead_obj = Lead.objects.filter(
                    organization=organization
                ).filter(
                    Q(company__iexact=comp_name) | Q(name__iexact=cust_name) | (Q(name__iexact=comp_name) if comp_name else Q(id=0))
                ).first()

            project_obj = None
            project_id_val = data.get('project_id')
            if project_id_val:
                from activities.models import Task
                project_obj = Task.objects.filter(id=project_id_val).filter(Q(organization=organization) | Q(lead__organization=organization)).first()

            quotation_obj = None
            quotation_id_val = data.get('quotation_id')
            if quotation_id_val:
                from .models import Quotation
                quotation_obj = Quotation.objects.filter(id=quotation_id_val, organization=organization).first()

            with transaction.atomic():
                invoice = Invoice.objects.create(
                    organization=organization,
                    lead=lead_obj,
                    project=project_obj,
                    quotation=quotation_obj,
                    customer_name=data.get('customer_name', ''),
                    company_name=data.get('company_name', ''),
                    phone_number=data.get('phone_number', ''),
                    email_address=data.get('email_address', ''),
                    billing_address=data.get('billing_address', ''),
                    gst_number=data.get('gst_number', ''),
                    invoice_number=data.get('invoice_number') or _generate_invoice_number(organization, data.get('invoice_date')),
                    invoice_date=data.get('invoice_date') or timezone.now().date(),
                    due_date=data.get('due_date') or timezone.now().date(),
                    status=status_val,
                    currency=data.get('currency', 'INR'),
                    subtotal=subtotal,
                    total_tax=total_tax,
                    total_discount=total_discount,
                    extra_discount=float(data.get('extra_discount') or 0),
                    shipping_charge=float(data.get('shipping_charge') or 0),
                    grand_total=grand_total,
                    amount_paid=amount_paid,
                    initial_amount_paid=initial_amount_paid,
                    balance_due=balance_due,
                    payment_method=data.get('payment_method', ''),
                    bank_account_details=data.get('bank_account_details', ''),
                    upi_id=data.get('upi_id', ''),
                    payment_notes=data.get('payment_notes', ''),
                    notes=data.get('notes', ''),
                    terms_conditions=data.get('terms_conditions', '')
                )
                
                for item in items:
                    InvoiceItem.objects.create(
                        invoice=invoice,
                        product_name=item.get('product_name', ''),
                        description=item.get('description', ''),
                        quantity=float(item.get('quantity') or 1),
                        unit_price=float(item.get('unit_price') or 0),
                        tax_percentage=float(item.get('tax_percentage') or 0),
                        discount_amount=float(item.get('discount_amount') or 0),
                        line_total=item.get('_calc_line_total', float(item.get('line_total') or 0))
                    )

                if amount_paid > 0 and status_val.lower() != 'cancelled':
                    pm_obj = FinancePaymentMethod.objects.filter(organization=organization, name__iexact=(invoice.payment_method or '')).first()
                    inc_obj = Income.objects.create(
                        organization=organization,
                        lead=lead_obj,
                        project=project_obj,
                        invoice=invoice,
                        date=invoice.invoice_date,
                        client_name=invoice.company_name or invoice.customer_name,
                        project_name=project_obj.title if project_obj else '',
                        payment_method=pm_obj,
                        amount=amount_paid,
                    )
                    InvoicePayment.objects.create(
                        organization=organization,
                        invoice=invoice,
                        income=inc_obj,
                        amount=amount_paid,
                        payment_date=invoice.invoice_date,
                        payment_method=invoice.payment_method or '',
                        notes='Initial payment recorded on invoice creation',
                        recorded_by=user_profile,
                    )
                log_audit_event(request, 'CREATE_INVOICE', 'finance', invoice, f"Created {invoice.invoice_number} for {invoice.grand_total}")
            
            return JsonResponse({'success': True, 'invoice_id': invoice.id})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})

    default_inv_number = _generate_invoice_number(organization)
    invoice_statuses = get_or_create_dynamic_statuses(organization, 'invoices', InvoiceStatus)
    
    return render(request, 'finance/invoice_form.html', {
        'profile': user_profile,
        'default_inv_number': default_inv_number,
        'today': timezone.now().date().isoformat(),
        'invoice_statuses': invoice_statuses,
    })


@login_required
@page_permission_required('finance_invoices')
def invoice_detail(request, invoice_id):
    user_profile = get_user_profile(request.user)
    invoice = get_object_or_404(Invoice, id=invoice_id, organization=user_profile.organization)
    payments = invoice.payments.all().order_by('-payment_date', '-created_at')
    
    return render(request, 'finance/invoice_detail.html', {
        'invoice': invoice,
        'payments': payments,
        'profile': user_profile
    })


def _compute_invoice_totals(data):
    """Server-side calculation of invoice item line totals, subtotal, tax, discount, and grand total."""
    items = data.get('items', [])
    extra_disc = float(data.get('extra_discount') or 0)
    ship = float(data.get('shipping_charge') or 0)
    if items:
        calc_sub = 0.0
        calc_tax = 0.0
        calc_disc = 0.0
        for item in items:
            qty = float(item.get('quantity') or 1)
            unit_p = float(item.get('unit_price') or 0)
            disc = float(item.get('discount_amount') or 0)
            tax_p = float(item.get('tax_percentage') or 0)
            base = max(0.0, qty * unit_p - disc)
            tax_amt = round(base * (tax_p / 100.0), 2)
            item['_calc_line_total'] = round(base + tax_amt, 2)
            calc_sub += qty * unit_p
            calc_disc += disc
            calc_tax += tax_amt
        subtotal = round(calc_sub, 2)
        total_tax = round(calc_tax, 2)
        total_discount = round(calc_disc, 2)
        grand_total = max(0.0, round(subtotal - total_discount - extra_disc + total_tax + ship, 2))
    else:
        subtotal = round(float(data.get('subtotal') or 0), 2)
        total_tax = round(float(data.get('total_tax') or 0), 2)
        total_discount = round(float(data.get('total_discount') or 0), 2)
        grand_total = max(0.0, round(subtotal - total_discount - extra_disc + total_tax + ship, 2))
    return items, subtotal, total_tax, total_discount, extra_disc, ship, grand_total


@login_required
@page_permission_required('finance_invoices')
def invoice_edit(request, invoice_id):
    user_profile = get_user_profile(request.user)
    organization = user_profile.organization
    if request.method == 'POST' and not request.user.is_superuser and not user_profile.check_edit_permission('finance_invoices'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    invoice = get_object_or_404(Invoice, id=invoice_id, organization=organization)
    
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            with transaction.atomic():
                invoice.customer_name = data.get('customer_name', '')
                invoice.company_name = data.get('company_name', '')
                invoice.phone_number = data.get('phone_number', '')
                invoice.email_address = data.get('email_address', '')
                invoice.billing_address = data.get('billing_address', '')
                invoice.gst_number = data.get('gst_number', '')
                invoice.invoice_date = data.get('invoice_date') or invoice.invoice_date
                invoice.due_date = data.get('due_date') or invoice.due_date

                if 'project_id' in data:
                    pid = data.get('project_id')
                    if pid:
                        from activities.models import Task
                        invoice.project = Task.objects.filter(id=pid).filter(Q(organization=organization) | Q(lead__organization=organization)).first()
                    else:
                        invoice.project = None

                raw_status = data.get('status')
                if raw_status:
                    invoice.status = raw_status.strip()

                items, subtotal, total_tax, total_discount, extra_disc, ship, grand_total = _compute_invoice_totals(data)
                invoice.subtotal = subtotal
                invoice.total_tax = total_tax
                invoice.total_discount = total_discount
                invoice.extra_discount = extra_disc
                invoice.shipping_charge = ship
                invoice.grand_total = grand_total

                recorded_payments_sum = round(float(invoice.payments.aggregate(total=Sum('amount'))['total'] or 0.0), 2)
                if 'amount_paid' in data:
                    requested_paid = max(0.0, round(float(data.get('amount_paid') or 0), 2))
                else:
                    requested_paid = recorded_payments_sum

                status_lower = (invoice.status or '').strip().lower()
                if status_lower == 'cancelled':
                    invoice.amount_paid = requested_paid
                    invoice.balance_due = 0.0
                elif status_lower == 'paid':
                    if (not invoice.initial_amount_paid or invoice.initial_amount_paid == 0) and requested_paid > 0 and requested_paid < grand_total:
                        invoice.initial_amount_paid = requested_paid
                    invoice.amount_paid = grand_total
                    invoice.balance_due = 0.0
                else:
                    invoice.amount_paid = min(requested_paid, grand_total) if grand_total > 0 else requested_paid
                    invoice.balance_due = max(0.0, round(grand_total - float(invoice.amount_paid), 2))
                    if invoice.amount_paid > 0 and invoice.balance_due == 0.0:
                        invoice.status = 'Paid'
                    elif invoice.amount_paid > 0 and invoice.balance_due > 0 and status_lower == 'pending':
                        invoice.status = 'Partial'
                    elif invoice.amount_paid == 0 and invoice.balance_due > 0 and status_lower == 'partial':
                        invoice.status = 'Pending'
                    invoice.initial_amount_paid = invoice.amount_paid

                # Keep InvoicePayment and linked Income records in sync with edited amount_paid
                target_paid = round(float(invoice.amount_paid or 0), 2)
                if status_lower != 'cancelled':
                    diff = round(target_paid - recorded_payments_sum, 2)
                    if diff > 0.009:
                        pm_name = (data.get('payment_method') or invoice.payment_method or '').strip()
                        pm_obj = FinancePaymentMethod.objects.filter(organization=organization, name__iexact=pm_name).first() if pm_name else None
                        inc_obj = Income.objects.create(
                            organization=organization,
                            lead=invoice.lead,
                            project=invoice.project,
                            invoice=invoice,
                            date=timezone.now().date(),
                            client_name=invoice.company_name or invoice.customer_name,
                            project_name=invoice.project.title if invoice.project else '',
                            payment_method=pm_obj,
                            amount=diff,
                        )
                        InvoicePayment.objects.create(
                            organization=organization,
                            invoice=invoice,
                            income=inc_obj,
                            amount=diff,
                            payment_date=timezone.now().date(),
                            payment_method=pm_name,
                            notes='Payment updated via invoice edit',
                            recorded_by=user_profile,
                        )
                    elif diff < -0.009:
                        to_reduce = abs(diff)
                        for pmt in invoice.payments.order_by('-payment_date', '-created_at', '-id'):
                            if to_reduce <= 0.009:
                                break
                            pmt_amt = round(float(pmt.amount or 0), 2)
                            if pmt_amt <= to_reduce + 0.009:
                                to_reduce = round(to_reduce - pmt_amt, 2)
                                if pmt.income:
                                    pmt.income.is_deleted = True
                                    pmt.income.deleted_at = timezone.now()
                                    pmt.income.deleted_by = request.user
                                    pmt.income.save(update_fields=['is_deleted', 'deleted_at', 'deleted_by'])
                                pmt.delete()
                            else:
                                new_pmt_amt = round(pmt_amt - to_reduce, 2)
                                pmt.amount = new_pmt_amt
                                pmt.save(update_fields=['amount'])
                                if pmt.income:
                                    pmt.income.amount = new_pmt_amt
                                    pmt.income.save(update_fields=['amount'])
                                to_reduce = 0.0

                invoice.payment_method = data.get('payment_method', '')
                invoice.bank_account_details = data.get('bank_account_details', '')
                invoice.upi_id = data.get('upi_id', '')
                invoice.payment_notes = data.get('payment_notes', '')
                invoice.notes = data.get('notes', '')
                invoice.terms_conditions = data.get('terms_conditions', '')
                
                if not invoice.lead:
                    cust_name = (data.get('customer_name') or '').strip()
                    comp_name = (data.get('company_name') or '').strip()
                    invoice.lead = Lead.objects.filter(
                        organization=organization
                    ).filter(
                        Q(company__iexact=comp_name) | Q(name__iexact=cust_name) | (Q(name__iexact=comp_name) if comp_name else Q(id=0))
                    ).first()

                invoice.save()
                
                invoice.items.all().delete()
                for item in items:
                    InvoiceItem.objects.create(
                        invoice=invoice,
                        product_name=item.get('product_name', ''),
                        description=item.get('description', ''),
                        quantity=float(item.get('quantity') or 1),
                        unit_price=float(item.get('unit_price') or 0),
                        tax_percentage=float(item.get('tax_percentage') or 0),
                        discount_amount=float(item.get('discount_amount') or 0),
                        line_total=item.get('_calc_line_total', float(item.get('line_total') or 0))
                    )
            log_audit_event(request, 'EDIT_INVOICE', 'finance', invoice, f"Updated {invoice.invoice_number} (Total: {invoice.grand_total})")
            return JsonResponse({'success': True, 'invoice_id': invoice.id})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})

    invoice_statuses = get_or_create_dynamic_statuses(organization, 'invoices', InvoiceStatus)
    
    return render(request, 'finance/invoice_form.html', {
        'profile': user_profile,
        'invoice': invoice,
        'invoice_statuses': invoice_statuses,
    })


@login_required
@page_permission_required('finance_invoices')
def invoice_delete(request, invoice_id):
    user_profile = get_user_profile(request.user)
    if not request.user.is_superuser and not user_profile.check_delete_permission('finance_invoices'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    invoice = get_object_or_404(Invoice, id=invoice_id, organization=user_profile.organization)
    
    if request.method == 'POST':
        log_audit_event(request, 'DELETE_INVOICE', 'finance', invoice, f"Deleted {invoice.invoice_number}")
        invoice.delete()
        return redirect('invoice_dashboard')
    
    return redirect('invoice_dashboard')


@login_required
@page_permission_required('finance_invoices')
def invoice_record_payment(request, invoice_id):
    """Record a partial or full payment on an invoice and sync a single Income record without duplication."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'POST required.'}, status=405)
    user_profile = get_user_profile(request.user)
    if not request.user.is_superuser and not user_profile.check_edit_permission('finance_invoices'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)

    org = user_profile.organization
    invoice = get_object_or_404(Invoice, id=invoice_id, organization=org)
    if (invoice.status or '').strip().lower() == 'cancelled':
        return JsonResponse({'success': False, 'error': 'Cannot record payment on a cancelled invoice.'}, status=400)

    try:
        data = json.loads(request.body) if request.content_type == 'application/json' else request.POST
        amount = float(data.get('amount') or 0)
    except (ValueError, TypeError, json.JSONDecodeError):
        return JsonResponse({'success': False, 'error': 'Invalid payment amount.'}, status=400)

    if amount <= 0:
        return JsonResponse({'success': False, 'error': 'Payment amount must be greater than zero.'}, status=400)

    remaining_due = max(0.0, round(float(invoice.grand_total or 0) - float(invoice.amount_paid or 0), 2))
    if float(invoice.grand_total or 0) > 0 and amount > remaining_due + 0.01:
        return JsonResponse({'success': False, 'error': f'Payment amount ({amount:.2f}) exceeds remaining balance due ({remaining_due:.2f}).'}, status=400)

    payment_date = data.get('payment_date') or timezone.now().date()
    payment_method = (data.get('payment_method') or invoice.payment_method or '').strip()
    reference_number = (data.get('reference_number') or '').strip()
    notes = (data.get('notes') or '').strip()

    with transaction.atomic():
        pm_obj = FinancePaymentMethod.objects.filter(organization=org, name__iexact=payment_method).first() if payment_method else None
        inc_obj = Income.objects.create(
            organization=org,
            lead=invoice.lead,
            project=invoice.project,
            invoice=invoice,
            date=payment_date,
            client_name=invoice.company_name or invoice.customer_name,
            project_name=invoice.project.title if invoice.project else '',
            payment_method=pm_obj,
            amount=amount,
        )
        payment = InvoicePayment.objects.create(
            organization=org,
            invoice=invoice,
            income=inc_obj,
            amount=amount,
            payment_date=payment_date,
            payment_method=payment_method,
            reference_number=reference_number or None,
            notes=notes or None,
            recorded_by=user_profile,
        )
        new_paid = round(float(invoice.amount_paid or 0) + amount, 2)
        grand_total = float(invoice.grand_total or 0)
        new_balance = max(0.0, round(grand_total - new_paid, 2))
        invoice.amount_paid = new_paid
        invoice.balance_due = new_balance
        invoice.status = 'Paid' if new_balance <= 0.0 else 'Partial'
        invoice.save(update_fields=['amount_paid', 'balance_due', 'status', 'updated_at'])

        log_audit_event(
            request,
            'RECORD_INVOICE_PAYMENT',
            'finance',
            invoice,
            f"Recorded payment {amount:.2f} (Payment #{payment.id}). New balance: {new_balance:.2f}"
        )

    stats = get_invoice_stats(org)
    return JsonResponse({
        'success': True,
        'payment_id': payment.id,
        'amount_paid': f"{float(invoice.amount_paid):.2f}",
        'balance_due': f"{float(invoice.balance_due):.2f}",
        'status': invoice.status,
        'stats': stats,
    })


@login_required
@page_permission_required('finance_invoices')
def invoice_update_status(request, invoice_id):
    if request.method == 'POST':
        user_profile = get_user_profile(request.user)
        if not request.user.is_superuser and not user_profile.check_edit_permission('finance_invoices'):
            return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
        invoice = get_object_or_404(Invoice, id=invoice_id, organization=user_profile.organization)
        try:
            data = json.loads(request.body)
            new_status = data.get('status')
            if new_status:
                new_status_str = new_status.strip()
                invoice.status = new_status_str
                update_fields = ['status']
                
                if new_status_str.lower() == 'cancelled':
                    invoice.balance_due = 0.00
                    update_fields.append('balance_due')
                elif new_status_str.lower() == 'paid':
                    if (not invoice.initial_amount_paid or invoice.initial_amount_paid == 0) and invoice.amount_paid > 0 and invoice.amount_paid < invoice.grand_total:
                        invoice.initial_amount_paid = invoice.amount_paid
                        update_fields.append('initial_amount_paid')
                    
                    remaining = max(0.0, float(invoice.grand_total or 0) - float(invoice.amount_paid or 0))
                    if remaining > 0 and not Income.objects.filter(invoice=invoice, is_deleted=False).exists():
                        pm_obj = FinancePaymentMethod.objects.filter(organization=user_profile.organization, name__iexact=(invoice.payment_method or '')).first()
                        inc_obj = Income.objects.create(
                            organization=user_profile.organization,
                            lead=invoice.lead,
                            project=invoice.project,
                            invoice=invoice,
                            date=timezone.now().date(),
                            client_name=invoice.company_name or invoice.customer_name,
                            project_name=invoice.project.title if invoice.project else '',
                            payment_method=pm_obj,
                            amount=remaining,
                        )
                        InvoicePayment.objects.create(
                            organization=user_profile.organization,
                            invoice=invoice,
                            income=inc_obj,
                            amount=remaining,
                            payment_date=timezone.now().date(),
                            payment_method=invoice.payment_method or '',
                            notes='Auto-recorded on marking invoice Paid',
                            recorded_by=user_profile,
                        )
                    invoice.amount_paid = invoice.grand_total
                    invoice.balance_due = 0.00
                    update_fields.extend(['amount_paid', 'balance_due'])
                
                invoice.save(update_fields=list(set(update_fields)))
                log_audit_event(request, 'UPDATE_INVOICE_STATUS', 'finance', invoice, f"Status changed to {invoice.status}")
                
                stats = get_invoice_stats(user_profile.organization)
                return JsonResponse({
                    'success': True,
                    'stats': stats,
                    'balance_due': f"{float(invoice.balance_due):.2f}",
                    'amount_paid': f"{float(invoice.amount_paid):.2f}",
                    'status': invoice.status
                })
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)})
    return JsonResponse({'success': False, 'error': 'Invalid request'})

