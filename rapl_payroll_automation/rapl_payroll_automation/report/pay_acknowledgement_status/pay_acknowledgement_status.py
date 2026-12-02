# Copyright (c) 2026, RAPL and contributors
"""One month's Pay Acknowledgement Register, row by row: who signed, for how
much, what was corrected or disputed, and whether the Salary Slip pays exactly
what they signed for."""

import frappe
from frappe.utils import add_months, get_first_day, getdate

from rapl_payroll_automation.api.pay_acknowledgement import REGISTER, ROW, register_for

ORDER = {"Changed after signing": 0, "Disputed": 1, "Pending": 2, "Signed": 3, "Exempt": 4}


def execute(filters=None):
	filters = frappe._dict(filters or {})
	start = get_first_day(getdate(filters.get("month") or add_months(getdate(), -1)))
	columns = [
		{"fieldname": "state", "label": "Acknowledgement", "fieldtype": "Data", "width": 160},
		{"fieldname": "employee", "label": "Employee", "fieldtype": "Link", "options": "Employee", "width": 90},
		{"fieldname": "employee_name", "label": "Name", "fieldtype": "Data", "width": 170},
		{"fieldname": "signed_net_pay", "label": "Signed for", "fieldtype": "Currency", "width": 110},
		{"fieldname": "slip_net_pay", "label": "Slip pays", "fieldtype": "Currency", "width": 110},
		{"fieldname": "salary_slip", "label": "Salary Slip", "fieldtype": "Link", "options": "Salary Slip", "width": 150},
		{"fieldname": "correction", "label": "Correction", "fieldtype": "Data", "width": 220},
		{"fieldname": "note", "label": "Dispute / exempt note", "fieldtype": "Data", "width": 240},
		{"fieldname": "signed_at", "label": "Marked at", "fieldtype": "Datetime", "width": 140},
		{"fieldname": "signed_by", "label": "Marked by", "fieldtype": "Link", "options": "User", "width": 140},
	]
	reg = register_for(start)
	if not reg:
		return columns, [], f"No Pay Acknowledgement Register for {start.strftime('%B %Y')} yet."

	visible = set(frappe.get_list("Employee", pluck="name", limit_page_length=0))
	rows = []
	for r in frappe.get_all(ROW, filters={"parent": reg.name, "parenttype": REGISTER},
							fields=["*"], order_by="idx asc"):
		if r.employee not in visible:
			continue
		state = "Changed after signing" if r.slip_check == "Changed after signing" else (r.status or "Pending")
		rows.append({
			"state": state, "employee": r.employee, "employee_name": r.employee_name,
			"signed_net_pay": r.signed_net_pay if r.status == "Signed" else None,
			"slip_net_pay": r.slip_net_pay if r.salary_slip else None, "salary_slip": r.salary_slip,
			"correction": r.correction, "note": r.dispute_note or r.exempt_reason,
			"signed_at": r.signed_at, "signed_by": r.signed_by,
		})
	if filters.get("state"):
		rows = [x for x in rows if x["state"] == filters.state]
	rows.sort(key=lambda x: (ORDER.get(x["state"], 9), x["employee"]))

	counts = {}
	for x in rows:
		counts[x["state"]] = counts.get(x["state"], 0) + 1
	summary = [
		{"label": k, "value": counts.get(k, 0), "datatype": "Int",
		 "indicator": {"Signed": "Green", "Disputed": "Orange", "Changed after signing": "Red"}.get(k, "Blue")}
		for k in ORDER
	]
	message = f"Register: {reg.name} ({'submitted' if reg.docstatus == 1 else 'signing in progress'})"
	return columns, rows, message, None, summary
