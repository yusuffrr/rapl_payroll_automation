# Copyright (c) 2026, RAPL and contributors
"""RAPL Payroll Automation Settings > Holiday OT hours without punches = 8.

A weekly off or holiday marked Present with no check-in and no check-out (a
site day, e.g. ATI) now earns this many OT hours. The field's default only
applies to a new Settings record, so set it here once on existing sites.
Change it in Settings; 0 switches it off.
"""

import frappe

SETTINGS = "RAPL Payroll Automation Settings"


def execute():
	if not frappe.db.get_single_value(SETTINGS, "holiday_ot_hours_without_punches"):
		frappe.db.set_single_value(SETTINGS, "holiday_ot_hours_without_punches", 8)
