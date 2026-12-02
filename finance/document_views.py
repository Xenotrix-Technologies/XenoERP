import json
import uuid
from decimal import Decimal
from datetime import datetime, date, timedelta
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse
from django.db.models import Sum, Count, Q
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from core.models import Organization, UserProfile, SystemNotification
from core.permissions import page_permission_required
from leads.models import Lead
from services.models import Service
from projects.models import Agreement, AgreementVersion
from finance.models import (
    DocumentSettings, Quotation, QuotationItem, QuotationPackage,
    QuotationDomainOption, QuotationPaymentStage, QuotationTerm,
    QuotationExclusion, QuotationActivity, QuotationVersion, DocumentTemplate
)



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


def get_or_create_document_settings(organization):
    settings, created = DocumentSettings.objects.get_or_create(
        organization=organization,
        defaults={
            'company_name': organization.name or 'Xenotrix Technologies',
            'address': '123 Tech Park, Suite 400, Hyderabad, Telangana, India',
            'phone': '+91 98765 43210',
            'email': 'contact@xenotrix.in',
            'website': 'https://xenotrix.in',
            'gstin': '36AAAAA0000A1Z5',
            'pan': 'ABCDE1234F',
            'bank_name': 'HDFC Bank',
            'account_name': (organization.name or 'Xenotrix Technologies') + ' Pvt Ltd',
            'account_number': '50200012345678',
            'ifsc_code': 'HDFC0001234',
            'upi_id': 'xenotrix@hdfcbank',
            'quotation_prefix': 'XT-QT',
            'agreement_prefix': 'XT-AGR',
            'next_quotation_number': 1,
            'next_agreement_number': 1,
            'footer_text': 'Thank you for choosing Xenotrix Technologies. For any queries, contact info@xenotrix.in.',
            'authorized_person_name': 'Authorized Signatory',
        }
    )
    return settings


from .document_services import (
    allocate_document_number,
    recalculate_quotation_totals_v2,
    build_document_variable_context,
    render_document_variables,
    validate_template_variables,
    generate_pdf_bytes,
)


def generate_next_quotation_number(organization):
    return allocate_document_number(organization, 'quotation')


def generate_next_agreement_number(organization):
    return allocate_document_number(organization, 'agreement')


def recalculate_quotation_totals(quotation):
    return recalculate_quotation_totals_v2(quotation)


def create_quotation_activity(quotation, user, activity_type, description, request=None):
    ip_addr = None
    if request:
        x_forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded:
            ip_addr = x_forwarded.split(',')[0].strip()
        else:
            ip_addr = request.META.get('REMOTE_ADDR')

    QuotationActivity.objects.create(
        quotation=quotation,
        user=user,
        activity_type=activity_type,
        description=description,
        ip_address=ip_addr
    )


def create_quotation_version_snapshot(quotation, user, summary="Saved version"):
    items_data = list(quotation.items.values())
    sections_data = list(quotation.sections.values())
    packages_data = list(quotation.packages.values())
    domains_data = list(quotation.domain_options.values())
    stages_data = list(quotation.payment_stages.values())
    terms_data = list(quotation.terms.values())
    exclusions_data = list(quotation.exclusions.values())

    snapshot = {
        'quotation_number': quotation.quotation_number,
        'project_title': quotation.project_title,
        'client_name': quotation.client_name,
        'company_name': quotation.company_name,
        'date': str(quotation.date),
        'valid_until': str(quotation.valid_until),
        'subtotal': str(quotation.subtotal),
        'discount_amount': str(quotation.discount_amount),
        'tax_amount': str(quotation.tax_amount),
        'grand_total': str(quotation.grand_total),
        'status': quotation.status,
        'objective_text': quotation.objective_text,
        'deliverables_summary_text': quotation.deliverables_summary_text,
        'success_metrics_text': quotation.success_metrics_text,
        'declaration_text': quotation.declaration_text,
        'items': items_data,
        'sections': sections_data,
        'packages': packages_data,
        'domain_options': domains_data,
        'payment_stages': stages_data,
        'terms': terms_data,
        'exclusions': exclusions_data,
    }

    QuotationVersion.objects.create(
        quotation=quotation,
        version_number=quotation.version,
        data_snapshot_json=json.dumps(snapshot, default=str),
        created_by=getattr(user, 'user', user) if user else None,
        change_summary=summary
    )


# ==========================================
# QUOTATIONS MANAGEMENT VIEWS
# ==========================================

@login_required
@page_permission_required('leads')
def quotation_quick_create_client(request):
    profile = get_user_profile(request.user)
    org = profile.organization

    if request.method == 'POST':
        try:
            data = json.loads(request.body) if request.content_type == 'application/json' else request.POST
            name = data.get('name', '').strip()
            company = data.get('company', '').strip()
            email = data.get('email', '').strip()
            phone = data.get('phone_number', '').strip()
            alt_phone = data.get('alt_phone_number', '').strip()
            location = data.get('location', '').strip()
            notes = data.get('notes', '').strip()

            if not name and not company:
                return JsonResponse({'success': False, 'error': 'Client Name or Company Name is required.'}, status=400)

            lead = Lead.objects.create(
                organization=org,
                name=name or company,
                company=company or name,
                email=email or None,
                phone_number=phone or 'N/A',
                alt_phone_number=alt_phone or '',
                location=location or '',
                notes=notes or '',
                status='Qualified',
                stage='Won',
                is_client=True,
                owner=profile
            )

            return JsonResponse({
                'success': True,
                'lead': {
                    'id': lead.id,
                    'name': lead.name,
                    'company': lead.company,
                    'email': lead.email or '',
                    'phone': lead.phone_number or '',
                    'alt_phone': lead.alt_phone_number or '',
                    'address': lead.location or '',
                }
            })
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

    return JsonResponse({'success': False, 'error': 'Invalid request method.'}, status=405)


