import csv
import io
import json
from datetime import timedelta, datetime
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import unquote
from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse, HttpResponse
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.db.models import Q, Sum
from django.template.loader import render_to_string

from .models import (
    ClientStatus, ProjectStatus, Agreement, AgreementVersion,
    AgreementService, ClientResponsibility, Deliverable
)
from core.models import UserProfile, SystemNotification
from core.permissions import page_permission_required
from leads.models import Lead
from services.models import Service, infer_billing_type_for_service_name
from activities.models import Task, TaskFile, Activity, Event

# ── Clients Views ────────────────────────────────────────────────────────────

def _resolve_client_billing(lead, agreement, lead_services):
    """
    Determine whether a client's engagement is a recurring retainer ('monthly'/'yearly')
    or a single/milestone project ('one_time'/'milestone') without forcing every
    client into a monthly retainer.
    """
    explicit = (getattr(lead, 'billing_type', None) or 'auto').strip().lower()
    if explicit and explicit != 'auto':
        return explicit

    if agreement and agreement.payment_cycle:
        cycle = agreement.payment_cycle.strip().lower()
        if any(k in cycle for k in ('one-time', 'one time', 'single', 'fixed', 'project')):
            return 'one_time'
        if 'milestone' in cycle:
            return 'milestone'
        if 'year' in cycle or 'annual' in cycle:
            return 'yearly'
        if 'month' in cycle:
            # Respect monthly only if there is an actual monthly_fee or recurring service
            if agreement.monthly_fee and float(agreement.monthly_fee) > 0:
                return 'monthly'

    if lead_services:
        types = [s.effective_billing_type for s in lead_services]
        if 'monthly' in types:
            return 'monthly'
        if 'yearly' in types:
            return 'yearly'
        if 'milestone' in types:
            return 'milestone'
        if 'one_time' in types:
            return 'one_time'

    if agreement and agreement.service:
        return agreement.service.effective_billing_type
    if agreement and agreement.agreement_type:
        return infer_billing_type_for_service_name(agreement.agreement_type)

    return 'monthly'


@login_required
@page_permission_required('clients')
def clients_view(request):
    org = request.user.profile.organization
    services_qs = Service.objects.filter(organization=org)
    leads = Lead.objects.filter(organization=org, is_client=True).prefetch_related('services').order_by('-created_at')

    # Pre-index agreements for O(1) in-memory lookup to avoid N+1 queries
    agreements_by_lead = {}
    agreements_by_company = {}
    for agr in Agreement.objects.filter(organization=org).select_related('service'):
        if agr.lead_id:
            agreements_by_lead[agr.lead_id] = agr
        if agr.company_name:
            agreements_by_company[agr.company_name.strip().lower()] = agr

    clients_list = []
    total_mrr = 0.0
    total_contract_value = 0.0
    one_time_projects_value = 0.0
    active_count = 0
    active_recurring_count = 0
    one_time_clients_count = 0
    onboarding_count = 0
    paused_count = 0
    completed_count = 0

    for lead in leads:
        company_name = lead.company or lead.name
        total_val = float(lead.value or 0.0)
        paid_val = float(lead.paid_amount or 0.0)
        total_contract_value += total_val

        clean_comp = company_name.strip().lower() if company_name else ''
        agreement = agreements_by_lead.get(lead.id) or (agreements_by_company.get(clean_comp) if clean_comp else None)
        lead_services = list(lead.services.all())

        billing_type = _resolve_client_billing(lead, agreement, lead_services)
        is_recurring = billing_type in ('monthly', 'yearly')

        if is_recurring:
            monthly_retainer = float(agreement.monthly_fee) if agreement and agreement.monthly_fee else (
                round(total_val / 12, 2) if total_val > 50000 else total_val
            )
            if monthly_retainer == 0 and total_val > 0:
                monthly_retainer = total_val
            display_amount = monthly_retainer
            billing_label = 'ANNUAL RETAINER' if billing_type == 'yearly' else 'MONTHLY RETAINER'
            billing_period_label = '/ year' if billing_type == 'yearly' else '/ month'
            default_end_label = 'Annual Contract' if billing_type == 'yearly' else 'Perpetual Retainer'
        else:
            monthly_retainer = 0.0
            agr_val = float(agreement.total_value) if agreement and agreement.total_value else 0.0
            display_amount = total_val if total_val > 0 else agr_val
            billing_label = 'MILESTONE PROJECT' if billing_type == 'milestone' else 'ONE-TIME PROJECT'
            billing_period_label = 'Milestone-Based' if billing_type == 'milestone' else 'Single Payment'
            default_end_label = 'Milestone Schedule' if billing_type == 'milestone' else 'One-Time Payment'
            one_time_projects_value += display_amount
            one_time_clients_count += 1

        st = (lead.status or '').strip().lower()
        if st in ['completed']:
            status_tab = 'completed'
            completed_count += 1
        elif st in ['active', 'contracted', 'won']:
            status_tab = 'active'
            active_count += 1
            if is_recurring:
                total_mrr += monthly_retainer
                active_recurring_count += 1
        elif st in ['qualified', 'new', 'onboarding', 'proposal']:
            status_tab = 'onboarding'
            onboarding_count += 1
        else:
            status_tab = 'paused'
            paused_count += 1

        if lead.lifecycle_stage in ['Enterprise', 'Growth', 'Pro', 'Starter']:
            tier = lead.lifecycle_stage
        elif total_val >= 100000 or monthly_retainer >= 50000:
            tier = 'Enterprise'
        elif total_val >= 30000 or monthly_retainer >= 15000:
            tier = 'Growth'
        elif total_val >= 15000:
            tier = 'Pro'
        else:
            tier = 'Starter'

        services_list = [s.name for s in lead_services]
        if not services_list:
            if agreement and agreement.service:
                services_list.append(agreement.service.name)
            elif agreement and agreement.agreement_type:
                services_list.append(agreement.agreement_type.replace(' Agreement', ''))
            else:
                services_list.append('Digital Marketing')

        linked_tasks = Task.objects.filter(
            Q(lead=lead) | (Q(title__icontains=company_name) if company_name else Q(id=0)),
            organization=org
        ).order_by('-created_at')

        projects_data = []
        active_tasks_count = 0
        total_deliverables = 0
        completed_deliverables = 0

        for t in linked_tasks:
            if not t.completed:
                active_tasks_count += 1
            m_total = t.milestones.count()
            m_done = t.milestones.filter(completed=True).count()
            todos_total = t.todos.count()
            todos_done = t.todos.filter(completed=True).count()

            deliv_count = m_total + todos_total
            deliv_done = m_done + todos_done
            total_deliverables += deliv_count
            completed_deliverables += deliv_done

            projects_data.append({
                'id': t.id,
                'name': t.title,
                'description': t.description or '',
                'progress': t.progress or (int((deliv_done / deliv_count * 100)) if deliv_count > 0 else (100 if t.completed else 0)),
                'target_end_date': t.due_date.strftime('%Y-%m-%d') if t.due_date else '',
                'priority': t.priority,
                'status': t.status.name if t.status else ('Completed' if t.completed else 'In Progress'),
                'deliverables_done': deliv_done,
                'deliverables_total': deliv_count
            })

        overall_progress = int((completed_deliverables / total_deliverables * 100)) if total_deliverables > 0 else (100 if status_tab == 'completed' else (75 if status_tab == 'active' else 25))

        client_events = []
        for e in Event.objects.filter(
            Q(title__icontains=company_name) | Q(description__icontains=company_name) | Q(title__icontains=lead.name),
            organization=org
        ).order_by('start_time')[:6]:
            client_events.append({
                'id': e.id,
                'title': e.title,
                'start_time': e.start_time.strftime('%b %d, %Y • %I:%M %p') if e.start_time else '',
                'color': e.color or '#00BAFF',
                'description': e.description or ''
            })

        clients_list.append({
            'id': lead.id,
            'name': lead.name,
            'company': company_name,
            'email': lead.email or '',
            'phone': lead.phone_number or '',
            'status': lead.status,
            'status_tab': status_tab,
            'tier': tier,
            'billing_type': billing_type,
            'lead_billing_type': getattr(lead, 'billing_type', 'auto') or 'auto',
            'is_recurring': is_recurring,
            'billing_label': billing_label,
            'billing_period_label': billing_period_label,
            'display_amount': display_amount,
            'monthly_retainer': monthly_retainer,
            'contract_value': total_val,
            'paid_amount': paid_val,
            'services': services_list,
            'agreement_start_date': agreement.start_date.strftime('%b %d, %Y') if agreement and agreement.start_date else (lead.created_at.strftime('%b %d, %Y') if lead.created_at else ''),
            'agreement_end_date': agreement.end_date.strftime('%b %d, %Y') if agreement and agreement.end_date else default_end_label,
            'projects': projects_data,
            'projects_count': len(projects_data),
            'active_tasks_count': active_tasks_count,
            'deliverables_progress': overall_progress,
            'upcoming_events': client_events,
            'notes': lead.notes or ''
        })

    all_service_objs = list(services_qs)
    all_service_names = [s.name for s in all_service_objs]
    if not all_service_names:
        all_service_names = ['Digital Marketing', 'SEO Retainer', 'Website Development', 'Content Strategy', 'Social Media', 'E-Commerce']
    service_billing_map = {s.name: s.effective_billing_type for s in all_service_objs}
    for s_name in all_service_names:
        service_billing_map.setdefault(s_name, infer_billing_type_for_service_name(s_name))

    avg_retainer = round(total_mrr / active_recurring_count, 2) if active_recurring_count > 0 else 0.0

    context = {
        'clients': clients_list,
        'clients_json': json.dumps(clients_list, default=str),
        'services': all_service_names,
        'service_billing_map_json': json.dumps(service_billing_map),
        'metrics': {
            'total_clients': len(clients_list),
            'active_clients': active_count,
            'active_recurring_count': active_recurring_count,
            'one_time_clients_count': one_time_clients_count,
            'onboarding_clients': onboarding_count,
            'paused_clients': paused_count,
            'completed_clients': completed_count,
            'total_mrr': total_mrr,
            'one_time_projects_value': one_time_projects_value,
            'total_contract_value': total_contract_value,
            'avg_retainer': avg_retainer
        }
    }
    return render(request, 'clients.html', context)

