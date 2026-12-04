# Copyright (c) 2026, RAPL and contributors
"""Employee > Flexible hours (custom_flexible_hours).

For someone with no fixed schedule, e.g. a driver called out whenever a car
is needed. The attendance rules then set no late mark and no automatic Half
Day or early exit for them; check-ins are still recorded, and a Half Day
chosen by hand still costs half a day. OT stays as their OT tick says
(normally off, entered by hand).

Idempotent: create_custom_fields() skips a field that already exists.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	meta = frappe.get_meta("Employee")
	field = {
		"fieldname": "custom_flexible_hours",
		"label": "Flexible hours (no automatic late mark / half day)",
		"fieldtype": "Check",
		"default": "0",
		"description": (
			"No fixed schedule (e.g. a driver). Late marks, automatic Half Day and early exit "
			"are not applied; check-ins are still recorded. Usually with OT unticked, so OT "
			"is entered by hand in the Attendance Console."
		),
	}
	for anchor in ("custom_ot_hours_divisor", "custom_ot"):
		if meta.has_field(anchor):
			field["insert_after"] = anchor
			break
	create_custom_fields({"Employee": [field]}, update=True)
