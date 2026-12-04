# Copyright (c) 2026, RAPL and contributors
#
# Salary Slip hook (registered in hooks.py):
#   before_validate -> set_precomputed_fields
#
# PF / ESI / PT are calculated ONLY by the salary structure formulas (RAPL's
# rule, confirmed Dec 2026: PF 12% of Basic capped at 3,000; ESI / PT as in
# the structures). Which of them apply is decided by each deduction row's
# condition: on structures from Dec 2026 the PF / ESI / PT ticks on the
# Salary Structure Assignment (api/statutory_ticks.py), on older ones the
# Employee ticks.
#
# Until 0.11.3 this module also recalculated PF / ESI / PT in Python with a
# DIFFERENT rule (PF capped at 1,800 on Basic + Conveyance; ESI / PT on
# Basic + HRA + Conveyance + OT, statutory numbers hard-coded). It only ran
# once three component fields in Settings were filled, which never happened
# on the live site, and hard-coded statutory figures go stale silently. It
# was removed so the structures are the only place these rules live: a rule
# change is a new structure assigned from the date it applies.

from rapl_payroll_automation.api.payroll_automation_utils import (
	get_additional_salary_total,
	get_automation_settings,
)


def set_precomputed_fields(doc, method):
	"""before_validate -- fills two reference fields on the slip (OT and
	Conveyance paid through Additional Salary). Shown for audit only; no
	formula or code reads them."""
	if not doc.employee or not doc.start_date or not doc.end_date:
		return

	settings = get_automation_settings()

	doc.custom_overtime_for_pt = get_additional_salary_total(
		doc.employee, settings.overtime_salary_component, doc.start_date, doc.end_date
	)
	doc.custom_conveyance_for_deductions = get_additional_salary_total(
		doc.employee, "Conveyance", doc.start_date, doc.end_date
	)
