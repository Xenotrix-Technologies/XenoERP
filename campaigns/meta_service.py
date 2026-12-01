import json
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timedelta
from decimal import Decimal
from django.utils import timezone
from django.db import transaction

from core.models import SystemNotification
from core.utils import log_audit_event
from .models import (
    MarketingAccount, Campaign, CampaignAdSet, CampaignAd,
    CampaignDailyInsight, CampaignSyncLog
)

META_GRAPH_BASE = "https://graph.facebook.com/v21.0"


class MetaAPIError(Exception):
    def __init__(self, message, code=None, is_token_expired=False):
        super().__init__(message)
        self.code = code
        self.is_token_expired = is_token_expired


def _meta_get(endpoint, access_token, params=None, timeout=15):
    """Execute a server-side GET request against the official Meta Graph API."""
    query = dict(params or {})
    query['access_token'] = access_token
    url = f"{META_GRAPH_BASE}/{endpoint.lstrip('/')}?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(url, method='GET')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', errors='replace')
        try:
            err_obj = json.loads(raw).get('error', {})
            msg = err_obj.get('message', raw)
            code = err_obj.get('code')
            is_expired = (code == 190)
        except Exception:
            msg = raw
            code = e.code
            is_expired = (e.code == 401)
        raise MetaAPIError(msg, code=code, is_token_expired=is_expired)
    except Exception as e:
        raise MetaAPIError(f"Meta API connection error: {str(e)}")


def validate_meta_account(account, user=None):
    """Validate token & permissions for a MarketingAccount via Meta Graph API."""
    if not account.access_token:
        account.connection_status = 'Disconnected'
        account.last_error = 'No access token configured.'
        account.save(update_fields=['connection_status', 'last_error', 'updated_at'])
        return False, 'No access token configured.'

    if account.token_expires_at and timezone.now() >= account.token_expires_at:
        account.connection_status = 'Expired'
        account.last_error = 'Access token has expired.'
        account.save(update_fields=['connection_status', 'last_error', 'updated_at'])
        if user:
            SystemNotification.objects.create(
                user=user,
                message=f"Meta Ad Account '{account.account_name}' token has expired.",
                type='warning'
            )
        return False, 'Access token has expired.'

    try:
        ad_acc_id = account.ad_account_id if str(account.ad_account_id).startswith('act_') else f"act_{account.ad_account_id}"
        acc_data = _meta_get(ad_acc_id, account.access_token, {'fields': 'name,account_status,currency'})
        perm_data = _meta_get('me/permissions', account.access_token)
        granted = [p['permission'] for p in perm_data.get('data', []) if p.get('status') == 'granted']
        account.permissions_json = json.dumps(granted)
        account.connection_status = 'Connected'
        account.last_error = None
        if acc_data.get('name') and not account.account_name:
            account.account_name = acc_data['name']
        account.save(update_fields=['permissions_json', 'connection_status', 'last_error', 'account_name', 'updated_at'])
        return True, 'Connected and permissions validated.'
    except MetaAPIError as e:
        account.connection_status = 'Expired' if e.is_token_expired else 'Error'
        account.last_error = str(e)
        account.save(update_fields=['connection_status', 'last_error', 'updated_at'])
        if user:
            SystemNotification.objects.create(
                user=user,
                message=f"Meta Ad Account '{account.account_name}' validation failed: {e}",
                type='warning'
            )
        return False, str(e)


def _extract_leads_and_conversions(actions_list):
    """Extract leads and conversion counts from Meta insights actions array."""
    leads = 0
    conversions = 0
    for act in (actions_list or []):
        atype = (act.get('action_type') or '').lower()
        val = int(float(act.get('value') or 0))
        if 'lead' in atype or 'messaging_conversation_started' in atype:
            leads += val
        if atype in ('offsite_conversion', 'purchase', 'complete_registration', 'lead', 'onsite_conversion.lead_grouped'):
            conversions += val
    return leads, max(conversions, leads)


