# Copyright (c) 2026, RAPL and contributors
"""Monthly Pay Acknowledgement Register: every worker signs for the month.

Replaces "print the attendance export, workers sign the paper". One register
per month (RAPL Pay Acknowledgement Register), one row per employee.

  1. HR creates the month's register from the Attendance Console (or the
     register form) and prints it: Name, Designation, Present, Absent, one
     column per late-mark band (count of late marks in that band), OT hours --
     frozen from checked attendance -- and a Signature column.
  2. Each worker comes to HR's desk. HR runs Compute net pay in the Console
     (net pay is shown on screen, not printed), the worker signs, HR clicks
     "Signed". That stores the net pay and the figures AT SIGNING on the row.
     If figures differ from the printed ones, the row records the correction
     (e.g. "OT 2:30 -> 4:30"); HR overwrites the printed figure on the sheet
     and the worker initials it.
     A worker who disagrees: HR clicks "Disputed" with a note, fixes it in the
     Console, and later clicks "Signed" once the worker signs.
  3. When everyone is through, the signed sheet is scanned, attached, and the
     register submitted. Rows stay editable after submit only through these
     Console actions (late re-signing, late joiners); new scans can be added.

NOT OPTIONAL: from the month set in RAPL Payroll Automation Settings
("Pay acknowledgement required from"), a Salary Slip cannot be submitted
unless the month's register is submitted, the worker's row is Signed (or
Exempt, set by an HR Manager with a reason) and the slip pays exactly the net
pay signed for. Through a Payroll Entry the check runs for the whole batch and
aborts it with the full list: if HRMS were allowed to skip only the blocked
slips, those would later be submitted one by one with no accrual Journal Entry.
"""

import hashlib
import json

import frappe
from frappe.utils import cint, flt, get_last_day, getdate, now_datetime

REGISTER = "RAPL Pay Acknowledgement Register"
ROW = "RAPL Pay Acknowledgement Row"
PRINT_FORMAT = "RAPL Pay Acknowledgement Register"
ROWS_PER_PAGE = 20  # must equal per_page in the print format
MAX_BANDS = 5       # late-mark band columns on the sheet (as on RAPL Late Mark Processing)


class PayAcknowledgementMissing(Exception):
	"""Deliberately NOT a frappe.ValidationError: HRMS's bulk submit catches
	ValidationError per slip and skips it; anything else aborts the batch."""


# ------------------------------------------------------------------ pure


def hhmm(hours):
	"""Hours as H:MM, rounded to the minute: 4.5 -> '4:30', 0 -> '0:00'."""
	minutes = int(round(flt(hours) * 60))
	return f"{minutes // 60}:{minutes % 60:02d}"


def late_detail(band_counts, order=None):
	"""({'1/4': 2, '1/6': 1}, ['1/6', '1/4']) -> (3, '1x1/6, 2x1/4')."""
	counts = {k: cint(v) for k, v in (band_counts or {}).items() if cint(v)}
	labels = [b for b in (order or []) if b in counts] + sorted(b for b in counts if b not in (order or []))
	return sum(counts.values()), ", ".join(f"{counts[b]}x{b}" for b in labels)


def attendance_figures(summary, band_order=None):
	"""What the sheet shows, from attendance_data.summarise().

	Present: full days present (Work From Home included) + half days at 0.5.
	Absent : absent days + days with no attendance record + the unpaid half of
	         half days. Holidays, weekly offs and leave are neither.
	"""
	half = flt(summary.get("half_day"))
	marks, detail = late_detail(summary.get("band_counts"), band_order)
	return {
		"present": flt(flt(summary.get("present")) + half * 0.5, 1),
		"half_days": half,
		"absent": flt(flt(summary.get("absent")) + flt(summary.get("no_record")) + half * 0.5, 1),
		"late_marks": marks,
		"late_detail": detail,
		"ot_hours": flt(summary.get("overtime_hours"), 2),
		"bands": {k: cint(v) for k, v in (summary.get("band_counts") or {}).items()},
	}


def band_columns(bands, counts):
	"""Per-column counts for the sheet: bands = ordered labels (max MAX_BANDS).
	A band beyond the last column is added to the last one, never dropped."""
	labels = list(bands)[:MAX_BANDS]
	out = [cint((counts or {}).get(b)) for b in labels]
	extra = sum(cint(v) for k, v in (counts or {}).items() if k not in labels)
	if extra and out:
		out[-1] += extra
	return out + [0] * (MAX_BANDS - len(out))


