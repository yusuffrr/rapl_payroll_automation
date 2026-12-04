app_name = "rapl_payroll_automation"
app_title = "Rinix HR"
app_publisher = "Rinix Automation Pvt Ltd"
app_description = (
	"Unified HR app for RAPL: Overtime, Late Mark, Half Day and Early Exit payroll "
	"automation, monthly attendance export, and Employee Advance outstanding tracking. "
	"Built on Frappe HRMS (version-16)."
)
app_email = "admin@rinix.example"
app_license = "mit"

# This app reads/writes Employee, Attendance, Shift Type, Leave Type, Salary
# Slip, Salary Component, Additional Salary, Salary Structure Assignment,
# Employee Advance, Expense Claim, Payment Entry, Journal Entry --
# all from ERPNext/HRMS. Both must be installed first.
required_apps = ["erpnext", "hrms"]

# Doc events -----------------------------------------------------------------
# Attendance: Late Mark bands, Half Day (arrival past the last configured band
#   OR pre-cutoff exit), Sunday/holiday guard (Holiday-List-driven), paid-leave
#   guard.
# Salary Slip: two hooks --
#   before_validate: pre-fetches Overtime + Conveyance totals into
#     custom_overtime_for_pt / custom_conveyance_for_deductions -- reference/
#     audit fields on the slip only.
#   validate: runs AFTER Salary Slip's own calculate_net_pay() completes and
#     overwrites PF/PT/ESI deduction amounts in plain Python.
#     NOTE: this is LIVE whenever pf_salary_component / pt_salary_component /
#     esi_salary_component are filled in RAPL Payroll Automation Settings --
#     and the form marks all three required (defaults PF / Professional Tax /
#     ESI), so any save of Settings fills them. A blank field makes that one
#     component a no-op. Changing these fields changes live payroll figures;
#     review salary_slip_hooks.py first. (An older comment here said the hook
#     was inert; that stopped being true when the fields became required.)
# Employee Advance + the four documents that move money against it: maintain
#   the custom_outstanding_balance field (paid - claimed - returned).
#   Migrated from frappe_attachment_plus; logic unchanged.
doc_events = {
	"Attendance": {
		"validate": "rapl_payroll_automation.api.attendance_automation.apply_attendance_deduction_logic",
	},
	"Salary Slip": {
		"before_validate": "rapl_payroll_automation.api.salary_slip_hooks.set_precomputed_fields",
		"validate": "rapl_payroll_automation.api.salary_slip_hooks.correct_statutory_deductions",
		# Pay Acknowledgement Register (api/pay_acknowledgement.py): no slip is
		# submitted unless the worker signed for exactly its net pay.
		"before_submit": "rapl_payroll_automation.api.pay_acknowledgement.before_salary_slip_submit",
		"on_submit": "rapl_payroll_automation.api.pay_acknowledgement.on_salary_slip_submit",
		"on_cancel": "rapl_payroll_automation.api.pay_acknowledgement.on_salary_slip_cancel",
	},
	"Employee Advance": {
		"validate": "rapl_payroll_automation.api.employee_advance.update_outstanding_balance",
		"on_update_after_submit": "rapl_payroll_automation.api.employee_advance.update_outstanding_balance",
	},
	"Payment Entry": {
		"on_submit": "rapl_payroll_automation.api.employee_advance.update_outstanding_balance_from_payment_entry",
		"on_cancel": "rapl_payroll_automation.api.employee_advance.update_outstanding_balance_from_payment_entry",
	},
	"Expense Claim": {
		# order-cost rollout, step 6: link claim lines to their order's Project
		"validate": "rapl_payroll_automation.api.order_costs.expense_claim_validate",
		"on_submit": [
			"rapl_payroll_automation.api.employee_advance.update_outstanding_balance_from_expense_claim",
			"rapl_payroll_automation.api.order_costs.expense_claim_on_change",
		],
		"on_cancel": [
			"rapl_payroll_automation.api.employee_advance.update_outstanding_balance_from_expense_claim",
			"rapl_payroll_automation.api.order_costs.expense_claim_on_change",
		],
	},
	# order-cost rollout, step 6: trips linked to orders; ticket Purchase Invoices
	"Travel Request": {
		"validate": "rapl_payroll_automation.api.order_costs.travel_request_validate",
		"on_submit": "rapl_payroll_automation.api.order_costs.travel_request_on_change",
		"on_cancel": "rapl_payroll_automation.api.order_costs.travel_request_on_change",
	},
	"Purchase Invoice": {
		"validate": "rapl_payroll_automation.api.order_costs.purchase_invoice_validate",
	},
	"Journal Entry": {
		"on_submit": "rapl_payroll_automation.api.employee_advance.update_outstanding_balance_from_journal_entry",
		"on_cancel": "rapl_payroll_automation.api.employee_advance.update_outstanding_balance_from_journal_entry",
	},
	"Additional Salary": {
		"on_submit": "rapl_payroll_automation.api.employee_advance.update_outstanding_balance_from_additional_salary",
		"on_cancel": "rapl_payroll_automation.api.employee_advance.update_outstanding_balance_from_additional_salary",
	},
	# Payroll Entry named after the month it pays (api/payroll_entry_naming.py).
	"Payroll Entry": {
		"autoname": "rapl_payroll_automation.api.payroll_entry_naming.autoname",
	},
	# Employee > Monthly Gross Salary / Basic / HRA / Salary Structure / CTC are
	# read-only copies of the assignment in force (api/salary_sync.py).
	# Stored attendance kept current when a rule's input changes
	# (api/auto_recalc.py): recalculated in the background, open months only.
	"Shift Type": {
		"on_update": "rapl_payroll_automation.api.auto_recalc.on_shift_type_update",
	},
	"Shift Assignment": {
		"on_submit": "rapl_payroll_automation.api.auto_recalc.on_shift_assignment_change",
		"on_cancel": "rapl_payroll_automation.api.auto_recalc.on_shift_assignment_change",
		"on_update_after_submit": "rapl_payroll_automation.api.auto_recalc.on_shift_assignment_change",
	},
	"RAPL Payroll Automation Settings": {
		"on_update": "rapl_payroll_automation.api.auto_recalc.on_settings_update",
	},
	"Holiday List": {
		"on_update": "rapl_payroll_automation.api.auto_recalc.on_holiday_list_update",
	},
	"Employee": {
		"on_update": "rapl_payroll_automation.api.auto_recalc.on_employee_update",
	},
	"Salary Structure Assignment": {
		# A structure that reads PF / ESI / PT from the assignment, none ticked:
		# warn (right for Scheme / Cash, a slip otherwise).
		"validate": "rapl_payroll_automation.api.statutory_ticks.warn_missing_ticks",
		"on_submit": "rapl_payroll_automation.api.salary_sync.on_assignment_change",
		"on_cancel": "rapl_payroll_automation.api.salary_sync.on_assignment_change",
	},
}

