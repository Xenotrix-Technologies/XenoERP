import json
import tempfile
from datetime import timedelta
from decimal import Decimal
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, Client, override_settings
from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone

from core.models import Organization, UserProfile, AuditLog
from leads.models import Lead, LeadStatus
from projects.models import Agreement, AgreementVersion, ProjectStatus
from activities.models import Task
from finance.models import (
    DocumentSettings, DocumentTemplate, Quotation, QuotationItem,
    QuotationVersion, Invoice, Income
)
from finance.document_services import (
    allocate_document_number, recalculate_quotation_totals_v2,
    render_document_variables, validate_template_variables,
    build_document_variable_context, generate_pdf_bytes,
)


@override_settings(
    MEDIA_ROOT=tempfile.gettempdir(),
    STORAGES={
        'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
        'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    },
)
class SalesDocumentsWorkflowTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='Xenotrix Technologies')

        self.admin_user = User.objects.create_user(username='sd_admin', password='Password123!', first_name='Admin', last_name='User')
        self.admin_profile = UserProfile.objects.create(
            user=self.admin_user,
            organization=self.org,
            role='Administrator',
        )

        self.sales_user = User.objects.create_user(username='sd_sales', password='Password123!', first_name='Sales', last_name='Exec')
        self.sales_profile = UserProfile.objects.create(
            user=self.sales_user,
            organization=self.org,
            role='Sales Executive',
            custom_permissions_json=json.dumps({
                'quotations': {'view': True, 'create': True, 'edit': True},
                'agreements': {'view': True, 'create': True, 'edit': True},
                'leads': {'view': True},
                'projects': {'view': True},
                'invoices': {'view': True},
            })
        )

        self.viewer_user = User.objects.create_user(username='sd_viewer', password='Password123!', first_name='Basic', last_name='Employee')
        self.viewer_profile = UserProfile.objects.create(
            user=self.viewer_user,
            organization=self.org,
            role='Employee',
            custom_permissions_json=json.dumps({
                'quotations': {'view': False},
                'agreements': {'view': False},
            })
        )

        self.doc_settings = DocumentSettings.objects.create(
            organization=self.org,
            company_name='Xenotrix Technologies',
            legal_name='Xenotrix Technologies Pvt Ltd',
            quotation_prefix='XT-QT',
            agreement_prefix='XT-AGR',
            default_gst_type='cgst_sgst',
        )

        self.lead_status = LeadStatus.objects.create(organization=self.org, name='Qualified', position=1)
        self.proj_status = ProjectStatus.objects.create(organization=self.org, name='In Progress', position=1)

        self.lead = Lead.objects.create(
            organization=self.org,
            name='Rohan Mehta',
            company='Apex Retail Pvt Ltd',
            email='rohan@apexretail.in',
            phone_number='+91-9876543210',
            address='Hyderabad, Telangana',
            gstin='36AABCA1234F1Z5',
            status='Qualified',
            qualification_status='Qualified',
            is_client=False,
        )

        self.client_http = Client()
        self.client_http.force_login(self.admin_user)

    def test_01_create_quotation_for_lead_and_02_convert_preserves_link(self):
        payload = {
            'project_title': 'Apex E-Commerce Revamp',
            'lead_id': self.lead.id,
            'date': timezone.now().date().isoformat(),
            'valid_until': (timezone.now().date() + timedelta(days=15)).isoformat(),
            'reference_number': 'REF-APEX-01',
            'tax_mode': 'exclusive',
            'gst_type': 'cgst_sgst',
            'items': [{
                'title': 'UI/UX Design',
                'description': 'Complete storefront',
                'pricing_type': 'fixed',
                'quantity': '1',
                'unit_price': '50000',
                'tax_rate': '18',
                'discount': '0',
            }],
        }
        resp = self.client_http.post(
            reverse('quotation_create'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(resp.status_code, 200)
        q = Quotation.objects.get(organization=self.org)
        self.assertTrue(q.quotation_number.startswith('XT-QT-'))
        self.assertEqual(q.lead_id, self.lead.id)
        self.assertEqual(q.company_name, 'Apex Retail Pvt Ltd')
        self.assertEqual(q.grand_total, Decimal('59000.00'))
        self.assertEqual(q.cgst_amount, Decimal('4500.00'))
        self.assertEqual(q.sgst_amount, Decimal('4500.00'))

        # Convert Lead -> Client without duplicating lead/client record
        self.lead.is_client = True
        self.lead.converted_at = timezone.now()
        self.lead.save()

        q.refresh_from_db()
        self.assertEqual(q.lead_id, self.lead.id)
        self.assertTrue(q.lead.is_client)
        self.assertEqual(Lead.objects.filter(organization=self.org, email='rohan@apexretail.in').count(), 1)

    def test_03_multi_item_decimal_gst_and_inclusive_calculations(self):
        q = Quotation.objects.create(
            organization=self.org,
            quotation_number=allocate_document_number(self.org, 'quotation'),
            lead=self.lead,
            client_name=self.lead.name,
            company_name=self.lead.company,
            project_title='Retainer + Setup',
            valid_until=timezone.now().date() + timedelta(days=15),
            tax_mode='exclusive',
            gst_type='igst',
            additional_charges=Decimal('2000.00'),
        )
        QuotationItem.objects.create(
            quotation=q, title='Platform Setup', pricing_type='fixed',
            quantity=Decimal('1'), unit_price=Decimal('40000.00'), tax_rate=Decimal('18.00'), discount=Decimal('5000.00')
        )
        QuotationItem.objects.create(
            quotation=q, title='SEO Monthly', pricing_type='monthly',
            quantity=Decimal('2'), unit_price=Decimal('15000.00'), tax_rate=Decimal('18.00'), discount=Decimal('0.00')
        )
        recalculate_quotation_totals_v2(q)
        q.refresh_from_db()
        # Taxable = (40000 - 5000) + 30000 = 65000; Tax 18% = 11700; + 2000 add_charges = 78700
        self.assertEqual(q.subtotal, Decimal('70000.00'))
        self.assertEqual(q.discount_amount, Decimal('5000.00'))
        self.assertEqual(q.tax_amount, Decimal('11700.00'))
        self.assertEqual(q.igst_amount, Decimal('11700.00'))
        self.assertEqual(q.cgst_amount, Decimal('0.00'))
        self.assertEqual(q.grand_total, Decimal('78700.00'))

        # Now switch to tax-inclusive
        q.tax_mode = 'inclusive'
        q.tax_rate = Decimal('18.00')
        q.additional_charges = Decimal('0.00')
        q.save()
        recalculate_quotation_totals_v2(q)
        q.refresh_from_db()
        self.assertEqual(q.grand_total, Decimal('65000.00'))

    def test_04_status_workflow_and_05_revision_snapshot(self):
        q = Quotation.objects.create(
            organization=self.org,
            quotation_number=allocate_document_number(self.org, 'quotation'),
            lead=self.lead,
            client_name=self.lead.name,
            project_title='Mobile App',
            valid_until=timezone.now().date() + timedelta(days=15),
            grand_total=Decimal('100000.00'),
            status='Draft',
        )
        resp = self.client_http.post(
            reverse('quotation_update_status', args=[q.id]),
            data=json.dumps({'status': 'Approved'}),
            content_type='application/json'
        )
        self.assertEqual(resp.status_code, 200)
        q.refresh_from_db()
        self.assertEqual(q.status, 'Approved')
        self.assertIsNotNone(q.approved_at)

        # Accept quotation
        resp = self.client_http.post(
            reverse('quotation_update_status', args=[q.id]),
            data=json.dumps({'status': 'Accepted'}),
            content_type='application/json'
        )
        self.assertEqual(resp.status_code, 200)
        q.refresh_from_db()
        self.assertEqual(q.status, 'Accepted')

        # Create revision -> preserves snapshot & increments version
        resp = self.client_http.post(reverse('quotation_create_revision', args=[q.id]), {
            'revision_notes': 'Updated timeline & scope'
        })
        self.assertEqual(resp.status_code, 200)
        q.refresh_from_db()
        self.assertEqual(q.version, 2)
        self.assertEqual(q.status, 'Draft')
        self.assertEqual(QuotationVersion.objects.filter(quotation=q).count(), 1)

    def test_06_convert_quotation_to_agreement_and_07_pdf_generation(self):
        q = Quotation.objects.create(
            organization=self.org,
            quotation_number=allocate_document_number(self.org, 'quotation'),
            lead=self.lead,
            client_name=self.lead.name,
            company_name=self.lead.company,
            email=self.lead.email,
            project_title='Enterprise ERP Rollout',
            valid_until=timezone.now().date() + timedelta(days=15),
            grand_total=Decimal('120000.00'),
            status='Accepted',
        )
        QuotationItem.objects.create(
            quotation=q, title='ERP Implementation', pricing_type='fixed',
            quantity=Decimal('1'), unit_price=Decimal('120000.00'), line_total=Decimal('120000.00')
        )

        resp = self.client_http.post(reverse('quotation_convert_to_agreement', args=[q.id]))
        self.assertIn(resp.status_code, (200, 302))
        q.refresh_from_db()
        agr = q.agreements.first()
        self.assertIsNotNone(agr)
        self.assertEqual(agr.lead_id, self.lead.id)
        self.assertEqual(agr.total_value, Decimal('120000.00'))

        # Test Quotation PDF & Agreement PDF generation
        q_pdf = self.client_http.get(reverse('quotation_pdf', args=[q.id]))
        self.assertEqual(q_pdf.status_code, 200)
        self.assertEqual(q_pdf['Content-Type'], 'application/pdf')
        self.assertTrue(q_pdf.content.startswith(b'%PDF'))

        agr_pdf = self.client_http.get(reverse('agreement_pdf', args=[agr.id]))
        self.assertEqual(agr_pdf.status_code, 200)
        self.assertEqual(agr_pdf['Content-Type'], 'application/pdf')
        self.assertTrue(agr_pdf.content.startswith(b'%PDF'))

    def test_08_upload_signed_09_activate_project_no_dup_10_milestone_invoice_no_income(self):
        q = Quotation.objects.create(
            organization=self.org,
            quotation_number=allocate_document_number(self.org, 'quotation'),
            lead=self.lead,
            client_name=self.lead.name,
            project_title='Cloud Migration',
            valid_until=timezone.now().date() + timedelta(days=15),
            grand_total=Decimal('200000.00'),
            status='Accepted',
        )
        agr = Agreement.objects.create(
            organization=self.org,
            agreement_number=allocate_document_number(self.org, 'agreement'),
            lead=self.lead,
            quotation=q,
            start_date=timezone.now().date(),
            end_date=timezone.now().date() + timedelta(days=180),
            client_name=self.lead.name,
            company_name=self.lead.company,
            client_email=self.lead.email,
            project_name='Cloud Migration',
            total_value=Decimal('200000.00'),
            status='Sent to Client',
        )

        # 8. Upload signed document
        dummy_pdf = SimpleUploadedFile('signed.pdf', b'%PDF-1.4 signed content', content_type='application/pdf')
        resp = self.client_http.post(reverse('agreement_upload_signed', args=[agr.id]), {
            'signed_document': dummy_pdf,
            'signed_by_name': 'Rohan Mehta',
        })
        self.assertEqual(resp.status_code, 302)
        agr.refresh_from_db()
        self.assertEqual(agr.status, 'Signed')
        self.assertIsNotNone(agr.signed_at)
        self.assertGreaterEqual(AgreementVersion.objects.filter(agreement=agr).count(), 1)

        # 9. Activate project from agreement (twice -> no duplicate project)
        resp1 = self.client_http.post(
            reverse('agreement_activate_project', args=[agr.id]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(resp1.status_code, 200)
        data1 = resp1.json()
        self.assertTrue(data1['created'])
        agr.refresh_from_db()
        self.assertEqual(agr.status, 'Active')
        self.assertIsNotNone(agr.project)

        resp2 = self.client_http.post(
            reverse('agreement_activate_project', args=[agr.id]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(resp2.status_code, 200)
        data2 = resp2.json()
        self.assertFalse(data2['created'])
        self.assertEqual(data2['project_id'], data1['project_id'])
        self.assertEqual(Task.objects.filter(agreement=agr).count(), 1)

        # 10. Create 40% milestone invoice -> linked, NO premature Income created
        resp_inv = self.client_http.post(
            reverse('agreement_create_invoice', args=[agr.id]),
            data=json.dumps({'percentage': 40, 'milestone_name': 'Advance 40%', 'tax_percentage': 18}),
            content_type='application/json'
        )
        self.assertEqual(resp_inv.status_code, 200)
        inv_data = resp_inv.json()
        inv = Invoice.objects.get(id=inv_data['invoice_id'])
        self.assertEqual(inv.agreement_id, agr.id)
        self.assertEqual(inv.project_id, agr.project_id)
        self.assertEqual(inv.quotation_id, q.id)
        self.assertEqual(inv.lead_id, self.lead.id)
        self.assertEqual(inv.subtotal, Decimal('80000.00'))
        self.assertEqual(inv.total_tax, Decimal('14400.00'))
        self.assertEqual(inv.grand_total, Decimal('94400.00'))
        self.assertEqual(inv.amount_paid, Decimal('0.00'))
        self.assertEqual(Income.objects.filter(organization=self.org).count(), 0)

    def test_11_sequential_numbering_never_reuses_deleted_numbers(self):
        n1 = allocate_document_number(self.org, 'quotation')
        n2 = allocate_document_number(self.org, 'quotation')
        self.assertNotEqual(n1, n2)
        q2 = Quotation.objects.create(
            organization=self.org, quotation_number=n2, client_name='Temp', project_title='Temp',
            valid_until=timezone.now().date() + timedelta(days=15)
        )
        q2.delete()
        n3 = allocate_document_number(self.org, 'quotation')
        self.assertNotEqual(n3, n2)
        self.assertGreater(int(n3.split('-')[-1]), int(n2.split('-')[-1]))

    def test_12_role_permissions_enforced(self):
        q = Quotation.objects.create(
            organization=self.org,
            quotation_number=allocate_document_number(self.org, 'quotation'),
            client_name='Client X',
            project_title='Perm Test',
            valid_until=timezone.now().date() + timedelta(days=15),
            status='Draft',
        )
        # Sales Executive without approve_quotation cannot approve
        self.client_http.force_login(self.sales_user)
        resp_sales = self.client_http.post(
            reverse('quotation_update_status', args=[q.id]),
            data=json.dumps({'status': 'Approved'}),
            content_type='application/json'
        )
        self.assertEqual(resp_sales.status_code, 403)

        # Basic Employee without page permission is blocked from quotations & agreements
        self.client_http.force_login(self.viewer_user)
        resp_emp_q = self.client_http.get(reverse('quotation_list'))
        self.assertIn(resp_emp_q.status_code, (302, 403))
        resp_emp_a = self.client_http.get(reverse('agreements'))
        self.assertIn(resp_emp_a.status_code, (302, 403))

    def test_13_expiry_archival_and_template_variables(self):
        # Expired active agreement auto-transitions to Expired on agreements_list_view
        agr_old = Agreement.objects.create(
            organization=self.org,
            agreement_number=allocate_document_number(self.org, 'agreement'),
            start_date=timezone.now().date() - timedelta(days=60),
            end_date=timezone.now().date() - timedelta(days=1),
            client_name='Old Client',
            total_value=Decimal('25000.00'),
            status='Active',
        )
        agr_archived = Agreement.objects.create(
            organization=self.org,
            agreement_number=allocate_document_number(self.org, 'agreement'),
            start_date=timezone.now().date(),
            end_date=timezone.now().date() + timedelta(days=30),
            client_name='Archived Client',
            total_value=Decimal('50000.00'),
            status='Draft',
            is_archived=True,
        )
        resp = self.client_http.get(reverse('agreements'))
        self.assertEqual(resp.status_code, 200)
        agr_old.refresh_from_db()
        self.assertEqual(agr_old.status, 'Expired')
        # Archived agreement excluded from default list & KPIs
        self.assertNotContains(resp, agr_archived.agreement_number)
        self.assertEqual(resp.context['kpis']['total_agreements'], 1)

        # Template variable rendering & validation
        ctx = build_document_variable_context(self.doc_settings, agreement=agr_old)
        missing = validate_template_variables('Hello {{client_name}}, missing {{nonexistent_var}}', ctx)
        self.assertEqual(missing, ['nonexistent_var'])
        rendered = render_document_variables('Agreement {{agreement_number}} for {{client_name}}', ctx)
        self.assertIn(agr_old.agreement_number, rendered)
        self.assertIn('Old Client', rendered)
