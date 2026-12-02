from django.db import models
from core.models import Organization


def infer_billing_type_for_service_name(name):
    n = (name or '').strip().lower()
    one_time_keywords = (
        'website', 'web dev', 'web design', 'app dev', 'mobile app',
        'ecommerce', 'e-commerce', 'landing page', 'branding', 'logo',
        'ui/ux', 'ui ux', 'migration', 'setup', 'audit', 'one-time', 'one time',
        'development', 'redesign'
    )
    if any(k in n for k in one_time_keywords):
        return 'one_time'
    return 'monthly'


class Service(models.Model):
    BILLING_TYPE_CHOICES = [
        ('monthly', 'Monthly Retainer'),
        ('one_time', 'One-Time Payment'),
        ('milestone', 'Milestone-Based'),
        ('yearly', 'Yearly / Annual'),
    ]

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='services')
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, null=True)
    price = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    billing_type = models.CharField(max_length=20, choices=BILLING_TYPE_CHOICES, default='monthly')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def effective_billing_type(self):
        # If explicitly set to non-default or service name clearly indicates one-time project
        if self.billing_type and self.billing_type != 'monthly':
            return self.billing_type
        return infer_billing_type_for_service_name(self.name)

    class Meta:
        db_table = 'services'
        ordering = ['name']

    def __str__(self):
        return self.name