scheduler_events = {
	# A raise dated today reaches Employee > Monthly Gross Salary / Basic / HRA / CTC.
	"daily": ["rapl_payroll_automation.api.salary_sync.sync_all"],
}

# Assets ---------------------------------------------------------------------
# Shared stylesheet for the Employee Attendance statement and the Attendance
# Console. Both render the same table shape, so the colour meanings (amber =
# late mark, red = money out, green = money in) must be defined in one place.
# MUST end in .bundle.css. Verified in frappe/esbuild/esbuild.js: the builder
# only discovers public/**/*.bundle.{js,ts,css,...}, and jinja_globals
# .bundled_asset() only rewrites a path containing ".bundle.". A plain
# public/css/x.css is never compiled and never reaches assets.json, so the
# stylesheet silently never loads and the page renders unstyled.
app_include_css = "rapl_attendance.bundle.css"

# Form scripts (order-cost rollout, step 6).
# employee_advance.js replaces Client Script "Employee Advance, Partial Payment Entry enabler".
doctype_js = {
	"Employee": "public/js/employee.js",
	"Payroll Entry": "public/js/payroll_entry.js",
	"Employee Advance": "public/js/employee_advance.js",
	"Travel Request": "public/js/travel_request.js",
}
doctype_list_js = {
	"Travel Request": "public/js/travel_request_list.js",
}

# Fixtures ---------------------------------------------------------------
# Filtered by explicit dt + fieldname rather than by module. The previous
# hrms_custom app filtered Custom Field on module = "Hrms Custom", but its
# only module was "Hrms Custom Attendance", so the filter matched nothing and
# no field was ever exported.
#
# These fields are created via Customize Form on the target site; listing them
# here means `bench --site [site] export-fixtures` captures them for
# redeployment. Adding this block does not change anything on migrate.
fixtures = [
	{
		"dt": "Custom Field",
		"filters": [
			[
				"name",
				"in",
				[
					"Attendance-custom_late_mark_band",
					"Attendance-custom_overtime",
					"Attendance-custom_overtime_hours",
					"Attendance-custom_overtime_manual",
					"Attendance-custom_late_mark_manual",
					"Attendance-custom_status_manual",
					"Attendance-custom_attendance_type",
					"Employee-custom_ot",
					"Employee-custom_ot_hours_divisor",
					"Employee-custom_monthly_salary",
					"Employee-custom_salary_structure",
					"Employee-custom_pf",
					"Employee-custom_pt",
					"Employee-custom_esi",
					"Salary Slip-custom_overtime_for_pt",
					"Salary Slip-custom_conveyance_for_deductions",
					"Salary Slip-custom_overtime_rate",
					"Salary Slip-custom_overtime_hours",
					"Employee Advance-custom_outstanding_balance",
					"Additional Salary-custom_reason",
					"Shift Type-custom_ot_minimum_minutes",
					"Employee-custom_flexible_hours",
					"Salary Structure Assignment-custom_pf_applicable",
					"Salary Structure Assignment-custom_esi_applicable",
					"Salary Structure Assignment-custom_pt_applicable",
					"Shift Type-custom_early_exit_before",
				],
			]
		],
	},
]