@login_required
@page_permission_required('agreements')
def quotation_list(request):
    profile = get_user_profile(request.user)
    org = profile.organization
    
    # Auto-expire outdated quotations
    today = timezone.now().date()
    Quotation.objects.filter(
        organization=org,
        valid_until__lt=today,
        status__in=['Draft', 'Sent', 'Viewed']
    ).update(status='Expired')

    quotations = Quotation.objects.filter(organization=org).select_related('lead', 'project', 'prepared_by__user').order_by('-created_at')
    if request.GET.get('show_archived') != 'true':
        quotations = quotations.filter(is_archived=False)

    search_q = request.GET.get('search', '').strip()
    status_filter = request.GET.get('status', '').strip()
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()
    salesperson_filter = request.GET.get('salesperson', '').strip()

    if search_q:
        quotations = quotations.filter(
            Q(quotation_number__icontains=search_q) |
            Q(project_title__icontains=search_q) |
            Q(project__title__icontains=search_q) |
            Q(client_name__icontains=search_q) |
            Q(company_name__icontains=search_q) |
            Q(email__icontains=search_q) |
            Q(phone__icontains=search_q)
        )

    if status_filter:
        quotations = quotations.filter(status=status_filter)
    if date_from:
        quotations = quotations.filter(date__gte=date_from)
    if date_to:
        quotations = quotations.filter(date__lte=date_to)
    if salesperson_filter:
        quotations = quotations.filter(salesperson__icontains=salesperson_filter)

    all_qs = Quotation.objects.filter(organization=org, is_archived=False)
    total_count = all_qs.count()
    draft_count = all_qs.filter(status='Draft').count()
    pending_approval_count = all_qs.filter(status='Pending Internal Approval').count()
    sent_count = all_qs.filter(status='Sent').count()
    viewed_count = all_qs.filter(status='Viewed').count()
    accepted_count = all_qs.filter(status='Accepted').count()
    rejected_count = all_qs.filter(status='Rejected').count()
    expired_count = all_qs.filter(status='Expired').count()

    total_quoted_val = all_qs.exclude(status__in=['Cancelled', 'Archived']).aggregate(total=Sum('grand_total'))['total'] or Decimal('0.00')
    accepted_quoted_val = all_qs.filter(status='Accepted').aggregate(total=Sum('grand_total'))['total'] or Decimal('0.00')
    conversion_rate = round((accepted_count / total_count) * 100, 1) if total_count > 0 else 0.0

    doc_settings = get_or_create_document_settings(org)

    context = {
        'quotations': quotations,
        'search_q': search_q,
        'status_filter': status_filter,
        'total_count': total_count,
        'draft_count': draft_count,
        'pending_approval_count': pending_approval_count,
        'sent_count': sent_count,
        'viewed_count': viewed_count,
        'accepted_count': accepted_count,
        'rejected_count': rejected_count,
        'expired_count': expired_count,
        'total_quoted_val': total_quoted_val,
        'accepted_quoted_val': accepted_quoted_val,
        'conversion_rate': conversion_rate,
        'doc_settings': doc_settings,
        'profile': profile,
    }
    return render(request, 'quotations/quotation_list.html', context)


@login_required
@page_permission_required('agreements')
def quotation_create(request):
    profile = get_user_profile(request.user)
    org = profile.organization
    doc_settings = get_or_create_document_settings(org)

    lead_id = request.GET.get('lead_id')
    selected_lead = None
    if lead_id:
        selected_lead = Lead.objects.filter(organization=org, id=lead_id).first()

    leads = Lead.objects.filter(organization=org).order_by('-created_at')
    services = Service.objects.filter(organization=org).order_by('name')
    templates = DocumentTemplate.objects.filter(organization=org, is_active=True)

    if request.method == 'POST':
        try:
            data = json.loads(request.body) if request.content_type == 'application/json' else request.POST

            q_num = data.get('quotation_number') or generate_next_quotation_number(org)
            lead_fk = None
            if data.get('lead_id'):
                lead_fk = Lead.objects.filter(organization=org, id=data.get('lead_id')).first()

            project_fk = None
            if data.get('project_id'):
                from activities.models import Task
                project_fk = Task.objects.filter(id=data.get('project_id')).filter(Q(organization=org) | Q(lead__organization=org)).first()

            valid_until_str = data.get('valid_until')
            if valid_until_str:
                valid_until_dt = datetime.strptime(valid_until_str, '%Y-%m-%d').date()
            else:
                valid_until_dt = timezone.now().date() + timedelta(days=10)

            quotation = Quotation.objects.create(
                organization=org,
                quotation_number=q_num,
                lead=lead_fk,
                project=project_fk,
                project_title=data.get('project_title', 'Project Proposal'),
                client_name=(data.get('client_name') or (lead_fk.name if lead_fk else '') or 'Unnamed Client'),
                company_name=(data.get('company_name') or (lead_fk.company if lead_fk else '') or ''),
                email=(data.get('email') or (lead_fk.email if lead_fk else '') or ''),
                phone=(data.get('phone') or (lead_fk.phone_number if lead_fk else '') or ''),
                alt_phone=(data.get('alt_phone') or (lead_fk.alt_phone_number if lead_fk else '') or ''),
                address=(data.get('address') or (lead_fk.address if lead_fk else '') or ''),
                city=data.get('city', ''),
                state=data.get('state', ''),
                country=data.get('country', 'India'),
                gstin=(data.get('gstin') or (lead_fk.gstin if lead_fk else '') or ''),
                contact_person=(data.get('contact_person') or (lead_fk.name if lead_fk else '') or ''),
                lead_source=(data.get('lead_source') or (lead_fk.lead_source if lead_fk else '') or ''),
                date=data.get('date') or timezone.now().date(),
                valid_until=valid_until_dt,
                prepared_by=profile,
                salesperson=data.get('salesperson', profile.user.get_full_name() or profile.user.username),
                currency=data.get('currency', doc_settings.default_currency),
                payment_terms_summary=data.get('payment_terms_summary', '50% Advance / 50% Completion'),
                reference_number=data.get('reference_number', '') or None,
                notes=data.get('notes', ''),
                internal_notes=data.get('internal_notes', ''),
                template_style=data.get('template_style', 'default'),
                objective_text=data.get('objective_text', ''),
                deliverables_summary_text=data.get('deliverables_summary_text', ''),
                success_metrics_text=data.get('success_metrics_text', ''),
                declaration_text=data.get('declaration_text', ''),
                sections_data_json=json.dumps(data.get('sections', [])) if isinstance(data.get('sections'), list) else data.get('sections_data_json', '[]'),
                show_bank_details=bool(data.get('show_bank_details', False)),
                discount_type=data.get('discount_type', 'fixed'),
                discount_rate=Decimal(str(data.get('discount_rate', 0))),
                discount_amount=Decimal(str(data.get('discount_amount', 0))),
                tax_mode=data.get('tax_mode', 'exclusive'),
                gst_type=data.get('gst_type', getattr(doc_settings, 'default_gst_type', 'none')),
                tax_rate=Decimal(str(data.get('tax_rate', 0))),
                additional_charges=Decimal(str(data.get('additional_charges', 0))),
                advance_amount=Decimal(str(data.get('advance_amount', 0))),
                status=data.get('status', 'Draft'),
            )

            # Insert Dynamic Sections
            sections_list = data.get('sections', [])
            for idx, sec in enumerate(sections_list):
                if isinstance(sec, dict) and sec.get('title'):
                    QuotationSection.objects.create(
                        quotation=quotation,
                        section_type=sec.get('section_type', 'custom_text'),
                        title=sec.get('title'),
                        content=sec.get('content', ''),
                        position=idx,
                        is_visible=bool(sec.get('is_visible', True))
                    )

            # Insert Dynamic Line Items
            items_list = data.get('items', [])
            for idx, item in enumerate(items_list):
                QuotationItem.objects.create(
                    quotation=quotation,
                    section_name=item.get('section_name') or 'Services',
                    title=item.get('title', 'Service Item'),
                    description=item.get('description', ''),
                    deliverables=item.get('deliverables', ''),
                    features=item.get('features', ''),
                    notes=item.get('notes', ''),
                    pricing_type=item.get('pricing_type', 'fixed'),
                    quantity=Decimal(str(item.get('quantity', 1))),
                    unit=item.get('unit', 'Item'),
                    unit_price=Decimal(str(item.get('unit_price', 0))),
                    discount_type=item.get('discount_type', 'fixed'),
                    discount=Decimal(str(item.get('discount', 0))),
                    tax_rate=Decimal(str(item.get('tax_rate', 0))),
                    is_optional=bool(item.get('is_optional', False)),
                    position=idx
                )

            # Insert Domain Options if provided
            domains_list = data.get('domain_options', [])
            for dom in domains_list:
                if dom.get('domain_name'):
                    QuotationDomainOption.objects.create(
                        quotation=quotation,
                        domain_name=dom.get('domain_name'),
                        period=dom.get('period', '3 Years'),
                        price=Decimal(str(dom.get('price', 0))),
                        is_recommended=bool(dom.get('is_recommended', False)),
                        is_selected=bool(dom.get('is_selected', False))
                    )

            # Insert Payment Stages
            stages_list = data.get('payment_stages', [])
            for idx, stage in enumerate(stages_list):
                if stage.get('stage_name'):
                    due_dt = None
                    if stage.get('due_date'):
                        try: due_dt = datetime.strptime(stage['due_date'], '%Y-%m-%d').date()
                        except: pass
                    QuotationPaymentStage.objects.create(
                        quotation=quotation,
                        stage_name=stage.get('stage_name'),
                        percentage=Decimal(str(stage.get('percentage', 0))),
                        amount=Decimal(str(stage.get('amount', 0))),
                        due_date=due_dt,
                        description=stage.get('description', ''),
                        position=idx
                    )

            # Insert Terms & Conditions
            terms_list = data.get('terms', [])
            for idx, t in enumerate(terms_list):
                if isinstance(t, dict) and t.get('content'):
                    QuotationTerm.objects.create(
                        quotation=quotation,
                        clause_title=t.get('clause_title', ''),
                        content=t.get('content'),
                        position=idx
                    )
                elif isinstance(t, str) and t.strip():
                    QuotationTerm.objects.create(
                        quotation=quotation,
                        content=t.strip(),
                        position=idx
                    )

            # Insert Exclusions
            exclusions_list = data.get('exclusions', [])
            for idx, ex in enumerate(exclusions_list):
                if isinstance(ex, dict) and ex.get('service_name'):
                    QuotationExclusion.objects.create(
                        quotation=quotation,
                        service_name=ex.get('service_name'),
                        charges_description=ex.get('charges_description', ''),
                        position=idx
                    )

            recalculate_quotation_totals(quotation)
            create_quotation_activity(quotation, profile, 'Created', f'Quotation {quotation.quotation_number} created.', request)
            create_quotation_version_snapshot(quotation, profile, 'Initial creation')

            if request.content_type == 'application/json':
                return JsonResponse({
                    'success': True,
                    'quotation_id': quotation.id,
                    'quotation_number': quotation.quotation_number,
                    'redirect_url': f'/quotations/{quotation.id}/'
                })
            
            return redirect('quotation_detail', quotation_id=quotation.id)

        except Exception as e:
            if request.content_type == 'application/json':
                return JsonResponse({'success': False, 'error': str(e)}, status=400)
            return render(request, 'quotations/quotation_form.html', {
                'error': str(e),
                'leads': leads,
                'services': services,
                'doc_settings': doc_settings,
                'default_q_num': generate_next_quotation_number(org),
                'selected_lead': selected_lead,
            })

    default_q_num = generate_next_quotation_number(org)
    context = {
        'leads': leads,
        'services': services,
        'templates': templates,
        'doc_settings': doc_settings,
        'default_q_num': default_q_num,
        'selected_lead': selected_lead,
        'today_date': timezone.now().date().strftime('%Y-%m-%d'),
        'valid_date': (timezone.now().date() + timedelta(days=10)).strftime('%Y-%m-%d'),
        'profile': profile,
    }
    return render(request, 'quotations/quotation_form.html', context)