@login_required
@page_permission_required('clients')
def quick_create_client_ajax(request):
    if request.method == 'POST':
        if not request.user.is_superuser and not request.user.profile.check_edit_permission('clients'):
            return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
        org = request.user.profile.organization
        name = request.POST.get('name', '').strip()
        company = request.POST.get('company', '').strip() or name
        email = request.POST.get('email', '').strip()
        phone = request.POST.get('phone', '').strip()
        status = request.POST.get('status', 'Active').strip()
        tier = request.POST.get('tier', 'Growth').strip()
        notes = request.POST.get('notes', '').strip()
        billing_type = (request.POST.get('billing_type') or 'auto').strip().lower()
        if billing_type not in ('auto', 'monthly', 'one_time', 'milestone', 'yearly'):
            billing_type = 'auto'

        try:
            entered_amount = float(request.POST.get('monthly_retainer', 0.0))
        except (ValueError, TypeError):
            entered_amount = 0.0

        if not name:
            return JsonResponse({'success': False, 'error': 'Client contact name is required.'})

        selected_services = request.POST.getlist('services[]') or request.POST.getlist('services')
        service_objs = []
        if selected_services:
            for s_name in selected_services:
                s_clean = s_name.strip()
                if s_clean:
                    inferred = infer_billing_type_for_service_name(s_clean)
                    service_obj, _ = Service.objects.get_or_create(
                        organization=org, name=s_clean, defaults={'billing_type': inferred}
                    )
                    service_objs.append(service_obj)

        effective_bt = billing_type
        if effective_bt == 'auto' and service_objs:
            types = [s.effective_billing_type for s in service_objs]
            effective_bt = 'monthly' if 'monthly' in types else ('yearly' if 'yearly' in types else types[0])

        if effective_bt in ('one_time', 'milestone', 'yearly'):
            lead_value = entered_amount if entered_amount > 0 else 0.0
        else:
            lead_value = entered_amount * 12 if entered_amount > 0 else 50000.0

        lead = Lead.objects.create(
            organization=org,
            name=name,
            company=company,
            email=email,
            phone_number=phone,
            status=status,
            stage='Won' if status.lower() in ['active', 'contracted'] else 'New',
            value=lead_value,
            is_client=True,
            billing_type=billing_type,
            lifecycle_stage=tier if tier in ['Enterprise', 'Growth', 'Pro', 'Starter'] else 'Growth',
            notes=notes
        )

        for service_obj in service_objs:
            lead.services.add(service_obj)

        return JsonResponse({
            'success': True,
            'message': f"Client '{company}' onboarded successfully.",
            'client_id': lead.id
        })

    return JsonResponse({'success': False, 'error': 'Invalid request method.'})

@login_required
@page_permission_required('clients')
def edit_client_ajax(request, client_id):
    if request.method == 'POST':
        if not request.user.is_superuser and not request.user.profile.check_edit_permission('clients'):
            return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
        org = request.user.profile.organization
        lead = get_object_or_404(Lead, id=client_id, organization=org)

        name = request.POST.get('name', '').strip()
        company = request.POST.get('company', '').strip()
        email = request.POST.get('email', '').strip()
        phone = request.POST.get('phone', '').strip()
        status = request.POST.get('status', '').strip()
        tier = request.POST.get('tier', '').strip()
        notes = request.POST.get('notes', '').strip()

        if name:
            lead.name = name
        old_company = lead.company
        if company:
            lead.company = company
        if 'email' in request.POST:
            lead.email = email or None
        if 'phone' in request.POST:
            lead.phone_number = phone
        if 'location' in request.POST:
            lead.location = request.POST.get('location', '').strip() or None
        if 'address' in request.POST:
            lead.address = request.POST.get('address', '').strip() or None
        if 'gstin' in request.POST:
            lead.gstin = request.POST.get('gstin', '').strip() or None
        if 'industry' in request.POST:
            lead.industry = request.POST.get('industry', '').strip() or None
        if 'website' in request.POST:
            lead.website = request.POST.get('website', '').strip() or None
        if 'client_category' in request.POST:
            lead.client_category = request.POST.get('client_category', '').strip() or None
        if 'account_manager_id' in request.POST:
            am_id = request.POST.get('account_manager_id', '').strip()
            lead.account_manager = UserProfile.objects.filter(id=am_id, organization=org).first() if am_id else None
        if status:
            lead.status = status
            if status.lower() in ['active', 'contracted']:
                lead.stage = 'Won'
        if tier in ['Enterprise', 'Growth', 'Pro', 'Starter']:
            lead.lifecycle_stage = tier
        if 'notes' in request.POST:
            lead.notes = notes
        if 'billing_type' in request.POST:
            bt = (request.POST.get('billing_type') or 'auto').strip().lower()
            if bt in ('auto', 'monthly', 'one_time', 'milestone', 'yearly'):
                lead.billing_type = bt

        selected_services = request.POST.getlist('services[]') or request.POST.getlist('services')
        if 'services[]' in request.POST or 'services' in request.POST:
            lead.services.clear()
            if selected_services:
                for s_name in selected_services:
                    s_clean = s_name.strip()
                    if s_clean:
                        inferred = infer_billing_type_for_service_name(s_clean)
                        service_obj, _ = Service.objects.get_or_create(
                            organization=org, name=s_clean, defaults={'billing_type': inferred}
                        )
                        lead.services.add(service_obj)

        agreements_qs = Agreement.objects.filter(
            Q(lead=lead) | (Q(company_name__iexact=lead.company) if lead.company else Q(id=0)),
            organization=org
        )
        effective_bt = _resolve_client_billing(lead, agreements_qs.first(), list(lead.services.all()))

        retainer_val = request.POST.get('monthly_retainer')
        if retainer_val is not None and retainer_val != '':
            try:
                entered_amount = float(retainer_val)
                if effective_bt in ('one_time', 'milestone'):
                    lead.value = entered_amount
                    for agr in agreements_qs:
                        agr.monthly_fee = 0
                        agr.total_value = entered_amount
                        agr.payment_cycle = 'Milestone' if effective_bt == 'milestone' else 'One-Time'
                        agr.save()
                elif effective_bt == 'yearly':
                    lead.value = entered_amount
                    for agr in agreements_qs:
                        agr.monthly_fee = round(entered_amount / 12, 2)
                        agr.total_value = entered_amount
                        agr.payment_cycle = 'Yearly'
                        agr.save()
                else:
                    lead.value = entered_amount * 12
                    for agr in agreements_qs:
                        agr.monthly_fee = entered_amount
                        agr.total_value = entered_amount * 12
                        agr.payment_cycle = 'Monthly'
                        agr.save()
            except (ValueError, TypeError):
                pass

        lead.save()

        if company and old_company and company != old_company:
            Lead.objects.filter(organization=org, company=old_company).update(company=company)

        from urllib.parse import quote
        return JsonResponse({
            'success': True,
            'message': f"Client '{lead.company}' updated successfully.",
            'redirect_url': f"/clients/profile/{quote(lead.company)}/" if lead.company else "/clients/"
        })

    return JsonResponse({'success': False, 'error': 'Invalid request method.'})

