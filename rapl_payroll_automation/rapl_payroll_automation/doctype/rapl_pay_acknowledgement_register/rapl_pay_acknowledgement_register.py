# Copyright (c) 2026, RAPL and contributors
"""One month's Pay Acknowledgement Register. See api/pay_acknowledgement.py."""

import math

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.naming import append_number_if_name_exists
from frappe.utils import get_last_day, getdate, now_datetime

from rapl_payroll_automation.api.pay_acknowledgement import (
	ROWS_PER_PAGE,
	refresh_counts,
	register_hash,
	verification_code,
)


class RAPLPayAcknowledgementRegister(Document):
	def autoname(self):
		base = getdate(self.start_date).strftime("%B %Y") + " - Pay Acknowledgement"
		self.name = append_number_if_name_exists(self.doctype, base, separator=" #")

	def before_insert(self):
		if not self.rows:
			from rapl_payroll_automation.api.pay_acknowledgement import fill_rows

			fill_rows(self)

	def validate(self):
		start, end = getdate(self.start_date), getdate(self.end_date)
		if start.day != 1 or end != getdate(get_last_day(start)):
			frappe.throw(_("A register covers one whole calendar month."))
		self.month_label = start.strftime("%B %Y")

		other = frappe.get_all(
			self.doctype,
			filters={"start_date": start, "docstatus": ["<", 2], "name": ["!=", self.name or ""]},
			pluck="name",
		)
		if other:
			frappe.throw(_("{0} already has a register: {1}").format(self.month_label, other[0]))

		seen = set()
		for r in self.rows:
			if r.employee in seen:
				frappe.throw(_("{0} is on the register twice.").format(r.employee))
			seen.add(r.employee)
		self._derive()

	def before_update_after_submit(self):
		self._derive()

	def _derive(self):
		self.figures_hash = register_hash(self.rows)
		self.verification_code = verification_code(self.figures_hash)
		main = [r for r in self.rows if not r.extra_page]
		extra = [r for r in self.rows if r.extra_page]
		self.page_count = math.ceil(len(main) / ROWS_PER_PAGE) + math.ceil(len(extra) / ROWS_PER_PAGE)
		for s in self.scans:
			if not s.uploaded_by:
				s.uploaded_by = frappe.session.user
				s.uploaded_on = now_datetime()
		counts = {"Pending": 0, "Signed": 0, "Disputed": 0, "Exempt": 0}
		for r in self.rows:
			counts[r.status or "Pending"] = counts.get(r.status or "Pending", 0) + 1
		self.signed_count, self.disputed_count = counts["Signed"], counts["Disputed"]
		self.pending_count, self.exempt_count = counts["Pending"], counts["Exempt"]

	def before_submit(self):
		open_rows = [f"{r.employee} {r.employee_name} ({r.status or 'Pending'})"
					 for r in self.rows if r.status not in ("Signed", "Exempt")]
		if open_rows:
			frappe.throw(_("Everyone must be Signed (or Exempt) before submitting. Still open:<br>{0}").format(
				"<br>".join(frappe.utils.escape_html(x) for x in open_rows)))
		if not self.scans:
			frappe.throw(_("Attach the scan of the signed sheet before submitting."))
		if not self.all_pages_attached:
			frappe.throw(_("Tick 'All signed pages are attached' once all {0} pages are in the scans.").format(
				self.page_count))

	def on_submit(self):
		refresh_counts(self.name)
