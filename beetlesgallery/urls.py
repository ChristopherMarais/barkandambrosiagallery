import re

from django.contrib import admin
from django.urls import path, re_path, include
from django.conf import settings
from django.conf.urls.static import static
from django.http import Http404, HttpResponseForbidden
from django.utils.cache import patch_vary_headers
from django.views.generic import RedirectView, TemplateView
from django.views.static import serve

from beetlesgallery.cache_policy import (
    is_gated_media,
    is_private_no_store_media,
    media_cache_control,
    normalize_media_path,
)
from beetlesgallery.beetles_app import views as beetles_views
from beetlesgallery.beetles_app import chunked_upload
from beetlesgallery.beetles_app import game_views
from beetlesgallery.beetles_app import fact_game_views
from beetlesgallery.beetles_app import morph_alignment_upload
from beetlesgallery.beetles_app import morph_game_views
from beetlesgallery.beetles_app import orient_game_views
from beetlesgallery.beetles_app import game_tuning_views
from beetlesgallery.beetles_app import site_notice
from beetlesgallery.beetles_app import bulk_validate
from beetlesgallery.beetles_app import review_coverage
from beetlesgallery.beetles_app import roi_reports
from beetlesgallery.beetles_app import interaction_views
from beetlesgallery.beetles_app import interaction_proposals_views
from beetlesgallery.beetles_app import interaction_upload_views
from beetlesgallery.beetles_app import interaction_downloads
from beetlesgallery.beetles_app import access_views
from beetlesgallery.beetles_app import access_tab_views
from beetlesgallery.beetles_app import scoped_access_views
from beetlesgallery.beetles_app import auth_sessions
from beetlesgallery.beetles_app import privacy_views
from beetlesgallery.beetles_app import (
    knowledge_edit_views,
    knowledge_key_rules_views,
    knowledge_key_views,
    knowledge_load_views,
    knowledge_sheet_views,
    knowledge_views,
)
from beetlesgallery.beetles_app.views import LoginViewWithRedirectMessage, PostOnlyLogoutView
from beetlesgallery.beetles_app import species_draft_views
from beetlesgallery.lab.labels import samples_scanned

