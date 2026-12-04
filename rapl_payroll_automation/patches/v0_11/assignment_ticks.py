# Copyright (c) 2026, RAPL and contributors
"""PF / ESI / PT ticks move to the Salary Structure Assignment (Dec 2026).

* Salary Structure Assignment > PF / ESI / PT applicable
  (custom_pf_applicable / custom_esi_applicable / custom_pt_applicable).
* Employee > PF / ESI / PT become read-only: copied from the assignment in
  force (api/salary_sync.py), changed with Employee > Change salary / ticks.
* RAPL Payroll Automation Settings > PF / ESI / PT on assignment from =
  2026-12-01 (only if empty).

The salary structures that read the new ticks are created by console script
12; until then nothing changes. Idempotent.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

SETTINGS = "RAPL Payroll Automation Settings"


def execute():
	ssa_meta = frappe.get_meta("Salary Structure Assignment")
	anchor = "variable" if ssa_meta.has_field("variable") else "base"
	fields = []
	for fieldname, label in (
		("custom_pf_applicable", "PF applicable"),
		("custom_esi_applicable", "ESI applicable"),
		("custom_pt_applicable", "PT applicable"),
	):
		fields.append({
			"fieldname": fieldname,
			"label": label,
			"fieldtype": "Check",
			"default": "0",
			"insert_after": anchor,
			"in_list_view": 0,
			"description": "Deducted on salary slips from this assignment's From Date "
						   "(salary structures that read assignment ticks).",
		})
		anchor = fieldname
	create_custom_fields({"Salary Structure Assignment": fields}, update=True)

	for fieldname in ("custom_pf", "custom_esi", "custom_pt"):
		name = frappe.db.get_value("Custom Field", {"dt": "Employee", "fieldname": fieldname})
		if not name:
			continue
		cf = frappe.get_doc("Custom Field", name)
		cf.read_only = 1
		cf.description = ("Copy of the current Salary Structure Assignment. Change it with "
						  "Change salary / ticks (top of this form).")
		cf.save()

	if frappe.get_meta(SETTINGS).has_field("statutory_ticks_from") and \
			not frappe.db.get_single_value(SETTINGS, "statutory_ticks_from"):
		frappe.db.set_single_value(SETTINGS, "statutory_ticks_from", "2026-12-01")
