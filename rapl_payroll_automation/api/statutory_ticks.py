# Copyright (c) 2026, RAPL and contributors
"""PF / ESI / PT ticks on the Salary Structure Assignment (from Dec 2026).

Until November 2026 the three ticks lived on the Employee (custom_pf /
custom_esi / custom_pt). They had no date: changing one changed every slip
calculated afterwards, draft slips of earlier months included. Now each
Salary Structure Assignment carries its own ticks, so a change is a new
assignment from the 1st of a month and earlier months keep theirs.

  custom_pf_applicable / custom_esi_applicable / custom_pt_applicable
      on Salary Structure Assignment. Not named custom_pf etc.: HRMS puts the
      assignment's fields AND the Employee's into one formula context, the
      Employee's last, so same-named Employee fields would override them.

Which ticks a slip uses is decided by its Salary Structure: a structure whose
PF / ESI / PT row condition reads custom_*_applicable takes the assignment's
tick; an older structure (condition on custom_pf, ...) keeps reading the
Employee's. So November and earlier work exactly as before.

The Employee ticks become read-only copies of the assignment in force today
(api/salary_sync.py), changed only through Employee > Change salary / ticks
(change_pay_setup below), which makes a dated assignment.
"""

import frappe
from frappe.utils import add_months, cint, flt, get_first_day, getdate, today

SSA = "Salary Structure Assignment"
KINDS = ("pf", "esi", "pt")
SSA_FIELD = {"pf": "custom_pf_applicable", "esi": "custom_esi_applicable", "pt": "custom_pt_applicable"}
EMPLOYEE_FIELD = {"pf": "custom_pf", "esi": "custom_esi", "pt": "custom_pt"}
SETTINGS = "RAPL Payroll Automation Settings"
FROM_FIELD = "statutory_ticks_from"


# ------------------------------------------------------------------ reading


def structure_reads(structure):
	"""{kind: True} for each of PF / ESI / PT whose deduction-row condition in
	this Salary Structure reads the assignment's tick. Cached per request."""
	if not structure:
		return {}
	cache = frappe.local.__dict__.setdefault("rapl_structure_reads", {})
	if structure not in cache:
		conditions = frappe.get_all(
			"Salary Detail",
			filters={"parent": structure, "parenttype": "Salary Structure", "parentfield": "deductions"},
			pluck="condition",
		)
		text = " ".join(c or "" for c in conditions)
		cache[structure] = {k: SSA_FIELD[k] in text for k in KINDS}
	return cache[structure]


def reads_all_ticks(structure):
	reads = structure_reads(structure)
	return all(reads.get(k) for k in KINDS)


def slip_ticks(employee, structure, assignment):
	"""{'pf': bool, 'esi': bool, 'pt': bool} for a salary slip.

	`assignment` is the slip's Salary Structure Assignment as a dict (the
	slip's own _salary_structure_assignment, which holds every column) or
	None. Each tick comes from the assignment when the structure's condition
	reads it there, else from the Employee."""
	reads = structure_reads(structure)
	emp = frappe.db.get_value("Employee", employee, list(EMPLOYEE_FIELD.values()), as_dict=True) or {}
	out = {}
	for k in KINDS:
		if reads.get(k) and assignment is not None:
			out[k] = bool(cint(_field(assignment, SSA_FIELD[k])))
		else:
			out[k] = bool(cint(_field(emp, EMPLOYEE_FIELD[k])))
	return out


def _field(obj, name):
	return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def ticks_from():
	"""First date the Change salary / ticks button may use (Settings)."""
	value = frappe.db.get_single_value(SETTINGS, FROM_FIELD) if frappe.get_meta(SETTINGS).has_field(FROM_FIELD) else None
	return getdate(value) if value else None


# ------------------------------------------------------------------ SSA form


def warn_missing_ticks(doc, method=None):
	"""Salary Structure Assignment validate: an assignment made by hand on a
	structure that reads the ticks, with none ticked, pays no PF / ESI / PT.
	Right for Scheme / Cash, a mistake otherwise -- so say it, don't block."""
	if not frappe.get_meta(SSA).has_field(SSA_FIELD["pf"]):
		return
	if not reads_all_ticks(doc.salary_structure):
		return
	if not any(cint(doc.get(SSA_FIELD[k])) for k in KINDS):
		frappe.msgprint(
			f"No PF, ESI or PT is ticked on this assignment, so {doc.employee} pays none of them "
			f"from {doc.from_date}. Right for Scheme / Cash; otherwise tick them.",
			title="PF / ESI / PT not ticked",
			indicator="orange",
		)


# ------------------------------------------------------------------ the button


def _in_force(employee, on_date):
	rows = frappe.get_all(
		SSA,
		filters={"employee": employee, "docstatus": 1, "from_date": ["<=", on_date]},
		fields=["*"],
		order_by="from_date desc, creation desc",
		limit=1,
	)
	return rows[0] if rows else None


