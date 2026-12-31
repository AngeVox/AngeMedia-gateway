"""WEB-REBUILD-1 frontend source contracts."""
from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SAAS_BILLING_SURFACE = re.compile(
    r"(?:features|pages|routes)/billing\b|(?:nav|route|page)\.billing\b|"
    r"\b(?:navigate|registerRoute|route)\s*\(\s*['\"]/?billing\b",
    re.IGNORECASE,
)
STUDIO_ROOT = ROOT / "app" / "www" / "assets" / "studio"
LAYOUT_JS = STUDIO_ROOT / "layout.js"
APP_JS = STUDIO_ROOT / "app.js"
I18N_JS = STUDIO_ROOT / "i18n.js"
THEME_CSS = STUDIO_ROOT / "styles" / "theme.css"
PAGES_CSS = STUDIO_ROOT / "styles" / "pages.css"
COMPONENTS_CSS = STUDIO_ROOT / "styles" / "components.css"
ASSETS_PAGE_JS = STUDIO_ROOT / "features" / "assets" / "page.js"
Dashboard_PAGE_JS = STUDIO_ROOT / "features" / "dashboard" / "page.js"
JOBS_PAGE_JS = STUDIO_ROOT / "features" / "jobs" / "page.js"
JOB_DISPLAY_JS = STUDIO_ROOT / "lib" / "job-display.js"
PROVIDERS_DIR = STUDIO_ROOT / "features" / "providers"
KEYS_PAGE_JS = STUDIO_ROOT / "features" / "gateway-keys" / "page.js"
GENERATE_VIDEO_PAGE_JS = STUDIO_ROOT / "features" / "generate-video" / "page.js"
GENERATE_VIDEO_SHIM_JS = STUDIO_ROOT / "pages" / "generate-video.js"
GENERATE_IMAGE_PAGE_JS = STUDIO_ROOT / "features" / "generate-image" / "page.js"
GENERATE_IMAGE_RESULT_JS = STUDIO_ROOT / "features" / "generate-image" / "result-preview.js"
JOB_RESULT_TRACKER_JS = STUDIO_ROOT / "components" / "job-result-tracker.js"
MODAL_JS = STUDIO_ROOT / "components" / "modal.js"
DIAGNOSTICS_PAGE_JS = STUDIO_ROOT / "features" / "diagnostics" / "page.js"
DIAGNOSTICS_SHIM_JS = STUDIO_ROOT / "pages" / "diagnostics.js"
JOBS_DETAIL_PAGE_JS = STUDIO_ROOT / "pages" / "jobs-detail.js"
ASSETS_DETAIL_PAGE_JS = STUDIO_ROOT / "pages" / "assets-detail.js"
WIP_PAGE_JS = STUDIO_ROOT / "features" / "wip" / "page.js"
CAPABILITIES_JS = STUDIO_ROOT / "lib" / "capabilities.js"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def read_feature(path: Path) -> str:
    return "\n".join(read(item) for item in sorted(path.glob("*.js")))


def studio_sources() -> dict[Path, str]:
    return {path: read(path) for path in STUDIO_ROOT.rglob("*.js")}


class WebStudioRebuildSourceContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.layout_source = read(LAYOUT_JS)
        cls.account_source = read(STUDIO_ROOT / 'components' / 'account-settings.js')
        cls.app_source = read(APP_JS)
        cls.i18n_source = read(I18N_JS)
        cls.theme_source = read(THEME_CSS)
        cls.pages_source = read(PAGES_CSS)
        cls.components_source = read(COMPONENTS_CSS)
        cls.dashboard_source = read(Dashboard_PAGE_JS)
        cls.assets_source = read(ASSETS_PAGE_JS)
        cls.jobs_source = read(JOBS_PAGE_JS)
        cls.job_display_source = read(JOB_DISPLAY_JS)
        cls.job_detail_content = read(STUDIO_ROOT / 'components' / 'job-detail-content.js')
        cls.providers_source = read_feature(PROVIDERS_DIR)
        cls.keys_source = read(KEYS_PAGE_JS)
        cls.generate_video_source = read(GENERATE_VIDEO_PAGE_JS)
        cls.generate_video_shim_source = read(GENERATE_VIDEO_SHIM_JS)
        cls.generate_image_source = read(GENERATE_IMAGE_PAGE_JS)
        cls.generate_image_result_source = read(GENERATE_IMAGE_RESULT_JS)
        cls.job_tracker_source = read(JOB_RESULT_TRACKER_JS) if JOB_RESULT_TRACKER_JS.exists() else ""
        cls.modal_source = read(MODAL_JS)
        cls.diagnostics_source = read(DIAGNOSTICS_PAGE_JS)
        cls.diagnostics_shim_source = read(DIAGNOSTICS_SHIM_JS)
        cls.jobs_detail_source = read(JOBS_DETAIL_PAGE_JS)
        cls.assets_detail_source = read(ASSETS_DETAIL_PAGE_JS)
        cls.wip_source = read(WIP_PAGE_JS)
        cls.capabilities_source = read(CAPABILITIES_JS)

    def test_formal_nav_contains_only_product_rc_entries(self) -> None:
        nav_routes = set(re.findall(r"hash:\s*['\"]([^'\"]+)['\"]", self.layout_source))
        self.assertEqual(
            nav_routes,
            {
                "#/dashboard",
                "#/generate/image",
                "#/generate/video",
                "#/jobs",
                "#/assets",
                "#/providers",
                "#/system",
                "#/gateway-keys",
            },
        )

    def test_detail_and_diagnostics_routes_are_registered_and_functional(self) -> None:
        for route in ("#/diagnostics", "#/jobs/:id", "#/assets/:id"):
            with self.subTest(route=route):
                self.assertIn(f"router.register('{route}'", self.app_source)
        self.assertIn("features/diagnostics/page.js", self.diagnostics_shim_source)
        self.assertIn("api.get('/admin/diagnostics/summary')", self.diagnostics_source)
        self.assertIn("api.get(`/admin/jobs/${encodeURIComponent(params.id)}`)", self.jobs_detail_source)
        self.assertIn("api.get(`/assets/${encodeURIComponent(params.id)}`)", self.assets_detail_source)
        self.assertIn("studio_open_job_id", self.assets_detail_source)
        for source in (self.diagnostics_source, self.jobs_detail_source, self.assets_detail_source):
            with self.subTest(source=source[:40]):
                self.assertNotIn("renderUnavailable", source)
                self.assertNotIn("wip.", source)
                self.assertNotIn("input_json", source)
                self.assertNotIn("output_json", source)
                self.assertNotIn("request_hash", source)
                self.assertNotIn("local_path", source)
                self.assertNotIn("setInterval", source)

    def test_diagnostics_topbar_entry_is_not_wip(self) -> None:
        self.assertIn("diagnosticsButton", self.layout_source)
        diagnostics_block = self.layout_source[
            self.layout_source.index("const diagnosticsButton"):
            self.layout_source.index("const logoutButton")
        ]
        self.assertIn("navigate('#/diagnostics')", diagnostics_block)
        self.assertNotIn("diagnosticsWip", diagnostics_block)
        self.assertNotIn("wip: true", diagnostics_block)

    def test_diagnostics_page_uses_safe_server_side_summary(self) -> None:
        for term in (
            "summary.health",
            "summary.queue",
            "summary.providers",
            "summary.recent_failed_jobs",
            "summary.dispatches",
            "summary.maintenance",
            "recordCleanupModal",
            "navigate('#/jobs')",
            "navigate('#/providers')",
            "safeText",
        ):
            with self.subTest(term=term):
                self.assertIn(term, self.diagnostics_source)
        for term in ("api.get('/jobs", "api.get('/assets?limit=100", "JSON.stringify"):
            with self.subTest(term=term):
                self.assertNotIn(term, self.diagnostics_source)

    def test_detail_pages_have_bounded_mobile_layout_contract(self) -> None:
        for class_name in (
            ".diagnostics-grid",
            ".diagnostics-section",
            ".diagnostics-list",
            ".detail-page",
            ".detail-grid",
            ".detail-preview",
        ):
            with self.subTest(class_name=class_name):
                self.assertIn(class_name, self.pages_source)
        mobile_match = re.search(r"@media \(max-width: 400px\)\s*\{(?P<body>.*?)\n\}", self.pages_source, re.S)
        self.assertIsNotNone(mobile_match)
        mobile = mobile_match.group("body")
        self.assertIn(".diagnostics-grid", mobile)
        self.assertIn(".detail-grid", mobile)

    def test_generate_video_page_is_catalog_aware_and_not_wip(self) -> None:
        self.assertIn("features/generate-video/page.js", self.generate_video_shim_source)
        self.assertIn("router.register('#/generate/video'", self.app_source)
        self.assertIn("api.get('/admin/catalog')", self.generate_video_source)
        self.assertIn("selectableVideoModels", self.generate_video_source)
        self.assertIn("videoProvidersForModels", self.generate_video_source)
        self.assertIn("item.media_type === 'video'", self.capabilities_source)
        self.assertIn("item.selectable === true", self.capabilities_source)
        self.assertIn("size_presets", self.generate_video_source)
        self.assertIn("params", self.generate_video_source)
        self.assertIn("supportsReferenceImage", self.generate_video_source)
        self.assertIn("ref_inputs", read(GENERATE_VIDEO_PAGE_JS.parent / "reference-payload.js"))
        self.assertIn("capabilities", self.generate_video_source)
        self.assertIn("api.post('/admin/jobs/videos'", self.generate_video_source)
        self.assertIn("safeErrorMessage", self.generate_video_source)
        self.assertIn("job_id", self.generate_video_source)
        self.assertIn("task_id", self.generate_video_source)
        self.assertIn("navigate('#/jobs')", self.generate_video_source)
        self.assertIn("navigate('#/assets')", self.generate_video_source)
        self.assertNotIn("renderUnavailable", self.generate_video_source)
        self.assertNotIn("wip.generateVideoTitle", self.generate_video_source)
        for provider_term in ("Agnes", "agnes_video", "agnes-video"):
            with self.subTest(provider_term=provider_term):
                self.assertNotIn(provider_term, self.generate_video_source)

    def test_no_saas_concepts_or_frontend_frameworks(self) -> None:
        # 渠道政策可描述上游计费；禁止的是SaaS账单页面、导航和路由入口。
        forbidden = ("team", "workspace", "organization", "subscription", "React", "Vue", "Svelte")
        for path, source in studio_sources().items():
            with self.subTest(path=str(path.relative_to(ROOT))):
                for term in forbidden:
                    self.assertNotIn(term, source)
                self.assertIsNone(SAAS_BILLING_SURFACE.search(source))

    def test_channel_cost_metadata_is_distinct_from_saas_billing_surfaces(self) -> None:
        for source in ("import './features/billing/page.js'", "'nav.billing': '账单'", "navigate('billing')", "registerRoute('/billing', render)"):
            with self.subTest(source=source):
                self.assertIsNotNone(SAAS_BILLING_SURFACE.search(source))
        self.assertIsNone(SAAS_BILLING_SURFACE.search("const kind = policy.billing; t('modelPolicy.billing.paid');"))

    def test_assets_use_real_download_delete_and_no_filesystem_path_display(self) -> None:
        self.assertIn("buildAssetDownloadName", self.assets_source)
        self.assertIn("api.delete(`/assets/${encodeURIComponent(asset.id)}`)", self.assets_source)
        self.assertIn("assets.openPreview", self.assets_source)
        self.assertNotIn("badge('WIP',", self.assets_source)
        self.assertNotIn("local_path", self.assets_source)
        self.assertNotIn("relative_path", self.assets_source)
        self.assertNotIn("storage_area", self.assets_source)
        self.assertIn("assetDisplayName", self.assets_source)

    def test_dashboard_uses_server_side_queue_summary(self) -> None:
        self.assertIn("api.get('/admin/dashboard/summary')", self.dashboard_source)
        self.assertIn("summary.queue", self.dashboard_source)
        self.assertIn("summary.storage", self.dashboard_source)
        self.assertIn("formatBytes", self.dashboard_source)
        self.assertIn("recent_failed_jobs", self.dashboard_source)
        self.assertIn("recent_assets", self.dashboard_source)
        self.assertNotIn("api.get('/jobs?limit=8&offset=0')", self.dashboard_source)
        self.assertNotIn("api.get('/assets?limit=100&offset=0')", self.dashboard_source)
        self.assertNotRegex(self.dashboard_source, r"\.reduce\(\(acc,\s*job\)")
        self.assertNotIn("setInterval", self.dashboard_source)

    def test_dashboard_and_jobs_support_local_display_clearing_without_deleting_records(self) -> None:
        self.assertIn("local-display-filters", self.dashboard_source)
        self.assertIn("studio_dashboard_recent_jobs_hidden_since", self.dashboard_source)
        self.assertIn("dashboard.clearRecent", self.dashboard_source)
        self.assertIn("dashboard.restoreHidden", self.dashboard_source)
        self.assertIn("local-display-filters", self.jobs_source)
        self.assertIn("studio_jobs_hidden_ids", self.jobs_source)
        self.assertIn("jobs.hideCurrentPage", self.jobs_source)
        self.assertIn("jobs.restoreHidden", self.jobs_source)
        self.assertNotIn("api.delete(`/admin/jobs", self.jobs_source)

    def test_jobs_cleanup_uses_formal_endpoint_and_double_confirmation(self) -> None:
        self.assertIn("doubleConfirmModal", self.modal_source)
        cleanup = (STUDIO_ROOT / 'components' / 'record-cleanup.js').read_text(encoding="utf-8")
        self.assertIn("recordCleanupModal", self.jobs_source)
        self.assertIn("recordCleanupModal", self.dashboard_source)
        self.assertIn("doubleConfirmModal", cleanup)
        self.assertIn("/admin/jobs/cleanup/preview", cleanup)
        self.assertIn("/admin/jobs/cleanup/cancel", cleanup)
        self.assertIn("/admin/jobs/cleanup", cleanup)
        self.assertIn("/admin/maintenance/retention/preview", cleanup)
        self.assertIn("jobs.cleanupConfirmText", cleanup)
        self.assertIn("preview_id: preview.data.preview_id", cleanup)
        self.assertIn("X-AngeMedia-Action-CSRF", cleanup)
        self.assertNotIn("api.delete(`/admin/jobs", self.jobs_source)

    def test_jobs_can_recover_stuck_queued_outbox_without_fake_retry(self) -> None:
        self.assertIn("api.post('/admin/jobs/requeue-stale'", self.jobs_source)
        self.assertIn("jobs.requeueStaleAction", self.jobs_source)
        self.assertIn("queuedJobs", self.jobs_source)
        self.assertNotIn("/admin/jobs/retry", self.jobs_source)

    def test_provider_runtime_timeouts_are_global_not_per_channel(self) -> None:
        self.assertIn("runtime-settings.js", self.providers_source)
        self.assertIn("IMAGE_PROVIDER_TIMEOUT", self.providers_source)
        self.assertIn("VIDEO_PROVIDER_TIMEOUT", self.providers_source)
        self.assertIn("api.post('/admin/config'", self.providers_source)
        self.assertIn(".provider-runtime-grid", self.pages_source)
        self.assertIn("providers.runtimeTimeoutTitle", self.i18n_source)

    def test_dashboard_storage_panel_is_host_disk_not_asset_count(self) -> None:
        storage_panel = self.dashboard_source[
            self.dashboard_source.index("function storagePanel"):
            self.dashboard_source.index("function recentFailuresPanel")
        ]
        self.assertIn("summary.storage", storage_panel)
        self.assertIn("storage.media_volume", storage_panel)
        self.assertIn("disk.used_percent", storage_panel)
        self.assertIn("storage.volumes", storage_panel)
        self.assertIn("media.generated_bytes", storage_panel)
        self.assertNotIn("summary?.assets", storage_panel)
        self.assertNotIn("assets.total", storage_panel)

    def test_assets_render_job_links_and_safe_queue_metadata(self) -> None:
        self.assertIn("asset.job", self.assets_source)
        self.assertIn("job.status", self.assets_source)
        self.assertIn("generation", self.assets_source)
        self.assertIn("openJobFromAsset", self.assets_source)
        self.assertIn("studio_open_job_id", self.assets_source)
        self.assertIn("provider", self.assets_source)
        self.assertIn("model", self.assets_source)
        self.assertNotIn("input_json", self.assets_source)
        self.assertNotIn("output_json", self.assets_source)
        self.assertNotIn("request_hash", self.assets_source)
        self.assertNotIn("setInterval", self.assets_source)

    def test_gateway_keys_hide_revoked_by_default_and_never_list_full_secret(self) -> None:
        self.assertIn("let showRevoked = false", self.keys_source)
        self.assertIn("showRevoked || !item.revoked_at", self.keys_source)
        self.assertIn("oneTimeSecret", self.keys_source)
        self.assertNotRegex(self.keys_source, r"item\.key\b")
        self.assertIn("key_hash", self.keys_source)
        self.assertIn("CREATE_FORBIDDEN_FIELDS", self.keys_source)

    def test_jobs_consume_structured_diagnostics(self) -> None:
        self.assertIn("displayJobErrorHint(job)", self.jobs_source)
        self.assertIn("job?.human_hint", self.job_display_source)
        for field in ("error_category", "retryable", "gateway_stage"):
            with self.subTest(field=field):
                self.assertIn(field, self.jobs_source)
        self.assertIn("safeText(job.error_message", self.jobs_source)
        self.assertIn("displayJobEventType", self.job_detail_content)
        self.assertIn("displayJobSummaryKey", self.job_detail_content)
        self.assertIn("jobDisplay.", self.job_display_source)
        self.assertIn("jobDisplay.events.worker_attempt_succeeded", self.i18n_source)
        self.assertIn("jobDisplay.stages.image_generate", self.i18n_source)
        self.assertIn("生成记录 ID", self.i18n_source)

    def test_dashboard_and_recent_images_share_readable_job_cards(self) -> None:
        card = read(STUDIO_ROOT / 'components' / 'recent-job-card.js')
        image_jobs = read(STUDIO_ROOT / 'features' / 'generate-image' / 'recent-jobs.js')
        self.assertIn('map(recentJobCard)', self.dashboard_source)
        self.assertIn('map(recentJobCard)', image_jobs)
        self.assertIn('statusBadge(job.status', card)
        self.assertIn("'#/jobs/' + encodeURIComponent(id)", card)

    def test_jobs_task_center_uses_server_side_filters_and_detail_drawer(self) -> None:
        self.assertIn("api.get(`/admin/jobs?", self.jobs_source)
        self.assertIn("URLSearchParams", self.jobs_source)
        for param in ("status", "kind", "provider", "model", "limit", "offset", "sort"):
            with self.subTest(param=param):
                self.assertIn(param, self.jobs_source)
        self.assertIn("api.get(`/admin/jobs/${encodeURIComponent(jobId)}`)", self.jobs_source)
        self.assertIn("job-detail-drawer", self.jobs_source)
        self.assertIn("jobDetailContent(detail, 'h3',", self.jobs_source)
        self.assertIn("jobDetailContent(detail, 'h2',", self.jobs_detail_source)
        for field in ('job-detail-section', 'input_summary', 'output_summary', 'events', 'attempts', 'assets', 'generation'):
            self.assertIn(field, self.job_detail_content)
        self.assertNotIn("api.get('/jobs?limit=100&offset=0')", self.jobs_source)
        self.assertNotIn("allJobs", self.jobs_source)
        self.assertNotIn("pageSlice", self.jobs_source)
        self.assertNotIn("input_json", self.jobs_source)
        self.assertNotIn("output_json", self.jobs_source)
        self.assertNotIn("request_hash", self.jobs_source)

    def test_video_jobs_have_explicit_on_demand_refresh(self) -> None:
        self.assertIn("/admin/jobs/${encodeURIComponent(job.id)}/refresh", self.jobs_source)
        self.assertIn("jobs.refreshStatus", self.jobs_source)
        self.assertIn("job.provider_status", self.jobs_source)

    def test_generate_pages_track_queued_job_results_without_interval_polling(self) -> None:
        self.assertIn("startJobResultTracker", self.generate_image_result_source)
        self.assertIn("startJobResultTracker", self.generate_video_source)
        self.assertIn("new EventSource", self.job_tracker_source)
        self.assertIn("/admin/jobs/${encodeURIComponent(jobId)}/stream", self.job_tracker_source)
        self.assertIn("refresh().catch(() => null)", self.job_tracker_source)
        self.assertIn("result-video", self.job_tracker_source)
        self.assertIn("controls: true", self.job_tracker_source)
        self.assertIn("result-image", self.job_tracker_source)
        for source in (self.generate_image_source, self.generate_image_result_source, self.generate_video_source, self.job_tracker_source):
            with self.subTest(source=source[:40]):
                self.assertNotIn("setInterval", source)
                self.assertNotIn("input_json", source)
                self.assertNotIn("output_json", source)
                self.assertNotIn("request_hash", source)
                self.assertNotIn("provider_raw_body", source)
        self.assertIn("navigate('#/assets')", self.jobs_source)
        self.assertNotIn("button(t('jobs.cancel')", self.jobs_source)
        self.assertNotIn("button(t('jobs.retry')", self.jobs_source)
        self.assertNotIn("button(t('jobs.cancel')", self.job_detail_content)
        self.assertNotIn("button(t('jobs.retry')", self.job_detail_content)
        self.assertIn("flatMap(([key, value])", self.job_detail_content)
        self.assertNotIn("setInterval", self.jobs_source)
        self.assertNotIn("setTimeout", self.jobs_source)
        self.assertIn("studio_asset_filter_job_id", self.jobs_source)
        self.assertIn("generateVideo.asyncJobHelp", self.generate_video_source)
        self.assertIn("startJobResultTracker(target", read(STUDIO_ROOT / "features" / "generate-image" / "result-preview.js"))
        for key in (
            "jobs.refreshPolled",
            "jobs.refreshCompleted",
            "jobs.refreshDownloadPending",
            "jobs.refreshFailed",
            "jobs.refreshThrottled",
        ):
            with self.subTest(key=key):
                self.assertIn(key, self.i18n_source)
        self.assertIn(".job-actions", self.pages_source)
        self.assertIn("@media (max-width: 400px)", self.pages_source)

    def test_jobs_task_center_has_bounded_mobile_layout_contract(self) -> None:
        for class_name in (
            ".jobs-filter-grid",
            ".job-detail-drawer-layer",
            ".job-detail-drawer-body",
            ".job-event-list",
            ".job-summary-grid",
        ):
            with self.subTest(class_name=class_name):
                self.assertIn(class_name, self.pages_source)
        mobile_match = re.search(r"@media \(max-width: 400px\)\s*\{(?P<body>.*?)\n\}", self.pages_source, re.S)
        self.assertIsNotNone(mobile_match)
        mobile = mobile_match.group("body")
        self.assertIn(".job-row", mobile)
        self.assertIn("grid-template-columns: minmax(0, 1fr)", mobile)
        self.assertIn(".jobs-filter-grid", mobile)

    def test_dashboard_and_assets_have_bounded_mobile_layout_contract(self) -> None:
        for class_name in (
            ".dashboard-asset-list",
            ".dashboard-status-grid",
            ".asset-job-strip",
            ".asset-card-actions",
        ):
            with self.subTest(class_name=class_name):
                self.assertIn(class_name, self.pages_source)
        mobile_match = re.search(r"@media \(max-width: 400px\)\s*\{(?P<body>.*?)\n\}", self.pages_source, re.S)
        self.assertIsNotNone(mobile_match)
        mobile = mobile_match.group("body")
        self.assertIn(".asset-job-strip", mobile)
        self.assertIn(".dashboard-status-grid", mobile)

    def test_providers_expose_only_minimal_custom_edit_test_actions(self) -> None:
        """Provider RC contract: custom providers get Edit/Test, platform actions stay hidden."""
        for term in ("Edit", "Test", "/test", "api.patch(`/admin/providers/"):
            with self.subTest(term=term):
                self.assertIn(term, self.providers_source)
        for term in ("Sort", "Fallback", "/sort", "/fallback"):
            with self.subTest(term=term):
                self.assertNotIn(term, self.providers_source)
        self.assertIn("/enabled", self.providers_source)
        self.assertIn("type: 'password'", self.providers_source)
        self.assertNotIn("status_url", self.providers_source)
        self.assertNotIn("quota_url", self.providers_source)

    def test_providers_support_custom_delete(self) -> None:
        """v0.2.1 合同: custom provider delete 必须存在。"""
        self.assertIn("common.delete", self.providers_source)
        self.assertIn("/admin/providers/", self.providers_source)
        self.assertIn("confirmModal", self.providers_source)
        self.assertIn("api.delete(path)", self.providers_source)

    def test_providers_edit_test_and_read_only_sections_contract(self) -> None:
        """Provider RC contract: custom is editable/testable; builtin/catalog/reserved are read-only."""
        for term in (
            "openEditProvider",
            "openCreateProvider",
            "openProviderDrawer",
            "editSubmit",
            "editSecretPlaceholder",
            "providers.testAction",
            "builtinProviders",
            "catalogProviders",
            "reservedProviders",
            "readOnly",
            "test_not_supported",
        ):
            with self.subTest(term=term):
                self.assertIn(term, self.providers_source)
        self.assertIn("provider-readonly-section", self.providers_source)
        self.assertIn("provider-readonly-summary", self.providers_source)
        self.assertIn("items.length", self.providers_source)
        self.assertIn("环境变量", self.i18n_source)
        self.assertIn("environment variables", self.i18n_source)
        self.assertIn("provider-readonly-experimental", self.providers_source)
        self.assertIn("provider-readonly-disabled", self.providers_source)

    def test_provider_create_form_uses_base_url_copy_and_validation(self) -> None:
        self.assertIn("'providers.endpoint': 'Base URL'", self.i18n_source)
        self.assertIn("OpenAI-compatible Base URL", self.i18n_source)
        self.assertIn("Do not include /images/generations", self.i18n_source)
        self.assertIn("不要填写 /images/generations", self.i18n_source)
        self.assertIn("validateProviderBaseUrl", self.providers_source)
        self.assertIn("new URL", self.providers_source)
        self.assertIn("providers.baseUrlMissingProtocol", self.providers_source)
        self.assertIn("providers.baseUrlNoEndpoint", self.providers_source)
        self.assertIn("providers.baseUrlHelp", self.providers_source)

    def test_provider_error_message_keeps_safe_detail_and_endpoint_policy_hint(self) -> None:
        self.assertIn("endpoint 安全策略", self.i18n_source)
        self.assertIn("special-use address", self.i18n_source)
        self.assertIn("providers.errorDetailPrefix", self.providers_source)
        self.assertIn("safeText(detail", self.providers_source)
        self.assertIn("providers.endpointPolicyRejected", self.providers_source)
        self.assertNotIn("privateUrlPolicy", self.providers_source)

    def test_light_theme_uses_neutral_background_without_light_glare(self) -> None:
        # The approved modern design deliberately replaced the old light
        # surface. Classic preserves the previous color family independently.
        modern = re.search(r'html\[data-theme="light"\]\s*\{(?P<body>[^}]*)\}', self.theme_source)
        classic = re.search(
            r'html\[data-layout="classic"\]\[data-theme="light"\]\s*\{(?P<body>[^}]*)\}', self.theme_source,
        )
        dark = re.search(r':root\s*\{(?P<body>[^}]*)\}', self.theme_source)
        classic_dark = re.search(r'html\[data-layout="classic"\]\s*\{(?P<body>[^}]*)\}', self.theme_source)
        self.assertIsNotNone(classic_dark)
        self.assertIsNotNone(modern)
        self.assertIsNotNone(classic)
        self.assertIsNotNone(dark)
        self.assertIn("--bg: #e9ecea", modern.group("body"))
        self.assertIn("--panel: #f2f5f2", modern.group("body"))
        self.assertIn("--bg: #f4f6f8", classic.group("body"))
        self.assertIn("--bg: #111213", dark.group("body"))
        self.assertIn("--panel: #1b1c1d", dark.group("body"))
        self.assertIn("--ambient: none", dark.group("body"))
        self.assertNotIn("radial-gradient", dark.group("body"))
        self.assertNotIn("radial-gradient", modern.group("body"))
        for selector in (
            r'html\[data-theme="light"\] body',
            r'html\[data-theme="light"\] #content',
            r'html\[data-theme="light"\] \.login-page',
        ):
            with self.subTest(selector=selector):
                match = re.search(selector + r"\s*\{(?P<body>[^}]*)\}", self.theme_source, re.S)
                self.assertIsNotNone(match)
                self.assertNotIn("radial-gradient", match.group("body"))

        def rgb_tokens(block):
            return dict(re.findall(r"--([a-z0-9-]+): (#[0-9a-fA-F]{6});", block))

        def luminance(hex_color):
            rgb = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            srgb = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in rgb]
            return sum(v * w for v, w in zip(srgb, (.2126, .7152, .0722)))

        def contrast(fg, bg):
            a, b = sorted([luminance(fg), luminance(bg)])
            return (b + .05) / (a + .05)

        # Normal-sized headings, descriptions, controls, and secondary
        # navigation still meet their required contrast, not merely hue.
        for name, palette in (("modern-dark", rgb_tokens(dark.group("body"))),
                              ("modern-light", rgb_tokens(modern.group("body"))),
                              ("classic-dark", rgb_tokens(classic_dark.group("body"))),
                              ("classic-light", rgb_tokens(classic.group("body")))):
            for fg, bg in (("text", "panel"), ("heading", "bg"), ("muted", "panel"),
                           ("soft", "panel"), ("soft", "panel-2"), ("action", "panel-2"), ("nav-group", "top"),
                           ("on-accent", "accent-solid")):
                with self.subTest(palette=name, foreground=fg, background=bg):
                    self.assertGreaterEqual(contrast(palette[fg], palette[bg]), 4.5)
            self.assertGreaterEqual(contrast(palette["line-strong"], palette["bg-2"]), 3.0)

    def test_generate_image_catalog_capability_contract(self) -> None:
        """Generate Image should follow the same minimal catalog-aware pattern as Generate Video."""
        generate_image_source = read_feature(STUDIO_ROOT / "features" / "generate-image")
        self.assertIn("api.get('/admin/catalog')", generate_image_source)
        self.assertIn("selectableImageModels", generate_image_source)
        self.assertIn("imageProvidersForModels", generate_image_source)
        self.assertIn("item.media_type === 'image'", self.capabilities_source)
        self.assertIn("item.selectable === true", self.capabilities_source)
        self.assertIn("size_presets", generate_image_source)
        self.assertIn("provider_model", generate_image_source)
        self.assertNotIn("IMAGE_SIZE_PRESETS", generate_image_source)

    def test_generate_image_custom_size_contract(self) -> None:
        self.assertIn("validateCustomSize", self.capabilities_source)
        self.assertIn("custom", self.capabilities_source)

    def test_topbar_account_modal_supports_username_and_password_changes(self) -> None:
        self.assertIn("topbar.account", self.layout_source)
        self.assertIn("openAccountModal", self.layout_source)
        self.assertIn("components/account-settings.js", self.layout_source)
        self.assertIn("api.get('/admin/account')", self.account_source)
        self.assertIn("api.patch('/admin/account'", self.account_source)
        self.assertNotIn("api.post('/admin/username'", self.account_source)
        self.assertNotIn("api.post('/admin/password'", self.account_source)
        self.assertIn("current_password", self.account_source)
        self.assertIn("new_username", self.account_source)
        self.assertIn("new_password", self.account_source)
        self.assertIn("confirm_new_password", self.account_source)
        self.assertEqual(self.account_source.count("autocomplete: 'current-password'"), 1)
        self.assertIn("account.combinedSection", self.i18n_source)
        self.assertIn(".account-modal", self.pages_source)
        self.assertIn("clearSession", self.account_source)
        self.assertIn("account.currentUsername", self.i18n_source)
        self.assertIn("account.saveAccount", self.i18n_source)

    def test_asset_thumbnail_and_preview_object_fit_contract(self) -> None:
        self.assertRegex(self.pages_source, r"\.result-image\s*\{[^}]*object-fit:\s*contain")
        self.assertRegex(self.pages_source, r"\.asset-thumb img\s*\{[^}]*object-fit:\s*contain")
        self.assertRegex(self.pages_source, r"\.asset-thumb video\s*\{[^}]*object-fit:\s*contain")


if __name__ == "__main__":
    unittest.main()