@login_required
@page_permission_required('clients')
def service_clients_view(request, service_id):
    org = request.user.profile.organization
    leads = Lead.objects.filter(organization=org, is_client=True)

    if service_id == 'all':
        service_name = "All Services"
    elif service_id == '0':
        service_name = "Uncategorized"
        leads = leads.filter(services__isnull=True)
    else:
        try:
            service = Service.objects.get(id=int(service_id), organization=org)
            service_name = service.name
            leads = leads.filter(services=service)
        except (ValueError, Service.DoesNotExist):
            messages.error(request, "Service not found.")
            return redirect('clients')

    clients_dict = {}
    for lead in leads:
        comp = lead.company
        if not comp:
            continue
        if comp not in clients_dict:
            clients_dict[comp] = {
                'company': comp,
                'contacts_count': 0,
                'total_value': 0.0,
                'total_paid': 0.0,
                'avg_score': 0,
                'leads': []
            }
        clients_dict[comp]['contacts_count'] += 1
        clients_dict[comp]['total_value'] = max(clients_dict[comp]['total_value'], float(lead.value or 0.0))
        clients_dict[comp]['total_paid'] = max(clients_dict[comp]['total_paid'], float(lead.paid_amount or 0.0))
        clients_dict[comp]['avg_score'] += lead.score
        clients_dict[comp]['leads'].append(lead)

    clients_list = []
    for comp, data in clients_dict.items():
        if data['contacts_count'] > 0:
            data['avg_score'] = int(data['avg_score'] / data['contacts_count'])
        clients_list.append(data)

    client_statuses = ClientStatus.objects.filter(organization=org)

    context = {
        'service_name': service_name,
        'clients': clients_list,
        'client_statuses': client_statuses,
    }
    return render(request, 'service_clients.html', context)

@login_required
@page_permission_required('clients')
def client_profile_view(request, company_name):
    company_name = unquote(company_name)
    org = request.user.profile.organization
    leads = Lead.objects.filter(organization=org, company=company_name).order_by('-created_at')

    if not leads.exists():
        messages.error(request, "Client not found.")
        return redirect('clients')

    total_value = max((lead.value or 0) for lead in leads) if leads.exists() else 0
    total_paid = max((lead.paid_amount or 0) for lead in leads) if leads.exists() else 0

    agreements = Agreement.objects.filter(
        Q(organization=org) & (Q(lead__in=leads) | Q(company_name=company_name) | Q(client_name=company_name))
    ).distinct().order_by('-created_at')

    from finance.models import Quotation, Invoice, Income, Expense, InvoicePayment
    from content_tracker.models import ContentItem
    from support.models import Ticket
    from leads.models import ClientContact

    contacts = ClientContact.objects.filter(organization=org, client__in=leads)
    projects = Task.objects.filter(organization=org, lead__in=leads).select_related('status', 'project_manager').order_by('-created_at')
    quotations = Quotation.objects.filter(organization=org, lead__in=leads).order_by('-created_at')
    invoices = Invoice.objects.filter(organization=org, lead__in=leads).order_by('-invoice_date')
    incomes = Income.objects.filter(organization=org, lead__in=leads, is_deleted=False).order_by('-date')
    expenses = Expense.objects.filter(organization=org, lead__in=leads, is_deleted=False).order_by('-date')
    payments = InvoicePayment.objects.filter(organization=org, invoice__in=invoices).order_by('-payment_date')
    content_items = ContentItem.objects.filter(organization=org, client__in=leads).order_by('-created_at')
    tickets = Ticket.objects.filter(organization=org).filter(Q(client__in=leads) | Q(project__in=projects)).distinct().order_by('-created_at')

    active_invoices = invoices.exclude(status__iexact='Cancelled')
    total_invoiced = sum(float(i.grand_total or 0) for i in active_invoices)
    total_received = sum(float(i.amount_paid or 0) for i in active_invoices)
    outstanding_balance = sum(float(i.balance_due or 0) for i in active_invoices)

    activities = Activity.objects.filter(lead__in=leads).order_by('-timestamp')
    primary_lead = leads.filter(is_client=True).first() or leads.first()
    client_statuses = ClientStatus.objects.filter(organization=org).order_by('position', 'id')
    account_managers = UserProfile.objects.filter(organization=org).select_related('user')

    context = {
        'company_name': company_name,
        'leads': leads,
        'contacts': contacts,
        'projects': projects,
        'quotations': quotations,
        'invoices': invoices,
        'incomes': incomes,
        'expenses': expenses,
        'payments': payments,
        'content_items': content_items,
        'tickets': tickets,
        'total_invoiced': total_invoiced,
        'total_received': total_received,
        'outstanding_balance': outstanding_balance,
        'total_value': total_value,
        'total_paid': total_paid,
        'agreements': agreements,
        'activities': activities,
        'primary_lead': primary_lead,
        'client_statuses': client_statuses,
        'account_managers': account_managers,
        'can_edit_client': request.user.is_superuser or request.user.profile.check_edit_permission('clients'),
        'can_delete_client': request.user.is_superuser or request.user.profile.check_delete_permission('clients'),
    }
    return render(request, 'client_profile.html', context)

@login_required
@page_permission_required('clients')
def edit_client_company(request):
    if request.method == 'POST':
        if not request.user.is_superuser and not request.user.profile.check_edit_permission('clients'):
            return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
        org = request.user.profile.organization
        old_name = request.POST.get('old_company_name', '').strip()
        new_name = request.POST.get('new_company_name', '').strip()

        if not old_name or not new_name:
            return JsonResponse({'success': False, 'error': 'Company names are required.'})

        leads_updated = Lead.objects.filter(organization=org, company=old_name).update(company=new_name)
        return JsonResponse({'success': True, 'message': f"Updated {leads_updated} records to '{new_name}'."})

    return JsonResponse({'success': False, 'error': 'Invalid request method.'})

@login_required
@page_permission_required('clients')
def delete_client_company(request):
    if request.method == 'POST':
        if not request.user.is_superuser and not request.user.profile.check_delete_permission('clients'):
            return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
        org = request.user.profile.organization
        company_name = request.POST.get('company_name', '').strip()

        if not company_name:
            return JsonResponse({'success': False, 'error': 'Company name is required.'})

        leads_deleted, _ = Lead.objects.filter(organization=org, company=company_name).delete()
        return JsonResponse({'success': True, 'message': f"Deleted company '{company_name}' and all its {leads_deleted} leads."})

    return JsonResponse({'success': False, 'error': 'Invalid request method.'})

@login_required
@page_permission_required('clients')
def client_contact_detail_view(request, lead_id):
    org = request.user.profile.organization
    try:
        lead = Lead.objects.get(id=lead_id, organization=org)
    except Lead.DoesNotExist:
        return redirect('clients')

    activities = lead.activities.all().order_by('-timestamp') if hasattr(lead, 'activities') else []
    tasks = lead.tasks.all().order_by('-created_at') if hasattr(lead, 'tasks') else []
    owners = UserProfile.objects.filter(organization=org)
    statuses = ClientStatus.objects.filter(organization=org)
    services = Service.objects.filter(organization=org)

    from finance.models import Quotation, Invoice, Income, Expense, InvoicePayment
    from content_tracker.models import ContentItem
    from support.models import Ticket
    from leads.models import ClientContact

    contacts = ClientContact.objects.filter(organization=org, client=lead)
    quotations = Quotation.objects.filter(organization=org, lead=lead).order_by('-created_at')
    agreements = Agreement.objects.filter(organization=org, lead=lead).order_by('-created_at')
    invoices = Invoice.objects.filter(organization=org, lead=lead).order_by('-invoice_date')
    incomes = Income.objects.filter(organization=org, lead=lead, is_deleted=False).order_by('-date')
    expenses = Expense.objects.filter(organization=org, lead=lead, is_deleted=False).order_by('-date')
    payments = InvoicePayment.objects.filter(organization=org, invoice__in=invoices).order_by('-payment_date')
    content_items = ContentItem.objects.filter(organization=org, client=lead).order_by('-created_at')
    tickets = Ticket.objects.filter(organization=org).filter(Q(client=lead) | Q(project__in=tasks)).distinct().order_by('-created_at')

    context = {
        'lead': lead,
        'activities': activities,
        'tasks': tasks,
        'contacts': contacts,
        'quotations': quotations,
        'agreements': agreements,
        'invoices': invoices,
        'incomes': incomes,
        'expenses': expenses,
        'payments': payments,
        'content_items': content_items,
        'tickets': tickets,
        'owners': owners,
        'statuses': statuses,
        'services': services,
    }
    return render(request, 'client_contact_detail.html', context)