def _require_hr():
	from rapl_payroll_automation.api.attendance_console import _require_hr as console_hr

	console_hr("read")
	if not frappe.has_permission(SSA, "create") or not frappe.has_permission(SSA, "submit"):
		frappe.throw("You need permission to create and submit Salary Structure Assignments.",
					 frappe.PermissionError)


@frappe.whitelist()
def get_pay_setup(employee, from_date=None):
	"""What the popup starts from: the assignment in force on `from_date`
	(default the 1st of next month), and which structures it may use."""
	_require_hr()
	first = ticks_from()
	default_date = get_first_day(add_months(getdate(today()), 1))
	if first and default_date < first:
		default_date = first
	on = getdate(from_date) if from_date else default_date
	cur = _in_force(employee, on)
	emp = frappe.db.get_value("Employee", employee, ["employee_name"] + list(EMPLOYEE_FIELD.values()),
							  as_dict=True) or {}
	ticks = {}
	for k in KINDS:
		if cur and structure_reads(cur.salary_structure).get(k):
			ticks[k] = cint(cur.get(SSA_FIELD[k]))
		else:
			ticks[k] = cint(emp.get(EMPLOYEE_FIELD[k]))
	structures = [s for s in frappe.get_all("Salary Structure", filters={"docstatus": 1, "is_active": "Yes"},
											 pluck="name", order_by="name asc") if reads_all_ticks(s)]
	return {
		"employee_name": emp.get("employee_name"),
		"from_date": str(on),
		"earliest": str(first) if first else None,
		"current": {
			"name": cur.name if cur else None,
			"from_date": str(cur.from_date) if cur else None,
			"salary_structure": cur.salary_structure if cur else None,
			"base": flt(cur.base) if cur else 0,
		},
		"salary_structure": cur.salary_structure if cur and cur.salary_structure in structures else None,
		"base": flt(cur.base) if cur else 0,
		"ticks": ticks,
		"structures": structures,
	}


@frappe.whitelist()
def change_pay_setup(employee, from_date, salary_structure, base, pf=0, esi=0, pt=0):
	"""Create and submit a Salary Structure Assignment from `from_date` with
	this structure, Base and PF / ESI / PT ticks."""
	_require_hr()
	from_date = getdate(from_date)
	base = flt(base, 2)
	first = ticks_from()
	if first and from_date < first:
		frappe.throw(f"Pick a date from {first.strftime('%d-%m-%Y')}: earlier months use the ticks "
					 "on the Employee, as before.")
	if base <= 0:
		frappe.throw("Enter the monthly gross (Base).")
	if not frappe.db.exists("Salary Structure", {"name": salary_structure, "docstatus": 1}):
		frappe.throw(f"Salary Structure {salary_structure} is not submitted.")
	if not reads_all_ticks(salary_structure):
		frappe.throw(f"{salary_structure} does not take PF / ESI / PT from the assignment. "
					 "Pick one of the structures listed.")
	emp = frappe.db.get_value("Employee", employee, ["company", "status", "date_of_joining", "relieving_date"],
							  as_dict=True)
	if not emp:
		frappe.throw(f"Employee {employee} not found.")
	if emp.date_of_joining and from_date < getdate(emp.date_of_joining):
		frappe.throw(f"{employee} joins on {emp.date_of_joining}.")
	if emp.relieving_date and from_date > getdate(emp.relieving_date):
		frappe.throw(f"{employee} was relieved on {emp.relieving_date}.")

	slip = frappe.get_all("Salary Slip",
						  filters={"employee": employee, "docstatus": 1, "end_date": [">=", from_date]},
						  pluck="name", limit=1)
	if slip:
		frappe.throw(f"Salary slip {slip[0]} covering {from_date} or later is already submitted. "
					 "Pick a later date.")
	same_day = frappe.db.get_value(SSA, {"employee": employee, "from_date": from_date, "docstatus": 1}, "name")
	if same_day:
		frappe.throw(f"Assignment {same_day} already starts on {from_date}. Cancel it first, "
					 "or pick another date.")

	prev = _in_force(employee, from_date)
	doc = frappe.new_doc(SSA)
	doc.employee = employee
	doc.company = emp.company
	doc.salary_structure = salary_structure
	doc.from_date = from_date
	doc.base = base
	doc.variable = 0
	if prev:
		for f in ("currency", "income_tax_slab", "payroll_payable_account"):
			if prev.get(f) and frappe.get_meta(SSA).has_field(f):
				doc.set(f, prev.get(f))
	for k, v in (("pf", pf), ("esi", esi), ("pt", pt)):
		doc.set(SSA_FIELD[k], cint(v))
	doc.insert()
	doc.submit()

	drafts = frappe.get_all("Salary Slip",
							filters={"employee": employee, "docstatus": 0, "end_date": [">=", from_date]},
							pluck="name")
	return {"name": doc.name, "draft_slips": drafts}