@login_required
@page_permission_required('agreements')
def quotation_edit(request, quotation_id):
    profile = get_user_profile(request.user)
    org = profile.organization
    quotation = get_object_or_404(Quotation, organization=org, id=quotation_id)
    doc_settings = get_or_create_document_settings(org)

    leads = Lead.objects.filter(organization=org).order_by('-created_at')
    services = Service.objects.filter(organization=org).order_by('name')

    if request.method == 'POST':
        try:
            data = json.loads(request.body) if request.content_type == 'application/json' else request.POST

            if quotation.status in ('Accepted', 'Sent', 'Viewed', 'Approved'):
                return JsonResponse({'success': False, 'error': f'{quotation.status} quotations cannot be silently overwritten. Please create a new revision.'}, status=400)

            if data.get('lead_id'):
                quotation.lead = Lead.objects.filter(organization=org, id=data.get('lead_id')).first()
            
            quotation.project_title = data.get('project_title', quotation.project_title)
            quotation.client_name = data.get('client_name', quotation.client_name)
            quotation.company_name = data.get('company_name', quotation.company_name)
            quotation.email = data.get('email', quotation.email)
            quotation.phone = data.get('phone', quotation.phone)
            quotation.alt_phone = data.get('alt_phone', quotation.alt_phone)
            quotation.address = data.get('address', quotation.address)
            quotation.city = data.get('city', quotation.city)
            quotation.state = data.get('state', quotation.state)
            quotation.country = data.get('country', quotation.country)
            quotation.gstin = data.get('gstin', quotation.gstin)
            quotation.contact_person = data.get('contact_person', quotation.contact_person)
            quotation.lead_source = data.get('lead_source', quotation.lead_source)
            quotation.currency = data.get('currency', quotation.currency)
            quotation.payment_terms_summary = data.get('payment_terms_summary', quotation.payment_terms_summary)
            quotation.notes = data.get('notes', quotation.notes)
            quotation.template_style = data.get('template_style', quotation.template_style)
            
            quotation.objective_text = data.get('objective_text', quotation.objective_text)
            quotation.deliverables_summary_text = data.get('deliverables_summary_text', quotation.deliverables_summary_text)
            quotation.success_metrics_text = data.get('success_metrics_text', quotation.success_metrics_text)
            quotation.declaration_text = data.get('declaration_text', quotation.declaration_text)
            if 'sections' in data:
                quotation.sections_data_json = json.dumps(data.get('sections', []))
            if 'show_bank_details' in data:
                quotation.show_bank_details = bool(data.get('show_bank_details', False))
            
            quotation.discount_type = data.get('discount_type', quotation.discount_type)
            if data.get('discount_rate') is not None:
                quotation.discount_rate = Decimal(str(data.get('discount_rate', 0)))
            if data.get('discount_amount') is not None:
                quotation.discount_amount = Decimal(str(data.get('discount_amount', 0)))
            if data.get('tax_rate') is not None:
                quotation.tax_rate = Decimal(str(data.get('tax_rate', 0)))

            if data.get('valid_until'):
                quotation.valid_until = datetime.strptime(data['valid_until'], '%Y-%m-%d').date()

            quotation.version += 1
            quotation.save()

            if 'sections' in data:
                quotation.sections.all().delete()
                for idx, sec in enumerate(data['sections']):
                    if isinstance(sec, dict) and sec.get('title'):
                        QuotationSection.objects.create(
                            quotation=quotation,
                            section_type=sec.get('section_type', 'custom_text'),
                            title=sec.get('title'),
                            content=sec.get('content', ''),
                            position=idx,
                            is_visible=bool(sec.get('is_visible', True))
                        )

            if 'items' in data:
                quotation.items.all().delete()
                for idx, item in enumerate(data['items']):
                    QuotationItem.objects.create(
                        quotation=quotation,
                        section_name=item.get('section_name') or 'Services',
                        title=item.get('title', 'Service Item'),
                        description=item.get('description', ''),
                        deliverables=item.get('deliverables', ''),
                        features=item.get('features', ''),
                        notes=item.get('notes', ''),
                        pricing_type=item.get('pricing_type', 'fixed'),
                        quantity=Decimal(str(item.get('quantity', 1))),
                        unit=item.get('unit', 'Item'),
                        unit_price=Decimal(str(item.get('unit_price', 0))),
                        discount_type=item.get('discount_type', 'fixed'),
                        discount=Decimal(str(item.get('discount', 0))),
                        tax_rate=Decimal(str(item.get('tax_rate', 0))),
                        is_optional=bool(item.get('is_optional', False)),
                        position=idx
                    )

            if 'domain_options' in data:
                quotation.domain_options.all().delete()
                for dom in data['domain_options']:
                    if dom.get('domain_name'):
                        QuotationDomainOption.objects.create(
                            quotation=quotation,
                            domain_name=dom.get('domain_name'),
                            period=dom.get('period', '3 Years'),
                            price=Decimal(str(dom.get('price', 0))),
                            is_recommended=bool(dom.get('is_recommended', False)),
                            is_selected=bool(dom.get('is_selected', False))
                        )

            if 'payment_stages' in data:
                quotation.payment_stages.all().delete()
                for idx, stage in enumerate(data['payment_stages']):
                    if stage.get('stage_name'):
                        due_dt = None
                        if stage.get('due_date'):
                            try: due_dt = datetime.strptime(stage['due_date'], '%Y-%m-%d').date()
                            except: pass
                        QuotationPaymentStage.objects.create(
                            quotation=quotation,
                            stage_name=stage.get('stage_name'),
                            percentage=Decimal(str(stage.get('percentage', 0))),
                            amount=Decimal(str(stage.get('amount', 0))),
                            due_date=due_dt,
                            description=stage.get('description', ''),
                            position=idx
                        )

            if 'terms' in data:
                quotation.terms.all().delete()
                for idx, t in enumerate(data['terms']):
                    if isinstance(t, dict) and t.get('content'):
                        QuotationTerm.objects.create(
                            quotation=quotation,
                            clause_title=t.get('clause_title', ''),
                            content=t.get('content'),
                            position=idx
                        )
                    elif isinstance(t, str) and t.strip():
                        QuotationTerm.objects.create(
                            quotation=quotation,
                            content=t.strip(),
                            position=idx
                        )

            if 'exclusions' in data:
                quotation.exclusions.all().delete()
                for idx, ex in enumerate(data['exclusions']):
                    if isinstance(ex, dict) and ex.get('service_name'):
                        QuotationExclusion.objects.create(
                            quotation=quotation,
                            service_name=ex.get('service_name'),
                            charges_description=ex.get('charges_description', ''),
                            position=idx
                        )

            recalculate_quotation_totals(quotation)
            create_quotation_activity(quotation, profile, 'Edited', f'Updated quotation {quotation.quotation_number} (v{quotation.version}).', request)
            create_quotation_version_snapshot(quotation, profile, f'Updated to version {quotation.version}')

            if request.content_type == 'application/json':
                return JsonResponse({'success': True, 'redirect_url': f'/quotations/{quotation.id}/'})
            return redirect('quotation_detail', quotation_id=quotation.id)

        except Exception as e:
            if request.content_type == 'application/json':
                return JsonResponse({'success': False, 'error': str(e)}, status=400)

    context = {
        'quotation': quotation,
        'leads': leads,
        'services': services,
        'doc_settings': doc_settings,
        'profile': profile,
    }
    return render(request, 'quotations/quotation_form.html', context)