@login_required
@page_permission_required('client_statuses')
def client_status_settings(request):
    org = request.user.profile.organization
    statuses = ClientStatus.objects.filter(organization=org)
    return render(request, 'generic_status_settings.html', {
        'category': 'clients',
        'title': 'Client Statuses',
        'statuses': statuses
    })

# ── Projects Views ───────────────────────────────────────────────────────────

def _bucket_board_tasks(tasks):
    """Partition projects into mutually-exclusive Kanban columns matching all ProjectStatus names."""
    completed_tasks = tasks.filter(Q(completed=True) | Q(status__name__iexact='Completed'))
    active_tasks = tasks.exclude(Q(completed=True) | Q(status__name__iexact='Completed'))
    backlog_tasks = active_tasks.filter(
        Q(status__name__iexact='Backlog') |
        Q(status__name__iexact='Not Started') |
        Q(status__name__iexact='Planning') |
        Q(status__name__iexact='On Hold')
    )
    todo_tasks = active_tasks.filter(status__name__iexact='Todo')
    review_tasks = active_tasks.filter(Q(status__name__iexact='Review') | Q(status__name__iexact='Under Review'))
    in_progress_tasks = active_tasks.exclude(
        id__in=backlog_tasks.values('id')
    ).exclude(
        id__in=todo_tasks.values('id')
    ).exclude(
        id__in=review_tasks.values('id')
    )
    return backlog_tasks, todo_tasks, in_progress_tasks, review_tasks, completed_tasks


@login_required
@page_permission_required('projects')
def projects_view(request):
    org = request.user.profile.organization
    tasks = Task.objects.filter(Q(lead__organization=org) | Q(organization=org)).select_related('lead', 'status').prefetch_related('assignees', 'milestones', 'todos').order_by('due_date')
    staff = UserProfile.objects.filter(organization=org)
    leads = Lead.objects.filter(organization=org)
    clients = Lead.objects.filter(organization=org, is_client=True).order_by('company')
    project_statuses = ProjectStatus.objects.filter(organization=org).order_by('position')

    today = timezone.now().date()
    total_projects = tasks.count()
    completed_projects = tasks.filter(Q(completed=True) | Q(status__name__iexact='Completed')).count()
    overdue_projects = tasks.filter(completed=False, due_date__lt=today).exclude(status__name__iexact='Completed').count()
    in_progress_projects = tasks.filter(Q(completed=False) & ~Q(status__name__iexact='Completed')).count()
    team_members_count = staff.count()

    q = request.GET.get('q', '').strip() or request.GET.get('search', '').strip()
    if q:
        tasks = tasks.filter(
            Q(title__icontains=q) |
            Q(description__icontains=q) |
            Q(lead__name__icontains=q) |
            Q(status__name__icontains=q)
        )

    filter_status = request.GET.get('status', '').strip()
    filter_priority = request.GET.get('priority', '').strip()
    filter_risk = request.GET.get('risk', '').strip()
    filter_starred = request.GET.get('starred', '').strip()
    filter_lead = request.GET.get('lead_id', '').strip()

    active_filter_count = 0
    if filter_status:
        active_filter_count += 1
        if filter_status.lower() == 'completed':
            tasks = tasks.filter(Q(completed=True) | Q(status__name__iexact='Completed'))
        else:
            tasks = tasks.filter(status__name__iexact=filter_status)

    if filter_priority:
        active_filter_count += 1
        tasks = tasks.filter(priority__iexact=filter_priority)

    if filter_risk:
        active_filter_count += 1
        tasks = tasks.filter(risk_level__iexact=filter_risk)

    if filter_starred == '1' or filter_starred.lower() == 'true':
        active_filter_count += 1
        tasks = tasks.filter(is_starred=True)

    if filter_lead:
        active_filter_count += 1
        if filter_lead == 'inhouse':
            tasks = tasks.filter(lead__isnull=True)
        elif filter_lead.isdigit():
            tasks = tasks.filter(lead_id=int(filter_lead))

    sort_by = request.GET.get('sort', 'due_date').strip()
    if sort_by == 'title':
        tasks = tasks.order_by('title')
    elif sort_by == '-title':
        tasks = tasks.order_by('-title')
    elif sort_by == 'priority':
        tasks = tasks.order_by('priority')
    elif sort_by == '-created_at':
        tasks = tasks.order_by('-created_at')
    elif sort_by == '-due_date':
        tasks = tasks.order_by('-due_date')
    else:
        tasks = tasks.order_by('due_date')

    backlog_tasks, todo_tasks, in_progress_tasks, review_tasks, completed_tasks = _bucket_board_tasks(tasks)

    task_activities = Activity.objects.filter(
        Q(lead__organization=org) | Q(lead__isnull=True),
        type='Task'
    ).order_by('-timestamp')[:20]

    all_project_files = TaskFile.objects.filter(
        Q(task__lead__organization=org) | Q(task__organization=org)
    ).select_related('task', 'uploaded_by').order_by('-uploaded_at')

    active_tab = request.GET.get('tab', 'overview')

    return render(request, 'projects.html', {
        'tasks': tasks,
        'staff': staff,
        'leads': leads,
        'clients': clients,
        'project_statuses': project_statuses,
        'total_projects': total_projects,
        'completed_projects': completed_projects,
        'overdue_projects': overdue_projects,
        'in_progress_projects': in_progress_projects,
        'team_members_count': team_members_count,
        'backlog_tasks': backlog_tasks,
        'todo_tasks': todo_tasks,
        'in_progress_tasks': in_progress_tasks,
        'review_tasks': review_tasks,
        'completed_tasks': completed_tasks,
        'task_activities': task_activities,
        'all_project_files': all_project_files,
        'active_tab': active_tab,
        'search_q': q,
        'active_filter_count': active_filter_count,
        'filter_status': filter_status,
        'filter_priority': filter_priority,
        'filter_risk': filter_risk,
        'filter_starred': filter_starred,
        'filter_lead': filter_lead,
        'sort_by': sort_by
    })

@login_required
@page_permission_required('projects')
def project_board_view(request):
    org = request.user.profile.organization
    tasks = Task.objects.filter(Q(lead__organization=org) | Q(organization=org)).select_related('lead', 'status').prefetch_related('assignees', 'milestones', 'todos').order_by('due_date')
    staff = UserProfile.objects.filter(organization=org)
    leads = Lead.objects.filter(organization=org)
    project_statuses = ProjectStatus.objects.filter(organization=org).order_by('position')

    today = timezone.now().date()
    total_projects = tasks.count()
    completed_projects = tasks.filter(Q(completed=True) | Q(status__name__iexact='Completed')).count()
    overdue_projects = tasks.filter(completed=False, due_date__lt=today).exclude(status__name__iexact='Completed').count()
    in_progress_projects = tasks.filter(Q(completed=False) & ~Q(status__name__iexact='Completed')).count()
    team_members_count = staff.count()

    backlog_tasks, todo_tasks, in_progress_tasks, review_tasks, completed_tasks = _bucket_board_tasks(tasks)

    return render(request, 'project_board.html', {
        'tasks': tasks,
        'staff': staff,
        'leads': leads,
        'project_statuses': project_statuses,
        'total_projects': total_projects,
        'completed_projects': completed_projects,
        'overdue_projects': overdue_projects,
        'in_progress_projects': in_progress_projects,
        'team_members_count': team_members_count,
        'backlog_tasks': backlog_tasks,
        'todo_tasks': todo_tasks,
        'in_progress_tasks': in_progress_tasks,
        'review_tasks': review_tasks,
        'completed_tasks': completed_tasks,
    })

@login_required
@page_permission_required('projects')
def project_timeline_view(request):
    org = request.user.profile.organization
    tasks = Task.objects.filter(Q(lead__organization=org) | Q(organization=org)).select_related('lead', 'status').prefetch_related('assignees', 'milestones', 'todos').order_by('due_date')
    staff = UserProfile.objects.filter(organization=org)
    leads = Lead.objects.filter(organization=org)
    project_statuses = ProjectStatus.objects.filter(organization=org).order_by('position')

    return render(request, 'project_timeline.html', {
        'tasks': tasks,
        'staff': staff,
        'leads': leads,
        'project_statuses': project_statuses,
    })

