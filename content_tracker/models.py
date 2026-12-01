from django.db import models
from core.models import Organization, UserProfile


class ContentItem(models.Model):
    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('Editing', 'Editing'),
        ('Review', 'Review'),
        ('Approved', 'Approved'),
        ('Published', 'Published'),
        ('Rejected', 'Rejected'),
        ('Scheduled', 'Scheduled'),
    ]

    PRIORITY_CHOICES = [
        ('Low', 'Low'),
        ('Medium', 'Medium'),
        ('High', 'High'),
        ('Urgent', 'Urgent'),
    ]

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='content_items')
    client = models.ForeignKey('leads.Lead', on_delete=models.CASCADE, related_name='content_items')
    project = models.ForeignKey('activities.Task', on_delete=models.SET_NULL, null=True, blank=True, related_name='content_items')
    video_title = models.CharField(max_length=255)
    editor = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='edited_content')
    approved_by = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_content')
    approved_at = models.DateTimeField(null=True, blank=True)
    date_received = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=50, choices=STATUS_CHOICES, default='Pending')
    priority = models.CharField(max_length=50, choices=PRIORITY_CHOICES, default='Medium')
    notes = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.status == 'Published':
            from campaigns.models import Campaign
            Campaign.objects.get_or_create(
                organization=self.organization,
                name=self.video_title,
                defaults={'status': 'Active'}
            )

    class Meta:
        db_table = 'content_items'
        ordering = ['-due_date', '-created_at']

    def __str__(self):
        return f"{self.video_title} ({self.client.name})"


class ContentDropdownOption(models.Model):
    CATEGORY_CHOICES = [
        ('status', 'Status'),
        ('priority', 'Priority'),
    ]
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='content_dropdown_options')
    category = models.CharField(max_length=50, choices=CATEGORY_CHOICES)
    value = models.CharField(max_length=100)
    display_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = 'content_dropdown_options'
        ordering = ['category', 'display_order', 'value']

    def __str__(self):
        return f"{self.get_category_display()}: {self.value}"