@login_required
@page_permission_required('agreements')
def quotation_detail(request, quotation_id):
    profile = get_user_profile(request.user)
    org = profile.organization
    quotation = get_object_or_404(Quotation, organization=org, id=quotation_id)
    doc_settings = get_or_create_document_settings(org)
    activities = quotation.activities.all()
    sections = quotation.sections.filter(is_visible=True)

    context = {
        'quotation': quotation,
        'doc_settings': doc_settings,
        'activities': activities,
        'sections': sections,
        'profile': profile,
    }
    return render(request, 'quotations/quotation_detail.html', context)


@login_required
@page_permission_required('agreements')
def quotation_duplicate(request, quotation_id):
    profile = get_user_profile(request.user)
    org = profile.organization
    orig_q = get_object_or_404(Quotation, organization=org, id=quotation_id)

    new_q_num = generate_next_quotation_number(org)
    new_q = Quotation.objects.create(
        organization=org,
        quotation_number=new_q_num,
        lead=orig_q.lead,
        project_title=orig_q.project_title,
        client_name=orig_q.client_name,
        company_name=orig_q.company_name,
        email=orig_q.email,
        phone=orig_q.phone,
        alt_phone=orig_q.alt_phone,
        address=orig_q.address,
        city=orig_q.city,
        state=orig_q.state,
        country=orig_q.country,
        gstin=orig_q.gstin,
        contact_person=orig_q.contact_person,
        lead_source=orig_q.lead_source,
        date=timezone.now().date(),
        valid_until=timezone.now().date() + timedelta(days=10),
        prepared_by=profile,
        salesperson=orig_q.salesperson,
        currency=orig_q.currency,
        payment_terms_summary=orig_q.payment_terms_summary,
        notes=orig_q.notes,
        template_style=orig_q.template_style,
        objective_text=orig_q.objective_text,
        deliverables_summary_text=orig_q.deliverables_summary_text,
        success_metrics_text=orig_q.success_metrics_text,
        declaration_text=orig_q.declaration_text,
        sections_data_json=orig_q.sections_data_json,
        discount_type=orig_q.discount_type,
        discount_rate=orig_q.discount_rate,
        discount_amount=orig_q.discount_amount,
        tax_rate=orig_q.tax_rate,
        tax_amount=orig_q.tax_amount,
        status='Draft',
        subtotal=orig_q.subtotal,
        grand_total=orig_q.grand_total,
        one_time_total=orig_q.one_time_total,
        monthly_recurring_total=orig_q.monthly_recurring_total,
        yearly_recurring_total=orig_q.yearly_recurring_total
    )

    for sec in orig_q.sections.all():
        QuotationSection.objects.create(
            quotation=new_q,
            section_type=sec.section_type,
            title=sec.title,
            content=sec.content,
            position=sec.position,
            is_visible=sec.is_visible
        )

    for item in orig_q.items.all():
        QuotationItem.objects.create(
            quotation=new_q,
            section_name=item.section_name,
            service=item.service,
            title=item.title,
            description=item.description,
            deliverables=item.deliverables,
            features=item.features,
            notes=item.notes,
            pricing_type=item.pricing_type,
            quantity=item.quantity,
            unit=item.unit,
            unit_price=item.unit_price,
            discount_type=item.discount_type,
            discount=item.discount,
            tax_rate=item.tax_rate,
            line_total=item.line_total,
            is_optional=item.is_optional,
            position=item.position
        )

    for pkg in orig_q.packages.all():
        QuotationPackage.objects.create(
            quotation=new_q,
            package_name=pkg.package_name,
            price=pkg.price,
            billing_frequency=pkg.billing_frequency,
            description=pkg.description,
            deliverables_text=pkg.deliverables_text,
            inclusions_text=pkg.inclusions_text,
            exclusions_text=pkg.exclusions_text,
            terms_text=pkg.terms_text
        )

    for dom in orig_q.domain_options.all():
        QuotationDomainOption.objects.create(
            quotation=new_q,
            domain_name=dom.domain_name,
            period=dom.period,
            price=dom.price,
            is_recommended=dom.is_recommended,
            is_selected=dom.is_selected
        )

    for stg in orig_q.payment_stages.all():
        QuotationPaymentStage.objects.create(
            quotation=new_q,
            stage_name=stg.stage_name,
            percentage=stg.percentage,
            amount=stg.amount,
            due_date=stg.due_date,
            description=stg.description,
            position=stg.position
        )

    for t in orig_q.terms.all():
        QuotationTerm.objects.create(quotation=new_q, clause_title=t.clause_title, content=t.content, position=t.position)
    for ex in orig_q.exclusions.all():
        QuotationExclusion.objects.create(quotation=new_q, service_name=ex.service_name, charges_description=ex.charges_description, position=ex.position)

    create_quotation_activity(new_q, profile, 'Created', f'Duplicated from {orig_q.quotation_number}.', request)

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'success': True, 'redirect_url': f'/quotations/{new_q.id}/'})
    return redirect('quotation_detail', quotation_id=new_q.id)


