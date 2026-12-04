# Copyright (c) 2026, RAPL and contributors
"""One-off deductions (penalty, canteen, damage...) added from the Attendance
Console.

Each one is a normal, submitted Additional Salary -- nothing new is stored --
so the Salary Slip, Compute net pay, the accounts and the reports pick it up
with no extra code. The Console only makes it quick and forces a reason.

Rules:
  * Only Deduction components that nothing else manages: not PF / ESI / PT,
    not the Console's own Late Mark / Advance / Overtime, not a component that
    a Salary Structure already deducts (e.g. Scheme Deduction), not tax.
  * One calendar month at a time; the Additional Salary is dated the 1st (or
    the joining date, if later).
  * A reason is required (custom_reason on Additional Salary).
  * Not once that month's Salary Slip is submitted, nor once the worker has
    signed the Pay Acknowledgement Register for it: they signed for a net pay
    that would no longer be true. Mark them Disputed first.
"""

import frappe
from frappe.utils import cint, flt, get_last_day, getdate

from rapl_payroll_automation.api.payroll_automation_utils import get_automation_settings

DOCTYPE = "Additional Salary"
REASON_FIELD = "custom_reason"
MIN_REASON = 5
# Partial withholding (console script 10): held back with the Salary Withheld
# deduction, paid back with the Withheld Salary Released earning.
WITHHELD = "Salary Withheld"
RELEASED = "Withheld Salary Released"


# ------------------------------------------------------------------ helpers


def _require_hr():
	from rapl_payroll_automation.api.attendance_console import _require_hr as console_hr

	console_hr("read")


def _month(start_date, end_date=None):
	start = getdate(start_date)
	end = getdate(end_date) if end_date else getdate(get_last_day(start))
	if start.day != 1 or end != getdate(get_last_day(start)):
		frappe.throw("Deductions are added one whole calendar month at a time.")
	return start, end


def _employee(employee):
	from rapl_payroll_automation.api.attendance_console import _permitted_employees

	rows = _permitted_employees([employee], include_inactive=True)
	if not rows:
		frappe.throw(f"Employee {employee} is not available to you.", frappe.PermissionError)
	return rows[0]


def managed_components(settings=None):
	"""Components the Console, the structures or the statutory hook own."""
	settings = settings or get_automation_settings()
	own = {
		settings.get(f)
		for f in ("overtime_salary_component", "late_mark_salary_component", "advance_salary_component",
				  "pf_salary_component", "pt_salary_component", "esi_salary_component")
	}
	in_structures = set(frappe.get_all(
		"Salary Detail",
		filters={"parenttype": "Salary Structure", "parentfield": "deductions"},
		pluck="salary_component", distinct=True,
	))
	return {c for c in own | in_structures if c}


@frappe.whitelist()
def get_deduction_components():
	"""Deduction components HR may add by hand."""
	_require_hr()
	skip = managed_components()
	rows = frappe.get_all(
		"Salary Component",
		filters={"type": "Deduction", "disabled": 0, "variable_based_on_taxable_salary": 0},
		fields=["name", "salary_component_abbr", "depends_on_payment_days"],
		order_by="name asc",
	)
	return [r for r in rows if r.name not in skip]


def _slip(employee, start):
	return frappe.get_all(
		"Salary Slip",
		filters={"employee": employee, "start_date": start, "docstatus": ["<", 2]},
		fields=["name", "docstatus"], order_by="docstatus desc", limit=1,
	)


def _block_reason(employee, start, end):
	"""Why the month's deductions can no longer change, or None."""
	slip = _slip(employee, start)
	if slip and slip[0].docstatus == 1:
		return f"The {start.strftime('%B %Y')} salary slip ({slip[0].name}) is already submitted."
	from rapl_payroll_automation.api.pay_acknowledgement import REGISTER, ROW, register_for

	reg = register_for(start)
	if reg:
		if reg.docstatus == 1:
			return f"The {start.strftime('%B %Y')} Pay Acknowledgement Register is already submitted."
		status = frappe.db.get_value(ROW, {"parent": reg.name, "parenttype": REGISTER, "employee": employee}, "status")
		if status == "Signed":
			return (f"{employee} has already signed for {start.strftime('%B %Y')}. Mark them Disputed "
					"(say why), change the deduction, and click Signed again once they have seen the new net pay.")
	return None


