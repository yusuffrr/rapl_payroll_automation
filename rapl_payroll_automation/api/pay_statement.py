# Copyright (c) 2026, RAPL and contributors
"""Printable pay statement for one employee and month, from the Attendance
Console: every day's attendance plus the full Compute net pay breakdown.

Nothing is stored. The figures are computed exactly as Compute net pay does
(same in-memory Salary Slip, same pending OT / late mark / advance amounts the
Console passes), so the printout equals what HR sees on screen. The worker's
signature is taken on the Pay Acknowledgement Register, not on this page.
"""

import frappe
from frappe.utils import flt, getdate

from rapl_payroll_automation.api.pay_acknowledgement import attendance_figures, hhmm


def _hm(value):
	"""'2026-11-02 09:41:22' -> '09:41'."""
	if not value:
		return ""
	return str(value).split(" ")[-1][:5]


def day_code(row):
	"""Short status for a build_month_rows() row (only submitted attendance counts)."""
	if not row.get("in_service", True):
		return ""
	att = row.get("attendance")
	if att and att.get("docstatus") == 1:
		return {"Present": "P", "Absent": "A", "Half Day": "HD", "On Leave": "L",
				"Work From Home": "WFH"}.get(att.get("status"), att.get("status") or "")
	if row.get("is_holiday"):
		return "WO" if row.get("is_weekly_off") else "H"
	if row.get("is_future"):
		return ""
	return "NR"


def day_line(row):
	att = row.get("attendance") or {}
	live = att.get("docstatus") == 1
	note = ""
	if live and att.get("leave_type"):
		note = att.get("leave_type")
	elif row.get("is_holiday") and not row.get("is_weekly_off"):
		note = row.get("holiday_description") or "Holiday"
	elif not row.get("in_service", True):
		note = "Not in service"
	return {
		"date": str(row["date"]),
		"day": row.get("day_label") or "",
		"code": day_code(row),
		"in": _hm(att.get("in_time")) if live else "",
		"out": _hm(att.get("out_time")) if live else "",
		"hours": hhmm(att.get("working_hours")) if live and att.get("working_hours") else "",
		"ot": hhmm(day_ot_hours(att)) if live and day_ot_hours(att) else "",
		"late": (att.get("late_mark_band") or "") if live else "",
		"note": note,
	}


def day_ot_hours(att):
	"""The day's OT exactly as the Console shows it and the OT draft pays it:
	worked out from the punches and the day's shift (or the hand-set value),
	not the figure stored on the Attendance -- that one is only refreshed by
	Recalculate, so after a shift change it was still the old shift's OT."""
	if att.get("overtime_seconds") is not None:
		return flt(att.get("overtime_seconds")) / 3600
	return flt(att.get("overtime_hours"))


@frappe.whitelist()
def get_pay_statement(employee, start_date, end_date, overtime=0, late_mark=0, advance=0):
	from rapl_payroll_automation.api.attendance_console import compute_net_pay
	from rapl_payroll_automation.api.attendance_data import (
		build_month_rows,
		get_band_definitions,
		summarise,
	)
	from rapl_payroll_automation.api.payroll_automation_utils import get_automation_settings

	pay = compute_net_pay(employee, start_date, end_date, overtime, late_mark, advance)   # checks HR access
	if pay.get("error"):
		frappe.throw(pay["error"])

	settings = get_automation_settings()
	start, end = getdate(start_date), getdate(end_date)
	month = build_month_rows(employee, start, end, settings)
	bands = [b["label"] for b in get_band_definitions(settings)]
	figures = attendance_figures(summarise(month["rows"], settings), bands)

	emp = frappe.db.get_value(
		"Employee", employee,
		["employee_name", "designation", "department", "date_of_joining", "relieving_date", "company"],
		as_dict=True,
	) or {}
	return {
		"employee": employee,
		"employee_name": emp.get("employee_name"),
		"designation": emp.get("designation"),
		"department": emp.get("department"),
		"company": emp.get("company"),
		"start_date": str(start),
		"end_date": str(end),
		"month_label": start.strftime("%B %Y"),
		"days": [day_line(r) for r in month["rows"]],
		"attendance": {
			"present": figures["present"], "half_days": figures["half_days"], "absent": figures["absent"],
			"late_marks": figures["late_marks"],
			"bands": [{"label": b, "count": figures["bands"].get(b, 0)} for b in bands],
			"ot": hhmm(figures["ot_hours"]),
		},
		"pay": pay,
	}