@login_required
@page_permission_required('projects')
def project_reports_view(request):
    org = request.user.profile.organization
    tasks = Task.objects.filter(Q(lead__organization=org) | Q(organization=org))
    staff = UserProfile.objects.filter(organization=org)

    today = timezone.now().date()
    total_projects = tasks.count()
    completed_projects = tasks.filter(Q(completed=True) | Q(status__name__iexact='Completed')).count()
    overdue_projects = tasks.filter(completed=False, due_date__lt=today).exclude(status__name__iexact='Completed').count()
    in_progress_projects = total_projects - completed_projects - overdue_projects
    if in_progress_projects < 0:
        in_progress_projects = 0

    high_priority_count = tasks.filter(priority='High').count()
    medium_priority_count = tasks.filter(priority='Medium').count()
    low_priority_count = tasks.filter(priority='Low').count()

    completion_rate = round((completed_projects / total_projects * 100), 1) if total_projects > 0 else 0

    return render(request, 'project_reports.html', {
        'tasks': tasks,
        'staff': staff,
        'total_projects': total_projects,
        'completed_projects': completed_projects,
        'overdue_projects': overdue_projects,
        'in_progress_projects': in_progress_projects,
        'high_priority_count': high_priority_count,
        'medium_priority_count': medium_priority_count,
        'low_priority_count': low_priority_count,
        'completion_rate': completion_rate,
    })

@login_required
@page_permission_required('projects')
def project_tasks_view(request):
    org = request.user.profile.organization
    tasks = Task.objects.filter(Q(lead__organization=org) | Q(organization=org)).select_related('lead', 'status').prefetch_related('assignees', 'milestones', 'todos').order_by('due_date')
    staff = UserProfile.objects.filter(organization=org)
    leads = Lead.objects.filter(organization=org)
    project_statuses = ProjectStatus.objects.filter(organization=org).order_by('position')

    return render(request, 'project_tasks.html', {
        'tasks': tasks,
        'staff': staff,
        'leads': leads,
        'project_statuses': project_statuses,
    })

@login_required
@page_permission_required('projects')
def project_milestones_view(request):
    org = request.user.profile.organization
    tasks = Task.objects.filter(Q(lead__organization=org) | Q(organization=org)).select_related('lead', 'status').prefetch_related('assignees', 'milestones', 'todos').order_by('due_date')
    staff = UserProfile.objects.filter(organization=org)
    leads = Lead.objects.filter(organization=org)

    return render(request, 'project_milestones.html', {
        'tasks': tasks,
        'staff': staff,
        'leads': leads,
    })

@login_required
@page_permission_required('projects')
def project_files_view(request):
    org = request.user.profile.organization
    tasks = Task.objects.filter(Q(lead__organization=org) | Q(organization=org)).select_related('lead', 'status').prefetch_related('assignees', 'milestones', 'todos').order_by('due_date')
    staff = UserProfile.objects.filter(organization=org)

    return render(request, 'project_files.html', {
        'tasks': tasks,
        'staff': staff,
    })

@login_required
@page_permission_required('projects')
def project_time_tracking_view(request):
    org = request.user.profile.organization
    tasks = Task.objects.filter(Q(lead__organization=org) | Q(organization=org)).select_related('lead', 'status').prefetch_related('assignees', 'milestones', 'todos').order_by('due_date')
    staff = UserProfile.objects.filter(organization=org)

    return render(request, 'project_time_tracking.html', {
        'tasks': tasks,
        'staff': staff,
    })

@login_required
def import_projects(request):
    if request.method == 'POST':
        org = request.user.profile.organization
        import_file = request.FILES.get('file')
        if not import_file:
            messages.error(request, "No import file selected.")
            return redirect('projects')

        created_count = 0
        errors = []

        try:
            content = import_file.read().decode('utf-8', errors='ignore')
            if import_file.name.endswith('.csv'):
                reader = csv.DictReader(io.StringIO(content))
                for idx, row in enumerate(reader, start=1):
                    title = row.get('title') or row.get('Project') or row.get('Name') or row.get('Title')
                    if not title:
                        errors.append(f"Row {idx}: Missing title")
                        continue

                    desc = row.get('description') or row.get('Description') or ''
                    prio = (row.get('priority') or row.get('Priority') or 'Medium').strip().capitalize()
                    risk = (row.get('risk') or row.get('Risk') or 'Low').strip().capitalize()

                    due_date = timezone.now().date() + timedelta(days=14)
                    due_str = row.get('due_date') or row.get('Due Date')
                    if due_str:
                        try:
                            due_date = datetime.strptime(due_str.strip(), '%Y-%m-%d').date()
                        except ValueError:
                            pass

                    Task.objects.create(
                        organization=org,
                        title=title.strip(),
                        description=desc.strip(),
                        priority=prio if prio in ['High', 'Medium', 'Low'] else 'Medium',
                        risk_level=risk if risk in ['High', 'Medium', 'Low'] else 'Low',
                        due_date=due_date
                    )
                    created_count += 1
            elif import_file.name.endswith('.json'):
                data = json.loads(content)
                items = data if isinstance(data, list) else data.get('projects', [])
                for idx, item in enumerate(items, start=1):
                    title = item.get('title') or item.get('name')
                    if not title:
                        errors.append(f"Item {idx}: Missing title")
                        continue

                    due_date = timezone.now().date() + timedelta(days=14)
                    due_str = item.get('due_date')
                    if due_str:
                        try:
                            due_date = datetime.strptime(due_str.strip(), '%Y-%m-%d').date()
                        except ValueError:
                            pass

                    Task.objects.create(
                        organization=org,
                        title=title.strip(),
                        description=item.get('description', ''),
                        priority=item.get('priority', 'Medium'),
                        risk_level=item.get('risk_level', 'Low'),
                        due_date=due_date
                    )
                    created_count += 1
            else:
                messages.error(request, "Unsupported file format. Please upload CSV or JSON.")
                return redirect('projects')

            if created_count > 0:
                messages.success(request, f"Successfully imported {created_count} project(s) into database!")
                try:
                    Activity.objects.create(
                        lead=None,
                        type='Task',
                        description=f"Imported {created_count} project(s) from {import_file.name}"
                    )
                except Exception:
                    pass
            if errors:
                messages.warning(request, f"Skipped {len(errors)} invalid record(s).")
        except Exception as e:
            messages.error(request, f"Error parsing import file: {str(e)}")

        return redirect('projects')
    return redirect('projects')

@login_required
@page_permission_required('project_statuses')
def project_status_settings(request):
    org = request.user.profile.organization
    statuses = ProjectStatus.objects.filter(organization=org)
    return render(request, 'generic_status_settings.html', {
        'category': 'projects',
        'title': 'Project Statuses',
        'statuses': statuses
    })

# ── Agreements Views ─────────────────────────────────────────────────────────

@login_required
@page_permission_required('agreements')
def agreements_list_view(request):
    org = request.user.profile.organization
    today = timezone.now().date()

    # Auto-expire active agreements past their end date
    Agreement.objects.filter(
        organization=org, status='Active', end_date__lt=today
    ).update(status='Expired')

    show_archived = request.GET.get('archived') == '1'
    base_qs = Agreement.objects.filter(organization=org, is_archived=show_archived).select_related('lead', 'service', 'project')

    search_query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', '').strip()

    agreements = base_qs
    if search_query:
        agreements = agreements.filter(
            Q(agreement_number__icontains=search_query) |
            Q(client_name__icontains=search_query) |
            Q(company_name__icontains=search_query) |
            Q(project_name__icontains=search_query)
        )
    if status_filter:
        agreements = agreements.filter(status=status_filter)

    # Real KPIs computed from non-archived agreements
    kpi_qs = Agreement.objects.filter(organization=org, is_archived=False)
    expiring_cutoff = today + timedelta(days=30)
    kpis = {
        'total_agreements': kpi_qs.count(),
        'pending_signatures': kpi_qs.filter(
            status__in=['Draft', 'Internal Review', 'Approved', 'Sent', 'Sent to Client', 'Viewed', 'Client Review', 'Revision Requested']
        ).count(),
        'active_agreements': kpi_qs.filter(status__in=['Signed', 'Active']).count(),
        'expiring_agreements': kpi_qs.filter(
            status__in=['Signed', 'Active'], end_date__gte=today, end_date__lte=expiring_cutoff
        ).count(),
        'completed_agreements': kpi_qs.filter(status='Completed').count(),
        'terminated_agreements': kpi_qs.filter(status__in=['Terminated', 'Expired']).count(),
        'total_contract_value': kpi_qs.exclude(status__in=['Terminated', 'Expired']).aggregate(
            total=Sum('total_value')
        )['total'] or Decimal('0.00'),
    }

    return render(request, 'agreements_list.html', {
        'agreements': agreements,
        'kpis': kpis,
        'search_query': search_query,
        'status_filter': status_filter,
        'show_archived': show_archived,
    })