@login_required
@page_permission_required('quotations')
def quotation_update_status(request, quotation_id):
    profile = get_user_profile(request.user)
    org = profile.organization
    quotation = get_object_or_404(Quotation, organization=org, id=quotation_id)

    if request.method == 'POST':
        data = json.loads(request.body) if request.content_type == 'application/json' else request.POST
        new_status = data.get('status')

        if new_status in dict(Quotation.STATUS_CHOICES):
            role_lower = (profile.role or '').lower()
            is_approver = request.user.is_superuser or any(r in role_lower for r in ['admin', 'manager'])
            if new_status in ('Approved', 'Accepted', 'Cancelled') and not is_approver:
                return JsonResponse({'success': False, 'error': 'Only authorized managers/admins can approve, accept, or cancel quotations.'}, status=403)

            old_status = quotation.status
            quotation.status = new_status
            if new_status == 'Approved':
                quotation.approved_by = profile
                quotation.approved_at = timezone.now()
            elif new_status == 'Accepted':
                quotation.accepted_at = timezone.now()
            elif new_status == 'Sent':
                quotation.sent_at = timezone.now()
            elif new_status == 'Archived':
                quotation.is_archived = True
            quotation.save()
            create_quotation_activity(quotation, profile, 'Status Changed', f'Status changed from {old_status} to {new_status}.', request)
            from core.utils import log_audit_event
            log_audit_event(request, f'QUOTATION_STATUS_{new_status.upper().replace(" ", "_")}', 'quotations', quotation, f"{old_status} -> {new_status}")

            return JsonResponse({'success': True, 'new_status': new_status})

    return JsonResponse({'success': False, 'error': 'Invalid status update request.'}, status=400)


@login_required
@page_permission_required('quotations')
def quotation_create_revision(request, quotation_id):
    """Create a new editable revision of an issued/sent/accepted quotation while preserving the previous snapshot."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'POST required.'}, status=405)
    profile = get_user_profile(request.user)
    org = profile.organization
    quotation = get_object_or_404(Quotation, organization=org, id=quotation_id)

    create_quotation_version_snapshot(quotation, request.user, summary=f"Snapshot before revision v{quotation.version + 1}")
    quotation.version += 1
    quotation.status = 'Draft'
    quotation.revision_notes = (request.POST.get('revision_notes') or '').strip() or quotation.revision_notes
    quotation.save(update_fields=['version', 'status', 'revision_notes', 'updated_at'])
    create_quotation_activity(quotation, profile, 'Revision Created', f'Created revision v{quotation.version}.', request)
    from core.utils import log_audit_event
    log_audit_event(request, 'QUOTATION_REVISION', 'quotations', quotation, f"Revision v{quotation.version} created")

    return JsonResponse({'success': True, 'version': quotation.version, 'status': quotation.status})


@login_required
@page_permission_required('quotations')
def quotation_send_email(request, quotation_id):
    """Send quotation email to client and record truthful dispatch log."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'POST required.'}, status=405)
    profile = get_user_profile(request.user)
    org = profile.organization
    quotation = get_object_or_404(Quotation, organization=org, id=quotation_id)
    to_email = (request.POST.get('to_email') or quotation.email or '').strip()
    if not to_email:
        return JsonResponse({'success': False, 'error': 'Recipient email is required.'}, status=400)

    from django.core.mail import send_mail
    from django.conf import settings as dj_settings
    doc_settings = get_or_create_document_settings(org)
    subject = request.POST.get('subject') or f"Quotation {quotation.quotation_number} from {doc_settings.company_name}"
    body = request.POST.get('message') or (
        f"Dear {quotation.client_name},\n\n"
        f"Please find your quotation {quotation.quotation_number} (Grand Total: {quotation.currency} {quotation.grand_total:.2f}).\n"
        f"View online: /quotation/view/{quotation.public_token}/\n\nRegards,\n{doc_settings.company_name}"
    )
    send_mail(subject, body, getattr(dj_settings, 'DEFAULT_FROM_EMAIL', 'noreply@xenocrm.com'), [to_email], fail_silently=False)

    quotation.status = 'Sent'
    quotation.sent_at = timezone.now()
    quotation.save(update_fields=['status', 'sent_at', 'updated_at'])
    create_quotation_activity(quotation, profile, 'Email Dispatched', f'Quotation email dispatched to {to_email}.', request)
    return JsonResponse({'success': True, 'status': quotation.status, 'message': f'Email dispatched to {to_email}.'})


