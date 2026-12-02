import csv
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.http import JsonResponse, HttpResponse
from django.contrib import messages
from django.urls import reverse
from django.db.models import Sum, Q, Count
from django.utils import timezone

from core.permissions import page_permission_required
from core.models import SystemNotification, UserProfile
from core.utils import get_or_create_dynamic_statuses, log_audit_event
from leads.models import Lead
from activities.models import Task
from .models import (
    Campaign, CampaignStatus, MarketingAccount, CampaignAdSet,
    CampaignAd, CampaignDailyInsight, CampaignSyncLog, SocialPost
)
from .meta_service import validate_meta_account, sync_meta_account_data


def _filter_campaigns(request, org):
    qs = Campaign.objects.filter(organization=org).select_related(
        'client', 'project', 'campaign_manager__user', 'marketing_account'
    ).prefetch_related('assigned_team')

    client_id = request.GET.get('client_id', '').strip()
    project_id = request.GET.get('project_id', '').strip()
    campaign_id = request.GET.get('campaign_id', '').strip()
    platform = request.GET.get('platform', '').strip()
    status = request.GET.get('status', '').strip()
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()

    if client_id and client_id.isdigit():
        qs = qs.filter(client_id=int(client_id))
    if project_id and project_id.isdigit():
        qs = qs.filter(project_id=int(project_id))
    if campaign_id and campaign_id.isdigit():
        qs = qs.filter(id=int(campaign_id))
    if platform:
        qs = qs.filter(platform__iexact=platform)
    if status:
        qs = qs.filter(status__iexact=status)
    if date_from:
        qs = qs.filter(Q(start_date__gte=date_from) | Q(created_at__date__gte=date_from))
    if date_to:
        qs = qs.filter(Q(end_date__lte=date_to) | Q(created_at__date__lte=date_to))

    return qs, {
        'client_id': client_id,
        'project_id': project_id,
        'campaign_id': campaign_id,
        'platform': platform,
        'status': status,
        'date_from': date_from,
        'date_to': date_to,
    }


@login_required
@page_permission_required('campaigns')
def campaign_view(request):
    org = request.user.profile.organization
    campaigns, filters = _filter_campaigns(request, org)

    total_spend = sum(float(c.spend or 0) for c in campaigns)
    total_gst = sum(c.calc_gst_amount for c in campaigns)
    total_spend_with_gst = round(total_spend + total_gst, 2)
    total_budget = sum(float(c.budget or 0) for c in campaigns)
    total_results = sum(c.effective_results for c in campaigns)
    total_impressions = sum(c.impressions or 0 for c in campaigns)
    total_reach = sum(c.reach or 0 for c in campaigns)
    total_clicks = sum(c.clicks or 0 for c in campaigns)
    total_conversions = sum(c.conversions or 0 for c in campaigns)
    avg_cost_per_result = round(total_spend / total_results, 2) if total_results > 0 else 0.00
    avg_cpc = round(total_spend / total_clicks, 2) if total_clicks > 0 else 0.00
    active_count = campaigns.filter(is_active=True).count()

    # Never pass access_token to template context
    meta_accounts = MarketingAccount.objects.filter(organization=org).select_related('client').defer('access_token')
    sync_logs = CampaignSyncLog.objects.filter(organization=org).select_related('marketing_account')[:10]
    clients = Lead.objects.filter(organization=org, is_client=True).order_by('company', 'name')
    projects = Task.objects.filter(Q(organization=org) | Q(lead__organization=org)).order_by('-created_at')
    staff = UserProfile.objects.filter(organization=org).select_related('user')

    context = {
        'campaigns': campaigns,
        'meta_accounts': meta_accounts,
        'sync_logs': sync_logs,
        'clients': clients,
        'projects': projects,
        'staff': staff,
        'filters': filters,
        'total_spend': total_spend,
        'total_gst': total_gst,
        'total_spend_with_gst': total_spend_with_gst,
        'total_budget': total_budget,
        'total_results': total_results,
        'total_impressions': total_impressions,
        'total_reach': total_reach,
        'total_clicks': total_clicks,
        'total_conversions': total_conversions,
        'avg_cost_per_result': avg_cost_per_result,
        'avg_cpc': avg_cpc,
        'active_count': active_count,
        'total_count': campaigns.count(),
    }
    return render(request, 'campaign.html', context)


