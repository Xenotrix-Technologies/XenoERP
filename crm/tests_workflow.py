import json
from datetime import date, timedelta
from decimal import Decimal
from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone

from core.models import Organization, UserProfile, AuditLog
from leads.models import Lead, ClientContact
from services.models import Service
from activities.models import Task, TaskMilestone, TaskTodo, Activity
from projects.models import ProjectStatus, ClientStatus, Agreement
from finance.models import Quotation, Invoice, InvoicePayment, Income, Expense
from content_tracker.models import ContentItem
from support.models import Ticket


class XenoERPWorkflowAuditTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Xenotrix Test Org")
        self.admin_user = User.objects.create_user(username="admin_test", password="pw")
        self.admin_profile = UserProfile.objects.create(user=self.admin_user, organization=self.org, role="Admin")

        self.sales_user = User.objects.create_user(username="sales_test", password="pw")
        self.sales_profile = UserProfile.objects.create(user=self.sales_user, organization=self.org, role="Sales Executive")

        self.dev_user = User.objects.create_user(username="dev_test", password="pw")
        self.dev_profile = UserProfile.objects.create(user=self.dev_user, organization=self.org, role="Developer")

        self.finance_user = User.objects.create_user(username="fin_test", password="pw")
        self.finance_profile = UserProfile.objects.create(user=self.finance_user, organization=self.org, role="Finance Executive")

        self.content_user = User.objects.create_user(username="content_test", password="pw")
        self.content_profile = UserProfile.objects.create(user=self.content_user, organization=self.org, role="Content Team")

        self.service = Service.objects.create(organization=self.org, name="Website Development", price=Decimal("50000.00"))
        self.status_in_progress = ProjectStatus.objects.create(organization=self.org, name="In Progress", position=1)
        self.status_completed = ProjectStatus.objects.create(organization=self.org, name="Completed", position=2)
        ClientStatus.objects.create(organization=self.org, name="Active", position=0)

        self.client_http = Client()

    def test_01_lead_qualification_and_conversion_and_duplicate_guard(self):
        self.client_http.force_login(self.sales_user)
        # Create Lead
        resp = self.client_http.post(reverse('add_lead'), {
            'name': 'Aarav Sharma',
            'company': 'Acme Innovations',
            'email': 'aarav@acme.in',
            'phone_number': '9998887776',
            'lead_source': 'Website',
            'value': '75000',
            'service': self.service.id,
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()['success'])

        lead = Lead.objects.get(email='aarav@acme.in')
        self.assertFalse(lead.is_client)
        self.assertEqual(lead.qualification_status, 'Unqualified')

        # Premature conversion must be blocked
        resp_premature = self.client_http.post(reverse('convert_lead_to_client', args=[lead.id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp_premature.status_code, 400)
        self.assertTrue(resp_premature.json().get('requires_qualification'))

        # Qualify Lead
        resp_qual = self.client_http.post(reverse('qualify_lead', args=[lead.id]), {
            'qualification_status': 'Qualified',
            'budget_suitable': 'true',
            'decision_maker_available': 'true',
            'expected_timeline': '30 days',
            'qualification_notes': 'Budget approved by CTO',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp_qual.status_code, 200)
        lead.refresh_from_db()
        self.assertEqual(lead.qualification_status, 'Qualified')
        self.assertFalse(lead.is_client)  # Must NOT auto-convert on qualification

        # Convert Lead to Client
        resp_conv = self.client_http.post(reverse('convert_lead_to_client', args=[lead.id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp_conv.status_code, 200)
        self.assertTrue(resp_conv.json()['success'])
        lead.refresh_from_db()
        self.assertTrue(lead.is_client)
        self.assertIsNotNone(lead.converted_at)
        self.assertEqual(lead.converted_by, self.sales_profile)
        self.assertTrue(ClientContact.objects.filter(client=lead, is_primary=True).exists())

        # Duplicate client prevention
        dup_lead = Lead.objects.create(
            organization=self.org, name='Aarav Duplicate', company='Acme Innovations',
            email='aarav@acme.in', phone_number='9998887777', qualification_status='Qualified', status='Qualified'
        )
        resp_dup = self.client_http.post(reverse('convert_lead_to_client', args=[dup_lead.id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp_dup.status_code, 409)
        self.assertTrue(resp_dup.json().get('duplicate_found'))

    def test_02_project_milestones_sprint_deliverables_and_completion_gate(self):
        client_lead = Lead.objects.create(
            organization=self.org, name='Priya Nair', company='NovaTech', email='priya@novatech.in',
            phone_number='9111222333', is_client=True, qualification_status='Qualified', status='Active'
        )
        self.client_http.force_login(self.admin_user)

        # Create project
        resp_proj = self.client_http.post(reverse('add_task'), {
            'lead_id': client_lead.id,
            'title': 'Website Development',
            'category_id': self.service.id,
            'project_manager_id': self.admin_profile.id,
            'budget': '120000',
            'due_date': (date.today() + timedelta(days=30)).isoformat(),
            'status_id': self.status_in_progress.id,
            'assignees': [self.dev_profile.id],
            'ajax': 'true',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp_proj.status_code, 200)
        proj = Task.objects.get(title='Website Development')
        self.assertEqual(proj.lead, client_lead)

        # Add Milestone 01
        resp_m1 = self.client_http.post(reverse('add_task_milestone', args=[proj.id]), {
            'title': 'UI/UX Design',
            'sprint_number': '1',
            'due_date': (date.today() + timedelta(days=10)).isoformat(),
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp_m1.status_code, 200)
        m1_id = resp_m1.json()['milestone']['id']

        # Add 2 sprint deliverables under Milestone 01
        d1_resp = self.client_http.post(reverse('add_task_todo', args=[proj.id]), {
            'milestone_id': m1_id, 'title': 'Homepage Design', 'assigned_to_id': self.dev_profile.id,
            'estimated_hours': '8', 'is_mandatory': 'true'
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        d2_resp = self.client_http.post(reverse('add_task_todo', args=[proj.id]), {
            'milestone_id': m1_id, 'title': 'Product Listing Design', 'assigned_to_id': self.dev_profile.id,
            'estimated_hours': '6', 'is_mandatory': 'true'
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        d1_id = d1_resp.json()['todo']['id']
        d2_id = d2_resp.json()['todo']['id']

        # Complete 1 deliverable -> 50% progress
        tog1 = self.client_http.post(reverse('toggle_task_todo', args=[d1_id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(tog1.json()['progress'], 50)
        m1 = TaskMilestone.objects.get(id=m1_id)
        self.assertEqual(m1.completion_percentage, 50)

        # Attempt to complete project with incomplete mandatory deliverable -> blocked
        comp_blocked = self.client_http.post(reverse('move_task_status', args=[proj.id]), {
            'status_id': self.status_completed.id,
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(comp_blocked.status_code, 400)

        # Approve/complete 2nd deliverable -> 100% progress & project completes cleanly
        rev2 = self.client_http.post(reverse('review_task_todo', args=[d2_id]), {
            'review_status': 'Approved'
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(rev2.status_code, 200)
        self.assertEqual(rev2.json()['progress'], 100)
        comp_ok = self.client_http.post(reverse('move_task_status', args=[proj.id]), {
            'status_id': self.status_completed.id,
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(comp_ok.status_code, 200)
        proj.refresh_from_db()
        self.assertTrue(proj.completed)

    def test_03_to_08_cross_module_finance_sales_cms_client360_dashboard(self):
        client_lead = Lead.objects.create(
            organization=self.org, name='Vikram Rao', company='Vortex Corp', email='vikram@vortex.in',
            phone_number='9000111222', is_client=True, qualification_status='Qualified', status='Active'
        )
        proj = Task.objects.create(
            organization=self.org, lead=client_lead, title='E-Commerce Platform',
            due_date=date.today() + timedelta(days=20), status=self.status_in_progress
        )
        self.client_http.force_login(self.admin_user)

        # Quotation -> Agreement
        q = Quotation.objects.create(
            organization=self.org, quotation_number='XT-QT-999', lead=client_lead, project=proj,
            client_name=client_lead.name, company_name=client_lead.company,
            valid_until=date.today() + timedelta(days=15), grand_total=Decimal('100000.00')
        )
        agr_resp = self.client_http.post(reverse('quotation_convert_to_agreement', args=[q.id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(agr_resp.status_code, 200)
        agr = Agreement.objects.get(quotation=q)
        self.assertEqual(agr.project, proj)
        self.assertEqual(agr.lead, client_lead)

        # Invoice + Partial Payment + Single Income (no duplication) + Cancelled Invoice exclusion
        inv_resp = self.client_http.post(reverse('invoice_create'), json.dumps({
            'lead_id': client_lead.id,
            'project_id': proj.id,
            'quotation_id': q.id,
            'customer_name': client_lead.name,
            'company_name': client_lead.company,
            'invoice_number': 'INV-TEST-001',
            'invoice_date': date.today().isoformat(),
            'due_date': (date.today() + timedelta(days=10)).isoformat(),
            'status': 'Pending',
            'items': [{'product_name': 'Phase 1', 'quantity': 1, 'unit_price': 10000, 'tax_percentage': 18, 'discount_amount': 0}],
        }), content_type='application/json')
        self.assertEqual(inv_resp.status_code, 200)
        inv = Invoice.objects.get(invoice_number='INV-TEST-001')
        self.assertEqual(float(inv.grand_total), 11800.00)
        self.assertEqual(inv.project, proj)

        # Record partial payment of 5000
        pay_resp = self.client_http.post(reverse('invoice_record_payment', args=[inv.id]), json.dumps({
            'amount': 5000, 'payment_method': 'Bank Transfer', 'notes': 'Advance'
        }), content_type='application/json')
        self.assertEqual(pay_resp.status_code, 200)
        inv.refresh_from_db()
        self.assertEqual(float(inv.amount_paid), 5000.00)
        self.assertEqual(float(inv.balance_due), 6800.00)
        self.assertEqual(inv.status, 'Partial')
        self.assertEqual(Income.objects.filter(invoice=inv, is_deleted=False).count(), 1)

        # Cancelled invoice must NOT be counted in totals
        Invoice.objects.create(
            organization=self.org, lead=client_lead, project=proj, customer_name=client_lead.name,
            invoice_number='INV-CANCELLED-1', invoice_date=date.today(), due_date=date.today(),
            status='Cancelled', grand_total=Decimal('99999.00'), balance_due=Decimal('0.00')
        )

        # CMS Content linked to client & project + approval
        cms_resp = self.client_http.post(reverse('add_content_item'), {
            'client_id': client_lead.id, 'project_id': proj.id,
            'video_title': 'Launch Promo Video', 'status': 'Pending'
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(cms_resp.status_code, 200)
        ci = ContentItem.objects.get(video_title='Launch Promo Video')
        self.assertEqual(ci.project, proj)
        self.client_http.post(reverse('update_content_item_status', args=[ci.id]), {'status': 'Approved'})
        ci.refresh_from_db()
        self.assertEqual(ci.approved_by, self.admin_profile)

        # Client 360 Profile
        prof_resp = self.client_http.get(reverse('client_profile', args=[client_lead.company]))
        self.assertEqual(prof_resp.status_code, 200)
        self.assertEqual(prof_resp.context['total_invoiced'], 11800.00)
        self.assertEqual(prof_resp.context['total_received'], 5000.00)
        self.assertEqual(prof_resp.context['outstanding_balance'], 6800.00)

        # Executive Dashboard JSON matches DB
        dash_resp = self.client_http.get(reverse('dashboard'), {'format': 'json'})
        self.assertEqual(dash_resp.status_code, 200)
        m = dash_resp.json()['metrics']
        self.assertEqual(m['total_invoiced'], 11800.00)
        self.assertEqual(m['total_invoiced_due'], 6800.00)
        self.assertEqual(m['monthly_income'], 5000.00)

    def test_09_and_10_role_permissions_and_universal_selector(self):
        # Developer cannot access Finance Invoices
        self.client_http.force_login(self.dev_user)
        fin_resp = self.client_http.get(reverse('invoice_dashboard'), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(fin_resp.status_code, 403)

        # Content Team cannot access Leads
        self.client_http.force_login(self.content_user)
        lead_resp = self.client_http.get(reverse('leads'), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(lead_resp.status_code, 403)

        # Finance Executive CAN access Finance Invoices
        self.client_http.force_login(self.finance_user)
        fin_ok = self.client_http.get(reverse('invoice_dashboard'))
        self.assertEqual(fin_ok.status_code, 200)

        # Universal Selector API
        Lead.objects.create(organization=self.org, name='SearchTarget', company='TargetCo', phone_number='123456', is_client=True)
        sel_resp = self.client_http.get(reverse('universal_selector_search'), {'q': 'TargetCo', 'type': 'client'})
        self.assertEqual(sel_resp.status_code, 200)
        self.assertEqual(len(sel_resp.json()['results']), 1)
        self.assertEqual(sel_resp.json()['results'][0]['company'], 'TargetCo')

    def test_11_projects_and_tasks_all_views_and_board_moving(self):
        self.client_http.force_login(self.admin_user)
        client_lead = Lead.objects.create(
            organization=self.org, name='Vines Owner', company='THE VINES',
            phone_number='9888777666', is_client=True, qualification_status='Qualified', status='Active'
        )

        # 1. Create project
        r_add = self.client_http.post(reverse('add_task'), {
            'lead_id': client_lead.id,
            'title': 'THE VINES',
            'description': 'Full project test',
            'due_date': (date.today() + timedelta(days=14)).isoformat(),
            'priority': 'High',
            'status_id': self.status_in_progress.id,
            'ajax': 'true',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(r_add.status_code, 200)
        task = Task.objects.get(title='THE VINES')

        # 2. Edit project (regression check for organization_id not-null)
        r_edit = self.client_http.post(reverse('edit_task', args=[task.id]), {
            'lead_id': client_lead.id,
            'title': 'THE VINES Updated',
            'description': 'Updated desc',
            'priority': 'Medium',
            'status_id': self.status_in_progress.id,
            'due_date': (date.today() + timedelta(days=21)).isoformat(),
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(r_edit.status_code, 200)
        self.assertTrue(r_edit.json()['success'])
        task.refresh_from_db()
        self.assertEqual(task.organization, self.org)

        # 3. Board moving across all 4 Kanban columns: Backlog -> In Progress -> Review -> Completed
        for col_name, ctx_key in [
            ('Backlog', 'backlog_tasks'),
            ('In Progress', 'in_progress_tasks'),
            ('Review', 'review_tasks'),
            ('Completed', 'completed_tasks'),
        ]:
            mv = self.client_http.post(reverse('move_task_status', args=[task.id]), {
                'status': col_name,
            }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertEqual(mv.status_code, 200, f"Move to {col_name} failed: {mv.content}")
            self.assertTrue(mv.json()['success'])

            pv = self.client_http.get(reverse('projects'), {'tab': 'board'})
            self.assertEqual(pv.status_code, 200)
            col_ids = [t.id for t in pv.context[ctx_key]]
            self.assertIn(task.id, col_ids, f"Task missing from {ctx_key} after moving to {col_name}")

        # 4. Star, Details JSON, Comments, Milestones & Todos CRUD
        self.assertTrue(self.client_http.post(reverse('toggle_task_star', args=[task.id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['is_starred'])
        self.assertEqual(self.client_http.get(reverse('task_details_json', args=[task.id])).status_code, 200)
        self.assertTrue(self.client_http.post(reverse('add_task_comment', args=[task.id]), {'message': 'Sprint check-in'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['success'])
        self.assertEqual(self.client_http.get(reverse('get_task_comments', args=[task.id])).status_code, 200)

        m_res = self.client_http.post(reverse('add_task_milestone', args=[task.id]), {'title': 'M1', 'due_date': date.today().isoformat()}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()
        self.assertTrue(m_res['success'])
        m_id = m_res['milestone']['id']
        self.assertTrue(self.client_http.post(reverse('edit_task_milestone', args=[m_id]), {'title': 'M1 Edited'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['success'])
        self.assertTrue(self.client_http.post(reverse('reschedule_task_milestone', args=[m_id]), {'due_date': (date.today() + timedelta(days=5)).isoformat()}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['success'])
        self.assertTrue(self.client_http.post(reverse('toggle_task_milestone', args=[m_id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['success'])

        t_res = self.client_http.post(reverse('add_task_todo', args=[task.id]), {'title': 'D1', 'milestone_id': m_id}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()
        self.assertTrue(t_res['success'])
        t_id = t_res['todo']['id']
        self.assertTrue(self.client_http.post(reverse('edit_task_todo', args=[t_id]), {'title': 'D1 Edited'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['success'])
        self.assertTrue(self.client_http.post(reverse('toggle_task_todo', args=[t_id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['success'])
        self.assertTrue(self.client_http.post(reverse('delete_task_todo', args=[t_id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['success'])
        self.assertTrue(self.client_http.post(reverse('delete_task_milestone', args=[m_id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['success'])

        # 5. All project sub-pages render 200
        for url_name in ['projects', 'project_board', 'project_tasks', 'project_timeline', 'project_milestones', 'project_files', 'project_time_tracking', 'project_reports']:
            self.assertEqual(self.client_http.get(reverse(url_name)).status_code, 200, f"{url_name} failed")

        # 6. Delete project
        r_del = self.client_http.post(reverse('delete_task', args=[task.id]), {}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(r_del.status_code, 200)
        self.assertFalse(Task.objects.filter(id=task.id).exists())

    def test_12_client_billing_one_time_vs_monthly_retainer(self):
        self.client_http.force_login(self.admin_user)
        # 1. Create a Website Development client (one-time payment) via quick_create_client_ajax
        r_web = self.client_http.post(reverse('quick_create_client_ajax'), {
            'company': 'Zeba Web Studio',
            'name': 'Musthafa',
            'status': 'Active',
            'tier': 'Starter',
            'billing_type': 'auto',
            'monthly_retainer': '43000',
            'services[]': ['Website Development'],
        })
        self.assertEqual(r_web.status_code, 200)
        web_id = r_web.json()['client_id']
        web_client = Lead.objects.get(id=web_id)
        # One-time project fee must NOT be multiplied by 12
        self.assertEqual(float(web_client.value), 43000.0)

        # 2. Create a Social Media client (monthly retainer)
        r_sm = self.client_http.post(reverse('quick_create_client_ajax'), {
            'company': 'Siv Digital',
            'name': 'Sandhya',
            'status': 'Active',
            'tier': 'Starter',
            'billing_type': 'monthly',
            'monthly_retainer': '18000',
            'services[]': ['Social Media'],
        })
        self.assertEqual(r_sm.status_code, 200)

        # 3. Verify clients_view renders one-time vs monthly accurately & MRR excludes one-time project
        resp = self.client_http.get(reverse('clients'))
        self.assertEqual(resp.status_code, 200)
        clients_data = {c['company']: c for c in resp.context['clients']}
        self.assertEqual(clients_data['Zeba Web Studio']['billing_label'], 'ONE-TIME PROJECT')
        self.assertEqual(clients_data['Zeba Web Studio']['billing_period_label'], 'Single Payment')
        self.assertEqual(clients_data['Zeba Web Studio']['display_amount'], 43000.0)
        self.assertEqual(clients_data['Zeba Web Studio']['monthly_retainer'], 0.0)
        self.assertFalse(clients_data['Zeba Web Studio']['is_recurring'])

        self.assertEqual(clients_data['Siv Digital']['billing_label'], 'MONTHLY RETAINER')
        self.assertEqual(clients_data['Siv Digital']['billing_period_label'], '/ month')
        self.assertEqual(clients_data['Siv Digital']['monthly_retainer'], 18000.0)
        self.assertTrue(clients_data['Siv Digital']['is_recurring'])

        # MRR must only include the recurring client (18000), not the 43000 one-time web project
        self.assertEqual(resp.context['metrics']['total_mrr'], 18000.0)
        self.assertEqual(resp.context['metrics']['one_time_clients_count'], 1)