@login_required
@page_permission_required('quotations')
def quotation_pdf_view(request, quotation_id):
    """Generate and serve a branded PDF for a quotation."""
    profile = get_user_profile(request.user)
    org = profile.organization
    quotation = get_object_or_404(Quotation, organization=org, id=quotation_id)
    doc_settings = get_or_create_document_settings(org)

    items_rows = "".join([
        f"<tr><td>{it.title}</td><td>{it.quantity} {it.unit}</td><td>{it.unit_price:.2f}</td><td>{it.discount:.2f}</td><td>{it.tax_rate:.1f}%</td><td>{it.line_total:.2f}</td></tr>"
        for it in quotation.items.all()
    ])
    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
    body {{ font-family: Helvetica, Arial, sans-serif; font-size: 11px; color: #1e293b; }}
    .hdr {{ border-bottom: 2px solid #0053db; padding-bottom: 10px; margin-bottom: 16px; }}
    h1 {{ color: #0053db; margin: 0; font-size: 18px; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 12px; }}
    th, td {{ border: 1px solid #cbd5e1; padding: 6px; text-align: left; }}
    th {{ background: #f1f5f9; }}
    .totals {{ margin-top: 14px; text-align: right; }}
    </style></head><body>
    <div class="hdr"><h1>{doc_settings.legal_name or doc_settings.company_name}</h1>
    <div>{doc_settings.address} | {doc_settings.email} | GSTIN: {doc_settings.gstin or ''}</div></div>
    <h2>QUOTATION: {quotation.quotation_number} (v{quotation.version})</h2>
    <p><strong>Client:</strong> {quotation.client_name} ({quotation.company_name or ''})<br>
    <strong>Project:</strong> {quotation.project.title if quotation.project else quotation.project_title}<br>
    <strong>Date:</strong> {quotation.date} | <strong>Valid Until:</strong> {quotation.valid_until}</p>
    <table><thead><tr><th>Item</th><th>Qty</th><th>Unit Price</th><th>Discount</th><th>Tax %</th><th>Line Total</th></tr></thead>
    <tbody>{items_rows}</tbody></table>
    <div class="totals">
    <p>Subtotal: {quotation.currency} {quotation.subtotal:.2f}<br>
    Discount: {quotation.currency} {quotation.discount_amount:.2f}<br>
    CGST: {quotation.currency} {quotation.cgst_amount:.2f} | SGST: {quotation.currency} {quotation.sgst_amount:.2f} | IGST: {quotation.currency} {quotation.igst_amount:.2f}<br>
    <strong>Grand Total: {quotation.currency} {quotation.grand_total:.2f}</strong></p>
    </div>
    <p><small>{doc_settings.footer_text}</small></p></body></html>"""

    pdf_bytes = generate_pdf_bytes(html)
    if not pdf_bytes:
        return HttpResponse(html, content_type='text/html')
    resp = HttpResponse(pdf_bytes, content_type='application/pdf')
    resp['Content-Disposition'] = f'attachment; filename="{quotation.quotation_number}.pdf"'
    return resp


@login_required
@page_permission_required('agreements')
def quotation_delete(request, quotation_id):
    profile = get_user_profile(request.user)
    org = profile.organization
    quotation = get_object_or_404(Quotation, organization=org, id=quotation_id)

    if request.method == 'POST':
        q_num = quotation.quotation_number
        quotation.delete()
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': f'Quotation {q_num} deleted.'})
        return redirect('quotation_list')

    return JsonResponse({'success': False, 'error': 'Invalid request method.'}, status=405)


@login_required
@page_permission_required('agreements')
def quotation_convert_to_agreement(request, quotation_id):
    profile = get_user_profile(request.user)
    org = profile.organization
    quotation = get_object_or_404(Quotation, organization=org, id=quotation_id)

    agr_num = generate_next_agreement_number(org)

    scope_lines = []
    deliverable_lines = []
    for item in quotation.items.all():
        desc = item.description or 'Standard service execution'
        scope_lines.append(f"• {item.title}: {desc}")
        if item.deliverables:
            deliverable_lines.append(f"• {item.title}: {item.deliverables}")
        else:
            deliverable_lines.append(f"• {item.title} ({item.quantity} {item.unit})")

    for pkg in quotation.packages.all():
        scope_lines.append(f"• Package: {pkg.package_name} - {pkg.description}")
        if pkg.deliverables_text:
            deliverable_lines.append(f"• {pkg.deliverables_text}")

    scope_str = "\n".join(scope_lines)
    deliverables_str = "\n".join(deliverable_lines)

    pmt_lines = []
    for stage in quotation.payment_stages.all():
        pmt_lines.append(f"• {stage.stage_name}: {stage.percentage}% (₹{stage.amount}) - Due: {stage.due_date or 'On Milestone'}")
    payment_terms_str = "\n".join(pmt_lines) if pmt_lines else quotation.payment_terms_summary

    agreement = Agreement.objects.create(
        organization=org,
        agreement_number=agr_num,
        quotation=quotation,
        lead=quotation.lead,
        project=quotation.project,
        date=timezone.now().date(),
        start_date=timezone.now().date(),
        end_date=timezone.now().date() + timedelta(days=365),
        client_name=quotation.client_name,
        company_name=quotation.company_name,
        client_email=quotation.email,
        client_phone=quotation.phone,
        client_address=quotation.address,
        gstin=quotation.gstin,
        agreement_type='Website Development Agreement' if 'Website' in (quotation.items.first().title if quotation.items.exists() else '') else 'Service Agreement',
        project_name=quotation.project_title or (quotation.items.first().title if quotation.items.exists() else 'CRM Digital Service'),
        monthly_fee=quotation.monthly_recurring_total,
        advance_payment=quotation.payment_stages.first().amount if quotation.payment_stages.exists() else Decimal('0.00'),
        total_value=quotation.grand_total,
        scope_of_work=scope_str,
        deliverables_text=deliverables_str,
        payment_terms_text=payment_terms_str,
        governing_law='Laws of Telangana, India',
        status='Draft'
    )

    create_quotation_activity(quotation, profile, 'Converted', f'Converted quotation {quotation.quotation_number} into agreement {agreement.agreement_number}.', request)

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'success': True, 'agreement_id': agreement.id, 'redirect_url': f'/agreements/{agreement.id}/edit/'})

    return redirect('edit_agreement', agreement_id=agreement.id)


# ==========================================
# PUBLIC CLIENT VIEW & E-SIGNATURE VIEWS
# ==========================================

def public_quotation_view(request, public_token):
    quotation = get_object_or_404(Quotation, public_token=public_token)
    doc_settings = get_or_create_document_settings(quotation.organization)

    if quotation.status in ['Draft', 'Sent']:
        quotation.status = 'Viewed'
        quotation.save()
        create_quotation_activity(quotation, None, 'Viewed', 'Client opened public quotation link.', request)

        for user_prof in UserProfile.objects.filter(organization=quotation.organization):
            SystemNotification.objects.create(
                user=user_prof.user,
                message=f"Client '{quotation.client_name}' viewed quotation {quotation.quotation_number}.",
                type='info'
            )

    sections = quotation.sections.filter(is_visible=True)

    context = {
        'quotation': quotation,
        'doc_settings': doc_settings,
        'sections': sections,
        'items': quotation.items.all(),
        'included_items': quotation.items.filter(is_optional=False),
        'optional_items': quotation.items.filter(is_optional=True),
        'packages': quotation.packages.all(),
        'domain_options': quotation.domain_options.all(),
        'payment_stages': quotation.payment_stages.all(),
        'terms': quotation.terms.all(),
        'exclusions': quotation.exclusions.all(),
    }
    return render(request, 'quotations/quotation_public.html', context)



@csrf_exempt
def public_quotation_accept(request, public_token):
    quotation = get_object_or_404(Quotation, public_token=public_token)

    if request.method == 'POST':
        data = json.loads(request.body) if request.content_type == 'application/json' else request.POST

        client_name = data.get('name') or quotation.client_name
        client_email = data.get('email') or quotation.email

        x_forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
        client_ip = x_forwarded.split(',')[0].strip() if x_forwarded else request.META.get('REMOTE_ADDR')

        quotation.status = 'Accepted'
        quotation.accepted_at = timezone.now()
        quotation.accepted_by_name = client_name
        quotation.accepted_by_email = client_email
        quotation.accepted_ip = client_ip
        quotation.save()

        if quotation.lead:
            quotation.lead.status = 'Qualified'
            quotation.lead.is_client = True
            quotation.lead.save()

        create_quotation_activity(quotation, None, 'Accepted', f'Quotation accepted by {client_name} ({client_email}).', request)

        for user_prof in UserProfile.objects.filter(organization=quotation.organization):
            SystemNotification.objects.create(
                user=user_prof.user,
                message=f"🎉 Quotation {quotation.quotation_number} was ACCEPTED by {client_name}!",
                type='success'
            )

        return JsonResponse({
            'success': True,
            'message': 'Quotation accepted successfully!',
            'accepted_at': quotation.accepted_at.strftime('%b %d, %Y %I:%M %p')
        })

    return JsonResponse({'success': False, 'error': 'Invalid request method.'}, status=405)


@csrf_exempt
def public_quotation_reject(request, public_token):
    quotation = get_object_or_404(Quotation, public_token=public_token)

    if request.method == 'POST':
        data = json.loads(request.body) if request.content_type == 'application/json' else request.POST

        reason = data.get('reason', 'Other')
        notes = data.get('notes', '')

        quotation.status = 'Rejected'
        quotation.rejection_reason = reason
        quotation.rejection_notes = notes
        quotation.save()

        create_quotation_activity(quotation, None, 'Rejected', f'Quotation rejected by client. Reason: {reason}. Notes: {notes}', request)

        for user_prof in UserProfile.objects.filter(organization=quotation.organization):
            SystemNotification.objects.create(
                user=user_prof.user,
                message=f"Quotation {quotation.quotation_number} was REJECTED by client ({reason}).",
                type='error'
            )

        return JsonResponse({'success': True, 'message': 'Feedback submitted.'})

    return JsonResponse({'success': False, 'error': 'Invalid request method.'}, status=405)


def public_agreement_view(request, public_token):
    agreement = get_object_or_404(Agreement, public_token=public_token)
    doc_settings = get_or_create_document_settings(agreement.organization)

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

        if agreement.lead:
            agreement.lead.status = 'Qualified'
            agreement.lead.is_client = True
            agreement.lead.save()

        for user_prof in UserProfile.objects.filter(organization=agreement.organization):
            SystemNotification.objects.create(
                user=user_prof.user,
                message=f"✍️ Agreement {agreement.agreement_number} HAS BEEN SIGNED by {signer_name}!",
                type='success'
            )

        return JsonResponse({
            'success': True,
            'message': 'Agreement signed successfully!',
            'signed_at': agreement.signed_at.strftime('%b %d, %Y %I:%M %p')
        })

    return JsonResponse({'success': False, 'error': 'Invalid request method.'}, status=405)


# ==========================================
# DOCUMENT SETTINGS & TEMPLATES VIEWS
# ==========================================

@login_required
@page_permission_required('settings')
def document_settings_view(request):
    profile = get_user_profile(request.user)
    org = profile.organization
    settings_obj = get_or_create_document_settings(org)

    if request.method == 'POST':
        settings_obj.company_name = request.POST.get('company_name', settings_obj.company_name)
        settings_obj.address = request.POST.get('address', settings_obj.address)
        settings_obj.phone = request.POST.get('phone', settings_obj.phone)
        settings_obj.email = request.POST.get('email', settings_obj.email)
        settings_obj.website = request.POST.get('website', settings_obj.website)
        settings_obj.gstin = request.POST.get('gstin', settings_obj.gstin)
        settings_obj.pan = request.POST.get('pan', settings_obj.pan)
        
        settings_obj.bank_name = request.POST.get('bank_name', settings_obj.bank_name)
        settings_obj.account_name = request.POST.get('account_name', settings_obj.account_name)
        settings_obj.account_number = request.POST.get('account_number', settings_obj.account_number)
        settings_obj.ifsc_code = request.POST.get('ifsc_code', settings_obj.ifsc_code)
        settings_obj.upi_id = request.POST.get('upi_id', settings_obj.upi_id)
        if request.POST.get('opening_balance') is not None and request.POST.get('opening_balance') != '':
            try:
                settings_obj.opening_balance = float(request.POST.get('opening_balance'))
            except (ValueError, TypeError):
                pass
        
        settings_obj.default_currency = request.POST.get('default_currency', settings_obj.default_currency)
        if request.POST.get('default_tax_rate') not in (None, ''):
            try:
                settings_obj.default_tax_rate = Decimal(str(request.POST.get('default_tax_rate')))
            except Exception:
                pass
        settings_obj.default_gst_type = request.POST.get('default_gst_type', settings_obj.default_gst_type)
        settings_obj.legal_name = request.POST.get('legal_name', settings_obj.legal_name)
        settings_obj.quotation_prefix = request.POST.get('quotation_prefix', settings_obj.quotation_prefix)
        settings_obj.agreement_prefix = request.POST.get('agreement_prefix', settings_obj.agreement_prefix)
        settings_obj.proposal_prefix = request.POST.get('proposal_prefix', settings_obj.proposal_prefix)
        settings_obj.numbering_reset = request.POST.get('numbering_reset', settings_obj.numbering_reset)
        settings_obj.require_quotation_approval = request.POST.get('require_quotation_approval') in ['on', 'true', '1']
        settings_obj.require_agreement_approval = request.POST.get('require_agreement_approval') in ['on', 'true', '1']
        settings_obj.footer_text = request.POST.get('footer_text', settings_obj.footer_text)
        settings_obj.authorized_person_name = request.POST.get('authorized_person_name', settings_obj.authorized_person_name)

        settings_obj.logo_choice = request.POST.get('logo_choice', settings_obj.logo_choice)
        settings_obj.logo_url = request.POST.get('logo_url', '').strip() or None
        if request.FILES.get('logo_file'):
            settings_obj.logo_file = request.FILES.get('logo_file')
            settings_obj.logo_choice = 'upload'

        settings_obj.seal_choice = request.POST.get('seal_choice', settings_obj.seal_choice)
        settings_obj.seal_url = request.POST.get('seal_url', '').strip() or None
        if request.FILES.get('seal_file'):
            settings_obj.seal_file = request.FILES.get('seal_file')
            settings_obj.seal_choice = 'upload'

        settings_obj.authorized_signature_url = request.POST.get('authorized_signature_url', '').strip() or None
        if request.FILES.get('signature_file'):
            settings_obj.signature_file = request.FILES.get('signature_file')

        settings_obj.save()
        from core.utils import log_audit_event
        log_audit_event(request, 'UPDATE_DOCUMENT_SETTINGS', 'documents', settings_obj, 'Updated Document Settings')
        return redirect('document_settings')

    context = {
        'settings': settings_obj,
        'profile': profile,
    }
    return render(request, 'documents/document_settings.html', context)


@login_required
@page_permission_required('settings')
def document_templates_view(request):
    profile = get_user_profile(request.user)
    org = profile.organization
    templates = DocumentTemplate.objects.filter(organization=org, is_archived=False)

    if request.method == 'POST':
        action = request.POST.get('action', 'create')
        if action == 'archive' and request.POST.get('template_id', '').isdigit():
            tmpl = get_object_or_404(DocumentTemplate, organization=org, id=int(request.POST['template_id']))
            tmpl.is_archived = True
            tmpl.is_active = False
            tmpl.save(update_fields=['is_archived', 'is_active', 'updated_at'])
            return redirect('document_templates')
        if action == 'duplicate' and request.POST.get('template_id', '').isdigit():
            orig = get_object_or_404(DocumentTemplate, organization=org, id=int(request.POST['template_id']))
            DocumentTemplate.objects.create(
                organization=org, category=orig.category, title=f"{orig.title} (Copy)",
                description=orig.description, content_json=orig.content_json,
                header_html=orig.header_html, footer_html=orig.footer_html, version=1,
            )
            return redirect('document_templates')

        cat = request.POST.get('category', 'quotation')
        title = request.POST.get('title')
        desc = request.POST.get('description', '')
        content = request.POST.get('content_json', '{}')
        header_html = request.POST.get('header_html', '')
        footer_html = request.POST.get('footer_html', '')

        DocumentTemplate.objects.create(
            organization=org,
            category=cat,
            title=title,
            description=desc,
            content_json=content,
            header_html=header_html,
            footer_html=footer_html,
            is_default=bool(request.POST.get('is_default'))
        )
        return redirect('document_templates')

    context = {
        'templates': templates,
        'profile': profile,
    }
    return render(request, 'documents/document_templates.html', context)


@login_required
@page_permission_required('settings')
def document_template_delete(request, template_id):
    profile = get_user_profile(request.user)
    org = profile.organization
    tmpl = get_object_or_404(DocumentTemplate, organization=org, id=template_id)
    tmpl.delete()
    return redirect('document_templates')


# ==========================================
# LEAD TO CLIENT CONVERSION VIEW
# ==========================================

@login_required
@page_permission_required('leads')
def convert_lead_to_client(request, lead_id):
    profile = get_user_profile(request.user)
    if not request.user.is_superuser and not (profile.check_edit_permission('leads') or profile.check_edit_permission('clients')):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': 'You do not have permission to convert leads.'}, status=403)
        messages.error(request, 'You do not have permission to convert leads.')
        return redirect('contact_detail', lead_id=lead_id)

    org = profile.organization
    lead = get_object_or_404(Lead, organization=org, id=lead_id)

    if lead.is_client:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'already_converted': True, 'client_id': lead.id, 'message': 'Lead is already a client.'})
        return redirect('client_contact_detail', lead_id=lead.id)

    force_override = (request.POST.get('force_override') == 'true' or request.GET.get('force_override') == 'true')
    is_qualified = (lead.qualification_status == 'Qualified' or (lead.status or '').strip().lower() == 'qualified')
    if not is_qualified and not force_override:
        err_msg = 'Lead must be qualified before conversion to a client.'
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'requires_qualification': True, 'error': err_msg}, status=400)
        messages.error(request, err_msg)
        return redirect('contact_detail', lead_id=lead.id)

    # Duplicate client detection by email or company name
    confirm_duplicate = (request.POST.get('confirm_duplicate') == 'true')
    associate_existing_id = request.POST.get('associate_existing_id')
    if associate_existing_id:
        existing_client = get_object_or_404(Lead, organization=org, id=associate_existing_id, is_client=True)
        from leads.models import ClientContact
        from activities.models import Activity, Task
        ClientContact.objects.get_or_create(
            organization=org,
            client=existing_client,
            name=lead.name,
            defaults={'email': lead.email, 'phone': lead.phone_number, 'is_primary': False, 'notes': f'Merged from lead #{lead.id}'}
        )
        lead.activities.update(lead=existing_client)
        Task.objects.filter(lead=lead).update(lead=existing_client)
        Quotation.objects.filter(lead=lead).update(lead=existing_client)
        Invoice.objects.filter(lead=lead).update(lead=existing_client)
        Agreement.objects.filter(lead=lead).update(lead=existing_client)
        lead.converted_at = timezone.now()
        lead.converted_by = profile
        lead.stage = 'Won'
        lead.status = 'Converted'
        lead.save()
        Activity.objects.create(
            lead=existing_client,
            user=profile,
            type='Conversion',
            description=f"Associated lead '{lead.name}' (#{lead.id}) with existing client '{existing_client.company or existing_client.name}'."
        )
        from core.utils import log_audit_event
        log_audit_event(request, 'ASSOCIATE_LEAD_TO_CLIENT', 'leads', existing_client, f"Lead #{lead.id} associated to Client #{existing_client.id}")
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'client_id': existing_client.id, 'message': 'Lead associated with existing client.'})
        return redirect('client_contact_detail', lead_id=existing_client.id)

    if not confirm_duplicate:
        dup_q = Q(id=0)
        if lead.email:
            dup_q |= Q(email__iexact=lead.email.strip())
        if lead.company:
            dup_q |= Q(company__iexact=lead.company.strip())
        existing_dup = Lead.objects.filter(organization=org, is_client=True).filter(dup_q).exclude(id=lead.id).first()
        if existing_dup:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': False,
                    'duplicate_found': True,
                    'error': f"A client record already exists for '{existing_dup.company or existing_dup.name}' ({existing_dup.email or 'no email'}).",
                    'existing_client': {
                        'id': existing_dup.id,
                        'name': existing_dup.name,
                        'company': existing_dup.company,
                        'email': existing_dup.email or '',
                    }
                }, status=409)

    from projects.models import ClientStatus
    from leads.models import ClientContact
    from activities.models import Activity
    first_client_status = ClientStatus.objects.filter(organization=org).order_by('position', 'id').first()

    lead.is_client = True
    lead.qualification_status = 'Qualified'
    if not lead.qualified_at:
        lead.qualified_at = timezone.now()
        lead.qualified_by = profile
    lead.converted_at = timezone.now()
    lead.converted_by = profile
    lead.account_manager = lead.account_manager or lead.owner or profile
    lead.status = first_client_status.name if first_client_status else 'Active'
    lead.stage = 'Won'
    lead.save()

    ClientContact.objects.get_or_create(
        organization=org,
        client=lead,
        name=lead.name,
        defaults={
            'email': lead.email,
            'phone': lead.phone_number,
            'is_primary': True,
            'role_title': 'Primary Contact',
        }
    )

    Activity.objects.create(
        lead=lead,
        user=profile,
        type='Conversion',
        description=f"Lead '{lead.name}' ({lead.company}) converted to Client by {profile.user.get_full_name() or profile.user.username}."
    )
    from core.utils import log_audit_event
    log_audit_event(request, 'CONVERT_LEAD_TO_CLIENT', 'leads', lead, f"Converted lead '{lead.name}' ({lead.company}) to Client.")

    SystemNotification.objects.create(
        user=profile.user,
        message=f"Lead '{lead.name}' ({lead.company}) was successfully converted to a CLIENT!",
        type='success'
    )

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({
            'success': True,
            'client_id': lead.id,
            'redirect_url': f"/clients/contact/{lead.id}/",
            'message': 'Lead converted to Client successfully.'
        })

    return redirect('client_contact_detail', lead_id=lead.id)
