// Copyright (c) 2026, RAPL and contributors

const RAPL_REGISTER_PRINT = "RAPL Pay Acknowledgement Register";

function rapl_print_register(frm, extra) {
	const url = `/printview?doctype=${encodeURIComponent(frm.doctype)}`
		+ `&name=${encodeURIComponent(frm.doc.name)}`
		+ `&format=${encodeURIComponent(RAPL_REGISTER_PRINT)}&trigger_print=1`
		+ (extra ? "&extra=1" : "");
	window.open(frappe.urllib.get_full_url(url));
}

frappe.ui.form.on("RAPL Pay Acknowledgement Register", {
	refresh(frm) {
		if (frm.is_new()) {
			frm.set_intro(__("Pick the month and save: everyone who is paid that month is added."));
			return;
		}
		frm.add_custom_button(__("Print register"), () => rapl_print_register(frm, false));
		if ((frm.doc.rows || []).some((r) => r.extra_page)) {
			frm.add_custom_button(__("Print extra page"), () => rapl_print_register(frm, true));
		}
		if (frm.doc.docstatus < 2) {
			frm.add_custom_button(__("Get employees"), () => {
				frappe.call({
					method: "rapl_payroll_automation.api.pay_acknowledgement.get_employees",
					args: { register: frm.doc.name },
					freeze: true,
					callback(r) {
						frappe.show_alert({
							message: r.message
								? __("{0} added. Print them with Print extra page.", [r.message])
								: __("Nobody is missing."),
							indicator: r.message ? "green" : "blue",
						});
						frm.reload_doc();
					},
				});
			});
		}

		const d = frm.doc;
		if (d.docstatus === 0) {
			frm.dashboard.set_headline_alert(
				__("Signed {0} · Disputed {1} · Not yet signed {2} · Exempt {3}. Mark each worker in the Attendance Console (Compute net pay → Signed). When everyone is through, attach the scan of all {4} pages, tick 'All signed pages are attached' and submit.",
					[d.signed_count || 0, d.disputed_count || 0, d.pending_count || 0, d.exempt_count || 0, d.page_count || 0]),
				d.pending_count || d.disputed_count ? "blue" : "green"
			);
		}
		const changed = (d.rows || []).filter((r) => r.slip_check === "Changed after signing");
		if (changed.length) {
			frm.dashboard.set_headline_alert(
				__("{0} worker(s) are paid a different amount than they signed for: {1}",
					[changed.length, changed.map((r) => frappe.utils.escape_html(r.employee_name || r.employee)).join(", ")]),
				"red"
			);
		}
	},
});