@login_required
@page_permission_required('campaigns')
def campaign_dashboard_view(request):
    org = request.user.profile.organization
    campaigns, filters = _filter_campaigns(request, org)

    total_campaigns = campaigns.count()
    active_count = campaigns.filter(Q(is_active=True) | Q(status__iexact='Active')).count()
    paused_count = campaigns.filter(status__iexact='Paused').count()
    completed_count = campaigns.filter(status__iexact='Completed').count()
    scheduled_count = campaigns.filter(status__iexact='Scheduled').count()
    clients_with_active_marketing = campaigns.filter(status__iexact='Active', client__isnull=False).values('client_id').distinct().count()

    total_spend = round(sum(float(c.spend or 0) for c in campaigns), 2)
    total_budget = round(sum(float(c.budget or 0) for c in campaigns), 2)
    total_management_fee = round(sum(float(c.management_fee or 0) for c in campaigns), 2)
    total_creative_cost = round(sum(float(c.creative_cost or 0) for c in campaigns), 2)
    total_results = sum(c.effective_results for c in campaigns)
    total_impressions = sum(c.impressions or 0 for c in campaigns)
    total_reach = sum(c.reach or 0 for c in campaigns)
    total_clicks = sum(c.clicks or 0 for c in campaigns)
    total_conversions = sum(c.conversions or 0 for c in campaigns)

    avg_cost_per_result = round(total_spend / total_results, 2) if total_results > 0 else 0.00
    avg_cpc = round(total_spend / total_clicks, 2) if total_clicks > 0 else 0.00

    meta_api_count = campaigns.filter(data_source='meta_api').count()
    manual_count = campaigns.filter(data_source='manual').count()

    top_campaigns = sorted(
        [c for c in campaigns if c.effective_results > 0],
        key=lambda c: (-c.effective_results, c.calc_cost_per_result)
    )[:5]
    underperforming_campaigns = sorted(
        [c for c in campaigns if float(c.spend or 0) > 0],
        key=lambda c: (c.effective_results, -float(c.spend or 0))
    )[:5]

    chart_names = [c.name[:25] + ('...' if len(c.name) > 25 else '') for c in campaigns[:6]]
    chart_spends = [float(c.spend or 0) for c in campaigns[:6]]
    chart_results = [c.effective_results for c in campaigns[:6]]
    chart_cpr = [c.calc_cost_per_result for c in campaigns[:6]]

    if request.GET.get('format') == 'json':
        return JsonResponse({
            'success': True,
            'metrics': {
                'clients_with_active_marketing': clients_with_active_marketing,
                'total_campaigns': total_campaigns,
                'active_campaigns': active_count,
                'paused_campaigns': paused_count,
                'completed_campaigns': completed_count,
                'scheduled_campaigns': scheduled_count,
                'total_ad_spend': total_spend,
                'total_budget': total_budget,
                'total_management_fee': total_management_fee,
                'total_creative_cost': total_creative_cost,
                'total_leads_generated': total_results,
                'total_reach': total_reach,
                'total_impressions': total_impressions,
                'total_clicks': total_clicks,
                'total_conversions': total_conversions,
                'avg_cpl': avg_cost_per_result,
                'avg_cpc': avg_cpc,
                'meta_api_campaigns': meta_api_count,
                'manual_campaigns': manual_count,
            }
        })

    clients = Lead.objects.filter(organization=org, is_client=True).order_by('company', 'name')
    projects = Task.objects.filter(Q(organization=org) | Q(lead__organization=org)).order_by('-created_at')
    meta_accounts = MarketingAccount.objects.filter(organization=org).select_related('client').defer('access_token')

    context = {
        'campaigns': campaigns,
        'clients': clients,
        'projects': projects,
        'meta_accounts': meta_accounts,
        'filters': filters,
        'clients_with_active_marketing': clients_with_active_marketing,
        'total_spend': total_spend,
        'total_budget': total_budget,
        'total_management_fee': total_management_fee,
        'total_creative_cost': total_creative_cost,
        'total_results': total_results,
        'total_impressions': total_impressions,
        'total_reach': total_reach,
        'total_clicks': total_clicks,
        'total_conversions': total_conversions,
        'avg_cost_per_result': avg_cost_per_result,
        'avg_cpc': avg_cpc,
        'active_count': active_count,
        'paused_count': paused_count,
        'completed_count': completed_count,
        'scheduled_count': scheduled_count,
        'total_count': total_campaigns,
        'meta_api_count': meta_api_count,
        'manual_count': manual_count,
        'top_campaigns': top_campaigns,
        'underperforming_campaigns': underperforming_campaigns,
        'chart_names_json': json.dumps(chart_names),
        'chart_spends_json': json.dumps(chart_spends),
        'chart_results_json': json.dumps(chart_results),
        'chart_cpr_json': json.dumps(chart_cpr),
    }
    return render(request, 'campaign_dashboard.html', context)


