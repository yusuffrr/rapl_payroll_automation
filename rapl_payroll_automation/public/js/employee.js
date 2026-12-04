// Copyright (c) 2026, RAPL and contributors
//
// Employee > "Change salary / ticks": one popup that creates a dated Salary
// Structure Assignment with the salary structure, monthly gross and the
// PF / ESI / PT ticks (api/statutory_ticks.py). The Employee's own PF / ESI /
// PT ticks are read-only copies of the assignment in force.

frappe.ui.form.on("Employee", {
	refresh(frm) {
		if (frm.is_new() || !frappe.model.can_create("Salary Structure Assignment")) return;
		frm.add_custom_button(__("Change salary / ticks"), () => rapl_change_pay_setup(frm));
	},
});

function rapl_change_pay_setup(frm, from_date) {
	frappe.call({
		method: "rapl_payroll_automation.api.statutory_ticks.get_pay_setup",
		args: { employee: frm.doc.name, from_date: from_date || null },
		callback(r) {
			const s = r.message;
			if (!s) return;
			if (!s.structures.length) {
				frappe.msgprint(__("No submitted, active salary structure takes PF / ESI / PT from the assignment yet."));
				return;
			}
			const cur = s.current || {};
			const d = new frappe.ui.Dialog({
				title: __("Change salary / ticks – {0}", [s.employee_name || frm.doc.name]),
				fields: [
					{
						fieldtype: "HTML",
						options: cur.name
							? `<p class="text-muted small">${__("Now: {0}, {1} from {2} ({3})", [
								frappe.utils.escape_html(cur.salary_structure || ""),
								format_currency(cur.base || 0, null, 0),
								frappe.datetime.str_to_user(cur.from_date),
								`<a href="/app/salary-structure-assignment/${encodeURIComponent(cur.name)}" target="_blank">${frappe.utils.escape_html(cur.name)}</a>`,
							])}</p>`
							: `<p class="text-muted small">${__("No salary assignment yet.")}</p>`,
					},
					{
						fieldname: "from_date", fieldtype: "Date", label: __("From date"), reqd: 1,
						default: s.from_date,
						description: s.earliest ? __("From {0} or later. Usually the 1st of a month.", [frappe.datetime.str_to_user(s.earliest)]) : "",
						change() {
							const v = d.get_value("from_date");
							if (v && v !== s.from_date) {
								d.hide();
								rapl_change_pay_setup(frm, v);   // re-read what is in force on that date
							}
						},
					},
					{
						fieldname: "salary_structure", fieldtype: "Select", label: __("Salary structure"), reqd: 1,
						options: s.structures, default: s.salary_structure || s.structures[0],
					},
					{ fieldname: "base", fieldtype: "Currency", label: __("Monthly gross (Base)"), reqd: 1, default: s.base },
					{ fieldtype: "Section Break", label: __("Deductions") },
					{ fieldname: "pf", fieldtype: "Check", label: __("PF"), default: s.ticks.pf },
					{ fieldtype: "Column Break" },
					{ fieldname: "esi", fieldtype: "Check", label: __("ESI"), default: s.ticks.esi },
					{ fieldtype: "Column Break" },
					{ fieldname: "pt", fieldtype: "Check", label: __("PT"), default: s.ticks.pt },
				],
				primary_action_label: __("Save"),
				primary_action(v) {
					d.get_primary_btn().prop("disabled", true);
					frappe.call({
						method: "rapl_payroll_automation.api.statutory_ticks.change_pay_setup",
						args: {
							employee: frm.doc.name, from_date: v.from_date, salary_structure: v.salary_structure,
							base: v.base, pf: v.pf ? 1 : 0, esi: v.esi ? 1 : 0, pt: v.pt ? 1 : 0,
						},
						freeze: true,
						callback(res) {
							d.hide();
							const out = res.message || {};
							frappe.show_alert({ message: __("Saved as {0}", [out.name]), indicator: "green" });
							if ((out.draft_slips || []).length) {
								frappe.msgprint(__("Draft salary slips from that date already exist: {0}. Open and save them again (or recreate them) so they use the new assignment.",
									[out.draft_slips.join(", ")]));
							}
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