def correction_text(printed, current):
	"""Printed vs at-signing figures, as HR writes them on the sheet."""
	parts = []
	if flt(printed.get("present"), 1) != flt(current.get("present"), 1):
		parts.append(f"Present {flt(printed.get('present'), 1):g} -> {flt(current.get('present'), 1):g}")
	if flt(printed.get("absent"), 1) != flt(current.get("absent"), 1):
		parts.append(f"Absent {flt(printed.get('absent'), 1):g} -> {flt(current.get('absent'), 1):g}")
	if (cint(printed.get("late_marks")), printed.get("late_detail") or "") != (
		cint(current.get("late_marks")), current.get("late_detail") or ""
	):
		parts.append(
			f"LM {cint(printed.get('late_marks'))} ({printed.get('late_detail') or '-'}) -> "
			f"{cint(current.get('late_marks'))} ({current.get('late_detail') or '-'})"
		)
	if hhmm(printed.get("ot_hours")) != hhmm(current.get("ot_hours")):
		parts.append(f"OT {hhmm(printed.get('ot_hours'))} -> {hhmm(current.get('ot_hours'))}")
	return "; ".join(parts)


def printed_of(row):
	get = row.get if hasattr(row, "get") else (lambda k: getattr(row, k, None))
	return {"present": get("printed_present"), "absent": get("printed_absent"),
			"late_marks": get("printed_late_marks"), "late_detail": get("printed_late_detail"),
			"ot_hours": get("printed_ot_hours")}


def register_hash(rows):
	"""Fingerprint of everything printed on the sheet."""
	payload = []
	for r in rows:
		p = printed_of(r)
		get = r.get if hasattr(r, "get") else (lambda k: getattr(r, k, None))
		payload.append([get("employee"), f"{flt(p['present'], 1):.1f}", f"{flt(p['absent'], 1):.1f}",
						cint(p["late_marks"]), p["late_detail"] or "", hhmm(p["ot_hours"])])
	raw = json.dumps(sorted(payload), separators=(",", ":"))
	return hashlib.sha256(raw.encode()).hexdigest()


def verification_code(hash_hex):
	code = (hash_hex or "")[:8].upper()
	return f"{code[:4]}-{code[4:]}" if code else ""


def slip_matches(signed_net, slip_net):
	return abs(flt(signed_net, 2) - flt(slip_net, 2)) < 0.005


def slip_problem(row, register_docstatus, slip_net_pay):
	"""Why a slip may not be submitted, or None. row None = not on the register."""
	if register_docstatus is None:
		return "no Pay Acknowledgement Register for the month"
	if register_docstatus != 1:
		return "the month's Pay Acknowledgement Register is not submitted (signed sheet not attached)"
	if row is None:
		return "not on the month's Pay Acknowledgement Register"
	status = row.get("status")
	if status == "Exempt":
		return None
	if status != "Signed":
		return f"acknowledgement is {status or 'Pending'}"
	if not slip_matches(row.get("signed_net_pay"), slip_net_pay):
		return (f"slip pays {flt(slip_net_pay, 2):.2f} but the worker signed for "
				f"{flt(row.get('signed_net_pay'), 2):.2f}: get them to sign again")
	return None


# ------------------------------------------------------------------ helpers


def _month(start_date, end_date=None):
	start = getdate(start_date)
	end = getdate(end_date) if end_date else getdate(get_last_day(start))
	if start.day != 1 or end != getdate(get_last_day(start)):
		frappe.throw("A Pay Acknowledgement Register covers one whole calendar month.")
	return start, end


def register_for(start_date, docstatus=("<", 2)):
	rows = frappe.get_all(REGISTER, filters={"start_date": getdate(start_date), "docstatus": list(docstatus)},
						  fields=["name", "docstatus"], order_by="creation desc", limit=1)
	return rows[0] if rows else None


def _require(ptype="write"):
	if not frappe.has_permission(REGISTER, ptype):
		frappe.throw(f"You do not have {ptype} permission on {REGISTER}.", frappe.PermissionError)


