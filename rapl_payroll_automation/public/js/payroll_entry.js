// Copyright (c) 2026, RAPL and contributors
//
// Payroll Entry > Make payment entries: a draft Bank Entry for everyone paid
// by bank and a draft Cash Entry for everyone whose Salary Mode is Cash
// (api/payroll_payments.py). Shows who goes where before making them.

frappe.ui.form.on("Payroll Entry", {
	refresh(frm) {
		if (frm.doc.docstatus !== 1 || !frappe.model.can_create("Journal Entry")) return;
		frm.add_custom_button(__("Make payment entries"), () => rapl_payment_entries(frm));
	},
});

function rapl_payment_entries(frm) {
	frappe.call({
		method: "rapl_payroll_automation.api.payroll_payments.preview_payment_entries",
		args: { payroll_entry: frm.doc.name },
		freeze: true,
		callback(r) {
			const p = r.message || {};
			const esc = frappe.utils.escape_html;
			if (!(p.groups || []).length) {
				frappe.msgprint({
					title: __("Nothing to pay"),
					message: (p.skipped || []).map((s) => esc(s)).join("<br>") || __("No submitted salary slips left to pay."),
				});
				return;
			}
			const groups = p.groups.map((g) => `
				<h5 style="margin-top:12px">${esc(g.mode)}: ${g.count} ${__("employees")}, ${format_currency(g.total)}
					<span class="text-muted small">${__("from")} ${esc(g.account)}</span></h5>
				<div style="max-height:180px;overflow:auto"><table class="table table-sm table-bordered small">
					${g.employees.map((e) => `<tr><td>${esc(e.employee)}</td><td>${esc(e.employee_name || "")}</td>
						<td class="text-right">${format_currency(e.net)}</td></tr>`).join("")}
				</table></div>`).join("");
			const skipped = (p.skipped || []).length
				? `<p class="text-muted small" style="margin-top:8px">${__("Left out")}:<br>${p.skipped.map((s) => esc(s)).join("<br>")}</p>`
				: "";
			const d = new frappe.ui.Dialog({
				title: __("Make payment entries"),
				size: "large",
				fields: [{ fieldtype: "HTML", options: `${groups}${skipped}
					<p class="small" style="margin-top:8px">${__("Each is saved as a draft Journal Entry. Add the UTR / cheque reference and date, check it, then submit.")}</p>` }],
				primary_action_label: __("Make drafts"),
				primary_action() {
					d.get_primary_btn().prop("disabled", true);
					frappe.call({
						method: "rapl_payroll_automation.api.payroll_payments.make_payment_entries",
						args: { payroll_entry: frm.doc.name },
						freeze: true,
						callback(res) {
							d.hide();
							const out = res.message || {};
							frappe.msgprint({
								title: __("Payment entries made (draft)"),
								indicator: "green",
								message: (out.entries || []).map((e) =>
									`<a href="/app/journal-entry/${encodeURIComponent(e.name)}" target="_blank">${esc(e.name)}</a>
									 &nbsp;${esc(e.mode)}: ${e.count} ${__("employees")}, ${format_currency(e.total)}`).join("<br>"),
							});
							frm.reload_doc();
						},
						always() { d.get_primary_btn().prop("disabled", false); },
					});
				},
			});
			d.show();
		},
	});
}
