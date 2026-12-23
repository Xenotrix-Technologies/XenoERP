from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
import json


class StatusStyleMixin:
    @property
    def color_hex(self):
        if getattr(self, 'color', '').startswith('#'):
            return self.color
        color_map = {
            'blue': '#0053db', 'grey': '#64748b', 'green': '#10b981', 
            'yellow': '#f59e0b', 'red': '#ef4444', 'orange': '#f97316', 
            'purple': '#a855f7', 'pink': '#ec4899', 'teal': '#14b8a6',
        }
        return color_map.get(getattr(self, 'color', '').lower(), '#64748b')

    @property
    def badge_style(self):
        hex_val = self.color_hex
        return f"background-color: {hex_val}1a; color: {hex_val}; border: 1px solid {hex_val}33;"


class Organization(models.Model):
    name = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'organizations'

    def __str__(self):
        return self.name

    def _invalidate_perm_cache(self):
        try:
            from django.core.cache import cache
            safe_role = '_'.join((self.name or '').strip().lower().split())
            cache.delete(f"staff_role_perms:{self.organization_id}:{safe_role}")
        except Exception:
            pass

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self._invalidate_perm_cache()

    def delete(self, *args, **kwargs):
        self._invalidate_perm_cache()
        return super().delete(*args, **kwargs)


class Department(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='departments')
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('organization', 'name')
        db_table = 'departments'

    def __str__(self):
        return self.name

    def _invalidate_perm_cache(self):
        try:
            from django.core.cache import cache
            safe_role = '_'.join((self.name or '').strip().lower().split())
            cache.delete(f"staff_role_perms:{self.organization_id}:{safe_role}")
        except Exception:
            pass

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self._invalidate_perm_cache()

    def delete(self, *args, **kwargs):
        self._invalidate_perm_cache()
        return super().delete(*args, **kwargs)


class StaffRole(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='staff_roles')
    name = models.CharField(max_length=100)
    permissions_json = models.TextField(default='{}')
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('organization', 'name')
        db_table = 'staff_roles'

    def __str__(self):
        return self.name

    def _invalidate_perm_cache(self):
        try:
            from django.core.cache import cache
            safe_role = '_'.join((self.name or '').strip().lower().split())
            cache.delete(f"staff_role_perms:{self.organization_id}:{safe_role}")
        except Exception:
            pass

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self._invalidate_perm_cache()

    def delete(self, *args, **kwargs):
        self._invalidate_perm_cache()
        return super().delete(*args, **kwargs)