def payroll_employees(start, end):
	"""Who is paid for the month: not Inactive, in service during it, with a
	Salary Structure Assignment in force by its end."""
	with_ssa = set(frappe.get_all(
		"Salary Structure Assignment",
		filters={"docstatus": 1, "from_date": ["<=", end]}, pluck="employee",
	))
	out = []
	for e in frappe.get_all(
		"Employee",
		filters={"status": ["!=", "Inactive"], "date_of_joining": ["<=", end]},
		fields=["name", "employee_name", "designation", "relieving_date"],
		order_by="name asc",
	):
		if e.relieving_date and getdate(e.relieving_date) < start:
			continue
		if e.name in with_ssa:
			out.append(e)
	return out


def band_setup(settings=None):
	"""[(label, 'HH:MM-HH:MM')] in band order, for the sheet's columns."""
	from rapl_payroll_automation.api.attendance_data import get_band_definitions

	out = []
	for b in get_band_definitions(settings):
		f, t = str(b.get("from_time") or ""), str(b.get("to_time") or "")
		out.append((b["label"], f"{f.rjust(8, '0')[:5]}-{t.rjust(8, '0')[:5]}" if f and t else ""))
	return out


def current_figures(employee, start, end, settings=None):
	from rapl_payroll_automation.api.attendance_data import (
		build_month_rows,
		get_band_definitions,
		summarise,
	)
	from rapl_payroll_automation.api.payroll_automation_utils import get_automation_settings

	settings = settings or get_automation_settings()
	data = build_month_rows(employee, start, end, settings)
	order = [b["label"] for b in get_band_definitions(settings)]
	return attendance_figures(summarise(data["rows"], settings), order)


def fill_rows(doc, extra=False):
	"""Add a row for every payroll employee not yet on the register."""
	from rapl_payroll_automation.api.payroll_automation_utils import get_automation_settings

	settings = get_automation_settings()
	start, end = _month(doc.start_date, doc.end_date)
	if not doc.get("band_1_label"):
		for n, (label, window) in enumerate(band_setup(settings)[:MAX_BANDS], start=1):
			doc.set(f"band_{n}_label", label)
			doc.set(f"band_{n}_time", window)
	labels = [doc.get(f"band_{n}_label") for n in range(1, MAX_BANDS + 1) if doc.get(f"band_{n}_label")]
	have = {r.employee for r in doc.rows}
	added = 0
	for e in payroll_employees(start, end):
		if e.name in have:
			continue
		f = current_figures(e.name, start, end, settings)
		doc.append("rows", {
			"employee": e.name, "employee_name": e.employee_name, "designation": e.designation,
			"status": "Pending",
			"printed_present": f["present"], "printed_half_days": f["half_days"],
			"printed_absent": f["absent"], "printed_late_marks": f["late_marks"],
			"printed_late_detail": f["late_detail"], "printed_ot_hours": f["ot_hours"],
			**{f"printed_band_{n}": c for n, c in enumerate(band_columns(labels, f["bands"]), start=1)},
			"extra_page": 1 if extra else 0,
		})
		added += 1
	return added


def _row(start, employee):
	reg = register_for(start)
	if not reg:
		frappe.throw(
			f"There is no Pay Acknowledgement Register for {start.strftime('%B %Y')} yet. "
			"Create it from the Console's Acknowledgement register button."
		)
	name = frappe.db.get_value(ROW, {"parent": reg.name, "parenttype": REGISTER, "employee": employee}, "name")
	if not name:
		frappe.throw(
			f"{employee} is not on the {start.strftime('%B %Y')} register. Open the register, click "
			"Get employees, and print the extra page."
		)
	return reg, name


def refresh_counts(register_name):
	counts = {s: 0 for s in ("Pending", "Signed", "Disputed", "Exempt")}
	for s in frappe.get_all(ROW, filters={"parent": register_name, "parenttype": REGISTER}, pluck="status"):
		counts[s or "Pending"] = counts.get(s or "Pending", 0) + 1
	frappe.db.set_value(REGISTER, register_name, {
		"signed_count": counts["Signed"], "disputed_count": counts["Disputed"],
		"pending_count": counts["Pending"], "exempt_count": counts["Exempt"],
	})   # modified moves on purpose: a register form opened before this click
	     # must not be saved over it ("modified after you opened it")


