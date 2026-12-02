from django.db import models
from django.utils import timezone
from core.models import Organization, UserProfile, StatusStyleMixin


class CampaignStatus(models.Model, StatusStyleMixin):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='campaign_statuses')
    name = models.CharField(max_length=50)
    color = models.CharField(max_length=20, default='#64748b')
    position = models.IntegerField(default=0)

    class Meta:
        unique_together = ('organization', 'name')
        ordering = ['position', 'id']
        db_table = 'campaign_statuses'

    def __str__(self):
        return self.name


class MarketingAccount(models.Model):
    CONNECTION_STATUS_CHOICES = [
        ('Connected', 'Connected'),
        ('Expired', 'Expired'),
        ('Disconnected', 'Disconnected'),
        ('Error', 'Error'),
    ]

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='marketing_accounts')
    client = models.ForeignKey('leads.Lead', on_delete=models.CASCADE, related_name='marketing_accounts')
    account_name = models.CharField(max_length=255)
    meta_business_id = models.CharField(max_length=100, blank=True, null=True)
    ad_account_id = models.CharField(max_length=100)
    page_id = models.CharField(max_length=100, blank=True, null=True)
    page_name = models.CharField(max_length=255, blank=True, null=True)
    instagram_account_id = models.CharField(max_length=100, blank=True, null=True)
    instagram_username = models.CharField(max_length=255, blank=True, null=True)
    # Stored server-side only; never serialized to frontend responses
    access_token = models.TextField(blank=True, null=True)
    token_expires_at = models.DateTimeField(blank=True, null=True)
    connection_status = models.CharField(max_length=30, choices=CONNECTION_STATUS_CHOICES, default='Connected')
    permissions_json = models.TextField(default='[]')
    last_synced_at = models.DateTimeField(blank=True, null=True)
    last_error = models.TextField(blank=True, null=True)
    created_by = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_marketing_accounts')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'marketing_accounts'
        unique_together = ('organization', 'ad_account_id')
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.account_name} ({self.ad_account_id})"

    @property
    def is_token_expired(self):
        if not self.access_token:
            return True
        if self.token_expires_at and timezone.now() >= self.token_expires_at:
            return True
        return self.connection_status in ('Expired', 'Disconnected')


