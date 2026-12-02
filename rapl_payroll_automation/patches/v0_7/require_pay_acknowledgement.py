# Copyright (c) 2026, RAPL and contributors
"""Pay Acknowledgement Register is compulsory from November 2026 salaries.

Sets RAPL Payroll Automation Settings > Pay acknowledgement required from to
1 November 2026 unless someone already chose a date. Clear the field to switch
the check off.
"""

import frappe

SETTINGS = "RAPL Payroll Automation Settings"


def execute():
	if not frappe.db.get_single_value(SETTINGS, "pay_ack_required_from"):
		frappe.db.set_single_value(SETTINGS, "pay_ack_required_from", "2026-11-01")