def _stamp_note(old, note):
	stamp = f"{now_datetime().strftime('%d-%m-%Y %H:%M')} {frappe.session.user}: {note.strip()}"
	return f"{old}\n{stamp}" if old else stamp


# ------------------------------------------------------------------ whitelisted


@frappe.whitelist()
def open_register(start_date, end_date):
	"""The month's register; created and filled if there is none yet."""
	start, end = _month(start_date, end_date)
	reg = register_for(start)
	if reg:
		return reg.name
	_require("create")
	doc = frappe.new_doc(REGISTER)
	doc.start_date, doc.end_date = start, end
	fill_rows(doc)
	doc.insert()
	return doc.name


@frappe.whitelist()
def get_employees(register):
	"""Add anyone missing (e.g. a late joiner)."""
	_require("write")
	doc = frappe.get_doc(REGISTER, register)
	if doc.docstatus == 2:
		frappe.throw("This register is cancelled.")
	# Once signing has started the sheet is out on paper: newcomers go on the
	# extra page. Before that they simply join the main print.
	started = doc.docstatus == 1 or any((r.status or "Pending") != "Pending" for r in doc.rows)
	added = fill_rows(doc, extra=started)
	if added:
		doc.save()
	return added


@frappe.whitelist()
def mark_signed(employee, start_date, end_date, overtime=0, late_mark=0, advance=0):
	"""The worker signed: store the net pay and figures at this moment."""
	_require("write")
	start, end = _month(start_date, end_date)
	reg, row_name = _row(start, employee)

	from rapl_payroll_automation.api.attendance_console import compute_net_pay

	res = compute_net_pay(employee, str(start), str(end), overtime, late_mark, advance)
	if res.get("error"):
		frappe.throw(res["error"])
	if res.get("month_in_progress"):
		frappe.throw("The month has not finished yet.")

	row = frappe.db.get_value(ROW, row_name, ["*"], as_dict=True)
	current = current_figures(employee, start, end)
	correction = correction_text(printed_of(row), current)
	frappe.db.set_value(ROW, row_name, {
		"status": "Signed",
		"signed_net_pay": flt(res.get("net_pay"), 2),
		"signed_present": current["present"], "signed_absent": current["absent"],
		"signed_late_marks": current["late_marks"], "signed_late_detail": current["late_detail"],
		"signed_ot_hours": current["ot_hours"],
		"correction": correction,
		"signed_at": now_datetime(), "signed_by": frappe.session.user,
		"exempt_reason": None,
	}, update_modified=False)
	refresh_counts(reg.name)
	frappe.get_doc(REGISTER, reg.name).add_comment(
		"Info", f"{employee}: Signed for {flt(res.get('net_pay'), 2):.2f}" + (f" (corrected: {correction})" if correction else "")
	)
	return {"register": reg.name, "net_pay": flt(res.get("net_pay"), 2),
			"rounded_total": flt(res.get("rounded_total"), 2), "correction": correction}


@frappe.whitelist()
def mark_disputed(employee, start_date, end_date, note):
	_require("write")
	if not (note or "").strip():
		frappe.throw("Write down what the worker disputes.")
	start, end = _month(start_date, end_date)
	reg, row_name = _row(start, employee)
	old = frappe.db.get_value(ROW, row_name, "dispute_note")
	frappe.db.set_value(ROW, row_name, {
		"status": "Disputed", "dispute_note": _stamp_note(old, note),
		"signed_at": now_datetime(), "signed_by": frappe.session.user,
	}, update_modified=False)
	refresh_counts(reg.name)
	frappe.get_doc(REGISTER, reg.name).add_comment("Info", f"{employee}: Disputed - {note.strip()}")
	return {"register": reg.name}


@frappe.whitelist()
def mark_exempt(employee, start_date, end_date, reason):
	"""HR Manager only: a worker who cannot come to sign (left, long leave)."""
	if "HR Manager" not in frappe.get_roles() and "System Manager" not in frappe.get_roles():
		frappe.throw("Only an HR Manager can exempt a worker from signing.", frappe.PermissionError)
	if not (reason or "").strip():
		frappe.throw("Give the reason this worker cannot sign.")
	start, end = _month(start_date, end_date)
	reg, row_name = _row(start, employee)
	frappe.db.set_value(ROW, row_name, {
		"status": "Exempt", "exempt_reason": _stamp_note(None, reason),
		"signed_at": now_datetime(), "signed_by": frappe.session.user,
	}, update_modified=False)
	refresh_counts(reg.name)
	frappe.get_doc(REGISTER, reg.name).add_comment("Info", f"{employee}: Exempt - {reason.strip()}")
	return {"register": reg.name}


