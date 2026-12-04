# Copyright (c) 2026, RAPL and contributors
"""Shift Type > OT starts after (minutes) (custom_ot_minimum_minutes).

Per shift, the minutes past the shift's end before overtime counts on a
working day. Blank / 0 = RAPL Payroll Automation Settings > OT minimum minutes
(45). Example: 10 on a 09:30-20:00 shift. Once past it, OT is counted from the
shift's end, as with the Settings value.

Idempotent: create_custom_fields() skips a field that already exists.
"""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	create_custom_fields(
		{
			"Shift Type": [
				{
					"fieldname": "custom_ot_minimum_minutes",
					"label": "OT starts after (minutes)",
					"fieldtype": "Int",
					"insert_after": "end_time",
					"non_negative": 1,
					"description": (
						"Minutes past the end time before overtime counts on a working day; "
						"OT is then counted from the end time. Blank or 0 = RAPL Payroll "
						"Automation Settings (45)."
					),
				},
			]
		},
		update=True,
	)