@login_required
@page_permission_required('agreements')
def create_agreement_view(request):
    org = request.user.profile.organization
    services = Service.objects.filter(organization=org)
    clients = Lead.objects.filter(organization=org).order_by('company', 'name')

    lead_id = request.GET.get('lead_id')
    selected_lead = None
    if lead_id:
        try:
            selected_lead = Lead.objects.get(id=int(lead_id), organization=org)
        except (ValueError, Lead.DoesNotExist):
            pass

    if request.method == 'POST':
        try:
            from finance.document_services import allocate_document_number
            from core.utils import log_audit_event

            agreement_number = allocate_document_number(org, 'agreement')

            service_id = request.POST.get('service')
            service = None
            if service_id:
                try:
                    service = Service.objects.get(id=int(service_id), organization=org)
                except (ValueError, Service.DoesNotExist):
                    pass

            client_lead_id = request.POST.get('client_lead_id')
            lead = None
            if client_lead_id:
                try:
                    lead = Lead.objects.get(id=int(client_lead_id), organization=org)
                except (ValueError, Lead.DoesNotExist):
                    pass
            elif selected_lead:
                lead = selected_lead

            project_id = request.POST.get('project_id')
            project = None
            if project_id:
                try:
                    project = Task.objects.get(id=int(project_id), organization=org)
                except (ValueError, Task.DoesNotExist):
                    pass

            agreement = Agreement.objects.create(
                organization=org,
                agreement_number=agreement_number,
                lead=lead,
                project=project,
                date=request.POST.get('date') or timezone.now().date(),
                start_date=request.POST.get('start_date') or timezone.now().date(),
                end_date=request.POST.get('end_date') or (timezone.now().date() + timedelta(days=365)),
                client_name=request.POST.get('client_name', ''),
                company_name=request.POST.get('company_name', ''),
                client_email=request.POST.get('client_email', ''),
                client_phone=request.POST.get('client_phone', ''),
                client_address=request.POST.get('client_address', ''),
                gstin=request.POST.get('gstin', ''),
                service=service,
                agreement_type=request.POST.get('agreement_type', 'Universal Service Agreement'),
                project_name=request.POST.get('project_name', ''),
                monthly_fee=request.POST.get('monthly_fee') or 0.00,
                advance_payment=request.POST.get('advance_payment') or 0.00,
                total_value=request.POST.get('total_value') or 0.00,
                payment_cycle=request.POST.get('payment_cycle', 'Monthly'),
                payment_method=request.POST.get('payment_method', 'Bank Transfer'),
                scope_of_work=request.POST.get('scope_of_work', ''),
                deliverables_text=request.POST.get('deliverables_text', ''),
                payment_terms_text=request.POST.get('payment_terms_text', ''),
                governing_law=request.POST.get('governing_law', 'Laws of Telangana, India'),
                confidentiality_clause=request.POST.get('confidentiality_clause', ''),
                ip_clause=request.POST.get('ip_clause', ''),
                termination_clause=request.POST.get('termination_clause', ''),
                refund_policy=request.POST.get('refund_policy', ''),
                limitation_liability=request.POST.get('limitation_liability', ''),
                dispute_resolution=request.POST.get('dispute_resolution', ''),
                posts_count=request.POST.get('posts_count') or 0,
                campaigns_count=request.POST.get('campaigns_count') or 0,
                revisions=request.POST.get('revisions') or 3,
                notice_period=request.POST.get('notice_period') or 30,
                notes=request.POST.get('notes', ''),
                project_estimation_json=request.POST.get('project_estimation_json', ''),
                prepared_by=request.user.profile,
                authorized_signatory=request.POST.get('authorized_signatory', ''),
                status=request.POST.get('status', 'Draft')
            )

            svc_titles = request.POST.getlist('service_title[]')
            svc_descs = request.POST.getlist('service_desc[]')
            for i in range(len(svc_titles)):
                title = svc_titles[i].strip()
                if title:
                    AgreementService.objects.create(
                        agreement=agreement,
                        title=title,
                        description=svc_descs[i].strip() if i < len(svc_descs) else ''
                    )

            deliv_titles = request.POST.getlist('deliverable_title[]')
            for t in deliv_titles:
                title = t.strip()
                if title:
                    Deliverable.objects.create(agreement=agreement, title=title)

            resp_texts = request.POST.getlist('responsibility_text[]')
            for r in resp_texts:
                text = r.strip()
                if text:
                    ClientResponsibility.objects.create(agreement=agreement, responsibility=text)

            AgreementVersion.objects.create(
                agreement=agreement,
                version_number=agreement.version or 1,
                snapshot_json=json.dumps({
                    'agreement_number': agreement.agreement_number,
                    'status': agreement.status,
                    'total_value': str(agreement.total_value),
                    'project_name': agreement.project_name,
                    'client_name': agreement.client_name,
                }),
                created_by=request.user,
                change_summary='Initial agreement created'
            )
            log_audit_event(request, 'create', 'Agreement', agreement, f"Created agreement {agreement.agreement_number}")

            SystemNotification.objects.create(user=request.user, message='Agreement created successfully.', type='success')
            return redirect('agreements')
        except Exception as e:
            messages.error(request, f"Error creating agreement: {str(e)}")

    current_lead_id = selected_lead.id if selected_lead else ''
    return render(request, 'agreement_form.html', {
        'action': 'Create',
        'agreement': None,
        'services': services,
        'clients': clients,
        'selected_lead': selected_lead,
        'current_lead_id': current_lead_id
    })

