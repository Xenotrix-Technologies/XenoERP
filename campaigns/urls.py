from django.urls import path
from . import views

urlpatterns = [
    path('campaign/', views.campaign_view, name='campaign'),
    path('campaign/dashboard/', views.campaign_dashboard_view, name='campaign_dashboard'),
    path('campaign/add/', views.add_campaign, name='add_campaign'),
    path('campaign/<int:campaign_id>/edit/', views.edit_campaign, name='edit_campaign'),
    path('campaign/<int:campaign_id>/delete/', views.delete_campaign, name='delete_campaign'),
    path('campaign/<int:campaign_id>/toggle-active/', views.toggle_campaign_active, name='toggle_campaign_active'),

    # Meta Marketing API Integration & Client Reports
    path('campaign/meta/connect/', views.connect_meta_account, name='connect_meta_account'),
    path('campaign/meta/<int:account_id>/sync/', views.sync_meta_account, name='sync_meta_account'),
    path('campaign/client-report/<int:client_id>/', views.client_meta_report_view, name='client_meta_report'),

    # Social Posts Management
    path('campaign/posts/', views.posts_management_view, name='social_posts'),
    path('campaign/posts/create/', views.create_social_post, name='create_social_post'),
    path('campaign/posts/<int:post_id>/workflow/', views.update_social_post_workflow, name='update_social_post_workflow'),

    path('statuses/campaigns/', views.campaign_status_settings, name='campaign_status_settings'),
]
