from django.db import models
from core.models import Organization, UserProfile


class ContentItem(models.Model):
    STATUS_CHOICES = [
        ('Idea', 'Idea'),
        ('Briefing', 'Briefing'),
        ('Pending', 'Pending'),
        ('Content Writing', 'Content Writing'),
        ('Editing', 'Editing'),
        ('Internal Review', 'Internal Review'),
        ('Design / Production', 'Design / Production'),
        ('Final Review', 'Final Review'),
        ('Review', 'Review'),
        ('Client Approval', 'Client Approval'),
        ('Approved', 'Approved'),
        ('Scheduled', 'Scheduled'),
        ('Published', 'Published'),
        ('Delivered', 'Delivered'),
        ('Draft', 'Draft'),
        ('Revision Required', 'Revision Required'),
        ('Rejected', 'Rejected'),
        ('On Hold', 'On Hold'),
        ('Cancelled', 'Cancelled'),
    ]

    PRIORITY_CHOICES = [
        ('Low', 'Low'),
        ('Medium', 'Medium'),
        ('High', 'High'),
        ('Urgent', 'Urgent'),
    ]

    CATEGORY_CHOICES = [
        ('Social Media', 'Social Media'),
        ('Website', 'Website'),
        ('Blog', 'Blog'),
        ('SEO', 'SEO'),
        ('Advertising', 'Advertising'),
        ('Email Marketing', 'Email Marketing'),
        ('Video Production', 'Video Production'),
    ]

    TYPE_CHOICES = [
        ('Social Media Caption', 'Social Media Caption'),
        ('Poster Content', 'Poster Content'),
        ('Carousel Content', 'Carousel Content'),
        ('Reel Script', 'Reel Script'),
        ('Video Script', 'Video Script'),
        ('Blog Article', 'Blog Article'),
        ('Website Content', 'Website Content'),
        ('SEO Article', 'SEO Article'),
        ('Product Description', 'Product Description'),
        ('Email Marketing Content', 'Email Marketing Content'),
    ]

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='content_items')
    client = models.ForeignKey('leads.Lead', on_delete=models.CASCADE, related_name='content_items')
    project = models.ForeignKey('activities.Task', on_delete=models.SET_NULL, null=True, blank=True, related_name='content_items')
    campaign = models.ForeignKey('campaigns.Campaign', on_delete=models.SET_NULL, null=True, blank=True, related_name='content_items')
    social_post = models.ForeignKey('campaigns.SocialPost', on_delete=models.SET_NULL, null=True, blank=True, related_name='content_items')

    video_title = models.CharField(max_length=255)
    content_category = models.CharField(max_length=100, default='Social Media')
    content_type = models.CharField(max_length=100, default='Video Script')
    platform = models.CharField(max_length=100, blank=True, null=True)
    description = models.TextField(blank=True, null=True)
    original_brief = models.TextField(blank=True, null=True)
    content_text = models.TextField(blank=True, null=True)

    editor = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='edited_content')
    content_writer = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='written_content')
    designer = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='designed_content')
    reviewer = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_content')

    approved_by = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_content')
    approved_at = models.DateTimeField(null=True, blank=True)

    date_received = models.DateField(null=True, blank=True)
    start_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    completion_date = models.DateField(null=True, blank=True)

    status = models.CharField(max_length=50, choices=STATUS_CHOICES, default='Pending')
    priority = models.CharField(max_length=50, choices=PRIORITY_CHOICES, default='Medium')
    current_version = models.IntegerField(default=1)
    revision_count = models.IntegerField(default=0)
    notes = models.TextField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'content_items'
        ordering = ['-due_date', '-created_at']
        indexes = [
            models.Index(fields=['organization', 'client', 'status']),
        ]

    def __str__(self):
        return f"{self.video_title} ({self.client.name})"


class ContentVersion(models.Model):
    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name='versions')
    version_number = models.IntegerField()
    title = models.CharField(max_length=255)
    content_text = models.TextField(blank=True, null=True)
    status_at_version = models.CharField(max_length=50, default='Draft')
    is_approved_version = models.BooleanField(default=False)
    change_summary = models.TextField(blank=True, null=True)
    created_by = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'content_versions'
        ordering = ['-version_number']
        unique_together = ('content_item', 'version_number')

    def __str__(self):
        return f"{self.content_item.video_title} v{self.version_number}"


class ContentAttachment(models.Model):
    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name='attachments')
    file = models.FileField(upload_to='cms_attachments/')
    filename = models.CharField(max_length=255)
    file_type = models.CharField(max_length=50, default='reference')  # reference, creative, final
    uploaded_by = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'content_attachments'
        ordering = ['-uploaded_at']


class ContentComment(models.Model):
    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name='comments')
    author = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True)
    comment_type = models.CharField(max_length=50, default='comment')  # comment, review_feedback, revision_request, approval
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'content_comments'
        ordering = ['created_at']


class ContentActivityLog(models.Model):
    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name='activity_logs')
    actor = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True)
    action = models.CharField(max_length=100)
    from_status = models.CharField(max_length=50, blank=True, null=True)
    to_status = models.CharField(max_length=50, blank=True, null=True)
    details = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'content_activity_logs'
        ordering = ['-created_at']


class CMSSettings(models.Model):
    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name='cms_settings')
    require_internal_review = models.BooleanField(default=True)
    require_client_approval = models.BooleanField(default=True)
    max_revisions_allowed = models.IntegerField(default=5)
    default_reviewer = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='default_reviewer_orgs')
    notify_on_assignment = models.BooleanField(default=True)
    notify_on_deadline = models.BooleanField(default=True)
    notify_on_overdue = models.BooleanField(default=True)
    notify_on_review = models.BooleanField(default=True)
    notify_on_approval = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'cms_settings'


class ContentDropdownOption(models.Model):
    CATEGORY_CHOICES = [
        ('category', 'Content Category'),
        ('content_type', 'Content Type'),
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