class Campaign(models.Model):
    STATUS_CHOICES = [
        ('Draft', 'Draft'),
        ('Planning', 'Planning'),
        ('Pending Approval', 'Pending Approval'),
        ('Scheduled', 'Scheduled'),
        ('Active', 'Active'),
        ('Paused', 'Paused'),
        ('Completed', 'Completed'),
        ('Cancelled', 'Cancelled'),
    ]

    OBJECTIVE_CHOICES = [
        ('Brand Awareness', 'Brand Awareness'),
        ('Traffic', 'Traffic'),
        ('Lead Generation', 'Lead Generation'),
        ('Sales', 'Sales'),
        ('Engagement', 'Engagement'),
        ('Website Conversions', 'Website Conversions'),
        ('App Promotion', 'App Promotion'),
    ]

    DATA_SOURCE_CHOICES = [
        ('manual', 'Manually Entered'),
        ('meta_api', 'Meta Marketing API'),
    ]

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='campaigns')
    client = models.ForeignKey('leads.Lead', on_delete=models.SET_NULL, null=True, blank=True, related_name='campaigns')
    project = models.ForeignKey('activities.Task', on_delete=models.SET_NULL, null=True, blank=True, related_name='campaigns')
    marketing_account = models.ForeignKey(MarketingAccount, on_delete=models.SET_NULL, null=True, blank=True, related_name='campaigns')
    meta_campaign_id = models.CharField(max_length=100, blank=True, null=True, db_index=True)

    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, null=True)
    objective = models.CharField(max_length=50, choices=OBJECTIVE_CHOICES, default='Lead Generation')
    status = models.CharField(max_length=50, choices=STATUS_CHOICES, default='Active')
    is_active = models.BooleanField(default=True)
    data_source = models.CharField(max_length=20, choices=DATA_SOURCE_CHOICES, default='manual')

    campaign_manager = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='managed_campaigns')
    assigned_team = models.ManyToManyField(UserProfile, blank=True, related_name='assigned_campaigns')

    # Performance Metrics
    results_count = models.IntegerField(default=0)
    results_type = models.CharField(max_length=100, default='Messaging conversations')
    cost_per_result = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    budget = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    budget_type = models.CharField(max_length=50, default='Lifetime')
    spend = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)

    # Separate Agency Service & Production Costs (never mixed with Ad Spend)
    management_fee = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    creative_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)

    # Meta GST Tax Tracking
    gst_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=18.00)
    gst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)

    impressions = models.IntegerField(default=0)
    reach = models.IntegerField(default=0)
    clicks = models.IntegerField(default=0)
    conversions = models.IntegerField(default=0)
    frequency = models.DecimalField(max_digits=6, decimal_places=2, default=0.00)
    ctr = models.DecimalField(max_digits=6, decimal_places=2, default=0.00)
    cpc = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    cpm = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)

    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)

    platform = models.CharField(max_length=100, default='Meta Ads')
    cost_center = models.CharField(max_length=255, blank=True, null=True)
    leads_generated = models.IntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'campaigns'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['organization', 'client', 'status']),
        ]

    def __str__(self):
        return self.name

    @property
    def effective_results(self):
        return self.results_count if self.results_count > 0 else self.leads_generated

    @property
    def calc_cost_per_result(self):
        if self.cost_per_result and float(self.cost_per_result) > 0:
            return float(self.cost_per_result)
        res = self.effective_results
        if res > 0 and self.spend:
            return round(float(self.spend) / float(res), 2)
        return 0.00

    @property
    def calc_cpc(self):
        if self.cpc and float(self.cpc) > 0:
            return float(self.cpc)
        if self.clicks > 0 and self.spend:
            return round(float(self.spend) / float(self.clicks), 2)
        return 0.00

    @property
    def calc_ctr(self):
        if self.ctr and float(self.ctr) > 0:
            return float(self.ctr)
        if self.impressions > 0 and self.clicks > 0:
            return round((float(self.clicks) / float(self.impressions)) * 100.0, 2)
        return 0.00

    @property
    def calc_gst_amount(self):
        if self.gst_amount and float(self.gst_amount) > 0:
            return float(self.gst_amount)
        if self.spend and float(self.spend) > 0:
            rate = float(self.gst_percentage or 18.00) / 100.0
            return round(float(self.spend) * rate, 2)
        return 0.00

    @property
    def total_spend_with_gst(self):
        return round(float(self.spend or 0.0) + self.calc_gst_amount, 2)

    @property
    def calc_cost_per_result_with_gst(self):
        res = self.effective_results
        if res > 0 and self.total_spend_with_gst:
            return round(float(self.total_spend_with_gst) / float(res), 2)
        return 0.00


class CampaignAdSet(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name='ad_sets')
    meta_adset_id = models.CharField(max_length=100, blank=True, null=True)
    name = models.CharField(max_length=255)
    status = models.CharField(max_length=50, default='Active')
    daily_budget = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    lifetime_budget = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    start_time = models.DateTimeField(null=True, blank=True)
    end_time = models.DateTimeField(null=True, blank=True)
    targeting_summary = models.TextField(blank=True, null=True)
    placement_summary = models.TextField(blank=True, null=True)
    spend = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    impressions = models.IntegerField(default=0)
    reach = models.IntegerField(default=0)
    clicks = models.IntegerField(default=0)
    conversions = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'campaign_ad_sets'
        ordering = ['-spend', 'name']

    def __str__(self):
        return f"{self.campaign.name} - {self.name}"


class CampaignAd(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name='ads')
    ad_set = models.ForeignKey(CampaignAdSet, on_delete=models.SET_NULL, null=True, blank=True, related_name='ads')
    meta_ad_id = models.CharField(max_length=100, blank=True, null=True)
    name = models.CharField(max_length=255)
    delivery_status = models.CharField(max_length=50, default='Active')
    creative_summary = models.TextField(blank=True, null=True)
    impressions = models.IntegerField(default=0)
    reach = models.IntegerField(default=0)
    clicks = models.IntegerField(default=0)
    spend = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    conversions = models.IntegerField(default=0)
    results = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'campaign_ads'
        ordering = ['-spend', 'name']

    def __str__(self):
        return f"{self.campaign.name} - {self.name}"


class CampaignDailyInsight(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name='daily_insights')
    date = models.DateField()
    spend = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    impressions = models.IntegerField(default=0)
    reach = models.IntegerField(default=0)
    clicks = models.IntegerField(default=0)
    leads = models.IntegerField(default=0)
    conversions = models.IntegerField(default=0)
    attribution_setting = models.CharField(max_length=100, default='7d_click_1d_view')
    data_source = models.CharField(max_length=20, default='meta_api')

    class Meta:
        db_table = 'campaign_daily_insights'
        unique_together = ('campaign', 'date', 'attribution_setting')
        ordering = ['-date']

    def __str__(self):
        return f"{self.campaign.name} ({self.date})"