urlpatterns = [
    path("samples/", include("beetlesgallery.lab.urls")),   # the lab's samples (docs/samples.md)
    re_path(r"^[vV]/(?P<number>[0-9]{1,10})/?$", samples_scanned, name="samples_scanned"),   # printed on labels: it has to stay
    path("admin/tools/valid-species/", beetles_views.admin_valid_species, name="admin_valid_species"),
    path("admin/tools/described-names/", beetles_views.admin_described_names, name="admin_described_names"),
    path('admin/', admin.site.urls),
    
    # --- Auth ---
    path("accounts/", RedirectView.as_view(pattern_name="my_account", permanent=False), name="accounts_root"),
    path("accounts/login/", LoginViewWithRedirectMessage.as_view(template_name="accounts/signin.html"), name="login"),
    path("accounts/logout/", PostOnlyLogoutView.as_view(), name="logout"),
    # Sign up (#535). Signed in, the same page asks for more access; the old request-access links still work.
    path("accounts/signup/", access_views.request_access, name="signup"),
    path("accounts/signup/sent/", access_views.request_access_sent, name="request_access_sent"),
    path("accounts/request-access/", access_views.request_access, name="request_access"),
    path("accounts/request-access/sent/", access_views.request_access_sent),
    path("accounts/create-account/", beetles_views.create_account, name="create_account"),
    path("accounts/set-password/<uidb64>/<token>/", access_views.SetPasswordView.as_view(), name="password_set"),
    path("accounts/verify-email/<uidb64>/<token>/", access_views.verify_email, name="verify_email"),
    path("accounts/password-reset/", access_views.ResetRequestView.as_view(), name="password_reset"),
    path("accounts/password-reset/sent/", access_views.password_reset_done, name="password_reset_done"),
    path("accounts/me/", beetles_views.my_account, name="my_account"),
    path("accounts/me/users/", beetles_views.my_account_users, name="my_account_users"),
    path("accounts/sign-out-devices/", auth_sessions.sign_out_other_devices, name="sign_out_devices"),

    # --- Pages ---
    # 1. Root URL -> Landing View (Sidebar "image_browser" links here)
    path('privacy/', privacy_views.privacy, name='privacy'),
    path('team/', TemplateView.as_view(template_name='team.html'), name='team'),
    path('', beetles_views.landing, name='image_browser'),
    
    # 2. /beetles/ -> Gallery View (Sidebar "Beetles" links here)
    path('beetles/', beetles_views.gallery, name='beetles_image_browser'),
    path('beetles/filters/', beetles_views.gallery_filters, name='gallery_filters'),
    path('beetles/data/', beetles_views.images_data, name='images_data'),
    path('beetles/coverage/', review_coverage.coverage, name='images_coverage'),

    # 3. /taxonomy/ -> Taxonomy Browser (Sidebar "Taxonomy Browser" links here)
    path('taxonomy/', beetles_views.taxonomy_browser, name='taxonomy_browser'),
    path('taxonomy/edit/', beetles_views.taxonomy_edit, name='taxonomy_edit'),
    path('taxonomy/overview/', beetles_views.taxonomy_overview, name='taxonomy_overview'),
    path('taxonomy/tree-data/', beetles_views.taxonomy_tree_data, name='taxonomy_tree_data'),
    path('taxonomy/described-names/', beetles_views.described_names_for_species, name='described_names_for_species'),
    path('taxonomy/species-images/', beetles_views.species_images, name='species_images'),
    path('taxonomy/search/', beetles_views.taxonomy_search, name='taxonomy_search'),
    path('taxonomy/search-all/', knowledge_views.taxonomy_search_all, name='taxonomy_search_all'),
    path('taxonomy/lock/', knowledge_edit_views.taxon_edit_lock, name='taxon_edit_lock'),
    path('taxonomy/unlock/', knowledge_edit_views.taxon_edit_unlock, name='taxon_edit_unlock'),
    # Species, genus, tribe and subfamily pages: images, names and what the literature says (knowledge_views.py)
    path('taxonomy/species/<str:species_id>/', knowledge_views.species_page, name='species_page'),
    path('taxonomy/species/<str:species_id>/publications/', knowledge_views.species_publications, name='species_publications'),
    path('taxonomy/species/<str:species_id>/facts.csv', knowledge_views.species_csv, name='species_csv'),
    path('taxonomy/find/', knowledge_views.taxon_find, name='taxon_find'),
    path('taxonomy/morphology-glossary/', knowledge_views.morphology_glossary, name='morphology_glossary'),
    path('taxonomy/edits/', knowledge_edit_views.changes, name='fact_changes'),
    path('taxonomy/edits/add/', knowledge_edit_views.fact_add, name='fact_add'),
    path('taxonomy/edits/decide/', knowledge_edit_views.decide, name='fact_decide'),
    path('taxonomy/edits/changes.csv', knowledge_edit_views.changes_csv, name='changes_csv'),
    path('taxonomy/data/', beetles_views.taxonomy_data, name='taxonomy_data'),
    path('taxonomy/data/morphology-alignments/upload/', morph_alignment_upload.upload_view, name='taxonomy_morph_alignments_upload'),
    path('taxonomy/data/morphology-alignments/template.csv', morph_alignment_upload.template_csv, name='taxonomy_morph_alignments_template'),
    path('taxonomy/load/', knowledge_load_views.load_page, name='knowledge_load'),
    path('taxonomy/load/example.csv', knowledge_load_views.example_csv, name='knowledge_load_example_csv'),
    path('taxonomy/load/<uuid:job_id>/start/', knowledge_load_views.load_start, name='knowledge_load_start'),
    path('taxonomy/load/<uuid:job_id>/discard/', knowledge_load_views.load_discard, name='knowledge_load_discard'),
    path('taxonomy/load/<uuid:job_id>/status/', knowledge_load_views.load_status, name='knowledge_load_status'),
    path('taxonomy/facts/votes.csv', knowledge_views.votes_csv, name='votes_csv'),
    path('taxonomy/facts/comments/<int:comment_id>/hide/', knowledge_views.comment_hide, name='comment_hide'),
    path('taxonomy/facts/<path:fact_id>/vote/', knowledge_views.fact_vote, name='fact_vote'),
    path('taxonomy/facts/<path:fact_id>/edit/', knowledge_edit_views.fact_edit, name='fact_edit'),
    path('taxonomy/fact/<path:fact_id>/validate/', knowledge_edit_views.fact_validate, name='fact_validate'),
    path('taxonomy/facts/<path:fact_id>/comment/', knowledge_views.fact_comment, name='fact_comment'),
    path('taxonomy/facts/<path:fact_id>/', knowledge_views.fact_card, name='fact_card'),   # path: some ids have a slash
    re_path(r'^taxonomy/(?P<rank>genus|subtribe|tribe|subfamily)/(?P<name>[^/]+)/$', knowledge_views.group_page, name='group_page'),
    re_path(r'^taxonomy/(?P<rank>genus|subtribe|tribe|subfamily)/(?P<name>[^/]+)/publications/$', knowledge_views.group_publications, name='group_publications'),
    re_path(r'^taxonomy/(?P<rank>genus|subtribe|tribe|subfamily)/(?P<name>[^/]+)/shared/$', knowledge_views.group_shared, name='group_shared'),
    re_path(r'^taxonomy/(?P<rank>genus|subtribe|tribe|subfamily)/(?P<name>[^/]+)/facts\.csv$', knowledge_views.group_csv, name='group_csv'),
    re_path(r'^taxonomy/(?P<rank>genus|subtribe|tribe|subfamily)/(?P<name>[^/]+)/open/$', knowledge_views.group_open, name='group_open'),
    # Inline species & synonym draft editor (species_draft_views.py)
    path('taxonomy/species-draft/status/', species_draft_views.species_draft_status, name='species_draft_status'),
    path('taxonomy/species-draft/stage/', species_draft_views.species_draft_stage, name='species_draft_stage'),
    path('taxonomy/species-draft/unstage/<int:change_id>/', species_draft_views.species_draft_unstage, name='species_draft_unstage'),
    path('taxonomy/species-draft/discard/', species_draft_views.species_draft_discard, name='species_draft_discard'),
    path('taxonomy/species-draft/publish/', species_draft_views.species_draft_publish, name='species_draft_publish'),

    # 4. /interactions/ -> Ecological Interactions (Pathogen & Parasite Database Preview)
    path('interactions/', beetles_views.interactions_preview, name='interactions_preview'),
    path('interactions/data/records.json', interaction_views.interactions_records, name='interactions_records'),
    path('interactions/data/hosts.json', interaction_views.interactions_hosts, name='interactions_hosts'),
    path('interactions/data/references.json', interaction_views.interactions_references, name='interactions_references'),
    path('interactions/review/', interaction_views.interaction_review, name='interaction_review'),
    path('interactions/proposals/', interaction_proposals_views.upload_interaction_proposals, name='upload_interaction_proposals'),
    path('interactions/upload/initial-file.csv', interaction_upload_views.interactions_initial_file, name='interactions_initial_file'),
    path('interactions/upload/', interaction_upload_views.upload_interactions, name='upload_interactions'),
    path('interactions/download/<slug:name>.<str:ext>', interaction_downloads.interactions_download, name='interactions_download'),
    path('interactions/export.csv', interaction_upload_views.interactions_export, name='interactions_export'),

    path('beetles/<uuid:beetle_id>/', beetles_views.beetle_detail, name='beetle_detail'),
    path('beetles/<uuid:beetle_id>/report/', roi_reports.report_roi, name='report_roi'),
    path('images/<uuid:asset_id>/preview/', beetles_views.image_preview_serve, name='image_preview'),
    path('images/<uuid:asset_id>/card/', beetles_views.image_card_preview_serve, name='image_card_preview'),

    # --- Tools ---
    path('upload/', beetles_views.upload_file, name='upload'),
    path('upload/chunk/', chunked_upload.upload_chunk, name='upload_chunk'),
    path('upload/chunk/status/', chunked_upload.upload_chunk_status, name='upload_chunk_status'),
    path("my-uploads/", beetles_views.data_management, name="data_management"),
    path('my-uploads/facts/', knowledge_sheet_views.bulk, name='facts_bulk'),
    path('my-uploads/facts/sheet.csv', knowledge_sheet_views.sheet_csv, name='facts_sheet'),
    path('my-uploads/facts/<int:upload_id>/', knowledge_sheet_views.upload_page, name='facts_upload'),
    path("events/", beetles_views.stream_updates, name="stream_updates"),
    path("downloads/start/", beetles_views.start_batch_download, name="start_batch_download"),
    path("updates/", beetles_views.update_upload, name="update_upload"),
    path("reference/download/", beetles_views.download_taxonomy_ref, name="download_taxonomy_ref"),
    path("reference/download-described-names/", beetles_views.download_described_names_ref, name="download_described_names_ref"),
    path("reference/archive/<str:ref_type>/<str:filename>/", beetles_views.download_taxonomy_archive, name="download_taxonomy_archive"),
    path('tools/classify/', beetles_views.tool_classify, name='tool_classify'),
    path('tools/classify/warm/', beetles_views.tool_classify_warm, name='tool_classify_warm'),
    path('tools/key/', knowledge_key_views.key_page, name='ai_key'),
    path('tools/key/step/', knowledge_key_views.key_step, name='ai_key_step'),
    path('tools/key/tree/', knowledge_key_views.key_tree, name='ai_key_tree'),
    path('tools/annotate/', beetles_views.tool_annotate, name='tool_annotate'),
    path('tools/annotate/featured-species-photo/', beetles_views.toggle_species_featured_photo, name='toggle_species_featured_photo'),
    path('tools/predictions/', beetles_views.upload_predictions, name='upload_predictions'),
    path('tools/predictions/key-rules/', knowledge_key_rules_views.key_logic_rules_page, name='ai_key_rules'),
    path('tools/predictions/key-rules/save/', knowledge_key_rules_views.key_logic_rule_save, name='ai_key_rule_save'),
    path('tools/predictions/key-rules/<int:rule_id>/toggle/', knowledge_key_rules_views.key_logic_rule_toggle, name='ai_key_rule_toggle'),
    path('tools/predictions/key-rules/<int:rule_id>/delete/', knowledge_key_rules_views.key_logic_rule_delete, name='ai_key_rule_delete'),
    path('tools/predictions/key-rules/restore-defaults/', knowledge_key_rules_views.key_logic_rules_restore_defaults, name='ai_key_rules_restore_defaults'),
    path('tools/predictions/key-rules/audit/', knowledge_key_rules_views.key_logic_rules_audit, name='ai_key_rules_audit'),
    path('tools/predictions/<uuid:job_id>/', beetles_views.upload_predictions_status, name='upload_predictions_status'),
    path('tools/bulk-validate/', bulk_validate.bulk_validate, name='bulk_validate'),
    path('tools/bulk-validate/filters/', bulk_validate.bulk_validate_filters, name='bulk_validate_filters'),
    path('tools/bulk-validate/<uuid:image_id>/details/', bulk_validate.bulk_validate_image_detail, name='bulk_validate_image_detail'),
    path('tools/bulk-validate/roi/<uuid:roi_id>/orientation/', bulk_validate.bulk_validate_roi_orientation, name='bulk_validate_roi_orientation'),
    path('tools/access-requests/', access_views.access_requests, name='access_requests'),
    path('tools/access/', access_tab_views.access_tab, name='access_switches'),
    path('tools/access/who-has-what.csv', access_tab_views.access_csv, name='access_csv'),
    path('tools/access/assignments/images/assign/', scoped_access_views.scoped_assign_images, name='scoped_assign_images'),
    path('tools/access/assignments/images/revoke/', scoped_access_views.scoped_revoke_images, name='scoped_revoke_images'),
    path('tools/access/assignments/taxa/assign/', scoped_access_views.scoped_assign_taxon, name='scoped_assign_taxon'),
    path('tools/access/assignments/taxa/<int:assignment_id>/revoke/', scoped_access_views.scoped_revoke_taxon, name='scoped_revoke_taxon'),
    path('tools/access/assignments/taxa/search/', scoped_access_views.scoped_taxon_search, name='scoped_taxon_search'),
    path('tools/access/assignments/users/<int:user_id>/images/', scoped_access_views.scoped_user_images, name='scoped_user_images'),
    path('tools/site-notice/', site_notice.edit, name='site_notice'),

    # --- Beetle ID game ---
    path('game/', game_views.game_home, name='game_home'),
    path('game/play/<str:mode>/', game_views.game_play, name='game_play'),
    path('game/api/start/', game_views.game_start, name='game_start'),
    path('game/api/exit/', game_views.game_exit, name='game_exit'),
    path('game/me/', game_views.game_report, name='game_report'),
    path('game/how-it-works/', game_views.game_how, name='game_how'),
    # Orientation, the beginner-friendly view-angle game (orient_game_views.py)
    path('game/orientation/', orient_game_views.page, name='orient_game'),
    path('game/orientation/next/', orient_game_views.next_question, name='orient_game_next'),
    path('game/orientation/answer/', orient_game_views.answer, name='orient_game_answer'),
    path('game/orientation/report-image/', orient_game_views.report_image, name='orient_game_report_image'),
    path('game/orientation/crop/<int:row_id>/<str:size>/', orient_game_views.crop, name='orient_game_crop'),
    path('game/api/orient-proposals/', orient_game_views.api_orient_proposals, name='game_orient_proposals'),
    path('game/api/orient-proposals/<uuid:roi_id>/review/', orient_game_views.api_review_orient_proposal, name='game_review_orient_proposal'),
    path('game/api/orient-applied/<uuid:roi_id>/revert/', orient_game_views.api_revert_orient_applied, name='game_revert_orient_applied'),
    # Fact Check, the reading game on the facts from publications (fact_game_views.py)
    path('game/source/', fact_game_views.page, name='fact_game'),
    path('game/source/next/', fact_game_views.next_question, name='fact_game_next'),
    path('game/source/answer/', fact_game_views.answer, name='fact_game_answer'),
    path('game/source/flag/', fact_game_views.flag, name='fact_game_flag'),
    # Morphology, the visual anatomy & trait game (morph_game_views.py)
    path('game/morphology/', morph_game_views.page, name='morph_game'),
    path('game/morphology/locate/', morph_game_views.locate_page, name='morph_locate_game'),
    path('game/morphology/pair/', morph_game_views.pair_page, name='morph_pair_game'),
    path('game/morphology/next/', morph_game_views.next_question, name='morph_game_next'),
    path('game/morphology/answer/', morph_game_views.answer, name='morph_game_answer'),
    path('game/morphology/flag/', morph_game_views.flag, name='morph_game_flag'),
    path('game/morphology/report-image/', morph_game_views.report_image, name='morph_game_report_image'),
    path('game/morphology/crop/<int:row_id>/<int:slot>/<str:size>/', morph_game_views.crop, name='morph_game_crop'),
    path('game/morphology/export.csv', morph_game_views.export_csv, name='morph_game_export_csv'),
    path('game/morphology/export.json', morph_game_views.export_json, name='morph_game_export_json'),
    path('game/unlocks/', game_views.game_unlocks, name='game_unlocks'),
    path('game/api/prefs/', game_views.game_prefs, name='game_prefs'),
    path('game/api/warm/', game_views.game_warm_others, name='game_warm'),
    path('game/checked/', game_views.game_checked_page, name='game_checked'),
    path('game/history/', game_views.game_history, name='game_history'),
    path('game/history/review/<str:mode>/<int:anchor_id>/', game_views.game_sitting_review, name='game_sitting_review'),
    path('game/api/report-item/', game_views.game_report_item, name='game_report_item'),
    path('game/staff/unlocks/', game_views.game_staff_unlocks, name='game_staff_unlocks'),
    path('game/leaderboard/', game_views.game_leaderboard, name='game_leaderboard'),
    path('game/players/<int:user_id>/profile/', game_views.game_profile, name='game_profile'),
    path('game/expertise/', game_views.game_expertise, name='game_expertise'),
    path('game/players/<int:user_id>/expertise/', game_views.game_expertise, name='game_player_expertise'),
    path('game/rounds/<uuid:round_id>/', game_views.game_round_review, name='game_round_review'),
    path('game/api/report/', game_views.game_report_roi, name='game_report_roi'),
    path('game/api/reports/<uuid:roi_id>/resolve/', game_views.game_resolve_reports, name='game_resolve_reports'),
    path('game/players/<int:user_id>/', game_views.game_player_report, name='game_player_report'),
    path('game/api/proposals/', game_views.game_proposals, name='game_proposals'),
    path('game/api/proposals/<uuid:roi_id>/review/', game_views.game_proposal_review, name='game_proposal_review'),
    path('game/api/applied/<uuid:roi_id>/revert/', game_views.game_applied_revert, name='game_applied_revert'),
    path('game/api/round/<uuid:round_id>/answer/', game_views.game_answer, name='game_answer'),
    path('game/api/round/<uuid:round_id>/review/<int:index>/', game_views.game_past_review, name='game_past_review'),
    path('game/api/round/<uuid:round_id>/upcoming/', game_views.game_upcoming, name='game_upcoming'),
    path('game/api/round/<uuid:round_id>/item/<int:index>/', game_views.game_item, name='game_item'),
    path('game/api/round/<uuid:round_id>/prepare/', game_views.game_prepare, name='game_prepare'),
    path('game/api/round/<uuid:round_id>/crop/<int:index>/<int:image>/<str:size>/', game_views.game_crop, name='game_crop'),
    path('game/api/taxa/', game_views.game_taxa, name='game_taxa'),
    path('game/settings/', game_views.game_settings, name='game_settings'),
    path('game/review/', game_views.game_review, name='game_review'),   # old address: redirects to the settings
    path('game/scoring/', game_tuning_views.scoring, name='game_scoring'),
    path('game/scoring/rescore/', game_tuning_views.rescore, name='game_scoring_rescore'),
    path('game/review/<str:kind>.csv', game_views.game_export, name='game_export'),

    # --- API ---
    path('api/v1/', include('beetlesgallery.beetles_app.api.urls')),
]