@login_required
@require_POST
@page_permission_required('campaigns')
def toggle_campaign_active(request, campaign_id):
    if not request.user.is_superuser and not request.user.profile.check_edit_permission('campaigns'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    org = request.user.profile.organization
    campaign = get_object_or_404(Campaign, id=campaign_id, organization=org)

    campaign.is_active = not campaign.is_active
    campaign.status = 'Active' if campaign.is_active else 'Paused'
    campaign.save(update_fields=['is_active', 'status', 'updated_at'])
    log_audit_event(request, f'CAMPAIGN_{campaign.status.upper()}', 'campaigns', campaign, f"Status toggled to {campaign.status}")

    return JsonResponse({
        'success': True,
        'is_active': campaign.is_active,
        'status': campaign.status,
        'message': f"Campaign is now {campaign.status}."
    })


@login_required
@require_POST
@page_permission_required('campaigns')
def add_campaign(request):
    if not request.user.is_superuser and not request.user.profile.check_edit_permission('campaigns'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    org = request.user.profile.organization
    name = (request.POST.get('name') or '').strip()
    if not name:
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': 'Campaign name is required.'}, status=400)
        messages.error(request, 'Campaign name is required.')
        return redirect('campaign')

    client_obj = None
    client_id = request.POST.get('client_id') or request.POST.get('lead_id')
    if client_id and str(client_id).isdigit():
        client_obj = Lead.objects.filter(id=int(client_id), organization=org).first()

    project_obj = None
    project_id = request.POST.get('project_id')
    if project_id and str(project_id).isdigit():
        project_obj = Task.objects.filter(id=int(project_id)).filter(Q(organization=org) | Q(lead__organization=org)).first()
        if project_obj and not client_obj and project_obj.lead:
            client_obj = project_obj.lead

    manager_obj = None
    mgr_id = request.POST.get('campaign_manager_id')
    if mgr_id and str(mgr_id).isdigit():
        manager_obj = UserProfile.objects.filter(id=int(mgr_id), organization=org).first()

    status = request.POST.get('status', 'Active')
    is_active = request.POST.get('is_active') == 'true' or status == 'Active'

    results_count = int(request.POST.get('results_count') or request.POST.get('leads_generated') or 0)
    results_type = request.POST.get('results_type') or 'Messaging conversations'
    cost_per_result = float(request.POST.get('cost_per_result') or 0.0)
    budget = float(request.POST.get('budget') or 0)
    budget_type = request.POST.get('budget_type') or 'Lifetime'
    spend = float(request.POST.get('spend') or 0)
    management_fee = float(request.POST.get('management_fee') or 0)
    creative_cost = float(request.POST.get('creative_cost') or 0)
    gst_percentage = float(request.POST.get('gst_percentage') or 18.0)
    gst_amount = float(request.POST.get('gst_amount') or 0.0)
    impressions = int(request.POST.get('impressions') or 0)
    reach = int(request.POST.get('reach') or 0)
    clicks = int(request.POST.get('clicks') or 0)
    conversions = int(request.POST.get('conversions') or 0)
    platform = request.POST.get('platform') or 'Meta Ads'
    objective = request.POST.get('objective') or 'Lead Generation'
    description = request.POST.get('description') or ''
    cost_center = request.POST.get('cost_center') or ''

    start_date = None
    if request.POST.get('start_date'):
        try:
            start_date = datetime.strptime(request.POST.get('start_date'), '%Y-%m-%d').date()
        except Exception:
            pass

    end_date = None
    if request.POST.get('end_date'):
        try:
            end_date = datetime.strptime(request.POST.get('end_date'), '%Y-%m-%d').date()
        except Exception:
            pass

    try:
        camp = Campaign.objects.create(
            organization=org,
            client=client_obj,
            project=project_obj,
            campaign_manager=manager_obj or request.user.profile,
            name=name,
            description=description or None,
            objective=objective,
            status=status,
            is_active=is_active,
            data_source='manual',
            results_count=results_count,
            results_type=results_type,
            cost_per_result=cost_per_result,
            budget=budget,
            budget_type=budget_type,
            spend=spend,
            management_fee=management_fee,
            creative_cost=creative_cost,
            gst_percentage=gst_percentage,
            gst_amount=gst_amount,
            impressions=impressions,
            reach=reach,
            clicks=clicks,
            conversions=conversions,
            start_date=start_date,
            end_date=end_date,
            platform=platform,
            cost_center=cost_center,
            leads_generated=results_count
        )
        team_ids = request.POST.getlist('assigned_team')
        if team_ids:
            camp.assigned_team.set(UserProfile.objects.filter(id__in=[int(x) for x in team_ids if str(x).isdigit()], organization=org))

        if budget > 0 and spend >= budget * 0.9:
            SystemNotification.objects.create(
                user=request.user,
                message=f"Budget threshold alert: Campaign '{camp.name}' spend ({spend:.2f}) reached >=90% of budget ({budget:.2f}).",
                type='warning'
            )

        log_audit_event(request, 'CREATE_CAMPAIGN', 'campaigns', camp, f"Created campaign '{camp.name}' ({camp.status})")
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'campaign_id': camp.id, 'message': 'Campaign created successfully.'})
        SystemNotification.objects.create(user=request.user, message=f"Campaign '{camp.name}' ({camp.status}) created.", type='success')
    except Exception as e:
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
        messages.error(request, f'Error launching campaign: {str(e)}')

    return redirect('campaign')


