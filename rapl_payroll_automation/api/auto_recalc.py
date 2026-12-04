# Copyright (c) 2026, RAPL and contributors
"""Keep the stored attendance figures current on their own.

Every Attendance carries what the rules decided for it -- late-mark band,
Half Day, early exit, OT hours. Late Mark Processing pays from those stored
values; the OT draft and the Console work OT out again from the punches. When
something the rules depend on changed (a shift's times, an assignment, a
setting, an employee's OT tick, a holiday), the stored values stayed as they
were until someone ran Recalculate in the Console -- so screens disagreed and
late marks could be cut on the old rule while OT was paid on the new one.

Now each such change queues a background recalculation of the affected
attendance, the same as the Console's Recalculate (apply_edits with no
edits), so stored and worked-out values agree again within moments:

  Shift Type saved, times / OT minutes / early-exit changed
                            -> days on that shift (and on no shift, if it is
                               the reference shift in Settings)
  Shift Assignment submitted / cancelled / end date changed
                            -> that employee's days: their shift is set from
                               the assignments, then recalculated
  Settings saved, a rule changed (bands, cutoffs, OT minimum, holiday OT,
  unpaid break, reference shift)   -> everyone
  Employee saved, OT tick / Flexible hours / Holiday List changed
                            -> that employee
  Holiday List saved        -> everyone on it (by Employee or Company)

Only OPEN months are touched: the window starts two months back, and a day
whose OT or late marks are already in submitted processing is skipped by
apply_edits itself (it asks for confirmation, which a background job never
gives). Hand-set values (pins) stay as set. Each job ends with a summary in
the Error Log only if something failed.
"""

import frappe
from frappe.utils import add_months, get_first_day, getdate, today

SETTINGS = "RAPL Payroll Automation Settings"
SHIFT_FIELDS = ("start_time", "end_time", "custom_ot_minimum_minutes", "custom_early_exit_before")
SETTINGS_FIELDS = (
	"early_exit_cutoff", "ot_minimum_minutes", "holiday_ot_hours_without_punches", "unpaid_break_minutes",
	"reference_shift_type", "half_day_leave_type",
)
EMPLOYEE_FIELDS = ("custom_ot", "custom_flexible_hours", "holiday_list", "default_shift")
CHUNK = 400


def window_start():
	"""First day of the month two months back: open months only."""
	return get_first_day(add_months(getdate(today()), -2))


def _changed(doc, fields):
	before = doc.get_doc_before_save()
	if before is None:
		return False
	return any(str(before.get(f) or "") != str(doc.get(f) or "") for f in fields if doc.meta.has_field(f))


def _queue(reason, **filters):
	frappe.enqueue(
		"rapl_payroll_automation.api.auto_recalc.run",
		queue="long",
		timeout=1800,
		enqueue_after_commit=True,
		reason=reason,
		**filters,
	)
	frappe.msgprint(
		f"Attendance from {window_start().strftime('%d-%m-%Y')} is being recalculated in the background "
		f"({reason}). Months already processed are not changed.",
		indicator="blue",
		alert=True,
	)


# ------------------------------------------------------------------ triggers


def on_shift_type_update(doc, method=None):
	if _changed(doc, SHIFT_FIELDS):
		_queue(f"Shift Type {doc.name} changed", shifts=[doc.name])


def on_shift_assignment_change(doc, method=None):
	if method == "on_update_after_submit" and not _changed(doc, ("end_date", "status")):
		return
	_queue(f"Shift Assignment {doc.name}", employees=[doc.employee], reassign=1)


def on_settings_update(doc, method=None):
	before = doc.get_doc_before_save()
	if before is None:
		return
	bands_now = _bands(doc)
	bands_before = _bands(before)
	if _changed(doc, SETTINGS_FIELDS) or bands_now != bands_before:
		_queue("Payroll Automation Settings changed")


def _bands(doc):
	return [tuple(str(r.get(f) or "") for f in ("label", "from_time", "to_time", "fraction"))
			for r in (doc.get("late_mark_bands") or [])]


def on_employee_update(doc, method=None):
	if _changed(doc, EMPLOYEE_FIELDS):
		_queue(f"Employee {doc.name} changed", employees=[doc.name], reassign=1 if _changed(doc, ("default_shift",)) else 0)


def on_holiday_list_update(doc, method=None):
	if doc.get_doc_before_save() is None:
		return
	emps = set(frappe.get_all("Employee", filters={"holiday_list": doc.name, "status": "Active"}, pluck="name"))
	companies = frappe.get_all("Company", filters={"default_holiday_list": doc.name}, pluck="name")
	if companies:
		emps |= set(frappe.get_all("Employee", filters={"company": ["in", companies], "status": "Active",
													  "holiday_list": ["in", ["", None]]}, pluck="name"))
	if emps:
		_queue(f"Holiday List {doc.name} changed", employees=sorted(emps))


# ------------------------------------------------------------------ the job


def shift_for(employee, day, default_shift=None):
	"""Shift on `day` from the employee's active, submitted Shift Assignments
	(latest start wins), else their default shift, else None."""
	rows = frappe.get_all(
		"Shift Assignment",
		filters={"employee": employee, "docstatus": 1, "status": "Active", "start_date": ["<=", day]},
		fields=["shift_type", "end_date"],
		order_by="start_date desc, creation desc",
	)
	for r in rows:
		if not r.end_date or getdate(r.end_date) >= getdate(day):
			return r.shift_type
	return default_shift


def records(employees=None, shifts=None):
	filters = {"docstatus": ["<", 2], "attendance_date": [">=", window_start()]}
	if employees:
		filters["employee"] = ["in", list(employees)]
	rows = frappe.get_all("Attendance", filters=filters,
						  fields=["name", "employee", "attendance_date", "shift"],
						  order_by="attendance_date asc")
	if shifts:
		shifts = set(shifts)
		ref = frappe.db.get_single_value(SETTINGS, "reference_shift_type")
		rows = [r for r in rows if (r.shift in shifts) or (not r.shift and ref in shifts)]
	return rows


def run(reason="", employees=None, shifts=None, reassign=0):
	"""Background job: recalculate open-month attendance (see module doc)."""
	from rapl_payroll_automation.api import attendance_console as console
	from rapl_payroll_automation.api.payroll_automation_utils import get_automation_settings

	user = frappe.session.user
	frappe.set_user("Administrator")
	try:
		rows = records(employees, shifts)
		settings = get_automation_settings()
		if reassign:
			defaults = dict(frappe.get_all("Employee", filters={"name": ["in", list({r.employee for r in rows}) or [""]]},
										   fields=["name", "default_shift"], as_list=True))
			for r in rows:
				want = shift_for(r.employee, r.attendance_date, defaults.get(r.employee))
				if want and want != r.shift and not console._processed_components(r.employee, r.attendance_date, settings):
					frappe.db.set_value("Attendance", r.name, "shift", want, update_modified=False)
					r.shift = want
		applied, failed = 0, []
		names = [r.name for r in rows]
		for i in range(0, len(names), CHUNK):
			out = console.apply_edits([{"name": n} for n in names[i:i + CHUNK]], confirm_processed=0)
			applied += len(out.get("applied") or [])
			failed += [f for f in (out.get("failed") or []) if not f.get("needs_confirmation")]
			frappe.db.commit()
		if failed:
			frappe.log_error(
				title=f"RAPL: auto-recalculate ({reason}): {len(failed)} not updated",
				message="\n".join(f"{f.get('name')}: {f.get('error')}" for f in failed[:200]),
			)
		return {"applied": applied, "failed": len(failed)}
	finally:
		frappe.set_user(user)