@frappe.whitelist()
def get_row_status(start_date, end_date, employees=None):
	"""For the Console: {employee: {status, signed_net_pay, ...}} plus the register."""
	start, _end = _month(start_date, end_date)
	reg = register_for(start)
	if not reg:
		return {"register": None, "rows": {}}
	if isinstance(employees, str):
		employees = json.loads(employees)
	filters = {"parent": reg.name, "parenttype": REGISTER}
	if employees:
		filters["employee"] = ["in", employees]
	rows = frappe.get_all(ROW, filters=filters,
						  fields=["employee", "status", "signed_net_pay", "correction", "slip_check"])
	return {"register": reg.name, "docstatus": reg.docstatus, "rows": {r.employee: r for r in rows}}


# ------------------------------------------------------------------ salary slip


def _required_from():
	from rapl_payroll_automation.api.payroll_automation_utils import get_automation_settings

	value = get_automation_settings().get("pay_ack_required_from")
	return getdate(value) if value else None


def _row_for_slip(employee, start_date):
	reg = register_for(start_date, docstatus=("<", 2))
	if not reg:
		return None, None
	row = frappe.db.get_value(ROW, {"parent": reg.name, "parenttype": REGISTER, "employee": employee},
							  ["name", "status", "signed_net_pay"], as_dict=True)
	return reg, row


def _batch_problems(payroll_entry):
	"""All blocked slips of a Payroll Entry, computed once per request."""
	cache = frappe.flags.setdefault("rapl_pay_ack_batch", {})
	if payroll_entry not in cache:
		problems = []
		for s in frappe.get_all("Salary Slip",
								filters={"payroll_entry": payroll_entry, "docstatus": 0},
								fields=["name", "employee", "employee_name", "start_date", "net_pay"]):
			reg, row = _row_for_slip(s.employee, s.start_date)
			why = slip_problem(row, reg.docstatus if reg else None, s.net_pay)
			if why:
				problems.append(f"{s.employee} {s.employee_name}: {why}")
		cache[payroll_entry] = problems
	return cache[payroll_entry]


def before_salary_slip_submit(doc, method=None):
	required = _required_from()
	if not required or getdate(doc.start_date) < required:
		return
	if frappe.flags.via_payroll_entry and doc.get("payroll_entry"):
		problems = _batch_problems(doc.payroll_entry)
		if problems:
			frappe.throw(
				"Salary Slips not submitted - pay acknowledgement missing for:<br>"
				+ "<br>".join(frappe.utils.escape_html(p) for p in problems),
				exc=PayAcknowledgementMissing,
				title="Pay acknowledgement",
			)
		return
	reg, row = _row_for_slip(doc.employee, doc.start_date)
	why = slip_problem(row, reg.docstatus if reg else None, doc.net_pay)
	if why:
		frappe.throw(f"{doc.employee} {doc.employee_name}: {why}.", title="Pay acknowledgement")


def on_salary_slip_submit(doc, method=None):
	"""Record on the row which slip paid and whether it matches. Never blocks."""
	try:
		reg, row = _row_for_slip(doc.employee, doc.start_date)
		if row:
			frappe.db.set_value(ROW, row.name, {
				"salary_slip": doc.name, "slip_net_pay": flt(doc.net_pay, 2),
				"slip_check": ("Matches" if row.status == "Exempt" or slip_matches(row.signed_net_pay, doc.net_pay)
							   else "Changed after signing"),
			}, update_modified=False)
	except Exception:
		frappe.log_error(frappe.get_traceback(), f"RAPL: pay acknowledgement stamp failed for {doc.name}")


def on_salary_slip_cancel(doc, method=None):
	try:
		for name in frappe.get_all(ROW, filters={"salary_slip": doc.name}, pluck="name"):
			frappe.db.set_value(ROW, name, {"salary_slip": None, "slip_net_pay": 0, "slip_check": "Not checked"},
								update_modified=False)
	except Exception:
		frappe.log_error(frappe.get_traceback(), f"RAPL: pay acknowledgement reset failed for {doc.name}")