@login_required
@require_POST
@page_permission_required('campaigns')
def edit_campaign(request, campaign_id):
    if not request.user.is_superuser and not request.user.profile.check_edit_permission('campaigns'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    org = request.user.profile.organization
    campaign = get_object_or_404(Campaign, id=campaign_id, organization=org)

    name = request.POST.get('name') or campaign.name
    status = request.POST.get('status') or campaign.status
    if 'is_active' in request.POST:
        campaign.is_active = request.POST.get('is_active') == 'true'
    else:
        campaign.is_active = (status == 'Active')

    if 'client_id' in request.POST:
        cid = request.POST.get('client_id')
        campaign.client = Lead.objects.filter(id=int(cid), organization=org).first() if cid and cid.isdigit() else None
    if 'project_id' in request.POST:
        pid = request.POST.get('project_id')
        campaign.project = Task.objects.filter(id=int(pid)).filter(Q(organization=org) | Q(lead__organization=org)).first() if pid and pid.isdigit() else None

    campaign.name = name
    campaign.status = status
    if 'description' in request.POST:
        campaign.description = request.POST.get('description')
    if 'objective' in request.POST and request.POST.get('objective'):
        campaign.objective = request.POST.get('objective')

    campaign.results_count = int(request.POST.get('results_count') or request.POST.get('leads_generated') or campaign.results_count)
    campaign.results_type = request.POST.get('results_type') or campaign.results_type
    campaign.cost_per_result = float(request.POST.get('cost_per_result') or campaign.cost_per_result)
    campaign.budget = float(request.POST.get('budget') or campaign.budget)
    campaign.budget_type = request.POST.get('budget_type') or campaign.budget_type
    campaign.spend = float(request.POST.get('spend') or campaign.spend)
    if 'management_fee' in request.POST and request.POST.get('management_fee') != '':
        campaign.management_fee = float(request.POST.get('management_fee'))
    if 'creative_cost' in request.POST and request.POST.get('creative_cost') != '':
        campaign.creative_cost = float(request.POST.get('creative_cost'))
    campaign.gst_percentage = float(request.POST.get('gst_percentage') or campaign.gst_percentage or 18.0)
    campaign.gst_amount = float(request.POST.get('gst_amount') or campaign.gst_amount or 0.0)
    campaign.impressions = int(request.POST.get('impressions') or campaign.impressions)
    campaign.reach = int(request.POST.get('reach') or campaign.reach)
    if 'clicks' in request.POST and request.POST.get('clicks') != '':
        campaign.clicks = int(request.POST.get('clicks'))
    if 'conversions' in request.POST and request.POST.get('conversions') != '':
        campaign.conversions = int(request.POST.get('conversions'))
    campaign.platform = request.POST.get('platform') or campaign.platform
    campaign.cost_center = request.POST.get('cost_center') or campaign.cost_center
    campaign.leads_generated = campaign.results_count

    if request.POST.get('start_date'):
        try:
            campaign.start_date = datetime.strptime(request.POST.get('start_date'), '%Y-%m-%d').date()
        except Exception:
            pass
    if request.POST.get('end_date'):
        try:
            campaign.end_date = datetime.strptime(request.POST.get('end_date'), '%Y-%m-%d').date()
        except Exception:
            pass

    try:
        campaign.save()
        log_audit_event(request, 'EDIT_CAMPAIGN', 'campaigns', campaign, f"Updated campaign '{campaign.name}'")
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': 'Campaign updated successfully.'})
        SystemNotification.objects.create(user=request.user, message='Campaign updated successfully.', type='success')
    except Exception as e:
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
        messages.error(request, f'Error updating campaign: {str(e)}')

    return redirect('campaign')


@login_required
@require_POST
@page_permission_required('campaigns')
def delete_campaign(request, campaign_id):
    if not request.user.is_superuser and not request.user.profile.check_delete_permission('campaigns'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    org = request.user.profile.organization
    campaign = get_object_or_404(Campaign, id=campaign_id, organization=org)

    try:
        log_audit_event(request, 'DELETE_CAMPAIGN', 'campaigns', campaign, f"Deleted campaign '{campaign.name}'")
        campaign.delete()
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'message': 'Campaign deleted successfully.'})
        SystemNotification.objects.create(user=request.user, message='Campaign deleted successfully.', type='success')
    except Exception as e:
        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
        messages.error(request, f'Error deleting campaign: {str(e)}')

    return redirect('campaign')