def sync_meta_account_data(account, date_preset='last_30d', since=None, until=None, initiated_by=None):
    """
    Synchronize Campaigns, Ad Sets, Ads, and Daily Insights from the official Meta Marketing API.
    Uses update_or_create to guarantee idempotency (no duplicate records on repeated syncs).
    """
    if account.is_token_expired:
        account.connection_status = 'Expired'
        account.last_error = 'Access token missing or expired.'
        account.save(update_fields=['connection_status', 'last_error', 'updated_at'])
        CampaignSyncLog.objects.create(
            organization=account.organization,
            marketing_account=account,
            initiated_by=initiated_by,
            status='Failed',
            message=account.last_error,
        )
        return {'success': False, 'error': account.last_error}

    ad_acc_id = account.ad_account_id if str(account.ad_account_id).startswith('act_') else f"act_{account.ad_account_id}"
    campaigns_synced = 0
    adsets_synced = 0
    ads_synced = 0

    try:
        camp_resp = _meta_get(
            f"{ad_acc_id}/campaigns",
            account.access_token,
            {'fields': 'id,name,objective,status,effective_status,daily_budget,lifetime_budget,start_time,stop_time', 'limit': 100}
        )
        meta_campaigns = camp_resp.get('data', [])

        insight_params = {
            'level': 'campaign',
            'fields': 'campaign_id,campaign_name,spend,impressions,reach,frequency,clicks,ctr,cpc,cpm,actions,date_start,date_stop',
            'time_increment': 1,
            'action_attribution_windows': json.dumps(['7d_click', '1d_view']),
            'limit': 500,
        }
        if since and until:
            insight_params['time_range'] = json.dumps({'since': str(since), 'until': str(until)})
        else:
            insight_params['date_preset'] = date_preset

        insights_resp = _meta_get(f"{ad_acc_id}/insights", account.access_token, insight_params)
        insights_rows = insights_resp.get('data', [])

        adsets_resp = _meta_get(
            f"{ad_acc_id}/adsets",
            account.access_token,
            {'fields': 'id,name,campaign_id,status,daily_budget,lifetime_budget,start_time,end_time', 'limit': 200}
        )
        ads_resp = _meta_get(
            f"{ad_acc_id}/ads",
            account.access_token,
            {'fields': 'id,name,campaign_id,adset_id,effective_status', 'limit': 200}
        )

        with transaction.atomic():
            camp_map = {}
            for mc in meta_campaigns:
                mc_id = mc['id']
                eff_status = (mc.get('effective_status') or mc.get('status') or 'Active').title()
                mapped_status = 'Active' if eff_status == 'Active' else ('Paused' if eff_status == 'Paused' else 'Completed')
                budget_raw = mc.get('lifetime_budget') or mc.get('daily_budget') or 0
                budget_val = Decimal(str(round(float(budget_raw) / 100.0, 2))) if budget_raw else Decimal('0.00')
                budget_type = 'Daily' if mc.get('daily_budget') and not mc.get('lifetime_budget') else 'Lifetime'

                camp_obj, _ = Campaign.objects.update_or_create(
                    organization=account.organization,
                    marketing_account=account,
                    meta_campaign_id=mc_id,
                    defaults={
                        'client': account.client,
                        'name': mc.get('name', f'Meta Campaign {mc_id}'),
                        'objective': (mc.get('objective') or 'Lead Generation').replace('_', ' ').title()[:50],
                        'status': mapped_status,
                        'is_active': (mapped_status == 'Active'),
                        'budget': budget_val,
                        'budget_type': budget_type,
                        'platform': 'Meta Ads',
                        'data_source': 'meta_api',
                    }
                )
                camp_map[mc_id] = camp_obj
                campaigns_synced += 1

            # Aggregate daily insights per campaign
            camp_totals = {cid: {'spend': 0.0, 'impressions': 0, 'reach': 0, 'clicks': 0, 'leads': 0, 'conversions': 0} for cid in camp_map}
            for row in insights_rows:
                cid = row.get('campaign_id')
                camp_obj = camp_map.get(cid)
                if not camp_obj:
                    continue
                d_str = row.get('date_start')
                if not d_str:
                    continue
                d_val = datetime.strptime(d_str[:10], '%Y-%m-%d').date()
                sp = float(row.get('spend') or 0)
                imp = int(float(row.get('impressions') or 0))
                rch = int(float(row.get('reach') or 0))
                clk = int(float(row.get('clicks') or 0))
                lds, conv = _extract_leads_and_conversions(row.get('actions'))

                CampaignDailyInsight.objects.update_or_create(
                    campaign=camp_obj,
                    date=d_val,
                    attribution_setting='7d_click_1d_view',
                    defaults={
                        'spend': Decimal(str(round(sp, 2))),
                        'impressions': imp,
                        'reach': rch,
                        'clicks': clk,
                        'leads': lds,
                        'conversions': conv,
                        'data_source': 'meta_api',
                    }
                )
                t = camp_totals[cid]
                t['spend'] += sp
                t['impressions'] += imp
                t['reach'] += rch
                t['clicks'] += clk
                t['leads'] += lds
                t['conversions'] += conv

            for cid, t in camp_totals.items():
                camp_obj = camp_map[cid]
                if t['spend'] > 0 or t['impressions'] > 0:
                    camp_obj.spend = Decimal(str(round(t['spend'], 2)))
                    camp_obj.impressions = t['impressions']
                    camp_obj.reach = t['reach']
                    camp_obj.clicks = t['clicks']
                    camp_obj.leads_generated = t['leads']
                    camp_obj.results_count = t['leads']
                    camp_obj.conversions = t['conversions']
                    camp_obj.ctr = Decimal(str(round((t['clicks'] / t['impressions']) * 100, 2))) if t['impressions'] > 0 else Decimal('0.00')
                    camp_obj.cpc = Decimal(str(round(t['spend'] / t['clicks'], 2))) if t['clicks'] > 0 else Decimal('0.00')
                    camp_obj.cpm = Decimal(str(round((t['spend'] / t['impressions']) * 1000, 2))) if t['impressions'] > 0 else Decimal('0.00')
                    camp_obj.cost_per_result = Decimal(str(round(t['spend'] / t['leads'], 2))) if t['leads'] > 0 else Decimal('0.00')
                    camp_obj.save()

            adset_map = {}
            for aset in adsets_resp.get('data', []):
                camp_obj = camp_map.get(aset.get('campaign_id'))
                if not camp_obj:
                    continue
                as_obj, _ = CampaignAdSet.objects.update_or_create(
                    campaign=camp_obj,
                    meta_adset_id=aset['id'],
                    defaults={
                        'name': aset.get('name', aset['id']),
                        'status': (aset.get('status') or 'Active').title(),
                        'daily_budget': Decimal(str(round(float(aset.get('daily_budget') or 0) / 100.0, 2))),
                        'lifetime_budget': Decimal(str(round(float(aset.get('lifetime_budget') or 0) / 100.0, 2))),
                    }
                )
                adset_map[aset['id']] = as_obj
                adsets_synced += 1

            for ad in ads_resp.get('data', []):
                camp_obj = camp_map.get(ad.get('campaign_id'))
                if not camp_obj:
                    continue
                CampaignAd.objects.update_or_create(
                    campaign=camp_obj,
                    meta_ad_id=ad['id'],
                    defaults={
                        'ad_set': adset_map.get(ad.get('adset_id')),
                        'name': ad.get('name', ad['id']),
                        'delivery_status': (ad.get('effective_status') or 'Active').title(),
                    }
                )
                ads_synced += 1

            account.connection_status = 'Connected'
            account.last_synced_at = timezone.now()
            account.last_error = None
            account.save(update_fields=['connection_status', 'last_synced_at', 'last_error', 'updated_at'])

            CampaignSyncLog.objects.create(
                organization=account.organization,
                marketing_account=account,
                initiated_by=initiated_by,
                status='Success',
                campaigns_synced=campaigns_synced,
                adsets_synced=adsets_synced,
                ads_synced=ads_synced,
                message=f"Synced {campaigns_synced} campaigns, {adsets_synced} ad sets, {ads_synced} ads.",
            )

        return {
            'success': True,
            'campaigns_synced': campaigns_synced,
            'adsets_synced': adsets_synced,
            'ads_synced': ads_synced,
        }
    except MetaAPIError as e:
        account.connection_status = 'Expired' if e.is_token_expired else 'Error'
        account.last_error = str(e)
        account.save(update_fields=['connection_status', 'last_error', 'updated_at'])
        CampaignSyncLog.objects.create(
            organization=account.organization,
            marketing_account=account,
            initiated_by=initiated_by,
            status='Failed',
            message=str(e),
        )
        if initiated_by and initiated_by.user:
            SystemNotification.objects.create(
                user=initiated_by.user,
                message=f"Meta sync failed for '{account.account_name}': {e}",
                type='warning'
            )
        return {'success': False, 'error': str(e)}