def list_manual_deductions(employee, start_date, end_date, settings=None):
	"""Submitted hand-added deductions for the month (incl. recurring ones running
	through it, which can only be changed on their own form)."""
	start, end = getdate(start_date), getdate(end_date)
	settings = settings or get_automation_settings()
	skip = {settings.get("late_mark_salary_component"), settings.get("advance_salary_component"),
			settings.get("overtime_salary_component")}
	has_reason = frappe.get_meta(DOCTYPE).has_field(REASON_FIELD)
	fields = ["name", "salary_component", "amount", "owner", "creation", "is_recurring", "type"]
	if has_reason:
		fields.append(REASON_FIELD)
	one_off = frappe.get_all(
		DOCTYPE,
		filters={"employee": employee, "docstatus": 1, "type": "Deduction", "is_recurring": 0,
				 "disabled": 0, "payroll_date": ["between", [start, end]]},
		fields=fields, order_by="creation asc",
	) + frappe.get_all(
		DOCTYPE,
		filters={"employee": employee, "docstatus": 1, "salary_component": RELEASED, "is_recurring": 0,
				 "disabled": 0, "payroll_date": ["between", [start, end]]},
		fields=fields, order_by="creation asc",
	)
	recurring = frappe.get_all(
		DOCTYPE,
		filters={"employee": employee, "docstatus": 1, "type": "Deduction", "is_recurring": 1,
				 "disabled": 0, "from_date": ["<=", end], "to_date": [">=", start]},
		fields=fields, order_by="creation asc",
	)
	out = []
	for r in one_off + recurring:
		if r.salary_component in skip:
			continue
		out.append({
			"name": r.name, "component": r.salary_component, "amount": flt(r.amount, 2),
			"reason": r.get(REASON_FIELD) or "", "by": r.owner, "on": str(r.creation)[:16],
			"recurring": cint(r.is_recurring),
			"release": 1 if r.salary_component == RELEASED else 0,
		})
	return out


def held_balance(employee, start_date):
	"""Salary still held for the employee: everything withheld BEFORE this
	month (Salary Withheld) minus everything released so far, in any month
	(Withheld Salary Released). Submitted Additional Salary only."""
	start = getdate(start_date)
	withheld = frappe.get_all(
		DOCTYPE,
		filters={"employee": employee, "docstatus": 1, "salary_component": WITHHELD,
				 "payroll_date": ["<", start]},
		pluck="amount",
	)
	released = frappe.get_all(
		DOCTYPE,
		filters={"employee": employee, "docstatus": 1, "salary_component": RELEASED},
		pluck="amount",
	)
	return max(flt(sum(flt(a) for a in withheld) - sum(flt(a) for a in released), 2), 0.0)


# ------------------------------------------------------------------ whitelisted