# ── Meta Ad Account Integration & Reporting ───────────────────────────────────

@login_required
@require_POST
@page_permission_required('campaigns')
def connect_meta_account(request):
    if not request.user.is_superuser and not request.user.profile.check_edit_permission('campaigns'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    org = request.user.profile.organization

    client_id = request.POST.get('client_id')
    ad_account_id = (request.POST.get('ad_account_id') or '').strip()
    account_name = (request.POST.get('account_name') or '').strip()
    access_token = (request.POST.get('access_token') or '').strip()

    if not client_id or not ad_account_id or not access_token:
        return JsonResponse({'success': False, 'error': 'Client, Ad Account ID, and Access Token are required.'}, status=400)

    client_obj = get_object_or_404(Lead, id=client_id, organization=org)
    expires_at = None
    if request.POST.get('token_expires_days', '').isdigit():
        expires_at = timezone.now() + timedelta(days=int(request.POST.get('token_expires_days')))

    account, _ = MarketingAccount.objects.update_or_create(
        organization=org,
        ad_account_id=ad_account_id,
        defaults={
            'client': client_obj,
            'account_name': account_name or f"{client_obj.company or client_obj.name} Meta Ads",
            'meta_business_id': (request.POST.get('meta_business_id') or '').strip() or None,
            'page_id': (request.POST.get('page_id') or '').strip() or None,
            'page_name': (request.POST.get('page_name') or '').strip() or None,
            'instagram_account_id': (request.POST.get('instagram_account_id') or '').strip() or None,
            'instagram_username': (request.POST.get('instagram_username') or '').strip() or None,
            'access_token': access_token,
            'token_expires_at': expires_at,
            'created_by': request.user.profile,
        }
    )

    is_valid, msg = validate_meta_account(account, user=request.user)
    log_audit_event(request, 'CONNECT_META_ACCOUNT', 'campaigns', account, f"Account {ad_account_id} status: {account.connection_status}")

    # Never expose access_token in response
    return JsonResponse({
        'success': True,
        'account_id': account.id,
        'connection_status': account.connection_status,
        'validated': is_valid,
        'message': msg,
    })


@login_required
@require_POST
@page_permission_required('campaigns')
def sync_meta_account(request, account_id):
    if not request.user.is_superuser and not request.user.profile.check_edit_permission('campaigns'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    org = request.user.profile.organization
    account = get_object_or_404(MarketingAccount, id=account_id, organization=org)

    date_preset = request.POST.get('date_preset', 'last_30d')
    since = request.POST.get('since')
    until = request.POST.get('until')
    result = sync_meta_account_data(account, date_preset=date_preset, since=since, until=until, initiated_by=request.user.profile)
    status_code = 200 if result.get('success') else 400
    return JsonResponse(result, status=status_code)


@login_required
@page_permission_required('campaigns')
def client_meta_report_view(request, client_id):
    """Client-isolated Meta Ads & Campaign Report page."""
    org = request.user.profile.organization
    client_obj = get_object_or_404(Lead, id=client_id, organization=org)
    campaigns = Campaign.objects.filter(organization=org, client=client_obj).prefetch_related('ad_sets', 'ads', 'daily_insights')
    accounts = MarketingAccount.objects.filter(organization=org, client=client_obj).defer('access_token')

    total_spend = round(sum(float(c.spend or 0) for c in campaigns), 2)
    total_leads = sum(c.effective_results for c in campaigns)
    total_impressions = sum(c.impressions or 0 for c in campaigns)
    total_clicks = sum(c.clicks or 0 for c in campaigns)
    total_mgmt_fee = round(sum(float(c.management_fee or 0) for c in campaigns), 2)
    total_creative_cost = round(sum(float(c.creative_cost or 0) for c in campaigns), 2)

    if request.GET.get('export') == 'csv':
        resp = HttpResponse(content_type='text/csv')
        resp['Content-Disposition'] = f'attachment; filename="meta_report_{client_obj.id}.csv"'
        writer = csv.writer(resp)
        writer.writerow(['Campaign', 'Source', 'Status', 'Spend', 'Management Fee', 'Creative Cost', 'Impressions', 'Reach', 'Clicks', 'Leads', 'CPL'])
        for c in campaigns:
            writer.writerow([
                c.name, c.get_data_source_display(), c.status, c.spend,
                c.management_fee, c.creative_cost, c.impressions, c.reach,
                c.clicks, c.effective_results, c.calc_cost_per_result
            ])
        return resp

    if request.GET.get('format') == 'json':
        return JsonResponse({
            'success': True,
            'client': {'id': client_obj.id, 'name': client_obj.company or client_obj.name},
            'campaigns': [
                {
                    'id': c.id, 'name': c.name, 'data_source': c.data_source, 'status': c.status,
                    'spend': float(c.spend or 0), 'management_fee': float(c.management_fee or 0),
                    'creative_cost': float(c.creative_cost or 0), 'leads': c.effective_results,
                    'impressions': c.impressions, 'clicks': c.clicks,
                }
                for c in campaigns
            ],
            'totals': {
                'total_spend': total_spend,
                'total_leads': total_leads,
                'total_impressions': total_impressions,
                'total_clicks': total_clicks,
                'total_management_fee': total_mgmt_fee,
                'total_creative_cost': total_creative_cost,
            }
        })

    return render(request, 'campaign.html', {
        'client_report': client_obj,
        'campaigns': campaigns,
        'meta_accounts': accounts,
        'total_spend': total_spend,
        'total_results': total_leads,
        'total_impressions': total_impressions,
        'total_clicks': total_clicks,
        'total_management_fee': total_mgmt_fee,
        'total_creative_cost': total_creative_cost,
        'total_count': campaigns.count(),
        'active_count': campaigns.filter(is_active=True).count(),
    })


# ── Social Posts Management ───────────────────────────────────────────────────

@login_required
@page_permission_required('post_management')
def posts_management_view(request):
    org = request.user.profile.organization
    posts = SocialPost.objects.filter(organization=org).select_related(
        'client', 'project', 'campaign', 'designer__user', 'content_writer__user', 'reviewer__user'
    )

    client_id = request.GET.get('client_id', '').strip()
    platform = request.GET.get('platform', '').strip()
    stage = request.GET.get('stage', '').strip()

    if client_id and client_id.isdigit():
        posts = posts.filter(client_id=int(client_id))
    if platform:
        posts = posts.filter(platform__iexact=platform)
    if stage:
        posts = posts.filter(workflow_stage__iexact=stage)

    if request.GET.get('format') == 'json':
        return JsonResponse({
            'success': True,
            'posts': [
                {
                    'id': p.id, 'title': p.title, 'client_id': p.client_id,
                    'client_name': p.client.company or p.client.name,
                    'project_id': p.project_id, 'campaign_id': p.campaign_id,
                    'platform': p.platform, 'content_type': p.content_type,
                    'workflow_stage': p.workflow_stage, 'approval_status': p.approval_status,
                    'publishing_status': p.publishing_status,
                    'scheduled_date': p.scheduled_date.isoformat() if p.scheduled_date else None,
                    'published_url': p.published_url or '',
                }
                for p in posts
            ]
        })

    clients = Lead.objects.filter(organization=org, is_client=True).order_by('company', 'name')
    projects = Task.objects.filter(Q(organization=org) | Q(lead__organization=org)).order_by('-created_at')
    campaigns_qs = Campaign.objects.filter(organization=org).order_by('-created_at')
    staff = UserProfile.objects.filter(organization=org).select_related('user')

    return render(request, 'post_management.html', {
        'posts': posts,
        'clients': clients,
        'projects': projects,
        'campaigns_list': campaigns_qs,
        'staff': staff,
        'workflow_stages': [s[0] for s in SocialPost.WORKFLOW_STAGES],
        'platforms': [p[0] for p in SocialPost.PLATFORM_CHOICES],
        'content_types': [t[0] for t in SocialPost.CONTENT_TYPE_CHOICES],
        'scheduled_count': posts.filter(workflow_stage='Scheduled').count(),
        'published_count': posts.filter(workflow_stage='Published').count(),
        'pending_approval_count': posts.filter(workflow_stage__in=['Internal Review', 'Client Approval']).count(),
        'revision_count': posts.filter(workflow_stage='Revision Required').count(),
    })


@login_required
@require_POST
@page_permission_required('post_management')
def create_social_post(request):
    if not request.user.is_superuser and not request.user.profile.check_edit_permission('post_management'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    org = request.user.profile.organization
    client_id = request.POST.get('client_id')
    title = (request.POST.get('title') or '').strip()
    if not client_id or not title:
        return JsonResponse({'success': False, 'error': 'Client and Post Title are required.'}, status=400)

    client_obj = get_object_or_404(Lead, id=int(client_id), organization=org)
    project_obj = None
    if request.POST.get('project_id', '').isdigit():
        project_obj = Task.objects.filter(id=int(request.POST['project_id'])).filter(Q(organization=org) | Q(lead__organization=org)).first()
    campaign_obj = None
    if request.POST.get('campaign_id', '').isdigit():
        campaign_obj = Campaign.objects.filter(id=int(request.POST['campaign_id']), organization=org).first()

    designer = UserProfile.objects.filter(id=int(request.POST['designer_id']), organization=org).first() if request.POST.get('designer_id', '').isdigit() else None
    writer = UserProfile.objects.filter(id=int(request.POST['content_writer_id']), organization=org).first() if request.POST.get('content_writer_id', '').isdigit() else None
    reviewer = UserProfile.objects.filter(id=int(request.POST['reviewer_id']), organization=org).first() if request.POST.get('reviewer_id', '').isdigit() else None

    sched_date = None
    if request.POST.get('scheduled_date'):
        try:
            sched_date = datetime.strptime(request.POST['scheduled_date'], '%Y-%m-%d').date()
        except Exception:
            pass
    sched_time = None
    if request.POST.get('scheduled_time'):
        try:
            sched_time = datetime.strptime(request.POST['scheduled_time'], '%H:%M').time()
        except Exception:
            pass

    post = SocialPost.objects.create(
        organization=org,
        client=client_obj,
        project=project_obj,
        campaign=campaign_obj,
        title=title,
        description=request.POST.get('description', ''),
        caption=request.POST.get('caption', ''),
        hashtags=request.POST.get('hashtags', ''),
        platform=request.POST.get('platform', 'Instagram'),
        content_type=request.POST.get('content_type', 'Static Poster'),
        creative_attachment=request.FILES.get('creative_attachment'),
        scheduled_date=sched_date,
        scheduled_time=sched_time,
        designer=designer,
        content_writer=writer,
        reviewer=reviewer,
        workflow_stage=request.POST.get('workflow_stage', 'Idea'),
        created_by=request.user.profile,
    )
    for assignee in (designer, writer):
        if assignee and assignee.user:
            SystemNotification.objects.create(
                user=assignee.user,
                message=f"New social post assigned: '{post.title}' ({post.platform}) for {client_obj.company or client_obj.name}.",
                type='info'
            )
    log_audit_event(request, 'CREATE_SOCIAL_POST', 'campaigns', post, f"Created post '{post.title}'")
    return JsonResponse({'success': True, 'post_id': post.id, 'workflow_stage': post.workflow_stage})


@login_required
@require_POST
@page_permission_required('post_management')
def update_social_post_workflow(request, post_id):
    if not request.user.is_superuser and not request.user.profile.check_edit_permission('post_management'):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    org = request.user.profile.organization
    post = get_object_or_404(SocialPost, id=post_id, organization=org)

    stage = (request.POST.get('workflow_stage') or '').strip()
    valid_stages = [s[0] for s in SocialPost.WORKFLOW_STAGES]
    if stage and stage not in valid_stages:
        return JsonResponse({'success': False, 'error': 'Invalid workflow stage.'}, status=400)

    if stage:
        post.workflow_stage = stage
        if stage == 'Client Approval':
            post.approval_status = 'Internal Approved'
        elif stage == 'Scheduled':
            post.approval_status = 'Client Approved'
            post.publishing_status = 'Scheduled'
            post.approved_by = request.user.profile
            post.approved_at = timezone.now()
        elif stage == 'Published':
            # Manual publishing confirmation requires published_url or explicit confirmation
            if not post.published_url and not request.POST.get('published_url') and request.POST.get('manual_confirm') != 'true':
                return JsonResponse({'success': False, 'error': 'Provide published_url or manual_confirm=true to mark Published.'}, status=400)
            post.publishing_status = 'Published'
            post.published_at = timezone.now()
        elif stage in ('Revision Required', 'Rejected'):
            post.approval_status = stage

    if request.POST.get('published_url'):
        post.published_url = request.POST['published_url'].strip()
    if request.POST.get('notes') is not None:
        post.notes = request.POST.get('notes')

    post.save()
    log_audit_event(request, 'UPDATE_POST_WORKFLOW', 'campaigns', post, f"Stage -> {post.workflow_stage}")
    return JsonResponse({
        'success': True,
        'post_id': post.id,
        'workflow_stage': post.workflow_stage,
        'approval_status': post.approval_status,
        'publishing_status': post.publishing_status,
    })


@login_required
@page_permission_required('campaigns_status')
def campaign_status_settings(request):
    org = request.user.profile.organization
    statuses = get_or_create_dynamic_statuses(org, 'campaigns', CampaignStatus)
    return render(request, 'generic_status_settings.html', {
        'category_title': 'Campaigns',
        'statuses': statuses,
        'add_url': reverse('add_dynamic_status', args=['campaigns']),
        'edit_url_prefix': '/statuses/category/campaigns/',
        'delete_url_prefix': '/statuses/category/campaigns/',
        'reorder_url': reverse('reorder_dynamic_statuses', args=['campaigns'])
    })