class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='members')
    role = models.CharField(max_length=100, default='Sales Executive')
    profile_image_url = models.CharField(max_length=1000, blank=True, null=True)
    profile_image_data = models.BinaryField(blank=True, null=True)
    profile_image_content_type = models.CharField(max_length=100, blank=True, null=True)
    phone_number = models.CharField(max_length=50, blank=True, null=True)
    location = models.CharField(max_length=255, blank=True, null=True)
    department = models.ForeignKey(Department, on_delete=models.SET_NULL, null=True, blank=True, related_name='members')
    custom_permissions_json = models.TextField(default='{}')
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'user_profiles'

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} ({self.role})"

    SETTINGS_SUBPAGES = [
        'content_settings',
        'lead_statuses',
        'leads_settings',
        'calendar_status',
        'calendar_status_settings',
        'clients_status',
        'client_status_settings',
        'support_status',
        'ticket_status_settings',
        'projects_status',
        'project_status_settings',
        'campaigns_status',
        'campaign_status_settings',
        'finance_status',
        'finance_status_settings',
        'services',
        'staff_roles',
        'notification_settings',
        'role_permissions',
        'departments',
    ]

    PERMISSION_ALIASES = {
        'lead_statuses': 'leads_settings',
        'leads_settings': 'lead_statuses',
        'calendar_status': 'calendar_status_settings',
        'calendar_status_settings': 'calendar_status',
        'clients_status': 'client_status_settings',
        'client_status_settings': 'clients_status',
        'support_status': 'ticket_status_settings',
        'ticket_status_settings': 'support_status',
        'projects_status': 'project_status_settings',
        'project_status_settings': 'projects_status',
        'campaigns_status': 'campaign_status_settings',
        'campaign_status_settings': 'campaigns_status',
        'cms_settings': 'content_settings',
        'content_settings': 'cms_settings',
        'finance_status': 'finance_status_settings',
        'finance_status_settings': 'finance_status',
        'staff': 'hr_employees',
        'hr_employees': 'staff',
        'campaigns': 'campaign',
        'campaign': 'campaigns',
        'agreements': 'quotations',
        'quotations': 'agreements',
    }

    def _lookup_perm_dict(self, perms_dict, page_name, action='view'):
        """
        Helper to look up a permission in a JSON dictionary.
        Returns True/False if an explicit setting exists, or None if not configured.
        """
        if not perms_dict or not isinstance(perms_dict, dict):
            return None

        role_lower = (self.role or '').lower().strip()
        candidate_prefixes = set([
            role_lower,
            role_lower.replace(' ', '_'),
            role_lower.replace('-', '_'),
            'employee',
            'administrator',
            'admin',
            'sales executive',
            'sales_executive',
            'manager',
            'staff',
            'user',
            'marketing executive officer',
            'chief executive editor',
            'chief technical officer',
            'editor',
            'content creater',
            'digital marketer',
        ])

        pages_to_check = [page_name]
        alias = self.PERMISSION_ALIASES.get(page_name)
        if alias and alias not in pages_to_check:
            pages_to_check.append(alias)

        for p in pages_to_check:
            # 1. Exact candidate keys (clean unprefixed first, then prefixed)
            search_keys = []
            if action == 'view':
                search_keys.append(p)
                search_keys.append(f"{p}_view")
                for prefix in candidate_prefixes:
                    search_keys.append(f"{prefix}_{p}")
                    search_keys.append(f"{prefix}-{p}")
                    search_keys.append(f"{prefix}_{p}_view")
            elif action == 'edit':
                search_keys.append(f"{p}_edit")
                search_keys.append(f"{p}-edit")
                search_keys.append(f"{p}_create")
                for prefix in candidate_prefixes:
                    search_keys.append(f"{prefix}_{p}_edit")
                    search_keys.append(f"{prefix}-{p}-edit")
                    search_keys.append(f"{prefix}_{p}_create")
            elif action == 'delete':
                search_keys.append(f"{p}_delete")
                search_keys.append(f"{p}-delete")
                for prefix in candidate_prefixes:
                    search_keys.append(f"{prefix}_{p}_delete")
                    search_keys.append(f"{prefix}-{p}-delete")

            for k in search_keys:
                if k in perms_dict:
                    val = perms_dict[k]
                    if val is True or val == True or str(val).lower() == 'true':
                        return True
                    elif val is False or val == False or str(val).lower() == 'false':
                        return False

            # 2. Suffix matching for any arbitrary prefix (e.g. "custom_role_leads")
            suffix = f"_{p}" if action == 'view' else f"_{p}_{action}"
            for k, val in perms_dict.items():
                if k == p or k.endswith(suffix):
                    if val is True or val == True or str(val).lower() == 'true':
                        return True
                    elif val is False or val == False or str(val).lower() == 'false':
                        return False

        return None

    def _get_custom_perms(self):
        if hasattr(self, '_cached_custom_perms'):
            return self._cached_custom_perms
        parsed = {}
        if self.custom_permissions_json:
            try:
                parsed = json.loads(self.custom_permissions_json) or {}
            except Exception:
                parsed = {}
        self._cached_custom_perms = parsed
        return parsed

    def _get_role_perms(self):
        if hasattr(self, '_cached_role_perms'):
            return self._cached_role_perms
        parsed = {}
        if self.role and self.organization_id:
            try:
                from django.core.cache import cache
                safe_role = '_'.join((self.role or '').strip().lower().split())
                cache_key = f"staff_role_perms:{self.organization_id}:{safe_role}"
                cached = cache.get(cache_key)
                if cached is None:
                    role_obj = StaffRole.objects.filter(
                        organization_id=self.organization_id, name__iexact=self.role
                    ).only('permissions_json').first()
                    if role_obj and role_obj.permissions_json:
                        cached = json.loads(role_obj.permissions_json) or {}
                    else:
                        cached = {}
                    cache.set(cache_key, cached, 60)
                parsed = cached
            except Exception:
                parsed = {}
        self._cached_role_perms = parsed
        return parsed

    def check_page_permission(self, page_name):
        try:
            if getattr(self, 'user', None) and self.user.is_superuser:
                return True
        except Exception:
            pass

        role_lower = (self.role or '').lower().strip()
        custom_perms = self._get_custom_perms()
        role_perms = self._get_role_perms()

        # 1. Check Staff-specific overrides first
        if custom_perms:
            res = self._lookup_perm_dict(custom_perms, page_name, action='view')
            if res is not None:
                return res

        # 2. Check Role-level permissions second
        if role_perms:
            res = self._lookup_perm_dict(role_perms, page_name, action='view')
            if res is not None:
                return res

        # 3. Check Parent module fallback in custom_perms or perms if this is a subpage
        main_module = page_name.split('_')[0] if '_' in page_name else None
        if main_module and main_module != page_name:
            if custom_perms:
                res = self._lookup_perm_dict(custom_perms, main_module, action='view')
                if res is not None:
                    return res
            if role_perms:
                res = self._lookup_perm_dict(role_perms, main_module, action='view')
                if res is not None:
                    return res

        # 4. Defaults fallback logic (only if no explicit permissions configured)
        if 'super admin' in role_lower or 'admin' in role_lower:
            return True
        elif 'project manager' in role_lower:
            return page_name in [
                'dashboard', 'clients', 'projects', 'projects_status', 'project_status_settings',
                'calendar', 'support', 'agreements', 'quotations', 'content_tracker', 'cms'
            ]
        elif 'manager' in role_lower:
            return page_name not in ['role_permissions', 'notification_settings']
        elif 'finance' in role_lower:
            return page_name in [
                'dashboard', 'finance', 'finance_dashboard', 'finance_invoices', 'finance_income',
                'finance_expenses', 'finance_reports', 'partner_payouts', 'finance_settings',
                'finance_status', 'finance_status_settings', 'clients', 'quotations', 'agreements'
            ]
        elif 'sales' in role_lower:
            return page_name in [
                'dashboard', 'leads', 'lead_statuses', 'leads_settings', 'pipeline',
                'clients', 'quotations', 'agreements', 'calendar', 'services'
            ]
        elif 'developer' in role_lower:
            return page_name in ['dashboard', 'projects', 'calendar', 'support']
        elif 'marketing manager' in role_lower or 'campaign manager' in role_lower or 'social media manager' in role_lower:
            return page_name in [
                'dashboard', 'campaigns', 'campaign', 'campaigns_status', 'campaign_status_settings',
                'post_management', 'cms', 'content_tracker', 'editor_dashboard', 'content_settings',
                'cms_settings', 'clients', 'projects', 'calendar'
            ]
        elif 'reviewer' in role_lower:
            return page_name in [
                'dashboard', 'cms', 'content_tracker', 'editor_dashboard',
                'post_management', 'campaigns', 'campaign', 'calendar'
            ]
        elif 'content' in role_lower or 'editor' in role_lower or 'writer' in role_lower or 'designer' in role_lower:
            return page_name in [
                'dashboard', 'cms', 'content_tracker', 'editor_dashboard', 'post_management',
                'campaigns', 'campaign', 'calendar'
            ]
        else:
            return page_name in ['dashboard', 'calendar', 'projects', 'support']

    def check_edit_permission(self, page_name):
        try:
            if getattr(self, 'user', None) and self.user.is_superuser:
                return True
        except Exception:
            pass

        # 1. Custom Staff Override
        custom_perms = self._get_custom_perms()
        if custom_perms:
            res = self._lookup_perm_dict(custom_perms, page_name, action='edit')
            if res is not None:
                return res

        # 2. Role-level permissions
        role_perms = self._get_role_perms()
        if role_perms:
            res = self._lookup_perm_dict(role_perms, page_name, action='edit')
            if res is not None:
                return res

        role_lower = (self.role or '').lower().strip()
        if 'admin' in role_lower:
            return True

        return self.check_page_permission(page_name)

    def check_delete_permission(self, page_name):
        try:
            if getattr(self, 'user', None) and self.user.is_superuser:
                return True
        except Exception:
            pass

        # 1. Custom Staff Override
        custom_perms = self._get_custom_perms()
        if custom_perms:
            res = self._lookup_perm_dict(custom_perms, page_name, action='delete')
            if res is not None:
                return res

        # 2. Role-level permissions
        role_perms = self._get_role_perms()
        if role_perms:
            res = self._lookup_perm_dict(role_perms, page_name, action='delete')
            if res is not None:
                return res

        role_lower = (self.role or '').lower().strip()
        if 'admin' in role_lower:
            return True

        return self.check_page_permission(page_name)

    @property
    def has_access_dashboard(self):
        return self.check_page_permission('dashboard')

    @property
    def has_access_leads(self):
        return self.check_page_permission('leads')

    @property
    def has_access_leads_settings(self):
        return self.check_page_permission('leads_settings')

    @property
    def has_access_lead_statuses(self):
        return self.check_page_permission('lead_statuses')

    @property
    def has_access_calendar(self):
        return self.check_page_permission('calendar')

    @property
    def has_access_calendar_status(self):
        return self.check_page_permission('calendar_status')

    @property
    def has_access_calendar_status_settings(self):
        return self.check_page_permission('calendar_status_settings')

    @property
    def has_access_clients(self):
        return self.check_page_permission('clients')

    @property
    def has_access_clients_status(self):
        return self.check_page_permission('clients_status')

    @property
    def has_access_client_status_settings(self):
        return self.check_page_permission('client_status_settings')

    @property
    def has_access_support(self):
        return self.check_page_permission('support')

    @property
    def has_access_support_status(self):
        return self.check_page_permission('support_status')

    @property
    def has_access_ticket_status_settings(self):
        return self.check_page_permission('ticket_status_settings')

    @property
    def has_access_projects(self):
        return self.check_page_permission('projects')

    @property
    def has_access_projects_status(self):
        return self.check_page_permission('projects_status')

    @property
    def has_access_project_status_settings(self):
        return self.check_page_permission('project_status_settings')

    @property
    def has_access_hr(self):
        return self.check_page_permission('hr')

    @property
    def has_access_hr_dashboard(self):
        return self.check_page_permission('hr_dashboard')

    @property
    def has_access_staff(self):
        return self.check_page_permission('staff')

    @property
    def has_access_hr_employees(self):
        return self.check_page_permission('hr_employees')

    @property
    def has_access_hr_attendance(self):
        return self.check_page_permission('hr_attendance')

    @property
    def has_access_hr_leaves(self):
        return self.check_page_permission('hr_leaves')

    @property
    def has_access_hr_payroll(self):
        return self.check_page_permission('hr_payroll')

    @property
    def has_access_hr_settings(self):
        return self.check_page_permission('hr_settings')

    @property
    def has_access_finance(self):
        return self.check_page_permission('finance')

    @property
    def has_access_finance_dashboard(self):
        return self.check_page_permission('finance_dashboard')

    @property
    def has_access_finance_invoices(self):
        return self.check_page_permission('finance_invoices')

    @property
    def has_access_finance_income(self):
        return self.check_page_permission('finance_income')

    @property
    def has_access_finance_expenses(self):
        return self.check_page_permission('finance_expenses')

    @property
    def has_access_finance_reports(self):
        return self.check_page_permission('finance_reports')

    @property
    def has_access_partner_payouts(self):
        return self.check_page_permission('partner_payouts')

    @property
    def has_access_finance_settings(self):
        return self.check_page_permission('finance_settings')

    @property
    def has_access_finance_status(self):
        return self.check_page_permission('finance_status')

    @property
    def has_access_finance_status_settings(self):
        return self.check_page_permission('finance_status_settings')

    @property
    def has_access_agreements(self):
        return self.check_page_permission('agreements')

    @property
    def has_access_quotations(self):
        return self.check_page_permission('quotations')

    @property
    def has_access_campaign(self):
        return self.check_page_permission('campaign')

    @property
    def has_access_campaigns(self):
        return self.check_page_permission('campaigns')

    @property
    def has_access_campaigns_status(self):
        return self.check_page_permission('campaigns_status')

    @property
    def has_access_campaign_status_settings(self):
        return self.check_page_permission('campaign_status_settings')

    @property
    def has_access_cms(self):
        return self.check_page_permission('cms')

    @property
    def has_access_content_tracker(self):
        return self.check_page_permission('content_tracker')

    @property
    def has_edit_content_tracker(self):
        return self.check_edit_permission('content_tracker')

    @property
    def has_delete_content_tracker(self):
        return self.check_delete_permission('content_tracker')

    @property
    def has_access_editor_dashboard(self):
        return self.check_page_permission('editor_dashboard')


    @property
    def has_access_content_settings(self):
        return self.check_page_permission('content_settings')

    @property
    def has_access_cms_settings(self):
        return self.check_page_permission('cms_settings')

    @property
    def has_access_post_management(self):
        return self.check_page_permission('post_management')

    @property
    def has_access_services(self):
        return self.check_page_permission('services')

    @property
    def has_access_staff_roles(self):
        return self.check_page_permission('staff_roles')

    @property
    def has_access_notification_settings(self):
        return self.check_page_permission('notification_settings')

    @property
    def has_access_role_permissions(self):
        return self.check_page_permission('role_permissions')

    @property
    def has_access_departments(self):
        return self.check_page_permission('departments')

    @property
    def has_any_settings_access(self):
        return (
            self.has_access_cms_settings or
            self.has_access_leads_settings or
            self.has_access_lead_statuses or
            self.has_access_clients_status or
            self.has_access_projects_status or
            self.has_access_campaigns_status or
            self.has_access_calendar_status or
            self.has_access_support_status or
            self.has_access_finance_status or
            self.has_access_services or
            self.has_access_staff_roles or
            self.has_access_notification_settings or
            self.has_access_role_permissions or
            self.has_access_departments or
            self.has_access_finance_settings
        )

    def check_action_permission(self, page_name, action='view'):
        if action == 'view':
            return self.check_page_permission(page_name)
        elif action in ['edit', 'create', 'update', 'add']:
            return self.check_edit_permission(page_name)
        elif action in ['delete', 'remove', 'destroy']:
            return self.check_delete_permission(page_name)
        return self.check_page_permission(page_name)

    def __getattr__(self, item):
        if item.startswith('has_access_'):
            page = item[len('has_access_'):]
            return self.check_page_permission(page)
        elif item.startswith('has_edit_'):
            page = item[len('has_edit_'):]
            return self.check_edit_permission(page)
        elif item.startswith('has_create_'):
            page = item[len('has_create_'):]
            return self.check_edit_permission(page)
        elif item.startswith('has_delete_'):
            page = item[len('has_delete_'):]
            return self.check_delete_permission(page)
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{item}'")


class SystemNotification(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='system_notifications')
    message = models.TextField()
    type = models.CharField(max_length=50, default='info')
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'system_notifications'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.type} - {self.user.username}"


class AuditLog(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='audit_logs')
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='audit_logs')
    action = models.CharField(max_length=100)
    module = models.CharField(max_length=100)
    object_type = models.CharField(max_length=100, blank=True, null=True)
    object_id = models.CharField(max_length=64, blank=True, null=True)
    object_repr = models.CharField(max_length=255, blank=True, null=True)
    details = models.TextField(blank=True, null=True)
    ip_address = models.CharField(max_length=50, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'audit_logs'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['organization', 'module', '-created_at']),
        ]

    def __str__(self):
        return f"[{self.module}] {self.action} - {self.object_repr or ''}"
