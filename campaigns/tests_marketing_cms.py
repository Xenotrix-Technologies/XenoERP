import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone

from core.models import Organization, UserProfile, SystemNotification
from leads.models import Lead
from activities.models import Task
from campaigns.models import (
    MarketingAccount, Campaign, CampaignAdSet, CampaignAd,
    CampaignDailyInsight, CampaignSyncLog, SocialPost
)
from content_tracker.models import (
    ContentItem, ContentVersion, ContentComment, ContentActivityLog, CMSSettings
)


class MarketingAndCMSAuditTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Xenotrix Agency")
        self.other_org = Organization.objects.create(name="Other Tenant Org")

        self.admin_user = User.objects.create_user(username="agency_admin", password="pw")
        self.admin_profile = UserProfile.objects.create(user=self.admin_user, organization=self.org, role="Admin")

        self.mkt_user = User.objects.create_user(username="mkt_mgr", password="pw")
        self.mkt_profile = UserProfile.objects.create(user=self.mkt_user, organization=self.org, role="Marketing Manager")

        self.writer_user = User.objects.create_user(username="writer1", password="pw")
        self.writer_profile = UserProfile.objects.create(user=self.writer_user, organization=self.org, role="Content Writer")

        self.designer_user = User.objects.create_user(username="designer1", password="pw")
        self.designer_profile = UserProfile.objects.create(user=self.designer_user, organization=self.org, role="Graphic Designer")

        self.reviewer_user = User.objects.create_user(username="reviewer1", password="pw")
        self.reviewer_profile = UserProfile.objects.create(user=self.reviewer_user, organization=self.org, role="Reviewer")

        self.dev_user = User.objects.create_user(username="dev1", password="pw")
        self.dev_profile = UserProfile.objects.create(user=self.dev_user, organization=self.org, role="Developer")

        self.other_org_user = User.objects.create_user(username="other_user", password="pw")
        self.other_org_profile = UserProfile.objects.create(user=self.other_org_user, organization=self.other_org, role="Marketing Manager")

        self.client_rec = Lead.objects.create(
            organization=self.org, name="Rohan Mehta", company="ABC Company",
            email="rohan@abc.in", phone_number="9876543210", is_client=True, status="Active"
        )
        self.project = Task.objects.create(
            organization=self.org, lead=self.client_rec, title="ABC Digital Retainer",
            due_date=date.today() + timedelta(days=30)
        )
        self.http = Client()

    def test_01_and_06_and_07_client_project_campaign_and_financial_separation(self):
        self.http.force_login(self.mkt_user)
        resp = self.http.post(reverse('add_campaign'), {
            'name': 'ABC Lead Gen Q4',
            'client_id': self.client_rec.id,
            'project_id': self.project.id,
            'objective': 'Lead Generation',
            'platform': 'Meta Ads',
            'status': 'Active',
            'budget': '25000',
            'spend': '10000',
            'management_fee': '5000',
            'creative_cost': '2000',
            'impressions': '50000',
            'reach': '32000',
            'clicks': '1200',
            'results_count': '80',
            'conversions': '80',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()['success'])

        camp = Campaign.objects.get(name='ABC Lead Gen Q4')
        self.assertEqual(camp.client, self.client_rec)
        self.assertEqual(camp.project, self.project)

        # Dashboard JSON keeps Ad Spend, Management Fee, and Creative Cost strictly separate
        dash = self.http.get(reverse('campaign_dashboard'), {'format': 'json', 'client_id': self.client_rec.id})
        self.assertEqual(dash.status_code, 200)
        m = dash.json()['metrics']
        self.assertEqual(m['total_ad_spend'], 10000.0)
        self.assertEqual(m['total_management_fee'], 5000.0)
        self.assertEqual(m['total_creative_cost'], 2000.0)
        self.assertEqual(m['total_budget'], 25000.0)
        self.assertEqual(m['total_leads_generated'], 80)
        self.assertEqual(m['avg_cpl'], 125.0)

    def test_02_and_10_meta_account_sync_and_token_security_and_idempotency(self):
        self.http.force_login(self.mkt_user)

        def fake_meta_get(endpoint, access_token, params=None, timeout=15):
            if endpoint.startswith('act_') and '/' not in endpoint:
                return {'id': endpoint, 'name': 'ABC Ad Account', 'account_status': 1, 'currency': 'INR'}
            if endpoint == 'me/permissions':
                return {'data': [{'permission': 'ads_read', 'status': 'granted'}]}
            if endpoint.endswith('/campaigns'):
                return {'data': [{'id': 'mc_101', 'name': 'Meta Synced Campaign', 'objective': 'LEAD_GENERATION', 'effective_status': 'ACTIVE', 'lifetime_budget': '1500000'}]}
            if endpoint.endswith('/insights'):
                return {'data': [{
                    'campaign_id': 'mc_101', 'date_start': date.today().isoformat(),
                    'spend': '4500.00', 'impressions': '18000', 'reach': '12000', 'clicks': '450',
                    'actions': [{'action_type': 'lead', 'value': '30'}]
                }]}
            if endpoint.endswith('/adsets'):
                return {'data': [{'id': 'as_1', 'name': 'AdSet Lookalike', 'campaign_id': 'mc_101', 'status': 'ACTIVE', 'daily_budget': '50000'}]}
            if endpoint.endswith('/ads'):
                return {'data': [{'id': 'ad_1', 'name': 'Video Ad 1', 'campaign_id': 'mc_101', 'adset_id': 'as_1', 'effective_status': 'ACTIVE'}]}
            return {'data': []}

        with patch('campaigns.meta_service._meta_get', side_effect=fake_meta_get):
            conn = self.http.post(reverse('connect_meta_account'), {
                'client_id': self.client_rec.id,
                'ad_account_id': 'act_123456',
                'account_name': 'ABC Meta Ads',
                'access_token': 'SECRET_TOKEN_XYZ',
                'token_expires_days': '60',
            }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertEqual(conn.status_code, 200)
            self.assertNotIn('SECRET_TOKEN_XYZ', conn.content.decode('utf-8'))
            acc_id = conn.json()['account_id']

            # First sync
            s1 = self.http.post(reverse('sync_meta_account', args=[acc_id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertEqual(s1.status_code, 200)
            self.assertEqual(s1.json()['campaigns_synced'], 1)

            # Second sync (duplicate guard: must NOT create duplicate Campaign/AdSet/Ad/Insight)
            s2 = self.http.post(reverse('sync_meta_account', args=[acc_id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertEqual(s2.status_code, 200)
            self.assertEqual(Campaign.objects.filter(meta_campaign_id='mc_101').count(), 1)
            self.assertEqual(CampaignDailyInsight.objects.filter(campaign__meta_campaign_id='mc_101').count(), 1)
            self.assertEqual(CampaignAdSet.objects.count(), 1)
            self.assertEqual(CampaignAd.objects.count(), 1)

        # Expired token handling
        acc = MarketingAccount.objects.get(id=acc_id)
        acc.token_expires_at = timezone.now() - timedelta(days=1)
        acc.save()
        s_exp = self.http.post(reverse('sync_meta_account', args=[acc_id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(s_exp.status_code, 400)
        acc.refresh_from_db()
        self.assertEqual(acc.connection_status, 'Expired')

    def test_03_social_post_workflow_and_manual_publish_guard(self):
        camp = Campaign.objects.create(organization=self.org, client=self.client_rec, project=self.project, name='Festive Campaign')
        self.http.force_login(self.mkt_user)

        cr = self.http.post(reverse('create_social_post'), {
            'client_id': self.client_rec.id,
            'project_id': self.project.id,
            'campaign_id': camp.id,
            'title': 'Diwali Carousel Post',
            'platform': 'Instagram',
            'content_type': 'Carousel',
            'designer_id': self.designer_profile.id,
            'content_writer_id': self.writer_profile.id,
            'reviewer_id': self.reviewer_profile.id,
            'scheduled_date': (date.today() + timedelta(days=3)).isoformat(),
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(cr.status_code, 200)
        post_id = cr.json()['post_id']
        # Notifications sent to designer & writer
        self.assertTrue(SystemNotification.objects.filter(user=self.writer_user).exists())

        for stage in ['Content Creation', 'Design', 'Internal Review', 'Client Approval', 'Scheduled']:
            w = self.http.post(reverse('update_social_post_workflow', args=[post_id]), {'workflow_stage': stage}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertEqual(w.status_code, 200)

        # Publishing without URL or manual_confirm must fail
        pub_fail = self.http.post(reverse('update_social_post_workflow', args=[post_id]), {'workflow_stage': 'Published'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(pub_fail.status_code, 400)

        # Publishing with published_url succeeds
        pub_ok = self.http.post(reverse('update_social_post_workflow', args=[post_id]), {
            'workflow_stage': 'Published',
            'published_url': 'https://instagram.com/p/test123'
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(pub_ok.status_code, 200)
        self.assertEqual(pub_ok.json()['publishing_status'], 'Published')

    def test_04_cms_versioning_revision_and_approval_workflow(self):
        self.http.force_login(self.mkt_user)
        add_r = self.http.post(reverse('add_content_item'), {
            'client_id': self.client_rec.id,
            'project_id': self.project.id,
            'video_title': 'SEO Pillar Blog',
            'content_category': 'SEO',
            'content_type': 'SEO Article',
            'content_writer_id': self.writer_profile.id,
            'reviewer_id': self.reviewer_profile.id,
            'content_text': 'Initial draft v1',
            'status': 'Content Writing',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(add_r.status_code, 200)
        item_id = add_r.json()['item_id']

        # Submit for review
        self.assertEqual(self.http.post(reverse('submit_content_review', args=[item_id]), {'action': 'submit_for_review'}).status_code, 200)

        # Request revision -> creates revision comment, increments revision_count
        self.http.force_login(self.reviewer_user)
        rev = self.http.post(reverse('submit_content_review', args=[item_id]), {
            'action': 'request_revision', 'feedback': 'Add H2 keywords'
        })
        self.assertEqual(rev.status_code, 200)
        self.assertEqual(rev.json()['revision_count'], 1)

        # Writer submits updated v2 without overwriting v1
        self.http.force_login(self.writer_user)
        sub2 = self.http.post(reverse('submit_content_review', args=[item_id]), {
            'action': 'submit_for_review', 'content_text': 'Updated draft v2 with H2 keywords'
        })
        self.assertEqual(sub2.json()['current_version'], 2)
        self.assertEqual(ContentVersion.objects.filter(content_item_id=item_id).count(), 2)

        # Reviewer approves final -> v2 marked approved, v1 preserved
        self.http.force_login(self.reviewer_user)
        app = self.http.post(reverse('submit_content_review', args=[item_id]), {'action': 'approve_final'})
        self.assertEqual(app.status_code, 200)
        self.assertTrue(ContentVersion.objects.get(content_item_id=item_id, version_number=2).is_approved_version)
        self.assertFalse(ContentVersion.objects.get(content_item_id=item_id, version_number=1).is_approved_version)

        # Editor Dashboard JSON reflects real data
        ed = self.http.get(reverse('editor_dashboard'), {'format': 'json'})
        self.assertEqual(ed.status_code, 200)
        self.assertEqual(ed.json()['kpi']['approved'], 1)

    def test_05_08_09_tenant_isolation_roles_and_exports(self):
        # Tenant isolation: other_org_user cannot access self.client_rec report
        self.http.force_login(self.other_org_user)
        iso = self.http.get(reverse('client_meta_report', args=[self.client_rec.id]))
        self.assertEqual(iso.status_code, 404)

        # Developer cannot access Campaigns or Content Tracker
        self.http.force_login(self.dev_user)
        self.assertEqual(self.http.get(reverse('campaign_dashboard'), HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 403)
        self.assertEqual(self.http.get(reverse('content_tracker'), HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 403)

        # Marketing Manager can export Client Meta Report CSV (even with empty campaigns)
        self.http.force_login(self.mkt_user)
        csv_resp = self.http.get(reverse('client_meta_report', args=[self.client_rec.id]), {'export': 'csv'})
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn('text/csv', csv_resp['Content-Type'])