@login_required
@page_permission_required('agreements')
def update_agreement_view(request, agreement_id):
    org = request.user.profile.organization
    agreement = get_object_or_404(Agreement, id=agreement_id, organization=org)
    services = Service.objects.filter(organization=org)
    clients = Lead.objects.filter(organization=org).order_by('company', 'name')

    if request.method == 'POST':
        create_amendment = request.POST.get('create_amendment') == '1'
        if agreement.status in ('Signed', 'Active', 'Completed') and not create_amendment:
            messages.error(request, 'Signed or active agreements cannot be edited directly. Create an amendment/revision instead.')
            return redirect('agreements')

        try:
            from core.utils import log_audit_event

            if create_amendment:
                agreement.version = (agreement.version or 1) + 1
                agreement.revision_notes = request.POST.get('revision_notes', agreement.revision_notes or '')

            agreement.date = request.POST.get('date') or timezone.now().date()
            agreement.start_date = request.POST.get('start_date') or timezone.now().date()
            agreement.end_date = request.POST.get('end_date') or (timezone.now().date() + timedelta(days=365))
            agreement.client_name = request.POST.get('client_name', '')
            agreement.company_name = request.POST.get('company_name', '')
            agreement.client_email = request.POST.get('client_email', '')
            agreement.client_phone = request.POST.get('client_phone', '')
            agreement.client_address = request.POST.get('client_address', '')
            agreement.gstin = request.POST.get('gstin', '')

            client_lead_id = request.POST.get('client_lead_id')
            if client_lead_id:
                try:
                    agreement.lead = Lead.objects.get(id=int(client_lead_id), organization=org)
                except (ValueError, Lead.DoesNotExist):
                    pass

            project_id = request.POST.get('project_id')
            if project_id:
                try:
                    agreement.project = Task.objects.get(id=int(project_id), organization=org)
                except (ValueError, Task.DoesNotExist):
                    pass

            service_id = request.POST.get('service')
            service = None
            if service_id:
                try:
                    service = Service.objects.get(id=int(service_id), organization=org)
                except (ValueError, Service.DoesNotExist):
                    pass
            agreement.service = service
            agreement.agreement_type = request.POST.get('agreement_type', agreement.agreement_type or 'Universal Service Agreement')
            agreement.project_name = request.POST.get('project_name', agreement.project_name)
            agreement.monthly_fee = request.POST.get('monthly_fee') or 0.00
            agreement.advance_payment = request.POST.get('advance_payment') or 0.00
            agreement.total_value = request.POST.get('total_value') or agreement.total_value or 0.00
            agreement.payment_cycle = request.POST.get('payment_cycle', 'Monthly')
            agreement.payment_method = request.POST.get('payment_method', 'Bank Transfer')
            agreement.scope_of_work = request.POST.get('scope_of_work', agreement.scope_of_work)
            agreement.deliverables_text = request.POST.get('deliverables_text', agreement.deliverables_text)
            agreement.payment_terms_text = request.POST.get('payment_terms_text', agreement.payment_terms_text)
            agreement.governing_law = request.POST.get('governing_law', agreement.governing_law or 'Laws of Telangana, India')
            agreement.confidentiality_clause = request.POST.get('confidentiality_clause', agreement.confidentiality_clause)
            agreement.ip_clause = request.POST.get('ip_clause', agreement.ip_clause)
            agreement.termination_clause = request.POST.get('termination_clause', agreement.termination_clause)
            agreement.refund_policy = request.POST.get('refund_policy', agreement.refund_policy)
            agreement.limitation_liability = request.POST.get('limitation_liability', agreement.limitation_liability)
            agreement.dispute_resolution = request.POST.get('dispute_resolution', agreement.dispute_resolution)
            agreement.posts_count = request.POST.get('posts_count') or 0
            agreement.campaigns_count = request.POST.get('campaigns_count') or 0
            agreement.revisions = request.POST.get('revisions') or 3
            agreement.notice_period = request.POST.get('notice_period') or 30
            agreement.notes = request.POST.get('notes', '')
            agreement.project_estimation_json = request.POST.get('project_estimation_json', '')
            if 'authorized_signatory' in request.POST:
                agreement.authorized_signatory = request.POST.get('authorized_signatory', '')
            if create_amendment:
                agreement.status = request.POST.get('status', 'Draft')
            else:
                agreement.status = request.POST.get('status', agreement.status or 'Draft')
            agreement.save()

            agreement.services.all().delete()
            svc_titles = request.POST.getlist('service_title[]')
            svc_descs = request.POST.getlist('service_desc[]')
            for i in range(len(svc_titles)):
                title = svc_titles[i].strip()
                if title:
                    AgreementService.objects.create(
                        agreement=agreement,
                        title=title,
                        description=svc_descs[i].strip() if i < len(svc_descs) else ''
                    )

            agreement.deliverables.all().delete()
            deliv_titles = request.POST.getlist('deliverable_title[]')
            for t in deliv_titles:
                title = t.strip()
                if title:
                    Deliverable.objects.create(agreement=agreement, title=title)

            agreement.responsibilities.all().delete()
            resp_texts = request.POST.getlist('responsibility_text[]')
            for r in resp_texts:
                text = r.strip()
                if text:
                    ClientResponsibility.objects.create(agreement=agreement, responsibility=text)

            latest_ver = agreement.versions.order_by('-version_number').first()
            next_ver_num = (latest_ver.version_number + 1) if latest_ver else (agreement.version or 1)
            AgreementVersion.objects.create(
                agreement=agreement,
                version_number=next_ver_num,
                snapshot_json=json.dumps({
                    'agreement_number': agreement.agreement_number,
                    'version': agreement.version,
                    'status': agreement.status,
                    'total_value': str(agreement.total_value),
                    'project_name': agreement.project_name,
                    'client_name': agreement.client_name,
                }),
                created_by=request.user,
                change_summary='Amendment created' if create_amendment else 'Agreement updated'
            )
            log_audit_event(request, 'update', 'Agreement', agreement, f"Updated agreement {agreement.agreement_number} (v{next_ver_num})")

            SystemNotification.objects.create(user=request.user, message='Agreement updated successfully.', type='success')
            return redirect('agreements')
        except Exception as e:
            messages.error(request, f"Error updating agreement: {str(e)}")

    current_lead_id = agreement.lead_id if agreement.lead_id else ''
    return render(request, 'agreement_form.html', {
        'action': 'Update',
        'agreement': agreement,
        'services': services,
        'clients': clients,
        'current_lead_id': current_lead_id
    })

@login_required
@page_permission_required('agreements')
def delete_agreement_view(request, agreement_id):
    if request.method == 'POST':
        org = request.user.profile.organization
        agreement = get_object_or_404(Agreement, id=agreement_id, organization=org)
        agreement.delete()
        SystemNotification.objects.create(user=request.user, message='Agreement deleted successfully.', type='success')
        return redirect('agreements')
    return JsonResponse({'success': False, 'error': 'Invalid request method.'})

@login_required
@page_permission_required('agreements')
def agreement_print_view(request, agreement_id):
    org = request.user.profile.organization
    agreement = get_object_or_404(Agreement, id=agreement_id, organization=org)
    doc_settings = None
    try:
        from finance.models import DocumentSettings
        doc_settings = DocumentSettings.objects.filter(organization=org).first()
    except Exception:
        pass
    return render(request, 'agreement_print.html', {
        'agreement': agreement,
        'organization': org,
        'doc_settings': doc_settings
    })

def public_agreement_view(request, public_token):
    agreement = get_object_or_404(Agreement, public_token=public_token)
    doc_settings = None
    try:
        from finance.models import DocumentSettings
        doc_settings = DocumentSettings.objects.filter(organization=agreement.organization).first()
    except Exception:
        pass

    if agreement.status in ['Draft', 'Sent']:
        agreement.status = 'Viewed'
        agreement.save()

    context = {
        'agreement': agreement,
        'doc_settings': doc_settings,
    }
    return render(request, 'agreements/agreement_public.html', context)

@csrf_exempt
def public_agreement_sign(request, public_token):
    agreement = get_object_or_404(Agreement, public_token=public_token)

    if agreement.status == 'Signed':
        return JsonResponse({'success': False, 'error': 'Agreement is already signed.'}, status=400)

    if request.method == 'POST':
        data = json.loads(request.body) if request.content_type == 'application/json' else request.POST

        signer_name = data.get('signer_name', agreement.client_name)
        signer_email = data.get('signer_email', agreement.client_email)
        sig_type = data.get('signature_type', 'draw')
        sig_data = data.get('signature_data')

        if not sig_data:
            return JsonResponse({'success': False, 'error': 'Signature data is required.'}, status=400)

        x_forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
        client_ip = x_forwarded.split(',')[0].strip() if x_forwarded else request.META.get('REMOTE_ADDR')

        agreement.status = 'Signed'
        agreement.signature_type = sig_type
        agreement.signature_data = sig_data
        agreement.signed_at = timezone.now()
        agreement.signed_by_name = signer_name
        agreement.signed_by_email = signer_email
        agreement.signed_ip = client_ip
        agreement.save()

        try:
            latest_ver = agreement.versions.order_by('-version_number').first()
            next_ver = (latest_ver.version_number + 1) if latest_ver else (agreement.version or 1)
            AgreementVersion.objects.create(
                agreement=agreement,
                version_number=next_ver,
                created_by=None,
                snapshot_json=json.dumps({'signed': True, 'signed_at': str(agreement.signed_at), 'signed_by_name': signer_name}),
                change_summary='Signed via Public Client Portal'
            )
        except Exception:
            pass

        return JsonResponse({
            'success': True,
            'message': 'Agreement successfully signed!',
            'signed_at': agreement.signed_at.strftime('%b %d, %Y %I:%M %p')
        })

    return JsonResponse({'success': False, 'error': 'Invalid request method.'}, status=405)


@login_required
@page_permission_required('agreements')
def agreement_upload_signed(request, agreement_id):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Invalid request method.'}, status=405)

    org = request.user.profile.organization
    agreement = get_object_or_404(Agreement, id=agreement_id, organization=org)
    from core.utils import log_audit_event

    signed_file = request.FILES.get('signed_document')
    signed_by_name = request.POST.get('signed_by_name', '').strip() or agreement.client_name
    signed_by_email = request.POST.get('signed_by_email', '').strip() or agreement.client_email
    activate_now = request.POST.get('activate_immediately') == '1'

    if not signed_file and not agreement.signed_document:
        return JsonResponse({'success': False, 'error': 'Signed document file is required.'}, status=400)

    if signed_file:
        agreement.signed_document = signed_file
    agreement.signed_by_name = signed_by_name
    agreement.signed_by_email = signed_by_email
    agreement.signed_at = agreement.signed_at or timezone.now()
    agreement.status = 'Active' if activate_now else 'Signed'
    agreement.save()

    latest_ver = agreement.versions.order_by('-version_number').first()
    next_ver = (latest_ver.version_number + 1) if latest_ver else (agreement.version or 1)
    AgreementVersion.objects.create(
        agreement=agreement,
        version_number=next_ver,
        snapshot_json=json.dumps({
            'status': agreement.status,
            'signed_at': str(agreement.signed_at),
            'signed_by_name': agreement.signed_by_name,
        }),
        created_by=request.user,
        change_summary='Signed agreement copy uploaded'
    )
    log_audit_event(request, 'update', 'Agreement', agreement, f"Uploaded signed document for {agreement.agreement_number} -> {agreement.status}")

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'status': agreement.status, 'agreement_id': agreement.id})
    messages.success(request, f"Signed copy uploaded for {agreement.agreement_number}.")
    return redirect('agreements')