# Files in the media folder that are never served: database dumps, logs and hidden files.
# (The backup used to write its database dump into the media folder, where this view would have served it.)
PRIVATE_MEDIA = re.compile(r"(^|/)\.|\.(sql|sql\.gz|dump|log)$", re.I)


def _can_access_private_media(user, normalized: str) -> bool:
    """Gate user-owned downloads, error logs, and raw upload/staging directories under /media/."""
    if not (user and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False)):
        return False

    rel_lower = normalized.lower()

    # Raw temporary staging areas are never served over HTTP.
    if (
        rel_lower in ("tmp_uploads", "prediction_uploads", "downloads/tmp")
        or rel_lower.startswith(("tmp_uploads/", "prediction_uploads/", "downloads/tmp/"))
    ):
        return False

    if getattr(user, "is_superuser", False):
        return True

    from django.db.models import Q
    from beetlesgallery.beetles_app.models import DownloadJob, UpdateBatch, UploadBatch

    if rel_lower.startswith("downloads/results/"):
        return (
            DownloadJob.objects.filter(requested_by=user)
            .filter(Q(csv_file=normalized) | Q(zip_file=normalized))
            .exists()
        )

    if rel_lower.startswith("upload_error_logs/") or rel_lower.startswith("uploads/"):
        return UploadBatch.objects.filter(uploaded_by=user, error_report_file=normalized).exists()

    if rel_lower.startswith("updates/"):
        return UpdateBatch.objects.filter(uploaded_by=user, report_file=normalized).exists()

    return False


