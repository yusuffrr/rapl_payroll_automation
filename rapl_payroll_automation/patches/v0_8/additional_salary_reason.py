# Copyright (c) 2026, RAPL and contributors
"""Additional Salary > Reason (custom_reason).

The Attendance Console's "+ Deduction" requires it for every hand-added
deduction (penalty, canteen, damage...), so a worker who asks why can be told.
Shown on the form after Amount; not copied when a document is duplicated.

Idempotent: create_custom_fields() skips a field that already exists.
"""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	create_custom_fields(
		{
			"Additional Salary": [
				{
					"fieldname": "custom_reason",
					"label": "Reason",
					"fieldtype": "Small Text",
					"insert_after": "amount",
					"no_copy": 1,
					"description": "Why this amount is added or deducted. Required for deductions added from the Attendance Console.",
				},
			]
		},
		update=True,
	)
