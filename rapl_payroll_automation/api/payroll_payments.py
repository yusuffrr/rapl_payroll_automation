# Copyright (c) 2026, RAPL and contributors
"""Payroll Entry > Make payment entries: one Bank Entry and one Cash Entry.

HRMS's own "Make Bank Entry" pays every salary slip of the Payroll Entry from
one account. RAPL pays most people by bank and some in cash (Employee >
Salary Mode), so that single entry was always wrong for one group. This makes
up to two DRAFT Journal Entries:

  Bank Entry  employees whose Salary Mode is not "Cash", from the Payroll
              Entry's Payment Account (and its Bank Account)
  Cash Entry  employees whose Salary Mode is "Cash", from the company's
              Default Cash Account

Each is built by HRMS's own Payroll Entry methods (get_salary_slip_details /
set_accounting_entries_for_bank_entry), so the lines, the per-employee
Payroll Payable party rows, cost centres and the reference back to the
Payroll Entry are exactly what HRMS would make. Withheld salaries (Salary
Withholding) are left out, as HRMS does. An employee already in a bank or
cash entry of this Payroll Entry (draft or submitted) is skipped, so running
it twice never pays anyone twice.

The entries are saved as drafts: add the UTR / cheque reference and date,
check, then submit.
"""

import frappe
from frappe.utils import flt

CASH = "Cash"


def _payroll_entry(name):
	pe = frappe.get_doc("Payroll Entry", name)
	pe.check_permission("write")
	if pe.docstatus != 1:
		frappe.throw("Submit the Payroll Entry first.")
	return pe


def _employee_wise():
	return bool(frappe.db.get_single_value("Payroll Settings", "process_payroll_accounting_entry_based_on_employee"))


def _already_paid(pe):
	"""Employees already in a Bank / Cash Entry of this Payroll Entry (draft or
	submitted), and whether any such entry exists at all."""
	je = frappe.qb.DocType("Journal Entry")
	jea = frappe.qb.DocType("Journal Entry Account")
	rows = (
		frappe.qb.from_(je)
		.inner_join(jea).on(je.name == jea.parent)
		.select(je.name, jea.party_type, jea.party)
		.where(
			(je.docstatus < 2)
			& (je.voucher_type.isin(["Bank Entry", "Cash Entry"]))
			& (jea.reference_type == "Payroll Entry")
			& (jea.reference_name == pe.name)
		)
	).run(as_dict=True)
	paid = {r.party for r in rows if r.party_type == "Employee" and r.party}
	return paid, sorted({r.name for r in rows})


def plan(pe):
	"""{groups: [...], skipped: [...]} -- what make_payment_entries would do."""
	employee_wise = _employee_wise()
	paid, existing = _already_paid(pe)
	if existing and not employee_wise:
		frappe.throw(
			f"This Payroll Entry already has bank / cash entries ({', '.join(existing)}). Without "
			"employee-wise payroll accounting (Payroll Settings) it can't tell who is paid, so make "
			"any remaining payment by hand."
		)

	per_emp = {}
	for d in pe.get_salary_slip_details(False):   # submitted, not withheld
		if frappe.db.get_value("Salary Component", d.salary_component, "statistical_component", cache=True):
			continue
		if d.parentfield not in ("earnings", "deductions"):
			continue
		e = per_emp.setdefault(d.employee, {"earnings": 0.0, "deductions": 0.0, "total_loan_repayment": 0.0,
											"salary_structure": d.salary_structure, "slips": set()})
		e[d.parentfield] += flt(d.amount)
		e["slips"].add(d.name)
		if d.get("total_loan_repayment"):
			e["total_loan_repayment"] = flt(d.total_loan_repayment)

	modes = dict(frappe.get_all("Employee", filters={"name": ["in", list(per_emp) or [""]]},
								fields=["name", "salary_mode"], as_list=True))
	names = dict(frappe.get_all("Employee", filters={"name": ["in", list(per_emp) or [""]]},
								fields=["name", "employee_name"], as_list=True))
	cash_account = frappe.get_cached_value("Company", pe.company, "default_cash_account")

	groups = {
		"Bank": {"mode": "Bank", "account": pe.payment_account, "bank_account": pe.get("bank_account"),
				 "employees": {}, "total": 0.0},
		CASH: {"mode": CASH, "account": cash_account, "bank_account": None, "employees": {}, "total": 0.0},
	}
	skipped = []
	for emp, e in sorted(per_emp.items()):
		net = flt(e["earnings"] - e["deductions"] - e["total_loan_repayment"], 2)
		who = f"{emp} {names.get(emp) or ''}".strip()
		if emp in paid:
			skipped.append(f"{who}: already in a bank / cash entry of this Payroll Entry")
			continue
		if net <= 0:
			skipped.append(f"{who}: nothing to pay ({net})")
			continue
		g = groups[CASH if modes.get(emp) == CASH else "Bank"]
		g["employees"][emp] = {"earnings": e["earnings"], "deductions": e["deductions"],
							   "total_loan_repayment": e["total_loan_repayment"],
							   "salary_structure": e["salary_structure"], "net": net, "name": names.get(emp)}
		g["total"] = flt(g["total"] + net, 2)

	out = [g for g in groups.values() if g["employees"]]
	for g in out:
		if not g["account"]:
			frappe.throw(
				"Set the Payment Account on the Payroll Entry (bank)." if g["mode"] == "Bank"
				else f"Set a Default Cash Account on Company {pe.company} for the cash salaries."
			)
	return {"groups": out, "skipped": skipped, "employee_wise": employee_wise}


@frappe.whitelist()
def preview_payment_entries(payroll_entry):
	pe = _payroll_entry(payroll_entry)
	p = plan(pe)
	return {
		"groups": [{"mode": g["mode"], "account": g["account"], "count": len(g["employees"]),
					"total": g["total"],
					"employees": [{"employee": k, "employee_name": v["name"], "net": v["net"]}
								  for k, v in g["employees"].items()]}
				   for g in p["groups"]],
		"skipped": p["skipped"],
	}


@frappe.whitelist()
def make_payment_entries(payroll_entry):
	"""Draft Bank Entry and / or Cash Entry. Returns their names."""
	pe = _payroll_entry(payroll_entry)
	p = plan(pe)
	if not p["groups"]:
		frappe.throw("Nobody left to pay on this Payroll Entry. " + "; ".join(p["skipped"][:5]))
	made = []
	for g in p["groups"]:
		# HRMS's own builder, pointed at this group's account and employees.
		pe.payment_account = g["account"]
		pe.bank_account = g["bank_account"]
		pe.employee_based_payroll_payable_entries = (
			{emp: {k: v[k] for k in ("earnings", "deductions", "total_loan_repayment", "salary_structure")}
			 for emp, v in g["employees"].items()}
			if p["employee_wise"] else {}
		)
		je = pe.set_accounting_entries_for_bank_entry(
			g["total"], f"salaries ({g['mode'].lower()}, {len(g['employees'])} employees)", p["employee_wise"]
		)
		if je:
			made.append({"name": je.name, "mode": g["mode"], "total": g["total"], "count": len(g["employees"])})
	return {"entries": made, "skipped": p["skipped"]}