@frappe.whitelist()
def add_deduction(employee, start_date, end_date, salary_component, amount, reason):
	_require_hr()
	start, end = _month(start_date, end_date)
	emp = _employee(employee)
	amount = flt(amount, 2)
	reason = (reason or "").strip()
	if amount <= 0:
		frappe.throw("Enter an amount above zero.")
	if len(reason) < MIN_REASON:
		frappe.throw("Write the reason for this deduction (the worker may ask).")
	if salary_component not in {c.name for c in get_deduction_components()}:
		frappe.throw(f"{salary_component} cannot be added here: it is not a Deduction component, or "
					 "PF / ESI / PT, the Console's Late Mark / Advance, or a salary structure already handles it.")
	if not frappe.get_meta(DOCTYPE).has_field(REASON_FIELD):
		frappe.throw("Additional Salary has no Reason field yet. Run bench migrate.")

	block = _block_reason(employee, start, end)
	if block:
		frappe.throw(block)

	joined = getdate(emp.date_of_joining) if emp.get("date_of_joining") else None
	payroll_date = max(start, joined) if joined else start
	if payroll_date > end:
		frappe.throw(f"{employee} joins after {end.strftime('%B %Y')}.")
	if emp.get("relieving_date") and getdate(emp.relieving_date) < payroll_date:
		frappe.throw(f"{employee} was relieved before {payroll_date}.")

	doc = frappe.new_doc(DOCTYPE)
	doc.employee = employee
	doc.company = emp.get("company")
	doc.salary_component = salary_component
	doc.amount = amount
	doc.payroll_date = payroll_date
	doc.overwrite_salary_structure_amount = 0
	doc.is_recurring = 0
	doc.set(REASON_FIELD, reason)
	doc.insert()   # permission-checked: HR needs create + submit on Additional Salary
	doc.submit()

	draft = _slip(employee, start)
	return {
		"name": doc.name,
		"draft_slip": draft[0].name if draft and draft[0].docstatus == 0 else None,
	}


@frappe.whitelist()
def cancel_deduction(name, start_date, end_date):
	_require_hr()
	start, end = _month(start_date, end_date)
	doc = frappe.get_doc(DOCTYPE, name)
	_employee(doc.employee)
	if doc.docstatus != 1:
		frappe.throw(f"{name} is not submitted.")
	if cint(doc.is_recurring):
		frappe.throw(f"{name} repeats every month: change or cancel it on its own form.")
	if doc.salary_component != RELEASED and (doc.type != "Deduction"
											 or doc.salary_component in managed_components()):
		frappe.throw(f"{name} is not a hand-added deduction.")
	if not (start <= getdate(doc.payroll_date) <= end):
		frappe.throw(f"{name} is not in {start.strftime('%B %Y')}.")
	block = _block_reason(doc.employee, start, end)
	if block:
		frappe.throw(block)
	doc.cancel()   # permission-checked
	draft = _slip(doc.employee, start)
	return {"draft_slip": draft[0].name if draft and draft[0].docstatus == 0 else None}


@frappe.whitelist()
def release_withheld(employee, start_date, end_date, amount, reason):
	"""Pay back salary held earlier: a Withheld Salary Released earning for this
	month, never more than is still held."""
	_require_hr()
	start, end = _month(start_date, end_date)
	emp = _employee(employee)
	amount = flt(amount, 2)
	reason = (reason or "").strip()
	if amount <= 0:
		frappe.throw("Enter an amount above zero.")
	if len(reason) < MIN_REASON:
		frappe.throw("Write why it is being released now.")
	if frappe.db.get_value("Salary Component", RELEASED, "type") != "Earning":
		frappe.throw(f"Salary Component '{RELEASED}' (type Earning) does not exist. Run console script 10.")
	held = held_balance(employee, start)
	if amount > held:
		frappe.throw(f"Only {held:,.2f} is still held for {employee}.")
	block = _block_reason(employee, start, end)
	if block:
		frappe.throw(block)

	joined = getdate(emp.date_of_joining) if emp.get("date_of_joining") else None
	payroll_date = max(start, joined) if joined else start
	if emp.get("relieving_date") and getdate(emp.relieving_date) < payroll_date:
		frappe.throw(f"{employee} was relieved before {payroll_date}.")

	doc = frappe.new_doc(DOCTYPE)
	doc.employee = employee
	doc.company = emp.get("company")
	doc.salary_component = RELEASED
	doc.amount = amount
	doc.payroll_date = payroll_date
	doc.overwrite_salary_structure_amount = 0
	doc.is_recurring = 0
	doc.set(REASON_FIELD, reason)
	doc.insert()
	doc.submit()
	draft = _slip(employee, start)
	return {"name": doc.name, "still_held": flt(held - amount, 2),
			"draft_slip": draft[0].name if draft and draft[0].docstatus == 0 else None}