@login_required
@page_permission_required('agreements')
def agreement_activate_project(request, agreement_id):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Invalid request method.'}, status=405)

    org = request.user.profile.organization
    agreement = get_object_or_404(Agreement, id=agreement_id, organization=org)
    from core.utils import log_audit_event

    if agreement.status not in ('Signed', 'Active', 'Completed'):
        return JsonResponse({'success': False, 'error': 'Agreement must be Signed or Active before activating a project.'}, status=400)

    # Reuse existing linked project without creating duplicates
    project = agreement.project
    created = False
    if not project:
        default_status = ProjectStatus.objects.filter(organization=org).order_by('position', 'id').first()
        linked_quotation = agreement.quotation
        project = Task.objects.create(
            organization=org,
            lead=agreement.lead,
            category=agreement.service,
            quotation=linked_quotation,
            agreement=agreement,
            title=agreement.project_name or f"{agreement.company_name or agreement.client_name} - {agreement.agreement_type}",
            description=agreement.scope_of_work or '',
            budget=agreement.total_value or Decimal('0.00'),
            start_date=agreement.start_date,
            due_date=agreement.end_date,
            status=default_status,
            project_manager=request.user.profile,
        )
        agreement.project = project
        created = True
    else:
        if not project.agreement_id:
            project.agreement = agreement
            project.save(update_fields=['agreement'])

    if agreement.status == 'Signed':
        agreement.status = 'Active'
    agreement.save()

    log_audit_event(
        request,
        'create' if created else 'update',
        'Agreement',
        agreement,
        f"{'Created' if created else 'Activated existing'} project #{project.id} ({project.title}) from {agreement.agreement_number}"
    )

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({'success': True, 'project_id': project.id, 'created': created, 'status': agreement.status})
    messages.success(request, f"Project '{project.title}' {'created' if created else 'activated'} from {agreement.agreement_number}.")
    return redirect('project_detail', project_id=project.id)


@login_required
@page_permission_required('agreements')
def agreement_create_invoice(request, agreement_id):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'Invalid request method.'}, status=405)

    org = request.user.profile.organization
    agreement = get_object_or_404(Agreement, id=agreement_id, organization=org)
    from finance.models import Invoice, InvoiceItem
    from core.utils import log_audit_event

    data = json.loads(request.body) if request.content_type == 'application/json' else request.POST

    milestone_name = (data.get('milestone_name') or '').strip() or f"Milestone Billing - {agreement.project_name or agreement.agreement_number}"
    raw_amount = data.get('amount')
    raw_percentage = data.get('percentage')
    tax_pct = Decimal(str(data.get('tax_percentage') or '0.00'))

    total_val = Decimal(str(agreement.total_value or '0.00'))
    if raw_amount is not None and str(raw_amount).strip() != '':
        base_amount = Decimal(str(raw_amount)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    elif raw_percentage is not None and str(raw_percentage).strip() != '':
        pct = Decimal(str(raw_percentage))
        base_amount = (total_val * pct / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    else:
        adv = Decimal(str(agreement.advance_payment or '0.00'))
        base_amount = adv if adv > Decimal('0.00') else total_val

    if base_amount <= Decimal('0.00'):
        return JsonResponse({'success': False, 'error': 'Invoice amount must be greater than zero.'}, status=400)

    tax_amount = (base_amount * tax_pct / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    grand_total = (base_amount + tax_amount).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    inv_date_str = data.get('invoice_date')
    due_date_str = data.get('due_date')
    inv_date = datetime.strptime(inv_date_str, '%Y-%m-%d').date() if inv_date_str else timezone.now().date()
    due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date() if due_date_str else (inv_date + timedelta(days=15))

    year = inv_date.year
    prefix = f"INV-{year}-"
    existing_nums = Invoice.objects.filter(invoice_number__startswith=prefix).values_list('invoice_number', flat=True)
    max_seq = 0
    for num in existing_nums:
        try:
            seq = int(num.split('-')[-1])
            if seq > max_seq:
                max_seq = seq
        except (ValueError, IndexError):
            pass
    invoice_number = f"{prefix}{max_seq + 1:04d}"

    linked_quotation = agreement.quotation
    invoice = Invoice.objects.create(
        organization=org,
        lead=agreement.lead,
        project=agreement.project,
        quotation=linked_quotation,
        agreement=agreement,
        customer_name=agreement.client_name or (agreement.lead.name if agreement.lead else ''),
        company_name=agreement.company_name or (agreement.lead.company if agreement.lead else ''),
        phone_number=agreement.client_phone or '',
        email_address=agreement.client_email or '',
        billing_address=agreement.client_address or '',
        gst_number=agreement.gstin or '',
        invoice_number=invoice_number,
        invoice_date=inv_date,
        due_date=due_date,
        status='Pending',
        currency='INR',
        subtotal=base_amount,
        total_tax=tax_amount,
        grand_total=grand_total,
        amount_paid=Decimal('0.00'),
        initial_amount_paid=Decimal('0.00'),
        balance_due=grand_total,
        notes=f"Generated from Agreement {agreement.agreement_number}",
    )

    InvoiceItem.objects.create(
        invoice=invoice,
        product_name=milestone_name,
        description=f"Agreement {agreement.agreement_number}",
        quantity=Decimal('1.00'),
        unit_price=base_amount,
        tax_percentage=tax_pct,
        discount_amount=Decimal('0.00'),
        line_total=grand_total,
    )

    log_audit_event(request, 'create', 'Invoice', invoice, f"Created invoice {invoice.invoice_number} (₹{grand_total}) from Agreement {agreement.agreement_number}")

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.content_type == 'application/json':
        return JsonResponse({
            'success': True,
            'invoice_id': invoice.id,
            'invoice_number': invoice.invoice_number,
            'grand_total': str(invoice.grand_total),
        })
    messages.success(request, f"Invoice {invoice.invoice_number} created from {agreement.agreement_number}.")
    return redirect('invoice_detail', invoice_id=invoice.id)


@login_required
@page_permission_required('agreements')
def agreement_pdf_view(request, agreement_id):
    org = request.user.profile.organization
    agreement = get_object_or_404(Agreement, id=agreement_id, organization=org)
    from finance.models import DocumentSettings
    from finance.document_services import build_document_variable_context, render_document_variables, generate_pdf_bytes

    doc_settings = DocumentSettings.objects.filter(organization=org).first()
    context = {
        'agreement': agreement,
        'organization': org,
        'doc_settings': doc_settings,
    }
    try:
        html_content = render_to_string('agreement_print.html', context, request=request)
    except Exception:
        var_ctx = build_document_variable_context(doc_settings, agreement=agreement)
        scope_rendered = render_document_variables(agreement.scope_of_work or '', var_ctx)
        company_title = (doc_settings.company_name if doc_settings else org.name) or 'Xenotrix Technologies'
        html_content = f"""
        <html><head><meta charset="utf-8"><style>
        body {{ font-family: Helvetica, Arial, sans-serif; font-size: 12px; color: #1e293b; }}
        h1 {{ font-size: 18px; color: #0f172a; }}
        .meta {{ margin-bottom: 16px; }}
        </style></head><body>
        <h1>{company_title} — Agreement {agreement.agreement_number}</h1>
        <div class="meta">
            <p><strong>Client:</strong> {agreement.client_name} ({agreement.company_name or ''})</p>
            <p><strong>Project:</strong> {agreement.project_name or agreement.agreement_type}</p>
            <p><strong>Total Value:</strong> INR {agreement.total_value}</p>
            <p><strong>Term:</strong> {agreement.start_date} to {agreement.end_date}</p>
        </div>
        <div>{scope_rendered}</div>
        </body></html>
        """

    pdf_bytes = generate_pdf_bytes(html_content)
    if not pdf_bytes:
        return HttpResponse('PDF generation unavailable.', status=500)

    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    disposition = 'attachment' if request.GET.get('download') == '1' else 'inline'
    response['Content-Disposition'] = f'{disposition}; filename="{agreement.agreement_number}.pdf"'
    return response