class CampaignSyncLog(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='campaign_sync_logs')
    marketing_account = models.ForeignKey(MarketingAccount, on_delete=models.CASCADE, related_name='sync_logs')
    initiated_by = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True)
    status = models.CharField(max_length=30, default='Success')  # Success, Failed, Partial
    campaigns_synced = models.IntegerField(default=0)
    adsets_synced = models.IntegerField(default=0)
    ads_synced = models.IntegerField(default=0)
    message = models.TextField(blank=True, null=True)
    synced_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'campaign_sync_logs'
        ordering = ['-synced_at']


class SocialPost(models.Model):
    WORKFLOW_STAGES = [
        ('Idea', 'Idea'),
        ('Content Creation', 'Content Creation'),
        ('Design', 'Design'),
        ('Internal Review', 'Internal Review'),
        ('Client Approval', 'Client Approval'),
        ('Scheduled', 'Scheduled'),
        ('Published', 'Published'),
        ('Revision Required', 'Revision Required'),
        ('Rejected', 'Rejected'),
        ('Cancelled', 'Cancelled'),
    ]

    APPROVAL_CHOICES = [
        ('Pending', 'Pending'),
        ('Internal Approved', 'Internal Approved'),
        ('Client Approved', 'Client Approved'),
        ('Revision Required', 'Revision Required'),
        ('Rejected', 'Rejected'),
    ]

    PUBLISHING_CHOICES = [
        ('Draft', 'Draft'),
        ('Scheduled', 'Scheduled'),
        ('Published', 'Published'),
        ('Failed', 'Failed'),
        ('Cancelled', 'Cancelled'),
    ]

    PLATFORM_CHOICES = [
        ('Facebook', 'Facebook'),
        ('Instagram', 'Instagram'),
        ('LinkedIn', 'LinkedIn'),
        ('Other', 'Other'),
    ]

    CONTENT_TYPE_CHOICES = [
        ('Static Poster', 'Static Poster'),
        ('Carousel', 'Carousel'),
        ('Reel', 'Reel'),
        ('Video', 'Video'),
        ('Story', 'Story'),
        ('Promotional Post', 'Promotional Post'),
        ('Educational Post', 'Educational Post'),
        ('Festival Post', 'Festival Post'),
    ]

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='social_posts')
    client = models.ForeignKey('leads.Lead', on_delete=models.CASCADE, related_name='social_posts')
    project = models.ForeignKey('activities.Task', on_delete=models.SET_NULL, null=True, blank=True, related_name='social_posts')
    campaign = models.ForeignKey(Campaign, on_delete=models.SET_NULL, null=True, blank=True, related_name='social_posts')

    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, null=True)
    caption = models.TextField(blank=True, null=True)
    hashtags = models.TextField(blank=True, null=True)
    platform = models.CharField(max_length=50, choices=PLATFORM_CHOICES, default='Instagram')
    content_type = models.CharField(max_length=50, choices=CONTENT_TYPE_CHOICES, default='Static Poster')
    creative_attachment = models.FileField(upload_to='social_creatives/', blank=True, null=True)

    scheduled_date = models.DateField(null=True, blank=True)
    scheduled_time = models.TimeField(null=True, blank=True)

    designer = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='designed_posts')
    content_writer = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='written_posts')
    reviewer = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_posts')

    workflow_stage = models.CharField(max_length=50, choices=WORKFLOW_STAGES, default='Idea')
    approval_status = models.CharField(max_length=50, choices=APPROVAL_CHOICES, default='Pending')
    publishing_status = models.CharField(max_length=50, choices=PUBLISHING_CHOICES, default='Draft')

    published_url = models.URLField(max_length=1000, blank=True, null=True)
    published_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_posts')
    approved_at = models.DateTimeField(null=True, blank=True)
    likes_count = models.IntegerField(default=0)
    comments_count = models.IntegerField(default=0)
    shares_count = models.IntegerField(default=0)
    reach_count = models.IntegerField(default=0)
    notes = models.TextField(blank=True, null=True)

    created_by = models.ForeignKey(UserProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_posts')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'social_posts'
        ordering = ['-scheduled_date', '-created_at']
        indexes = [
            models.Index(fields=['organization', 'client', 'workflow_stage']),
        ]

    def __str__(self):
        return f"{self.title} ({self.platform})"
