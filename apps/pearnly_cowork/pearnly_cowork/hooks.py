from pearnly_core.desk.assets import versioned_asset

app_name = "pearnly_cowork"
app_title = "Pearnly Cowork"
app_publisher = "Pearnly"
app_description = "Cowork 产品：录入工作台、识别记录、推送日志、对账中心、库存盘点"
app_email = "hello@pearnly.com"
app_license = "mit"

# Apps
# ------------------

# required_apps = []

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "pearnly_cowork",
# 		"logo": "/assets/pearnly_cowork/logo.png",
# 		"title": "Pearnly Cowork",
# 		"route": "/pearnly_cowork",
# 		"has_permission": "pearnly_cowork.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/pearnly_cowork/css/pearnly_cowork.css"
# app_include_js = "/assets/pearnly_cowork/js/pearnly_cowork.js"

# include js, css files in header of web template
# web_include_css = "/assets/pearnly_cowork/css/pearnly_cowork.css"
# web_include_js = "/assets/pearnly_cowork/js/pearnly_cowork.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "pearnly_cowork/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# 个人信息页（共用层的原生 User 表单）里追加 LINE 绑定块。
doctype_js = {"User": "public/desk/user-line.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "pearnly_cowork/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "pearnly_cowork.utils.jinja_methods",
# 	"filters": "pearnly_cowork.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "pearnly_cowork.install.before_install"
# after_install = "pearnly_cowork.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "pearnly_cowork.uninstall.before_uninstall"
# after_uninstall = "pearnly_cowork.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "pearnly_cowork.utils.before_app_install"
# after_app_install = "pearnly_cowork.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "pearnly_cowork.utils.before_app_uninstall"
# after_app_uninstall = "pearnly_cowork.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "pearnly_cowork.build.after_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "pearnly_cowork.notifications.get_notification_config"

# Awesome Bar
# -----------
# Extra search results: list of dicts with label, description, route, index.
# route: ["List", "ToDo"], "/desk/docs/some/page", or "https://example.com"
# awesomebar_search = ["pearnly_cowork.search.awesomebar_results"]

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"pearnly_cowork.tasks.all"
# 	],
# 	"daily": [
# 		"pearnly_cowork.tasks.daily"
# 	],
# 	"hourly": [
# 		"pearnly_cowork.tasks.hourly"
# 	],
# 	"weekly": [
# 		"pearnly_cowork.tasks.weekly"
# 	],
# 	"monthly": [
# 		"pearnly_cowork.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "pearnly_cowork.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "pearnly_cowork.custom.task.CustomTaskMixin"
# }

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "pearnly_cowork.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "pearnly_cowork.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["pearnly_cowork.utils.before_request"]
# after_request = ["pearnly_cowork.utils.after_request"]

# Job Events
# ----------
# before_job = ["pearnly_cowork.utils.before_job"]
# after_job = ["pearnly_cowork.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"pearnly_cowork.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []


# 录入工作台这一条链的页面脚本：工作台（列表 + 目标弹窗）、目标/连接状态、
# 上传识别二级页。按内容版本号加载，改完刷新即生效。
app_include_js = [
    versioned_asset("pearnly_cowork", "desk/choice.js"),
    versioned_asset("pearnly_cowork", "desk/targets.js"),
    versioned_asset("pearnly_cowork", "desk/intake.js"),
    versioned_asset("pearnly_cowork", "desk/intake-choices.js"),
    versioned_asset("pearnly_cowork", "desk/intake-upload.js"),
    versioned_asset("pearnly_cowork", "desk/team.js"),
    versioned_asset("pearnly_cowork", "desk/post-file.js"),
    versioned_asset("pearnly_cowork", "desk/stocktake-entry.js"),
    versioned_asset("pearnly_cowork", "desk/stocktake.js"),
    versioned_asset("pearnly_cowork", "desk/recon.js"),
    versioned_asset("pearnly_cowork", "desk/line-binding.js"),
    versioned_asset("pearnly_cowork", "desk/work.js"),
    # 自动录入规则页（录入工作台子路由 pearnly-intake/folders，2026-10-07）
    versioned_asset("pearnly_cowork", "desk/intake-folders.js"),
]
app_include_css = [versioned_asset("pearnly_cowork", "desk/intake.css"), versioned_asset("pearnly_cowork", "desk/recon.css"),
                   versioned_asset("pearnly_cowork", "desk/work.css")]

# Native resource APIs and Desk lists share the same backend scope.
permission_query_conditions = {
    "Cowork Workspace Import": "pearnly_cowork.masters.workspace_import.deny",
    "Cowork Invoice Category": "pearnly_cowork.history.categories.native_query",
    "Cowork Supplier Category Memory": "pearnly_cowork.history.categories.native_query",
    "Cowork Name Memory": "pearnly_cowork.history.names.native_query",
    "Cowork Push Notification": "pearnly_cowork.push.native.documents.native_query",
    "Cowork Bank Evidence": "pearnly_cowork.reconciliation.bank_evidence.deny",
    "Cowork Supplier Posting Profile": "pearnly_cowork.masters.push_inputs.deny",
    "Cowork ERP Mapping": "pearnly_cowork.masters.push_inputs.deny",
    "Cowork Recon Preset": "pearnly_cowork.reconciliation.preset_store.deny",
    "Cowork Recon Rerun": "pearnly_cowork.recon_center.rerun.deny",
    "Cowork Express Choice": "pearnly_cowork.push.choices.deny_query",
    "Cowork Express Choice Change": "pearnly_cowork.push.choices.deny_query",
    "Cowork POS Layout": "pearnly_cowork.pos_import.layouts.deny_query",
    "Cowork Companion Delivery": "pearnly_cowork.companion.delivery_documents.native_query",
    "Cowork Express Agent Credential": "pearnly_cowork.companion.documents.native_query",
    "Cowork CC Desktop Device": "pearnly_cowork.companion.device_documents.native_query",
    "Cowork ERP Connection": "pearnly_cowork.connections.access.native_query",
    "Cowork ERP Snapshot": "pearnly_cowork.connections.access.native_query",
    "Cowork ERP Refresh": "pearnly_cowork.connections.access.native_query",
    "Cowork Express Account Set": "pearnly_cowork.connections.access.native_query",
    "Cowork Express Reach": "pearnly_cowork.connections.access.native_query",
    "Cowork Express Account Facts": "pearnly_cowork.connections.access.native_query",
    "Cowork Push Record": "pearnly_cowork.push.native.documents.native_query",
    "Cowork Push Attempt": "pearnly_cowork.push.native.documents.native_query",
    "Cowork Push Writer Lock": "pearnly_cowork.push.native.documents.native_query",
    "Cowork OCR Batch": "pearnly_cowork.ocr.execution.access.query",
    "Pearnly OCR Work": "pearnly_cowork.ocr.execution.access.work_query",
    "Cowork OCR Correction": "pearnly_cowork.ocr.feedback.access.native_query",
    "Cowork Workspace": "pearnly_cowork.access.scope.workspace_query",
    "Cowork Client": "pearnly_cowork.access.scope.client_query",
    "Cowork OCR History": "pearnly_cowork.access.scope.history_query",
    "Cowork Source File": "pearnly_cowork.files.access.source_query",
    "File": ["pearnly_cowork.files.access.file_query", "pearnly_cowork.work.access.file_query"],
    "Cowork Stocktake Task": "pearnly_cowork.stocktake.access.task_query",
    "Cowork Stocktake Item": "pearnly_cowork.stocktake.access.item_query",
    "Cowork Stocktake Entry": "pearnly_cowork.stocktake.access.entry_query",
    "Cowork Stocktake Operation": "pearnly_cowork.stocktake.access.operation_query",
    "Cowork Bank Reconciliation": "pearnly_cowork.reconciliation.bank_recon_access.task_query",
    "Cowork Bank Reconciliation Row": "pearnly_cowork.reconciliation.bank_recon_access.row_query",
    "Cowork Income Reconciliation": "pearnly_cowork.reconciliation.income_recon_access.task_query",
    "Cowork Income Reconciliation Row": "pearnly_cowork.reconciliation.income_recon_access.row_query",
    "Cowork VAT Check": "pearnly_cowork.reconciliation.vat_check_access.task_query",
    "Cowork Tax Draft": "pearnly_cowork.tax.access.task_query",
    "Cowork WHT Choice": "pearnly_cowork.tax.memory.deny_query",
    "Cowork WHT Certificate": "pearnly_cowork.history.certificates.deny_query",
    "Cowork Work Board": "pearnly_cowork.work.access.board_query",
    "Cowork Work Card": "pearnly_cowork.work.access.card_query",
    "Cowork Work Label": "pearnly_cowork.work.access.label_query",
    "Cowork Work Activity": "pearnly_cowork.work.access.activity_query",
    "Cowork Work Notification": "pearnly_cowork.work.access.notification_query",
    "Cowork Work Column": "pearnly_cowork.work.access.column_query",
    "Cowork Work Field": "pearnly_cowork.work.access.field_query",
    "Cowork Work Mirror": "pearnly_cowork.work.access.mirror_query",
    "Cowork Work Rule": "pearnly_cowork.work.access.rule_query",
    "Cowork Folder Intake Rule": "pearnly_cowork.folder_intake.access.deny_query",
    "Cowork Folder Intake Run": "pearnly_cowork.folder_intake.access.deny_query",
    "Cowork Folder Intake File": "pearnly_cowork.folder_intake.access.deny_query",
    "Cowork Company Folder": "pearnly_cowork.folder_intake.access.deny_query",
    "Cowork Company": "pearnly_cowork.companies.access.deny_query",
    "Cowork Company Note": "pearnly_cowork.companies.access.deny_query",
    "Cowork Company Choice": "pearnly_cowork.companies.access.deny_query",
    "Cowork Company Automation": "pearnly_cowork.companies.access.deny_query",
    "Cowork Companion Request": "pearnly_cowork.companion.request_access.deny_query",
    "Cowork Express Readback": "pearnly_cowork.readback.access.deny_query",
}
has_permission = {
    "Cowork Workspace Import": "pearnly_cowork.masters.workspace_import.deny",
    "Cowork Invoice Category": "pearnly_cowork.history.categories.deny",
    "Cowork Supplier Category Memory": "pearnly_cowork.history.categories.deny",
    "Cowork Name Memory": "pearnly_cowork.history.names.deny",
    "Cowork Push Notification": "pearnly_cowork.push.native.documents.native_permission",
    "Cowork Bank Evidence": "pearnly_cowork.reconciliation.bank_evidence.deny",
    "Cowork Supplier Posting Profile": "pearnly_cowork.masters.push_inputs.deny",
    "Cowork ERP Mapping": "pearnly_cowork.masters.push_inputs.deny",
    "Cowork Recon Preset": "pearnly_cowork.reconciliation.preset_store.deny",
    "Cowork Recon Rerun": "pearnly_cowork.recon_center.rerun.deny",
    "Cowork Express Choice": "pearnly_cowork.push.choices.deny",
    "Cowork Express Choice Change": "pearnly_cowork.push.choices.deny",
    "Cowork POS Layout": "pearnly_cowork.pos_import.layouts.deny",
    "Cowork Companion Delivery": "pearnly_cowork.companion.delivery_documents.native_permission",
    "Cowork Express Agent Credential": "pearnly_cowork.companion.documents.native_permission",
    "Cowork CC Desktop Device": "pearnly_cowork.companion.device_documents.native_permission",
    "Cowork ERP Connection": "pearnly_cowork.connections.access.native_permission",
    "Cowork ERP Snapshot": "pearnly_cowork.connections.access.native_permission",
    "Cowork ERP Refresh": "pearnly_cowork.connections.access.native_permission",
    "Cowork Express Account Set": "pearnly_cowork.connections.access.native_permission",
    "Cowork Express Reach": "pearnly_cowork.connections.access.native_permission",
    "Cowork Express Account Facts": "pearnly_cowork.connections.access.native_permission",
    "Cowork Push Record": "pearnly_cowork.push.native.documents.native_permission",
    "Cowork Push Attempt": "pearnly_cowork.push.native.documents.native_permission",
    "Cowork Push Writer Lock": "pearnly_cowork.push.native.documents.native_permission",
    "Cowork OCR Batch": "pearnly_cowork.ocr.execution.access.has_permission",
    "Pearnly OCR Work": "pearnly_cowork.ocr.execution.access.work_permission",
    "Cowork OCR Correction": "pearnly_cowork.ocr.feedback.access.native_permission",
    "Cowork Workspace": "pearnly_cowork.access.scope.workspace_permission",
    "Cowork Client": "pearnly_cowork.access.scope.client_permission",
    "Cowork OCR History": "pearnly_cowork.access.scope.history_permission",
    "Cowork Source File": "pearnly_cowork.files.access.source_permission",
    "File": ["pearnly_cowork.files.access.file_permission", "pearnly_cowork.work.access.file_permission"],
    "Cowork Stocktake Task": "pearnly_cowork.stocktake.access.has_permission",
    "Cowork Stocktake Item": "pearnly_cowork.stocktake.access.has_permission",
    "Cowork Stocktake Entry": "pearnly_cowork.stocktake.access.has_permission",
    "Cowork Stocktake Operation": "pearnly_cowork.stocktake.access.has_permission",
    "Cowork Bank Reconciliation": "pearnly_cowork.reconciliation.bank_recon_access.has_permission",
    "Cowork Bank Reconciliation Row": "pearnly_cowork.reconciliation.bank_recon_access.has_permission",
    "Cowork Income Reconciliation": "pearnly_cowork.reconciliation.income_recon_access.has_permission",
    "Cowork Income Reconciliation Row": "pearnly_cowork.reconciliation.income_recon_access.has_permission",
    "Cowork VAT Check": "pearnly_cowork.reconciliation.vat_check_access.has_permission",
    "Cowork Tax Draft": "pearnly_cowork.tax.access.has_permission",
    "Cowork WHT Choice": "pearnly_cowork.tax.memory.deny",
    "Cowork WHT Certificate": "pearnly_cowork.history.certificates.deny",
    "Cowork Work Board": "pearnly_cowork.work.access.has_permission",
    "Cowork Work Card": "pearnly_cowork.work.access.has_permission",
    "Cowork Work Label": "pearnly_cowork.work.access.has_permission",
    "Cowork Work Activity": "pearnly_cowork.work.access.has_permission",
    "Cowork Work Notification": "pearnly_cowork.work.access.notification_permission",
    "Cowork Work Column": "pearnly_cowork.work.access.has_permission",
    "Cowork Work Field": "pearnly_cowork.work.access.has_permission",
    "Cowork Work Mirror": "pearnly_cowork.work.access.has_permission",
    "Cowork Work Rule": "pearnly_cowork.work.access.has_permission",
    "Cowork Folder Intake Rule": "pearnly_cowork.folder_intake.access.deny",
    "Cowork Folder Intake Run": "pearnly_cowork.folder_intake.access.deny",
    "Cowork Folder Intake File": "pearnly_cowork.folder_intake.access.deny",
    "Cowork Company Folder": "pearnly_cowork.folder_intake.access.deny",
    "Cowork Company": "pearnly_cowork.companies.access.deny",
    "Cowork Company Note": "pearnly_cowork.companies.access.deny",
    "Cowork Company Choice": "pearnly_cowork.companies.access.deny",
    "Cowork Company Automation": "pearnly_cowork.companies.access.deny",
    "Cowork Companion Request": "pearnly_cowork.companion.request_access.deny",
    "Cowork Express Readback": "pearnly_cowork.readback.access.deny",
}
doc_events = {"Pearnly OCR Work": {
    "before_insert": "pearnly_cowork.ocr.execution.work_guard.mutation",
    "before_validate": "pearnly_cowork.ocr.execution.work_guard.mutation",
    "validate": "pearnly_cowork.ocr.execution.work_guard.mutation",
    "on_trash": "pearnly_cowork.ocr.execution.work_guard.deny_delete",
}, "DocShare": {
    "before_validate": ["pearnly_cowork.masters.workspace_import.reject_share", "pearnly_cowork.history.categories.reject_share", "pearnly_cowork.history.names.reject_share", "pearnly_cowork.masters.push_inputs.reject_share", "pearnly_cowork.reconciliation.bank_evidence.reject_share", "pearnly_cowork.access.scope.reject_share",
        "pearnly_cowork.companion.delivery_documents.reject_share",
        "pearnly_cowork.companion.documents.reject_share",
        "pearnly_cowork.companion.device_documents.reject_share",
        "pearnly_cowork.connections.access.reject_share", "pearnly_cowork.push.native.documents.reject_share",
        "pearnly_cowork.ocr.execution.access.reject_share", "pearnly_cowork.ocr.feedback.access.reject_share",
        "pearnly_cowork.files.access.reject_share", "pearnly_cowork.stocktake.access.reject_share",
        "pearnly_cowork.reconciliation.bank_recon_access.reject_share",
        "pearnly_cowork.reconciliation.income_recon_access.reject_share",
        "pearnly_cowork.reconciliation.vat_check_access.reject_share",
        "pearnly_cowork.tax.access.reject_share", "pearnly_cowork.tax.memory.reject_share",
        "pearnly_cowork.history.certificates.reject_share",
        "pearnly_cowork.reconciliation.preset_store.reject_share",
        "pearnly_cowork.recon_center.rerun.reject_share",
        "pearnly_cowork.work.access.reject_share", "pearnly_cowork.push.choices.reject_share",
        "pearnly_cowork.pos_import.layouts.reject_share",
        "pearnly_cowork.folder_intake.access.reject_share", "pearnly_cowork.companion.request_access.reject_share",
        "pearnly_cowork.readback.access.reject_share", "pearnly_cowork.companies.access.reject_share"],
    "validate": ["pearnly_cowork.masters.workspace_import.reject_share", "pearnly_cowork.history.categories.reject_share", "pearnly_cowork.history.names.reject_share", "pearnly_cowork.masters.push_inputs.reject_share", "pearnly_cowork.reconciliation.bank_evidence.reject_share", "pearnly_cowork.access.scope.reject_share",
        "pearnly_cowork.companion.delivery_documents.reject_share",
        "pearnly_cowork.companion.documents.reject_share",
        "pearnly_cowork.companion.device_documents.reject_share",
        "pearnly_cowork.connections.access.reject_share", "pearnly_cowork.push.native.documents.reject_share",
        "pearnly_cowork.ocr.execution.access.reject_share", "pearnly_cowork.ocr.feedback.access.reject_share",
        "pearnly_cowork.files.access.reject_share", "pearnly_cowork.stocktake.access.reject_share",
        "pearnly_cowork.reconciliation.bank_recon_access.reject_share",
        "pearnly_cowork.reconciliation.income_recon_access.reject_share",
        "pearnly_cowork.reconciliation.vat_check_access.reject_share",
        "pearnly_cowork.tax.access.reject_share", "pearnly_cowork.tax.memory.reject_share",
        "pearnly_cowork.history.certificates.reject_share",
        "pearnly_cowork.reconciliation.preset_store.reject_share",
        "pearnly_cowork.recon_center.rerun.reject_share",
        "pearnly_cowork.work.access.reject_share", "pearnly_cowork.push.choices.reject_share",
        "pearnly_cowork.pos_import.layouts.reject_share",
        "pearnly_cowork.folder_intake.access.reject_share", "pearnly_cowork.companion.request_access.reject_share",
        "pearnly_cowork.readback.access.reject_share", "pearnly_cowork.companies.access.reject_share"],
}}
extend_doctype_class = {
    "File": ["pearnly_cowork.files.guard.CoworkFileGuard"],
    "Pearnly OCR Work": ["pearnly_cowork.ocr.execution.work_guard.CoworkWorkGuard"],
}
before_login = ["pearnly_cowork.companion.http_auth.before_login"]
before_request = ["pearnly_cowork.companion.http_auth.before_request"]
auth_hooks = ["pearnly_cowork.companion.http_auth.authenticate_request"]
after_request = ["pearnly_cowork.files.api.protect_response", "pearnly_cowork.companion.http_auth.after_request"]
override_whitelisted_methods = {
    "frappe.core.api.file.zip_files": "pearnly_cowork.files.api.guarded_zip_files",
}

pearnly_ocr_handlers = {"cowork.invoice": "pearnly_cowork.ocr.execution.workflow.run",
                        # 销项税报告核查的图片 / PDF 发票（同一个识别引擎，结果不进识别记录）
                        "cowork.vat_check": "pearnly_cowork.recon_center.invoice_ocr.run",
                        # 对账三类文档（银行账单 / 总账 / 销项税报告）要模型读的：扫描件、照片、要模型兜底的 PDF
                        "cowork.recon_document": "pearnly_cowork.recon_center.document_ocr.run"}
# LINE 发来的单据：识别落成票后推卡、最终失败时回一句（不是从 LINE 来的原件什么都不做）。
# 轮到识别时余额不足、要等充值后自己接着做的来源（文件夹任务，用户 10-07 定）；别的来源当场失败、说余额不足
cowork_ocr_waits_for_balance = ["pearnly_cowork.folder_intake.events.waits_for_balance"]
# 这份识别带的付款方式是定时任务预设的，不是人这次选的：不写到销售收据上（用户 12-24）
cowork_ocr_payment_preset = ["pearnly_cowork.folder_intake.events.payment_preset"]
cowork_ocr_recognized = ["pearnly_cowork.line.intake.recognized", "pearnly_cowork.folder_intake.events.recognized"]
# 推送时这张票已定的选择（push/application/service.py 的 `_fixed`）：定时任务的票推往该任务的连接与账套时带任务默认处理，
# 网页复核页、手机、CC 重推同一口径；取不到回 {}（2026-10-12）。
# 后登记的覆盖先登记的：这一批上传前选的部门（`connections.batch_fields`，12-15）优先于定时任务的预设
cowork_push_fixed_choices = ["pearnly_cowork.folder_intake.push.fixed_for", "pearnly_cowork.push.application.batch_department.fixed_for"]
# 哪些票出自定时任务（按原件的文件行）：网页上传 / LINE 的自动推扫描（`push.automation.sweep`）不碰它们，由定时任务自己判。
cowork_push_task_histories = ["pearnly_cowork.folder_intake.push.task_histories"]
# 要人选费用科目时的历史建议（push/application/service.py 的 `_suggest`）：这本账套近 12 个月这家供应商常用的科目，
# 经按需请求请电脑读、按连接 + 账套存；取不到回 none、不抛错（科目建议 B，2026-10-15）。
cowork_push_account_history = ["pearnly_cowork.readback.history.for_push"]
# 票的推送状态 / 原因变了（history/push_state.py 投影推送账本时）：定时任务的票在提交后马上刷新那份文件的结果与结果表格，
# 不等每 10 分钟的跟进（2026-10-13）。
# 代录事件源（共用层，统一对话框架 14.2）：这张票属于哪个还在跑的代录任务，就提交后以任务主人身份收尾一次并推事件（只读产品）
# 录入列表 / 详情读票时补的只读标记（`history.push_state.marked`；history 不导入 push）：推送此刻在等 Express 关闭的
# 多带 ``push_waiting``，网页据此显示现成那句 ``intake.error.ACCOUNT_BUSY_LOCKED``（11-12；读的时候算，不写票）
# 撤回中（正在写时点了撤回，12-03 NLT #8）的多带 ``push_withdrawing``，网页显示「撤回中」、不再给撤回
cowork_history_push_marks = ["pearnly_cowork.push.express_wait.mark", "pearnly_cowork.push.unknown.mark", "pearnly_cowork.push.recheck.mark",
                             "pearnly_cowork.push.withdrawing.mark", "pearnly_cowork.push.address_note.mark"]
cowork_history_push_filters = ["pearnly_cowork.push.unknown.list_filters"]
cowork_push_state_changed = ["pearnly_cowork.folder_intake.events.pushed", "pearnly_core.express_operator.feed.receipt",
                             "pearnly_cowork.line.save.pushed"]
pearnly_ocr_failure_handlers = {"cowork.invoice": "pearnly_cowork.line.intake.ocr_failed"}
# 续跑时遇到上一个进程留下的「结果不明」调用，由对账的识别任务自己处理：账单 / 总账 / 税报按有限次重发，发票当成这一页
# 读不出交引擎按页兜底；不整份作废（2026-09-30 压测第 18 轮）。
pearnly_ocr_resume_unknown = ["cowork.vat_check", "cowork.recon_document"]
# 识别有了结论：等它的对账放回队列接着跑（对账等识别时不占进程）；任何一份结束都腾出识别名额，放等名额的对账
# （recon_center/waiting.py，2026-10-01）。
# 录入识别有了结论还要告诉 CC 对话里挂着等它的调用（识别完 CC 接着做，pearnly_core.assistant.waits，2026-11-06）
pearnly_ocr_finished_handlers = {kind: ["pearnly_cowork.recon_center.waiting.work_finished"]
                                 + (["pearnly_cowork.assistant.tools.recognition_finished"] if kind == "cowork.invoice" else [])
                                 for kind in ("cowork.invoice", "cowork.vat_check", "cowork.recon_document")}
# 识别交给 Cloud Tasks（站点配置 pearnly_cowork_ocr_tasks，默认关）时，读的过程中的进度由 Cloud Run 回调送来，
# 按类别交给这里登记的函数更新页面 / 看板（ocr/remote/callback.py，2026-10-01）。
cowork_remote_progress = {"cowork.invoice": "pearnly_cowork.ocr.execution.workflow.remote_progress",
                          "cowork.recon_document": "pearnly_cowork.recon_center.document_ocr.remote_progress"}

# Product-owned menu, implemented routes, permissions and native sidebar groups (ADR-009).
# 菜单（用户 2026-09-26）：录入工作台、对账中心、库存盘点、工作协调；团队管理放左下角用户菜单。
# 识别记录、推送日志、客户、公司资料、集成、使用教程不做。库存盘点照搬 ERP、只去掉盘点在库（2026-09-26）；
# 工作协调是团队看板（2026-09-27）：不单独售卖（功能码 None），勾了「工作协调」或管理员就能进。
# 显示名 2026-09-27 改为「任务管理」，图标 square-kanban，与 LINE 菜单格子同一个图标。
pearnly_navigation = [{'product': 'cowork',
  'app': 'pearnly_cowork',
  # 字段说明收进标题旁的说明图标（共用层 `pearnly_core/public/desk/field-help.js`，用户 11-02）
  'field_help': 'icon',
  'profile_label': 'My Profile',
  # 团队管理勾选框的分组：业务功能一组，个人信息 + LINE 一组（与 ERP「用户菜单」同一口径）。
  'permission_groups': [('General', ['pearnly-intake', 'pearnly-recon-bank', 'pearnly-recon-income', 'pearnly-recon-vat',
                                     'pearnly-stocktake', 'pearnly-work']),
                        ('User Settings', ['user', 'pearnly-team'])],
  'pages': [('nav.home', 'pearnly-home', 'house', None),
            ('nav.intake', 'pearnly-intake', 'scan', 'intake'),
            # 对账中心拆成三个侧栏入口（用户 2026-09-26）；团队管理里也是三个可单独勾选的角色（2026-09-27）。
            ('cowork.nav.reconBank', 'pearnly-recon-bank', 'landmark', 'recon'),
            ('cowork.nav.reconIncome', 'pearnly-recon-income', 'receipt', 'recon'),
            ('cowork.nav.reconVat', 'pearnly-recon-vat', 'file-check', 'recon'),
            ('nav.stocktake', 'pearnly-stocktake', 'boxes', 'stocktake'),
            ('cowork.nav.work', 'pearnly-work', 'square-kanban', None),
            ('nav.team', 'pearnly-team', 'users-round', None)],
  'available': ['pearnly-home', 'pearnly-intake', 'pearnly-recon-bank', 'pearnly-recon-income', 'pearnly-recon-vat',
                'pearnly-stocktake', 'pearnly-work', 'pearnly-team'],
  'permissions': {'pearnly-intake': {'doctype': 'Intake Record'},
                  'pearnly-recon-bank': {'any_role': ['Cowork Bank Reconciliation', 'Cowork Admin']},
                  'pearnly-recon-income': {'any_role': ['Cowork Income Reconciliation', 'Cowork Admin']},
                  'pearnly-recon-vat': {'any_role': ['Cowork VAT Check', 'Cowork Admin']},
                  'pearnly-stocktake': {'any_role': ['Cowork Stocktake', 'Cowork Admin']},
                  'pearnly-work': {'any_role': ['Cowork Work', 'Cowork Admin']},
                  # 能管本产品用户的是主账号（产品管理员）与管理员（「团队管理」，用户 12-15）；判据在 `team.service.require_manage`
                  'pearnly-team': {'any_role': ['Cowork Team', 'Cowork Admin']},
                  # 个人信息：勾了「个人信息」或「LINE」的人都进得去（LINE 在个人信息里绑）。
                  'user': {'any_role': ['Cowork Profile', 'Cowork LINE', 'Cowork Admin']}},
  'user_menu': ['pearnly-team'],
  # 页头入口声明（回归方案 A 节，10-26）：每页页头允许出现的入口（语义码）。我们自己的页面由 scripts/check-entries.py 核对代码里
  # 加的每个按钮都在这里；框架原生视图（Form/User、报表）运行时只放行这里列的（core desk/actions.js）；"*" 是各页共用的。
  'actions': {
    "*": ["selection", "Select Columns"],
    "pearnly-home": ["home.ledger.export", "home.topup", "home.plans.title", "Delete", "home.billing"],
    "pearnly-intake": ["cowork.folder.new", "Export", "Submit", "Save", "intake.action.new"],
    "pearnly-recon-bank": ["cowork.recon.new", "cowork.recon.presets", "cowork.recon.running", "cowork.recon.start", "Cancel", "cowork.recon.live.back", "Save", "cowork.recon.export", "cowork.recon.questions"],
    "pearnly-recon-income": ["cowork.recon.new", "cowork.recon.presets", "cowork.recon.running", "cowork.recon.start", "Cancel", "cowork.recon.live.back", "Save", "cowork.recon.export", "cowork.recon.questions"],
    "pearnly-recon-vat": ["cowork.recon.new", "cowork.recon.presets", "cowork.recon.running", "cowork.recon.start", "Cancel", "cowork.recon.live.back", "Save", "cowork.recon.export", "cowork.recon.questions"],
    "pearnly-stocktake": ["cowork.stock.count.new", "cowork.stock.count.start", "cowork.stock.count.close", "cowork.stock.action.export"],
    "pearnly-team": ["cowork.team.new", "Save", "Cancel"],
    "pearnly-work": ["cowork.work.notify.title", "cowork.work.board.create", "cowork.work.board.settings", "cowork.work.labels.manage", "cowork.work.fields.manage", "cowork.work.rules.manage", "cowork.work.board.members", "cowork.work.archived.title"],
    "Form/User": ["Save"],
  },
  # 允许的全局快捷键：Ctrl+S 保存 / 主按钮。其余原生全局快捷键（搜索栏、全局搜索、快捷键表、清缓存重载、控制台、换主题……）不注册；
  # 挂在我们自己页面上的（收银台）照常。
  'shortcuts': ['ctrl+s'],
  # 除我们自己的页面（pearnly-*）与本人个人页外允许打开的框架视图（标准路由前两段）；没有 = 框架路由一律换成首页。
  'routes': []}]

# 团队管理 / 个人信息 / LINE 三个没有 DocType 挂着的角色，装好、升级后确保存在；
# 站点内部那一份归属（Cowork 不做公司隔离）也一并确保存在。
after_install = ["pearnly_cowork.team.setup.sync_roles", "pearnly_cowork.access.scope.ensure_on_migrate",
                 "pearnly_cowork.work.service.ensure_on_migrate"]
after_migrate = ["pearnly_cowork.team.setup.sync_roles", "pearnly_cowork.access.scope.ensure_on_migrate",
                 "pearnly_cowork.work.service.ensure_on_migrate"]
boot_session = "pearnly_cowork.line.boot.boot_session"
# 文件夹自动录入的站点总闸放进启动信息（不进按用户缓存的 boot_session，改总闸后刷新页面即生效）。
pearnly_line_handlers = ["pearnly_cowork.line.handlers.handle"]
# 团队层级（用户 12-15）：别人的账号只有主账号能改，绕开团队页直接保存也一样；判据在共用层 `desk.team_policy`
pearnly_team_policy = ["pearnly_cowork.team.policy.declare"]
pearnly_line_open_question = ["pearnly_cowork.line.ask.with_question"]  # 后台结果末尾重带等答的题（12-22，同 ERP）
pearnly_line_question_actions = ["precheck", "cowork_item"]  # 哪些按钮是题：答完后待取箱里带着它们的不再出（D-133，同 ERP）


# MR.ERP 推送的兜底巡检：丢失的排队任务重新排上、过期的执行转结果不明（见 push.mrerp.runner.sweep）。
# 工作协调看板：每 5 分钟按卡片的"提醒时间"发到期提醒、到期后发一次过期提醒（同一到期时刻每人各一次）。
scheduler_events = {"cron": {"*/5 * * * *": ["pearnly_cowork.push.mrerp.runner.sweep",
                                             "pearnly_cowork.work.reminders.run",
                                             # 部署 / 重启时被杀的对账续跑（recon_center/jobs.py）
                                             "pearnly_cowork.recon_center.jobs.resume_abandoned",
                                             # 定时任务的前一天提醒与完成简报（folder_intake/schedule.py）
                                             "pearnly_cowork.folder_intake.schedule.notices",
                                             # 网页上传 / LINE 的票判类、出提议，不推（数字会计员第 3 期、用户 12-15，push/automation/sweep.py）
                                             "pearnly_cowork.push.automation.sweep.run"],
                             "* * * * *": [
                                 # 推往 MR.ERP 等账号的、没发出去到点自动再试的，重新排上（push/mrerp/runner.py）
                                 "pearnly_cowork.push.mrerp.runner.tick",
                                 # 等识别的对账：提醒万一没送到、时限到了、开始读了、名额腾出来了，放回队列（recon_center/waiting.py）
                                 "pearnly_cowork.recon_center.waiting.tick",
                                 # 对账按租户限流：清掉不在跑却占着名额的，补位（recon_center/slots.py）
                                 "pearnly_cowork.recon_center.slots.tick",
                                 # 文件夹自动录入的后台推进（folder_intake/schedule.py）
                                 "pearnly_cowork.folder_intake.schedule.tick"]},
                    # 对账预设问题留着的原文件：过期没人答的删掉（recon_center/rerun.py）。
                    # 取来的电脑日志 7 天后删（folder_intake/logs_api.py）
                    "daily": ["pearnly_cowork.recon_center.rerun.expire", "pearnly_cowork.folder_intake.logs_api.sweep",
                              # 没生成票的原件留 180 天（files/retention.py）
                              "pearnly_cowork.files.retention.sweep",
                              # 结束满 30 天的「请电脑读账套」请求（connections/refresh.py）；删盘点任务没删完的照片（stocktake/upload.py）
                              "pearnly_cowork.connections.refresh.prune", "pearnly_cowork.stocktake.upload.clear_deleted_photos"]}

# 后台 worker 父进程预先导入的模块（`pearnly_core/execution/worker.py`）：对账长任务与每分钟的定时任务。
# 任务照旧每次 fork，只是不再每个任务重新导入；导入不能开连接、不能依赖 Site。
# 智能体工具（ADR-019 / ADR-009）：Cowork 自己声明，共用层汇总并以当前用户身份在服务端执行。
# 实操任务页底部的对话用的工具（共用层 pearnly_core.express_operator.tools，对话框甲）也在这里列上
pearnly_assistant_tools = ["pearnly_cowork.assistant.tools.TOOLS", "pearnly_cowork.assistant.company_tools.TOOLS",
                           "pearnly_core.express_operator.tools.TOOLS"]
# Cowork 自己的说话规矩（账套按公司名说，不说文件夹代码）：共用层接在共用说明后面
pearnly_assistant_guidance = ["pearnly_cowork.assistant.tools.GUIDANCE",
                              "pearnly_cowork.assistant.company_tools.GUIDANCE"]
# 工具进行中的说法（对话底部的工作状态行，如「正在识别单据」）：共用层汇总，译文在本 App 术语表
pearnly_assistant_step_names = ["pearnly_cowork.assistant.step_names.STEP_NAMES",
                                "pearnly_core.express_operator.tools.STEP_NAMES"]
# CC 按公司主档组织对话（ADR-020）：共用层取这个模块的 KIND / PERIOD / SCOPE / allowed / view / context
pearnly_assistant_projects = ["pearnly_cowork.companies.provider"]
# 业务菜单按公司账本出（先选公司再出菜单，同 ERP）
pearnly_guide_ledger = ["pearnly_cowork.companies.provider.guide_ledger"]
# 每 5 分钟的提醒入口（`folder_intake.schedule.notices`）顺带叫的：「待处理」早上汇总（ADR-020，补充 乙）。
# 经 hooks 声明而不是 folder_intake 直接导入 companies（companies 依赖 folder_intake，反过来会成环）。
cowork_scheduled_notices = ["pearnly_cowork.companies.pending.morning"]
# 公司主档页「记住的选择」里来自 Express 历史的「供应商 → 科目」（推送时会直接用的那些）：读与删（删了这家供应商不再
# 按历史用）。存放在 readback 域（科目建议 B），companies 不导入它（readback 依赖 push，companies 也依赖 push，各走各的）。
cowork_company_history_choices = ["pearnly_cowork.readback.history.company_choices"]
cowork_company_history_forget = ["pearnly_cowork.readback.history.company_forget"]
# 月结台账「核对」一段：这家公司各本 Express 账套这个月最近的回读（能用这条连接的人都看得到，逐条连接核）。
# companies 不导入 readback（同上）。
cowork_company_month_readback = ["pearnly_cowork.readback.service.month_status"]
# 推送准备的公司规则（第 2 期统一客户规则）：这份账套所属公司的规则垫在账套记忆之下（`push/application/service.py` 的
# `_decisions`）；按目录这一行的身份直接查公司、不缓存。push 域不导入 companies（companies 依赖 push）。
cowork_push_company_choices = ["pearnly_cowork.companies.rules.for_push"]
# 同税号几个对方档（12-14 用户：新的压住旧的，旧的直接删）：推送准备遇到时删掉这家公司适用于这份账套的旧对方档规则
# （`companies.rules.several_for_push`）；电脑读回主档后删这份账套的旧对方档记忆（`push.choices.masters_read`，connections 不导入 push）。
cowork_push_company_rules_several = ["pearnly_cowork.companies.rules.several_for_push"]
cowork_account_masters_read = ["pearnly_cowork.push.choices.masters_read"]
# 自动推送档位（数字会计员第 3 期第 3、5 条）：这份账套所属公司此刻的档位与最近一次合格回读覆盖的期间；按这张单日期该推往哪份
# 账套（T1 同一判据，自动推前的核对用）。push 域不导入 companies；取不到按 L0、按「选不出」。
cowork_push_company_tier = ["pearnly_cowork.companies.automation.tier_for_push"]
# 「本公司」（12-14）：这次业务所属公司的税号与名称——识别判完整税票与本方名称、推送准备与派发核对、CC 对话判方向共用
# （`access.own_company`）；ocr / push / assistant 不导入 companies，取不到用工作空间的。
cowork_own_company = ["pearnly_cowork.companies.tasks.own_identity"]
cowork_reported_tax = ["pearnly_cowork.companies.tasks.reported_tax"]
# 「剩下的那本」（D-222）：公司用的是另一本、那本不在了，选账套的地方不替人选上它（`connections.left_over`）；connections 不导入 companies。
cowork_left_over_books = ["pearnly_cowork.companies.left_over.keys"]
cowork_push_day_books = ["pearnly_cowork.companies.automation.day_books"]
# 账套记忆定的科目、现 / 赊、对方档要最近连续 3 张有证据的同值：凭记忆推出去的单在合格回读里覆盖、整张没被改才算
# （审查处理 10-16；10-17 推广到现 / 赊与对方档）。
cowork_push_readback_marks = ["pearnly_cowork.companies.automation.readback_marks"]
# 自动推的单写入核不上：这家立刻降到 L0（第 8 条，推送回执调用）。
cowork_push_verify_mismatch = ["pearnly_cowork.companies.automation.on_mismatch"]
# 回读处理完按这期统计升降档位（第 8 条，`readback.service._process` 结束时）；统计用的回读变化由 readback 提供（第 7 条）。
# readback 与 companies 互不导入。
cowork_readback_ready = ["pearnly_cowork.companies.automation.on_readback"]
cowork_company_month_changes = ["pearnly_cowork.readback.service.month_changes"]
# 推送回读（CC 的 written.company_rules）：推送时用上的公司规则现在还在不在、值改没改（`companies.rules.values_now`）。
cowork_push_company_choices_saved = ["pearnly_cowork.companies.rules.values_now"]
# 定时任务的提醒 / 完成简报属于哪家公司（点开到这家的主档页）：folder_intake 不导入 companies（反过来依赖）。
cowork_rules_company = ["pearnly_cowork.companies.service.company_of_rules"]
# 定时任务跟随公司当年账套（T1）：保存任务时所选账套属于哪家主档（与分店），到点按单据日期取这家公司覆盖那天的账套
# （`folder_intake.follow`）；folder_intake 不导入 companies（反过来依赖）。
cowork_task_company = ["pearnly_cowork.companies.tasks.company_of"]
cowork_task_book_picked = ["pearnly_cowork.companies.provider.remember_picked"]
cowork_task_books = ["pearnly_cowork.companies.tasks.books_of"]
# 对话的账套选择器里选了「剩下的那本」：记下这一年用它（`companies.provider.remember_ledger`，D-222）；companies 不导入 history。
cowork_company_renamed = ["pearnly_cowork.history.document_policy.company_renamed"]
cowork_remember_policy = ["pearnly_cowork.history.document_policy.record"]
# Express 池里各台电脑此刻在不在线、版本（`connections.pool.presence`，账套主档要不要请电脑读、会不会要升级）：电脑与
# 密钥归 companion，connections 不导入它（ADR-021）。
cowork_pool_presence = ["pearnly_cowork.companion.credentials.pool_peers"]
# 同一台电脑的旧记录改挂到它已认领的记录上（`companion.devices`）：按电脑记的读文件夹任务、在途文件、公司文件夹一并转过去
# （ADR-021 第 4 批；companion 不导入文件夹域），冻结给旧记录、还没写完的定时任务推送记录也改由新记录写（10-16 审查）
cowork_reader_device_moved = ["pearnly_cowork.folder_intake.readers.moved",
                              "pearnly_cowork.push.native.service.reroute"]
# 一台电脑要退役（「电脑」列表移除、没人认领的旧电脑密钥用完）：冻结给它、还在排队的定时任务推送记录转人工（`push.no_writer`），
# 不永远排着（ADR-021 第 51、53 条，10-16 审查）
# 远程控制（ADR-030）：Cowork 的电脑走连接通道
pearnly_remote_channel = "pearnly_cowork.companion.remote"

cowork_device_retiring = ["pearnly_cowork.push.native.service.release_route"]
# 一台电脑在一条连接上断开（CC 桌面版「断开连接」，电脑没退役）：钉给它、还在排队的代录单转人工，不永远排着（12-22）
cowork_device_left = ["pearnly_cowork.push.native.service.release_operators"]
# 推送记录由哪台电脑写入（`written_by_device` → 电脑名，ADR-021 第 6 批：CC 列推送结果 / 单据详情的 ``written.writer``）：
# 电脑归 companion，push 不导入它
cowork_device_labels = ["pearnly_cowork.companion.devices.labels"]
# 收入对账（`reconciliation.income_recon_service.known_numbers`）：票面号与 Express 单号不同的已推单据（票号超长，CC 桌面版给销项单
# 自编号，2026-10-20 教程录制），按推送记录里的两个号配；reconciliation 不导入 push
cowork_recon_known_numbers = ["pearnly_cowork.push.application.service.known_numbers"]
# LINE 识别后按行追问存货对照（11-06 按行选物料）：推送侧的取行 / 标题 / 记答案 / 搜存货（`line.items` 不导入推送域）
cowork_line_items = ["pearnly_cowork.push.application.line_items"]

pearnly_worker_preload = [
    "pearnly_cowork.recon_center.jobs",
    "pearnly_cowork.recon_center.document_ocr",
    "pearnly_cowork.recon_center.vat_check",
    "pearnly_cowork.recon_center.sheets",
    "pearnly_cowork.recon_center.waiting",
    "pearnly_cowork.recon_center.slots",
    "pearnly_cowork.recon_center.rerun",
    "pearnly_cowork.pearnly_cowork.doctype.cowork_bank_reconciliation.cowork_bank_reconciliation",
    "pearnly_cowork.ocr.enterprise.text_layer",
    "pearnly_cowork.push.mrerp.runner",
    "pearnly_cowork.work.reminders",
    "pdfminer.high_level",
]

# 代录 Express（共用层 pearnly_core.express_operator，评估 docs/work/2026-10-26-express-operator-product-评估.md）：CC 里「代录」
# 列这家公司「等着录入」的识别单据，交单走推送同一条路、载荷加代录标记（载荷 16），派给选定的电脑。
pearnly_express_operator = {
    "allowed": "pearnly_cowork.assistant.operator_source.allowed",
    "sources": "pearnly_cowork.assistant.operator_source.sources",
    # 这个月以外还等着录的单按月计数（代录计划这个月为空时 CC 说清、问要不要改月份，A 线 11-15）
    "elsewhere": "pearnly_cowork.assistant.operator_source.elsewhere",
    "precheck": "pearnly_cowork.assistant.operator_source.precheck",
    # 同一张票已写进 Express 的（对话里交票时每次取卡都问，不做整套预检，12-23）
    "written": "pearnly_cowork.assistant.operator_source.written",
    # 这几张各是哪张票：同一批里有两张相同、另一张还在代录任务里没交的，共用层照它认（D-209）
    "tickets": "pearnly_cowork.assistant.operator_source.tickets",
    "intake": "pearnly_cowork.assistant.operator_source.intake",
    "uploads": "pearnly_cowork.assistant.operator_source.uploads",
    "regroup": "pearnly_cowork.assistant.operator_source.regroup",
    "submit": "pearnly_cowork.assistant.operator_source.submit",
    "target": "pearnly_cowork.assistant.operator_source.target",
    # 账本不能代录的公司（MR.ERP）：不建代录任务、不出业务入口、不收文件、不交单（12-22）
    "unavailable": "pearnly_cowork.assistant.operator_source.unavailable",
    # 代录中途断了、在 Express 里留下的空单头（D-19：补问卡给【作废】）
    "left_empty": "pearnly_cowork.assistant.operator_source.left_empty",
    "status": "pearnly_cowork.assistant.operator_source.status",
    # 点停止：还没被电脑领走的推送当场撤回（12-22）
    "withdraw": "pearnly_cowork.assistant.operator_source.withdraw",
    "resolve": "pearnly_cowork.assistant.operator_source.resolve",
    "pending": "pearnly_cowork.assistant.operator_source.pending_documents",
    # 没录成的原因给模型的那句话（express_operator_status，测试机1 11-12：模型把原因码原样说给用户）
    "reason_text": "pearnly_cowork.push.export_facts.reason_text",
    # 任务排着等电脑时在等的本人电脑名称（页面「等待电脑 · 名称」，A 线 11-12）
    "waiting_on": "pearnly_cowork.assistant.operator_source.waiting_on",
    # 本人电脑此刻能不能写（没电脑 / 够不到 / 只有同事在线 / 关着 → 已有原因码，经 reason_text 出话；11-16 H 组）
    "computer_state": "pearnly_cowork.assistant.operator_source.computer_state",
}

# 写账前置判定（共用层 pearnly_core.write_precheck，评估 docs/work/2026-11-04-precheck-card.md）：开始前确认卡片的取数、作答与
# 待处理里停着的单记下后重推；直写、代录、定时任务、自动推同一次判定。
pearnly_write_precheck = {
    "allowed": "pearnly_cowork.assistant.operator_source.allowed",
    "check": "pearnly_cowork.assistant.precheck_source.check",
    "remember": "pearnly_cowork.assistant.precheck_source.remember",
    "search": "pearnly_cowork.assistant.precheck_source.search",
    "resume": "pearnly_cowork.assistant.precheck_source.resume",
}

# 录过的票先核账本（共用入口 `pearnly_core.ledger_tickets.check_present`，A 线 11-11）：Express 经本产品自己的 CC 桌面版请求通道；
# MR.ERP 一侧按本产品的连接直读 MR.ERP 列表（D 线 11-11，`push.mrerp.ledger_check`）
pearnly_ledger_check = {"express": "pearnly_cowork.readback.ledger_check.check",
                        "mrerp": "pearnly_cowork.push.mrerp.ledger_check.check"}

# 引导声明（总设计 docs/work/2026-11-14-cc-guided-master-design.md 2.2）：每项业务一份声明，共用引擎 `pearnly_core.assistant.guide` 据此出菜单与卡
pearnly_guides = ["pearnly_cowork.assistant.guides.GUIDES", "pearnly_cowork.assistant.guided.readback.GUIDES",
                  "pearnly_cowork.assistant.guided.recon.GUIDES", "pearnly_cowork.assistant.guided.vat.GUIDES",
                  "pearnly_cowork.assistant.guided.pos.GUIDES", "pearnly_cowork.assistant.guided.wht.GUIDES",
                  "pearnly_cowork.assistant.guided.stocktake.GUIDES", "pearnly_cowork.assistant.guided.company.GUIDES",
                  "pearnly_cowork.assistant.guided.pending.GUIDES", "pearnly_cowork.assistant.guided.work.GUIDES",
                  "pearnly_cowork.assistant.guided.folder_task.GUIDES"]

# 站外 LINE 表面随部署同步（pearnly_core.line_surfaces；deploy-run.sh 的 surfaces 步骤逐站对照、有漂移才发布、发布后回读）
pearnly_line_surfaces = [{"product": "cowork", "module": "pearnly_cowork.line.menu_surface"}]