def media_serve_with_cache(request, path, document_root=None, show_indexes=False):
    normalized = normalize_media_path(path)
    if PRIVATE_MEDIA.search(path) or PRIVATE_MEDIA.search(normalized):
        raise Http404
    gated = is_gated_media(normalized)
    private_no_store = is_private_no_store_media(normalized)
    if gated:
        from beetlesgallery.beetles_app.image_previews import can_access_originals

        if not can_access_originals(getattr(request, "user", None)):
            response = HttpResponseForbidden("Full-resolution images require download access.")
            response["Cache-Control"] = "no-store"
            response["Vary"] = "Cookie"
            return response
    elif private_no_store:
        if not _can_access_private_media(getattr(request, "user", None), normalized):
            response = HttpResponseForbidden("You do not have access to this file.")
            response["Cache-Control"] = "no-store"
            response["Vary"] = "Cookie"
            return response
    if document_root is None:
        document_root = settings.MEDIA_ROOT
    response = serve(request, path, document_root, show_indexes)
    # Public derivatives cache for a year on browser & Cloudflare; gated originals stay private + Vary: Cookie;
    # private downloads/logs stay private, no-store + Vary: Cookie.
    response["Cache-Control"] = media_cache_control(normalized)
    if gated or private_no_store:
        patch_vary_headers(response, ("Cookie",))
    return response

# Serve Media Files (User Uploads) manually since we don't have Nginx
urlpatterns += [
    re_path(r'^media/(?P<path>.*)$', media_serve_with_cache),
]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)