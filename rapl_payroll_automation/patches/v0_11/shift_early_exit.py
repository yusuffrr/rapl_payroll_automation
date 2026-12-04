# Copyright (c) 2026, RAPL and contributors
"""Shift Type > Early exit before (custom_early_exit_before).

Leaving before this time makes the day a Half Day (early exit) for anyone on
the shift, e.g. 18:30 on a 09:30-19:30 shift. Blank = RAPL Payroll Automation
Settings > Early Exit Cutoff (17:00), as before. Idempotent.
"""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	create_custom_fields(
		{
			"Shift Type": [
				{
					"fieldname": "custom_early_exit_before",
					"label": "Early exit before",
					"fieldtype": "Time",
					"insert_after": "custom_ot_minimum_minutes",
					"description": "Check-out before this time makes the day a Half Day (early exit). "
								   "Blank = RAPL Payroll Automation Settings > Early Exit Cutoff.",
				},
			]
		},
		update=True,
	)
