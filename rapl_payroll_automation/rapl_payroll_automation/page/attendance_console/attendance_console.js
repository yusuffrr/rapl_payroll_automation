// Copyright (c) 2026, RAPL and contributors
//
// Attendance Console -- HR editing surface.
//
// Pending edits live in a Map keyed by Attendance name, NOT in the DOM.
// Collapsing a group, switching filters or reloading a section must never
// discard them, and the unsaved count stays accurate regardless of what is
// currently visible.
//
// Nothing here computes a rule. Derived values always come back from the
// server after Apply, because the browser must never be the thing that decides
// what a band or an overtime figure is.

frappe.pages["attendance-console"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Attendance Console"),
		single_column: true,
	});

	const MONTHS = [
		"January", "February", "March", "April", "May", "June",
		"July", "August", "September", "October", "November", "December",
	];

	const state = {
		data: null,
		pending: new Map(),   // attendance name -> {name, modified, in_time, out_time, status}
		overrides: new Map(), // employee -> edited summary values (ot hours/rate/amount, band counts, per-day rate)
		selected: new Set(),  // attendance names
		expanded: new Set(),  // employee ids
		adv: new Map(),       // employee -> Set of ticked Employee Advance names
		netpay: new Map(),    // employee -> computed pay result
		netopen: new Set(),   // employees whose breakdown is expanded
		leave: new Map(),     // employee -> Set of ticked absent dates
		netpay_busy: new Set(), // employees with a Compute net pay call running
		netver: new Map(),      // employee -> bumps on every edit that changes net pay
		ack: new Map(),         // employee -> Pay Acknowledgement Register row {status, signed_net_pay, correction}
		ack_register: null,     // the loaded month's register name, if any
		ded_components: null,   // Deduction components HR may add by hand (loaded on first use)
	};

	const month_field = page.add_field({
		fieldname: "month", label: __("Month"), fieldtype: "Select",
		options: MONTHS, default: MONTHS[new Date().getMonth()],
	});
	const year_field = page.add_field({
		fieldname: "year", label: __("Year"), fieldtype: "Select",
		options: year_options(), default: String(new Date().getFullYear()),
	});
	const employee_field = page.add_field({
		fieldname: "employee", label: __("Employee"), fieldtype: "Link",
		options: "Employee", get_query: () => ({ filters: { status: "Active" } }),
	});
	const cutoff_field = page.add_field({
		fieldname: "advance_cutoff", label: __("Advances to"), fieldtype: "Date",
	});

	const filter_field = page.add_field({
		fieldname: "only_flagged", label: __("Show"), fieldtype: "Select",
		options: [__("Needs attention"), __("All records")],
		default: __("Needs attention"),
	});

	const $body = $(`
		<div class="ac-wrap" style="padding:10px 0;">
			<div class="ac-bulk" style="display:none;"></div>
			<div class="ac-msg text-muted" style="padding:24px 0; text-align:center;">
				${__("Choose a period, then Load.")}
			</div>
			<div class="ac-grid-out"></div>
			<div class="ac-foot" style="display:none;"></div>
		</div>
	`).appendTo(page.main);

	page.set_primary_action(__("Load"), load);
	page.add_inner_button(__("Acknowledgement register"), () => {
		const range = state.data ? loaded_period() : period();
		if (!range) return;
		frappe.call({
			method: "rapl_payroll_automation.api.pay_acknowledgement.open_register",
			args: { start_date: range.start, end_date: range.end },
			freeze: true,
			freeze_message: __("Preparing the register..."),
			callback(r) {
				if (r.message) frappe.set_route("Form", "RAPL Pay Acknowledgement Register", r.message);
			},
		});
	});

	function year_options() {
		const now = new Date().getFullYear();
		const out = [];
		for (let y = now + 1; y >= now - 4; y--) out.push(String(y));
		return out;
	}

	function period() {
		const mi = MONTHS.indexOf(month_field.get_value());
		const year = parseInt(year_field.get_value(), 10);
		if (mi < 0 || !year) return null;
		const iso = (d) =>
			`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
		return { start: iso(new Date(year, mi, 1)), end: iso(new Date(year, mi + 1, 0)) };
	}

	// The period the grid was LOADED for. Every action after a load uses this,
	// never the dropdowns: switching the Month dropdown without pressing Load
	// used to build next month's draft from this month's grid and overrides,
	// and date advance recoveries in the wrong month.
	function loaded_period() {
		return state.range || period();
	}

	function status(msg) {
		$body.find(".ac-msg").text(msg || "").toggle(Boolean(msg));
	}

	// ---------------------------------------------------------------- load

	function load() {
		const range = period();
		if (!range) return frappe.msgprint(__("Choose a month and year."));
		// A cut-off date typed for another month would silently hide this
		// month's later advances: a load of a DIFFERENT month ignores it.
		const opts = { reset_cutoff: Boolean(state.range && state.range.start !== range.start) };

		if (state.pending.size) {
			frappe.confirm(
				__("Discard {0} unsaved change(s)?", [state.pending.size]),
				() => { state.pending.clear(); state.selected.clear(); do_load(range, undefined, opts); }
			);
			return;
		}
		do_load(range, undefined, opts);
	}

	// A follow-up reload (after Apply, Create, ...) passes the employee that
	// was LOADED; only the Load button reads the live Employee box.
	function do_load(range, employee = employee_field.get_value(), opts = {}) {
		if (employee === undefined) employee = employee_field.get_value();
		if (opts.reset_cutoff) {
			// Cleared HERE (only when the load really happens), and not read
			// back from the field below: set_value is asynchronous.
			state.auto_cutoff = null;
			cutoff_field.set_value("");
		}
		status(__("Loading..."));
		$body.find(".ac-grid-out").empty();

		frappe.call({
			method: "rapl_payroll_automation.api.attendance_console.get_console_data",
			args: {
				start_date: range.start,
				end_date: range.end,
				employees: employee ? JSON.stringify([employee]) : null,
				only_flagged: filter_field.get_value() === __("Needs attention") ? 1 : 0,
				// Only a cut-off the user TYPED is sent. The auto-filled one
				// belongs to the month it was loaded for; sending it again
				// pinned September's cut-off onto October.
				advance_cutoff: (!opts.reset_cutoff && cutoff_field.get_value() && cutoff_field.get_value() !== state.auto_cutoff)
					? cutoff_field.get_value() : null,
			},
			freeze: true,
			freeze_message: __("Reading attendance..."),
			error() {
				status(__("Could not load. Check the Error Log, then try again."));
				// Nothing on screen to act on: hide the footer/bulk bar so their
				// buttons cannot act on the previously loaded month.
				state.data = null;
				$body.find(".ac-foot, .ac-bulk").hide();
				$body.find(".ac-grid-out").empty();   // nothing left to edit against null data
			},
			callback(r) {
				// Summary overrides belong to one period and employee set. A
				// reload of the SAME view (after Apply, Create...) keeps them;
				// a different month or employee filter starts clean.
				const view = `${range.start}|${employee || ""}`;
				const same_view = state.view === view;
				if (!same_view) state.overrides.clear();
				state.view = view;
				state.range = range;
				state.loaded_employee = employee || null;
				state.data = r.message;
				state.selected.clear();
				state.netpay.clear();
				load_ack_status(range);
				// Every recoverable advance starts ticked -- HR usually recovers
				// everything and unticks the exceptions. A reload of the SAME
				// view keeps what HR unticked: re-ticking it silently after an
				// Apply would recover an advance someone had deliberately left.
				const prev_adv = state.adv;
				state.adv = new Map();
				(state.data.groups || []).forEach((g) => {
					const names = (g.advances || []).map((a) => a.name);
					const kept = same_view && prev_adv.has(g.employee)
						? names.filter((n) => prev_adv.get(g.employee).has(n)
							|| !(state.adv_seen && state.adv_seen.has(n)))
						: names;
					state.adv.set(g.employee, new Set(kept));
				});
				state.adv_seen = new Set((state.data.groups || []).flatMap((g) => (g.advances || []).map((a) => a.name)));
				if (!same_view) {
					state.leave.clear();
				} else {
					// Keep only picks that are still Absent with no leave yet:
					// a picked day fixed to Present would otherwise still be
					// sent to Create leave and refused.
					(state.data.groups || []).forEach((g) => {
						const picked = state.leave.get(g.employee);
						if (!picked) return;
						const still = new Set();
						(g.rows || []).forEach((row) => {
							const att = row.attendance;
							if (picked.has(row.date) && att && att.status === "Absent" && !att.leave_application) {
								still.add(row.date);
							}
						});
						state.leave.set(g.employee, still);
					});
				}
				const typed_cutoff = !opts.reset_cutoff && cutoff_field.get_value() && cutoff_field.get_value() !== state.auto_cutoff;
				if (state.data.advance_cutoff && !typed_cutoff) {
					state.auto_cutoff = state.data.advance_cutoff;
					cutoff_field.set_value(state.data.advance_cutoff);
				}
				refresh_derived_overrides();
				if (state.data && state.data.groups.length === 1) {
					state.expanded.add(state.data.groups[0].employee);
				}
				render();
			},
		});
	}

	// ---------------------------------------------------------------- render

	// ONE table for the whole grid. The employee summary row and its day rows
	// share a single column set, so every summary value sits directly above the
	// day-level column it is the total of: Cut over Cut, OT h over OT h,
	// OT money over OT money. Two separate tables could never line up, and the
	// mismatched widths were the reason the page looked unbalanced.
	const VISIT_TYPES = ["Site Visit", "Client Visit", "Vendor Visit"];

	const COLS = [
		{ w: "5%" }, { w: "4%" },
		{ w: "13%", label: () => __("Date") },
		{ w: "10%", label: () => __("In") },
		{ w: "10%", label: () => __("Out") },
		{ w: "7%", label: () => __("Hrs"), num: true },
		{ w: "14%", label: () => __("Status") },
		{ w: "12%", label: () => __("Visit") },
		{ w: "5%", label: () => __("PL"), num: true, title: () => __("Paid leave") },
		{ w: "9%", label: () => __("Late") },
		{ w: "8%", label: () => __("OT h:mm"), num: true },
		{ w: "7%", label: () => __("Cut") + " \u20b9", num: true },
	];

	// ---------------------------------------------------------------- overrides
	//
	// Summary-row overrides live here, keyed by employee, and are session only:
	// the durable record is the RAPL Overtime / Late Mark Processing draft the
	// values are written into. Day-level pins are different -- those persist on
	// the Attendance record itself via custom_overtime_manual /
	// custom_late_mark_manual, because that is what future saves recompute.

	function ov(employee, field, computed) {
		const o = state.overrides.get(employee);
		return o && field in o ? o[field] : computed;
	}

	function set_ov(employee, field, value) {
		const o = state.overrides.get(employee) || {};
		o[field] = value;
		state.overrides.set(employee, o);
	}

	// Whole minutes, seconds dropped -- the same way In/Out times are shown
	// (22:43:40 reads 22:43), so Out minus shift end matches the OT shown.
	// Rounding the minutes used to show 4:44 for 4h 43m 48s, and could even
	// produce "4:60".
	// IDs go into HTML attributes: escape them, so an Employee ID typed with a
	// quote cannot break out of data-employee="..." (attr() reads it back
	// unescaped).
	const esc_attr = (v) => frappe.utils.escape_html(String(v === undefined || v === null ? "" : v));

	function hhmm_from_seconds(seconds) {
		const s = Math.max(0, Math.round(flt(seconds)));
		if (!s) return "";
		const h = Math.floor(s / 3600);
		const m = Math.floor((s % 3600) / 60);
		return `${h}:${String(m).padStart(2, "0")}`;
	}

	function render() {
		if (!state.data || !state.data.groups.length) {
			status(__("Nothing to show for this period."));
			render_footer();
			return;
		}
		status("");
		const bands = state.data.bands || [];
		const all_names = selectable_names();
		const all_on = all_names.length && all_names.every((n) => state.selected.has(n));
		const head = COLS.map(
			(c, i) => i === 0
				? `<th style="width:${c.w}"><input type="checkbox" class="ac-pick-all" ${all_on ? "checked" : ""}
					title="${__("Select every day of every employee shown (for Recalculate, Set out time, Status)")}"></th>`
				: `<th style="width:${c.w}" class="${c.num ? "ac-num" : ""}"${c.title ? ` title="${c.title()}"` : ""}>${c.label ? c.label() : ""}</th>`
		).join("");
		const body = state.data.groups.map((g) => render_group(g, bands)).join("");
		const banner = state.data.month_in_progress
			? `<div class="ac-month-banner ea-late">&#9203; ${__("Month not finished - figures are up to {0}. Days after that are shown as Upcoming and earn nothing yet.", [frappe.datetime.str_to_user(state.data.today)])}</div>`
			: "";
		$body.find(".ac-grid-out").html(
			`${banner}<table class="ea-table ac-grid"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`
		);
		render_bulk();
		render_footer();
	}

	function render_group(g, bands) {
		const open = state.expanded.has(g.employee);
		const s = g.summary;
		const e = g.entry;
		const emp = g.employee;
		const ot_secs = ov(emp, "ot_hours_hhmm", e.ot_hours_hhmm);
		const ot_rate = ov(emp, "ot_rate", e.ot_rate);
		const ot_amount = ov(emp, "amount", e.ot_amount);
		const per_day = ov(emp, "per_day_rate", e.per_day_rate);
		const late_amount = ov(emp, "late_amount", e.late_amount);
		const dirty = state.overrides.has(emp);

		const band_inputs = bands
			.map((b, i) => {
				const v = ov(emp, `band_${i + 1}_count`, e.band_counts[b.label] || 0);
				return `<span class="ac-field"><label>${frappe.utils.escape_html(b.label)}</label>` +
					`<input class="ac-cell ac-sum ac-band" data-employee="${esc_attr(emp)}" data-field="band_${i + 1}_count" value="${v || ""}" placeholder="0"></span>`;
			})
			.join("");

		const processed = [];
		if (e.ot_already_processed) processed.push(__("OT paid"));
		if (e.late_already_processed) processed.push(__("Late paid"));

		// The summary is a free-form BLOCK spanning the whole grid, not a table
		// row. It has no In, Out or Hrs, and its Late cell holds a count per
		// band rather than one label -- forcing it into the day columns made it
		// cramped and made the whole page read as misaligned.
		const rows = [`
			<tr class="ac-emp-row ${open ? "ac-open" : ""} ${dirty ? "ac-ov" : ""}" data-employee="${esc_attr(emp)}">
				<td colspan="${COLS.length}" class="ac-emp-cell">
					<div class="ac-emp-top">
						${(() => {
							const mine = selectable_names(g);
							if (!mine.length) return "";
							const on = mine.every((n) => state.selected.has(n));
							return `<input type="checkbox" class="ac-pick-emp" data-employee="${esc_attr(emp)}" ${on ? "checked" : ""}
								title="${__("Select all {0} days of this employee", [mine.length])}">`;
						})()}
						<span class="ac-caret fa fa-chevron-${open ? "down" : "right"}"></span>
						<div class="ac-emp-id">
							<div class="ac-emp-name">${frappe.utils.escape_html(g.employee_name || "")} - ${emp}</div>
							<div class="ac-emp-sub">
								<span>${frappe.utils.escape_html(g.grade || "")}</span>
								${s.red_flags ? `<span class="ea-cut">&#9873; ${s.red_flags}</span>` : ""}
								${s.amber_flags ? `<span class="ea-late">&#9873; ${s.amber_flags}</span>` : ""}
								${g.employee_status && g.employee_status !== "Active"
									? `<span class="ea-dim">${__("left")} ${g.relieving_date ? frappe.datetime.str_to_user(g.relieving_date) : ""}</span>` : ""}
								${g.ot_rule ? `<span class="ea-dim" title="${__("Differs from the default: OT starts after this time (Shift Type > OT starts after) and the OT rate divides the day's pay by this many hours (Employee > OT Hours Divisor)")}">${frappe.utils.escape_html(g.ot_rule)}</span>` : ""}
								${g.flexible_hours ? `<span class="ea-dim" title="${__("Employee > Flexible hours: no automatic late mark, half day or early exit")}">${__("flexible hours")}</span>` : ""}
								${g.ot_eligible ? "" : `<span class="ea-dim" title="${__("Employee.custom_ot is off - automatic OT is not calculated, but you can still enter it by hand")}">${__("manual OT")}</span>`}
								${processed.length ? `<span class="ea-late">${processed.join(" &middot; ")}</span>` : ""}
							</div>
						</div>
						<div class="ac-emp-counts">
							${render_day_counts(s)}
						</div>
						${render_leave_head(g)}
						${open ? "" : `<div class="ac-emp-money">
							<span class="ea-ot">+${format_currency(ot_amount || 0)}</span>
							<span class="ea-cut">&minus;${format_currency(late_amount || 0)}</span>
							<span class="ea-cut">&minus;${format_currency(advance_total(g))}</span>
							<b class="${(flt(ot_amount) - flt(late_amount) - advance_total(g)) < 0 ? "ea-cut" : "ea-ot"}">${
								format_currency(flt(ot_amount) - flt(late_amount) - advance_total(g))}</b>
						</div>`}
					</div>
					<div class="ac-emp-zones">
						<div class="ac-zone">
							<div class="ac-zone-h">${__("LATE MARK")}</div>
							<div class="ac-zone-body">
								${band_inputs}
								<span class="ac-field"><label>&#8377;/${__("day")}</label>
									<input class="ac-cell ac-sum" data-employee="${esc_attr(emp)}" data-field="per_day_rate"
										value="${per_day || ""}" placeholder="0"
										title="${__("Monthly gross salary divided by calendar days in the period")}"></span>
								<span class="ac-spacer"></span>
								<input class="ac-cell ac-sum ea-cut" data-employee="${esc_attr(emp)}" data-field="late_amount"
									value="${late_amount || ""}" placeholder="0" title="${__("Total late mark deduction")}">
							</div>
						</div>
						<div class="ac-zone">
							<div class="ac-zone-h">${__("OVERTIME")}</div>
							<div class="ac-zone-body">
								<span class="ac-field"><label>h:mm</label>
									<input class="ac-cell ac-sum" data-employee="${esc_attr(emp)}" data-field="ot_hours_hhmm"
										value="${ot_secs ? hhmm_from_seconds(ot_secs) : ""}" placeholder="0:00"></span>
								<span class="ac-field"><label>&#8377;/${__("hr")}</label>
									<input class="ac-cell ac-sum" data-employee="${esc_attr(emp)}" data-field="ot_rate"
										value="${ot_rate || ""}" placeholder="0"
										title="${__("Per-day rate divided by the overtime divisor. The denominator depends on grade.")}"></span>
								<span class="ac-spacer"></span>
								<input class="ac-cell ac-sum ea-ot" data-employee="${esc_attr(emp)}" data-field="amount"
									value="${ot_amount || ""}" placeholder="0" title="${__("Overtime earned")}">
							</div>
						</div>
						${render_advance_zone(g)}
					</div>
					<div class="ac-effect">
						<span class="ac-zone-h">${__("EFFECT")}</span>
						<span class="ea-ot">${__("OT")} +${format_currency(ot_amount || 0)}</span>
						<span class="ea-cut">${__("Cut")} &minus;${format_currency(late_amount || 0)}</span>
						<span class="ea-cut">${__("Advance")} &minus;${format_currency(advance_total(g))}</span>
						<span class="ac-spacer"></span>
						<button class="btn btn-xs ac-netpay" data-employee="${esc_attr(emp)}" ${state.netpay_busy.has(emp) ? "disabled" : ""}>${
							state.netpay_busy.has(emp) ? __("Computing...")
								: state.netpay.has(emp) ? __("Recompute") : __("Compute net pay")}</button>
					</div>
					${render_netpay(g)}
				</td>
			</tr>`];

		if (open) rows.push(g.rows.map((row) => render_day(g, row, bands)).join(""));
		return rows.join("");
	}

	// ---------------------------------------------------------------- advances
	//
	// One line per unrecovered Employee Advance, because the draft creates one
	// Additional Salary PER advance carrying ref_docname back to it. A single
	// lump sum could not be linked to anything.

	function advance_total(g) {
		const picked = state.adv.get(g.employee) || new Set();
		return (g.advances || [])
			.filter((a) => picked.has(a.name))
			.reduce((sum, a) => sum + flt(a.outstanding), 0);
	}

	function render_advance_zone(g) {
		const list = g.advances || [];
		if (!list.length) {
			return `<div class="ac-zone"><div class="ac-zone-h">${__("ADVANCE")}</div>
				<div class="ac-zone-body ea-dim">${__("Nothing to recover")}</div></div>`;
		}
		const picked = state.adv.get(g.employee) || new Set();
		const outstanding = list.reduce((s, a) => s + flt(a.outstanding), 0);
		const open = state.expanded.has("adv:" + g.employee);

		const lines = list.map((a) => `
			<div class="ac-adv-line">
				<input type="checkbox" class="ac-adv-pick" data-employee="${esc_attr(g.employee)}"
					data-advance="${esc_attr(a.name)}" ${picked.has(a.name) ? "checked" : ""}>
				<span class="ac-adv-name">${a.name}</span>
				<span class="ea-dim">${frappe.datetime.str_to_user(a.posting_date)}</span>
				<span class="ea-dim ac-adv-purpose">${frappe.utils.escape_html(a.purpose || "")}</span>
				<span class="ac-spacer"></span>
				<span class="ea-cut">${format_currency(a.outstanding)}</span>
			</div>`).join("");

		return `<div class="ac-zone">
			<div class="ac-zone-h">${__("ADVANCE")}</div>
			<div class="ac-zone-body ac-adv-head" data-employee="${esc_attr(g.employee)}">
				<span class="ea-dim">${__("outstanding")} <b>${format_currency(outstanding)}</b></span>
				<span class="ac-spacer"></span>
				<span class="ea-cut"><b>${format_currency(advance_total(g))}</b></span>
				<span class="ac-adv-toggle">${list.length} ${open ? "&#9652;" : "&#9662;"}</span>
			</div>
			${open ? `<div class="ac-adv-list">${lines}</div>` : ""}
		</div>`;
	}

	// ---------------------------------------------------------------- net pay

	function render_netpay(g) {
		const res = state.netpay.get(g.employee);
		if (!res) return "";
		if (res.error) {
			return `<div class="ac-netpay-bar ea-cut">${frappe.utils.escape_html(res.error)}</div>`;
		}
		const open = state.netopen.has(g.employee);
		const rows = (list) => (list || []).map((r) => `
			<div class="ac-pay-row ${r.injected ? "ac-pay-injected" : ""}">
				<span>${frappe.utils.escape_html(r.component)}</span>
				<span>${format_currency(r.amount)}</span>
			</div>`).join("");

		return `
			<div class="ac-netpay-bar" data-employee="${esc_attr(g.employee)}">
				<b>${__("Computed pay")}</b>
				${flt(g.monthly_gross) ? `<span class="ac-emp-gross" title="${__("Full monthly salary: Base of the Salary Structure Assignment in force for this month, before days, OT and deductions")}">${__("Monthly gross")} <b>${format_currency(g.monthly_gross, null, 0)}</b> &rarr;</span>` : ""}
				<span>${__("Net")} <b class="ac-net">${format_currency(res.net_pay)}</b></span>
				<span class="ea-dim">${res.month_in_progress ? __("month-to-date, up to {0}", [frappe.datetime.str_to_user(res.through_date || "")]) : __("provisional")} &middot; ${flt(res.payment_days, 2)}/${flt(res.total_working_days, 2)} ${__("days")}</span>
				<span class="ac-spacer"></span>
				${res.month_in_progress ? "" : ack_controls(g.employee)}
				${res.deductions_locked ? "" : `<button class="btn btn-xs btn-default ac-ded-add" data-employee="${esc_attr(g.employee)}"
					title="${__("Add a one-off deduction (penalty, canteen, damage...) for this month")}">+ ${__("Deduction")}</button>`}
				${(!res.deductions_locked && flt(res.held_balance) > 0) ? `<button class="btn btn-xs btn-default ac-held-release" data-employee="${esc_attr(g.employee)}"
					data-held="${flt(res.held_balance)}"
					title="${__("Salary held back in earlier months (Salary Withheld) and not yet paid")}">${__("Release held {0}", [format_currency(res.held_balance, null, 0)])}</button>` : ""}
				<button class="btn btn-xs btn-default ac-pay-print" data-employee="${esc_attr(g.employee)}"
					title="${__("Print this month's attendance and the full pay breakdown")}">${__("Print")}</button>
				<span class="ac-pay-toggle">${__("breakdown")} ${open ? "&#9652;" : "&#9662;"}</span>
			</div>
			${render_manual_deductions(g.employee, res)}
			${open ? `
			<div class="ac-pay-detail">
				<div class="ac-pay-cols">
					<div>
						<div class="ac-zone-h">${__("EARNINGS")}</div>
						${rows(res.earnings)}
						<div class="ac-pay-row ac-pay-total"><span>${__("Gross")}</span><span>${format_currency(res.gross_pay)}</span></div>
					</div>
					<div>
						<div class="ac-zone-h">${__("DEDUCTIONS")}</div>
						${rows(res.deductions)}
						<div class="ac-pay-row ac-pay-total"><span>${__("Total")}</span><span>${format_currency(res.total_deduction)}</span></div>
					</div>
				</div>
				${res.days ? `<div class="ea-dim ac-pay-note">${__("Days")}: ${__("period")} ${flt(res.days.period, 1)}
					&minus; ${__("absent")} ${flt(res.days.absent, 1)} &minus; ${__("half-day shortfall")} ${flt(res.days.half_absent * res.days.half_fraction, 1)}
					&minus; ${__("no record")} ${flt(res.days.missing, 1)} &minus; ${__("LWP")} ${flt(res.days.lwp, 1)}
					${res.days.not_yet_earned ? `&minus; ${__("not yet earned")} ${flt(res.days.not_yet_earned, 1)}` : ""}
					= <b>${flt(res.console_payment_days !== undefined ? res.console_payment_days : res.payment_days, 1)}</b></div>` : ""}
				${!res.month_in_progress && res.console_payment_days !== undefined
					&& Math.abs(flt(res.native_payment_days) - flt(res.console_payment_days)) > 0.001
					? `<div class="ea-late ac-pay-note">${__("The Salary Slip pays {0} days, so this figure uses {0}. The Console counts {1}: Payroll Settings (Payroll Based On / Consider Unmarked Attendance As) treat absent or unmarked days differently. Fix those settings if {1} is right.", [flt(res.native_payment_days, 1), flt(res.console_payment_days, 1)])}</div>`
					: ""}
				${(res.setup_warnings || []).map((w) => `<div class="ea-late ac-pay-note">${frappe.utils.escape_html(w)}</div>`).join("")}
				${res.already_submitted ? `<div class="ea-late ac-pay-note">${__("Overtime / Late Mark already submitted for this period - not added again.")}</div>` : ""}
				<div class="ac-pay-net">
					<div>
						<div class="ac-zone-h">${__("NET")}</div>
						<div class="ac-net-big">${format_currency(res.net_pay)}</div>
					</div>
					<div class="ea-dim ac-pay-note">${__("Nothing is saved. Overtime, Late Mark and Advance are not yet submitted — this figure moves if attendance changes.")}</div>
				</div>
			</div>` : ""}`;
	}

	// "Present 27.5 = Worked 19 + Weekly off 7 + 3 half days (1.5)": the
	// paid-day figure and exactly what makes it up, each count shown once.
	// (It used to show "half 1.5" in brackets AND "Half day 3" beside it --
	// the same days twice, in two different units.)
	function render_day_counts(s) {
		const half = s.half_days_unpaid || 0;
		const parts = [
			`${__("Worked")} <b>${s.worked_days || 0}</b>${s.wfh ? ` <span class="ea-dim">(${__("{0} WFH", [s.wfh])})</span>` : ""}`,
			`${__("Weekly off / holiday")} <b>${s.off_days || 0}</b>`,
		];
		if (half) parts.push(`<b>${half}</b> ${half === 1 ? __("half day") : __("half days")} <span class="ea-dim">(${flt(half * 0.5, 1)})</span>`);
		const others = [];
		if (s.on_leave) others.push(`${__("Leave")} <b>${s.on_leave}</b>`);
		others.push(`${__("Absent")} <b>${s.absent || 0}</b>`);
		if (s.missing_days) others.push(`<span class="ea-late" title="${__("Working days with no attendance record: unpaid until marked")}">${__("No record")} <b>${s.missing_days}</b></span>`);
		return `<span title="${__("Days paid: worked days + weekly offs and holidays + half a day for each half day")}">${__("Present")} <b>${flt(s.payable_days, 1)}</b></span>
			<span class="ea-dim">=</span> ${parts.join(` <span class="ea-dim">+</span> `)}
			&nbsp;&middot;&nbsp; ${others.join("&nbsp;&middot;&nbsp;")}`;
	}

	function render_manual_deductions(emp, res) {
		const list = res.manual_deductions || [];
		if (!list.length) return "";
		const items = list.map((d) => {
			const who = `${frappe.utils.escape_html(d.by || "")} ${frappe.utils.escape_html(d.on || "")}`;
			const cancel = (res.deductions_locked || d.recurring) ? ""
				: `<a class="ac-ded-cancel" data-employee="${esc_attr(emp)}" data-name="${esc_attr(d.name)}"
					title="${__("Cancel this deduction")}">&#10005;</a>`;
			return `<span class="ac-ded-item ${d.release ? "ac-ded-release" : ""}" title="${who}">
				<a href="/app/additional-salary/${encodeURIComponent(d.name)}" target="_blank">${frappe.utils.escape_html(d.component)}</a>
				${d.release ? "+" : "&minus;"}${format_currency(d.amount)}
				${d.reason ? `<span class="ea-dim">(${frappe.utils.escape_html(d.reason)})</span>` : ""}
				${d.recurring ? `<span class="ea-dim">${__("every month")}</span>` : ""}
				${cancel}</span>`;
		}).join("");
		return `<div class="ac-ded-list"><span class="ac-zone-h">${__("OTHER DEDUCTIONS / RELEASES")}</span>${items}
			${res.deductions_locked ? `<span class="ea-dim" title="${esc_attr(res.deductions_locked)}">${__("locked")}</span>` : ""}</div>`;
	}

	// ---------------------------------------------------------------- leave
	//
	// Only Absent days can become leave. Leave Application's own
	// validate_attendance() refuses a range covering any Present or Work From
	// Home day, so offering the tick anywhere else would only produce an error.
	//
	// Eligibility comes from LEAVE ALLOCATION, not the custom_paid_leave flag
	// on Employee -- that flag is wired to nothing.

	function leave_picked(employee) {
		return state.leave.get(employee) || new Set();
	}

	function render_leave_head(g) {
		const lv = g.leave || {};
		if (!lv.leave_type) return "";
		const picked = leave_picked(g.employee);
		if (!lv.eligible) {
			return `<span class="ac-leave-head ea-dim"
				title="${__("No leave allocation for this employee")}">${__("no")} ${frappe.utils.escape_html(lv.leave_type)}</span>`;
		}
		return `<span class="ac-leave-head">
				<span class="ea-dim">${__("Leave Balance")}</span> <b>${flt(lv.balance, 1)}</b>
				${lv.taken ? `<span class="ea-dim" style="margin-left:7px">${__("Leave Taken")}</span> <b>${lv.taken}</b>` : ""}
				${picked.size ? `<button class="btn btn-xs ac-leave-create" data-employee="${esc_attr(g.employee)}" style="margin-left:7px">${__("Create leave")} (${picked.size})</button>` : ""}
			</span>`;
	}

	function leave_cell(g, row, att) {
		const lv = g.leave || {};
		if (!lv.leave_type) return '<span class="ea-dim">&mdash;</span>';
		if (att.leave_application) {
			return `<span class="ea-dim" title="${frappe.utils.escape_html(att.leave_application)}">&#10003;</span>`;
		}
		if (att.status !== "Absent") return '<span class="ea-dim">&mdash;</span>';
		if (!lv.eligible) {
			return `<span class="ea-dim" title="${__("No leave allocation")}">&#9633;</span>`;
		}
		const picked = leave_picked(g.employee);
		return `<input type="checkbox" class="ac-leave-pick" data-employee="${esc_attr(g.employee)}"
			data-date="${esc_attr(row.date)}" ${picked.has(row.date) ? "checked" : ""}>`;
	}

	function render_day(g, row, bands) {
		const att = row.attendance;
		const date_label = `${row.day_label} ${row.date.slice(8, 10)}`;
		const flag = top_flag(row.flags);
		const flag_cell = flag
			? `<td class="ac-num ${flag.level === "red" ? "ea-cut" : flag.level === "amber" ? "ea-late" : "ea-dim"}" title="${frappe.utils.escape_html(flag.message)}">&#9679;</td>`
			: '<td class="ac-num"></td>';
		const dash = '<td class="ac-num ea-dim">&mdash;</td>';

		if (!att && row.is_future && !row.is_holiday) {
			return `<tr class="ac-day ea-off ac-future" data-date="${esc_attr(row.date)}" data-employee="${esc_attr(g.employee)}"><td></td>${flag_cell}
				<td class="ea-dim ac-indent">${date_label}</td>
				<td colspan="9" class="ea-dim">${__("Upcoming")}</td></tr>`;
		}

		if (!att) {
			if (row.is_holiday) {
				return `<tr class="ac-day ea-off" data-date="${esc_attr(row.date)}" data-employee="${esc_attr(g.employee)}"><td></td>${flag_cell}
					<td class="ea-dim ac-indent">${date_label}</td>
					<td colspan="9" class="ea-dim">${row.is_weekly_off ? __("Weekly off") : frappe.utils.escape_html(row.holiday_description || __("Holiday"))}
						${g.can_create ? `<button class="btn btn-xs ac-create ac-create-inline">${__("Create")}</button>` : ""}</td>
				</tr>`;
			}
			if (!row.in_service) return "";
			const cancelled = (row.flags || []).some((f) => f.code === "cancelled_only");
			const action = g.can_create
				? `<button class="btn btn-xs ac-create ac-create-inline">${__("Create")}</button>`
				: `<span class="ea-dim">${__("Left")}</span>`;
			return `<tr class="ac-day ea-missing" data-date="${esc_attr(row.date)}" data-employee="${esc_attr(g.employee)}">
					<td></td>${flag_cell}
					<td class="ac-indent">${date_label}</td>
					<td colspan="9">${cancelled ? __("Only a cancelled record exists") : __("No attendance record")} ${action}</td>
				</tr>`;
		}

		const pending = state.pending.get(att.name);
		const val = (f) => (pending && f in pending ? pending[f] : att[f]);
		// The pending map is keyed by the SERVER field names (apply_edits reads
		// custom_overtime_hours / custom_late_mark_band), but attendance_data
		// publishes them to the browser without the custom_ prefix. Reading the
		// prefixed name straight off att gave undefined, so the OT input
		// rendered blank on every row and the band never preselected.
		const pv = (pending_key, att_value) =>
			pending && pending_key in pending ? pending[pending_key] : att_value;
		const e = g.entry;
		// Per-day money is display only -- the payable figures live on the
		// summary row above, and now sit in the same columns as these.
		const ot_amount = flt(att.overtime_hours) * flt(ov(g.employee, "ot_rate", e.ot_rate));
		const band = bands.find((b) => b.label === att.late_mark_band);
		const cut = band ? flt(band.fraction) * flt(ov(g.employee, "per_day_rate", e.per_day_rate)) : 0;

		return `<tr class="ac-day ${pending ? "ac-dirty" : ""} ${row.is_holiday ? "ea-worked-off" : ""}" data-name="${esc_attr(att.name)}">
				<td><input type="checkbox" class="ac-pick" ${state.selected.has(att.name) ? "checked" : ""}></td>
				${flag_cell}
				<td class="ac-indent">${date_label}</td>
				<td><input class="ac-in ac-cell" value="${hhmm(val("in_time"))}" placeholder="--:--"></td>
				<td><input class="ac-out ac-cell" value="${hhmm(val("out_time"))}" placeholder="--:--"></td>
				<td class="ac-num">${att.working_hours ? flt(att.working_hours, 2) : '<span class="ea-dim">&mdash;</span>'}</td>
				<td>${status_select(val("status"), att)}</td>
				<td>${visit_select(pv("custom_attendance_type", att.attendance_type), att, val)}</td>
				<td class="ac-num">${leave_cell(g, row, att)}</td>
				<td>${band_select(pv("custom_late_mark_band", att.late_mark_band), att, bands)}</td>
				<td class="ac-num"><input class="ac-cell ac-day-ot ${att.overtime_manual ? "ac-pinned" : ""}"
					value="${day_ot_hhmm(att)}" placeholder="0:00"
					title="${att.overtime_manual ? __("Set by hand - the rules will not recalculate this day") : __("Leave blank for automatic")}"></td>
				<td class="ac-num">${cut ? `<span class="ea-cut">${deduction_down(cut)}</span>` : '<span class="ea-dim">&mdash;</span>'}</td>
			</tr>`;
	}

	// A pending edit shows what was typed; otherwise the exact paid seconds
	// from the server (falls back to the stored hours for older payloads).
	function day_ot_hhmm_saved(att) {
		if (att.overtime_seconds === undefined || att.overtime_seconds === null) {
			return hhmm_from_seconds(flt(att.overtime_hours) * 3600);
		}
		if (att.overtime_manual && !flt(att.overtime_seconds)) return "0:00";
		return hhmm_from_seconds(att.overtime_seconds);
	}

	function day_ot_hhmm(att) {
		const pending = state.pending.get(att.name);
		if (pending && "custom_overtime_hours" in pending) {
			return pending.custom_overtime_hours === "" ? ""
				: hhmm_from_seconds(Math.round(flt(pending.custom_overtime_hours) * 3600));
		}
		if (att.overtime_seconds !== undefined && att.overtime_seconds !== null) {
			// A pinned zero shows "0:00" so it is distinguishable from blank
			// ("automatic").
			if (att.overtime_manual && !flt(att.overtime_seconds)) return "0:00";
			return hhmm_from_seconds(att.overtime_seconds);
		}
		return hhmm_from_seconds(flt(att.overtime_hours) * 3600);
	}

	function band_select(value, att, bands) {
		// Editable so a single day's late mark can be waived without falsifying
		// the punch. Choosing anything here sets custom_late_mark_manual, which
		// stops the rules recalculating this day; "auto" clears it again.
		// "none" must NOT send an empty string: the server treats empty as
		// "reset to automatic", so waiving a late mark would silently come back
		// on the next save. __none__ means "pinned, and the band is cleared".
		// "auto" is selected when nothing is pinned. Marking "none" selected made
		// every ordinary row look like a deliberately waived late mark.
		// What is SELECTED: a pending choice wins over the saved state (a
		// pending "none" used to re-render as "auto", a pending "auto" as "none").
		const pending = state.pending.get(att.name);
		const sel = pending && "custom_late_mark_band" in pending
			? (pending.custom_late_mark_band === "" ? "__auto__" : pending.custom_late_mark_band)
			: (att.late_mark_manual ? (att.late_mark_band || "__none__") : "__auto__");
		const opt = (v, label) => `<option value="${frappe.utils.escape_html(v)}" ${v === sel ? "selected" : ""}>${frappe.utils.escape_html(label)}</option>`;
		return `<select class="ac-cell ac-day-band ${att.late_mark_manual ? "ac-pinned" : ""}"
			title="${att.late_mark_manual ? __("Set by hand - the rules will not recalculate this day") : __("Automatic")}">
			${opt("__auto__", __("auto"))}${opt("__none__", __("none"))}${bands.map((b) => opt(b.label, b.label)).join("")}</select>`;
	}

	function visit_select(value, att, val) {
		// Required only when Present with BOTH punches empty. Without it every
		// site visit reads as a forgotten punch and the flag stops meaning
		// anything. Never required when a punch exists, or for Work From Home.
		const status = val("status");
		const required = status === "Present" && !val("in_time") && !val("out_time");
		const opts = ['<option value="">&mdash;</option>']
			.concat(VISIT_TYPES.map((t) =>
				`<option value="${t}" ${t === value ? "selected" : ""}>${__(t)}</option>`))
			.join("");
		return `<select class="ac-cell ac-visit ${required && !value ? "ac-required" : ""} ${value ? "" : "ea-dim"}"
			title="${required ? __("Required: Present with no punch times") : __("Optional")}">${opts}</select>`;
	}

	function status_select(value, att) {
		// Locked ONLY for a real leave -- one backed by a Leave Application, or
		// carrying a leave type the automation did not write. An auto-applied
		// half day also has a leave_type, and locking those made the punch
		// behind them impossible to correct.
		if (att.genuine_leave) {
			return `<span class="ea-dim" title="${frappe.utils.escape_html(att.leave_type || "")}">${frappe.utils.escape_html(value)} &middot; ${__("leave")}</span>`;
		}
		// "On Leave" is deliberately absent. Setting it here writes the status
		// by SQL with no leave_type or leave_application, because
		// check_leave_record() never runs -- payroll would find no leave to
		// deduct against. On Leave belongs to an approved Leave Application.
		const options = ["Present", "Absent", "Half Day", "Work From Home"];
		// A status the Console cannot set (e.g. a legacy "On Leave" with no
		// leave type) is shown read-only: a dropdown would silently display
		// -- and on the next edit queue -- "Present" instead.
		if (!options.includes(value)) {
			return `<span class="ea-dim">${frappe.utils.escape_html(value || "")}</span>`;
		}
		const pinned = att.status_manual;
		return `<select class="ac-status ac-cell ${pinned ? "ac-pinned" : ""}"
			title="${pinned ? __("Status set by hand - the rules will not re-apply Half Day for this day") : __("Automatic")}">${options
			.map((o) => `<option value="${o}" ${o === value ? "selected" : ""}>${__(o)}</option>`)
			.join("")}</select>`;
	}

	function top_flag(flags) {
		if (!flags || !flags.length) return null;
		return (
			flags.find((f) => f.level === "red") ||
			flags.find((f) => f.level === "amber") ||
			flags[0]
		);
	}

	// "9:33" and "09:33" are the same time.
	function norm_hhmm(v) {
		const m = /^(\d{1,2}):(\d{2})$/.exec(String(v || "").trim());
		return m ? `${m[1].padStart(2, "0")}:${m[2]}` : String(v || "").trim();
	}

	function hhmm(value) {
		if (!value) return "";
		return String(value).length > 10 ? String(value).slice(11, 16) : String(value);
	}

	// ---------------------------------------------------------------- editing

	$body.on("click", ".ac-emp-row", function (e) {
		if ($(e.target).is("input, select, button")) return;
		const employee = String($(this).attr("data-employee"));
		if (state.expanded.has(employee)) state.expanded.delete(employee);
		else state.expanded.add(employee);
		render();
	});

	// Overrides keep only what was TYPED; an amount the Console derived from
	// typed hours/rate is recomputed from the freshly loaded figures, so a
	// reload after Apply cannot leave a stale amount to go into the draft.
	function refresh_derived_overrides() {
		const bands = state.data.bands || [];
		state.overrides.forEach((o, employee) => {
			const g = (state.data.groups || []).find((x) => x.employee === employee);
			if (!g) return;
			if (o._amount_auto) {
				const secs = flt(ov(employee, "ot_hours_hhmm", g.entry.ot_hours_hhmm));
				o.amount = Math.round(secs / 3600 * flt(ov(employee, "ot_rate", g.entry.ot_rate)));
			}
			if (o._late_auto) {
				let fraction = 0;
				bands.forEach((b, i) => {
					fraction += flt(b.fraction) * flt(ov(employee, `band_${i + 1}_count`, g.entry.band_counts[b.label] || 0));
				});
				o.late_amount = deduction_down(fraction * flt(ov(employee, "per_day_rate", g.entry.per_day_rate)));
			}
		});
	}

	$body.on("change", ".ac-sum", function () {
		// Cascade copied from the doctype forms so the Console and the created
		// draft can never produce different figures:
		//   OT h:mm changed -> ot_hours -> amount = round(hours x rate)
		//   rate    changed -> amount = round(hours x rate)
		//   amount  changed -> stands alone (not recomputed until h:mm or rate move)
		//   band count / per-day rate changed -> cut = down(sum(count x fraction) x per_day)
		const employee = String($(this).attr("data-employee"));
		const field = $(this).data("field");
		const raw = $(this).val();
		const g = state.data.groups.find((x) => x.employee === employee);
		if (!g) return;
		const bands = state.data.bands || [];

		if (field === "ot_hours_hhmm") {
			const secs = seconds_from_hhmm(raw);
			if (raw && secs === null) {
				frappe.show_alert({ message: __("Use H:MM, e.g. 2:30"), indicator: "orange" });
				return render();
			}
			// Same minutes as shown (4:43 vs 04:43, or the seconds the display
			// drops): not an edit -- don't override the exact figure.
			const shown = Math.floor(flt(ov(employee, "ot_hours_hhmm", g.entry.ot_hours_hhmm)) / 60) * 60;
			if (raw && secs === shown) return render();
			set_ov(employee, "ot_hours_hhmm", secs || 0);
		} else if (field.startsWith("band_")) {
			// Whole days only: 1.5 would price at 1.5 but be stored as 2.
			if (raw !== "" && !/^\d+$/.test(String(raw).trim())) {
				frappe.show_alert({ message: __("Band counts must be whole numbers (0 or more)"), indicator: "orange" });
				return render();
			}
			set_ov(employee, field, flt(raw));
		} else {
			if (raw !== "" && (isNaN(parseFloat(raw)) || parseFloat(raw) < 0)) {
				frappe.show_alert({ message: __("Enter a number of 0 or more"), indicator: "orange" });
				return render();
			}
			set_ov(employee, field, flt(raw));
		}

		const o = state.overrides.get(employee) || {};
		// Same rule as the server: hours to 2dp, then amount half-up.
		// Exact hours from the seconds; only the amount is rounded (as the server).
		const hours = flt(ov(employee, "ot_hours_hhmm", g.entry.ot_hours_hhmm)) / 3600;
		const rate = flt(ov(employee, "ot_rate", g.entry.ot_rate));

		if (field === "ot_hours_hhmm" || field === "ot_rate") {
			o.amount = Math.round(hours * rate);
			o._amount_auto = true;   // derived -- recomputed after every reload
		}
		if (field === "amount") delete o._amount_auto;       // typed -- stands
		if (field === "late_amount") delete o._late_auto;
		if (field.startsWith("band_") || field === "per_day_rate") {
			const per_day = flt(ov(employee, "per_day_rate", g.entry.per_day_rate));
			let fraction = 0;
			bands.forEach((b, i) => {
				fraction += flt(b.fraction) * flt(ov(employee, `band_${i + 1}_count`, g.entry.band_counts[b.label] || 0));
			});
			o.late_amount = deduction_down(fraction * per_day);
			o._late_auto = true;
		}
		state.overrides.set(employee, o);
		state.netpay.delete(employee);   // the net figure used the old amounts
		state.netver.set(employee, (state.netver.get(employee) || 0) + 1);
		render();
	});

	$body.on("change", ".ac-leave-pick", function (e) {
		e.stopPropagation();
		const emp = String($(this).attr("data-employee"));
		const date = String($(this).data("date"));
		const g = state.data.groups.find((x) => x.employee === emp);
		const picked = leave_picked(emp);

		if (this.checked) {
			// Hard stop at the balance. validate_balance_leaves() would throw on
			// creation anyway, and a raw Frappe error after ticking eight days is
			// a worse experience than refusing the seventh.
			const balance = flt((g && g.leave && g.leave.balance) || 0);
			if (picked.size + 1 > balance) {
				this.checked = false;
				frappe.show_alert({
					message: __("Only {0} day(s) of leave available", [balance]),
					indicator: "orange",
				});
				return;
			}
			picked.add(date);
		} else {
			picked.delete(date);
		}
		state.leave.set(emp, picked);
		render();
	});

	$body.on("click", ".ac-leave-create", function (e) {
		e.stopPropagation();
		const emp = String($(this).attr("data-employee"));
		const dates = Array.from(leave_picked(emp));
		if (!dates.length) return;
		frappe.confirm(
			__("Create approved leave for {0} day(s)? The attendance for those days becomes On Leave.", [dates.length]),
			() => frappe.call({
				method: "rapl_payroll_automation.api.attendance_console.create_leave_applications",
				args: { employee: emp, dates: JSON.stringify(dates) },
				freeze: true,
				callback(r) {
					const res = r.message || {};
					frappe.msgprint({
						title: __("{0} created, {1} failed",
								  [(res.created || []).length, (res.failed || []).length]),
						indicator: (res.failed || []).length ? "orange" : "green",
						message:
							(res.created || []).map((c) =>
								`<div><a href="${encodeURI(c.route)}" target="_blank">${frappe.utils.escape_html(c.name)}</a> &mdash; ${frappe.datetime.str_to_user(c.from_date)} to ${frappe.datetime.str_to_user(c.to_date)} (${c.days})</div>`).join("") +
							(res.failed || []).map((f) =>
								`<div class="text-muted">${f.from_date}: ${frappe.utils.escape_html(f.error)}</div>`).join(""),
					});
					state.leave.delete(emp);
					do_load(loaded_period(), state.loaded_employee);
				},
			})
		);
	});

	$body.on("click", ".ac-adv-head", function (e) {
		e.stopPropagation();
		const key = "adv:" + String($(this).attr("data-employee"));
		if (state.expanded.has(key)) state.expanded.delete(key);
		else state.expanded.add(key);
		render();
	});

	$body.on("click", ".ac-adv-pick", function (e) {
		e.stopPropagation();
		const emp = String($(this).attr("data-employee"));
		const adv = $(this).data("advance");
		const picked = state.adv.get(emp) || new Set();
		if (this.checked) picked.add(adv);
		else picked.delete(adv);
		state.adv.set(emp, picked);
		state.netpay.delete(emp);   // the net figure used the old advance total
		state.netver.set(emp, (state.netver.get(emp) || 0) + 1);
		render();
	});

	$body.on("click", ".ac-netpay", function (e) {
		e.stopPropagation();
		const emp = String($(this).attr("data-employee"));
		const g = state.data && state.data.groups.find((x) => x.employee === emp);
		if (!g) {
			// Never fail silently -- this button used to do nothing at all for
			// IDs like "75" (jQuery's .data() turned them into the number 75).
			frappe.show_alert({ message: __("Reload the console and try again."), indicator: "orange" });
			return;
		}
		const range = loaded_period();
		const token = state.data && state.data.loaded_at;
		const ver = state.netver.get(emp) || 0;   // edits made while it runs make the result stale
		const stale = () => !state.data || state.data.loaded_at !== token || (state.netver.get(emp) || 0) !== ver;
		const $btn = $(this);
		// A re-render recreates the button, so the busy flag lives in state.
		if ($btn.prop("disabled") || state.netpay_busy.has(emp)) return;
		state.netpay_busy.add(emp);
		$btn.prop("disabled", true).text(__("Computing..."));
		frappe.call({
			method: "rapl_payroll_automation.api.attendance_console.compute_net_pay",
			args: {
				employee: emp,
				start_date: range.start,
				end_date: range.end,
				// The Console's pending amounts -- not yet submitted, so the
				// preview slip cannot see them on its own.
				overtime: ov(emp, "amount", g.entry.ot_amount) || 0,
				late_mark: ov(emp, "late_amount", g.entry.late_amount) || 0,
				advance: advance_total(g),
			},
			// No page freeze: one slow employee must not lock the whole
			// console, and an error must release the button.
			freeze: false,
			callback(r) {
				// The grid was reloaded (other month / filter) while this ran:
				// the result belongs to a view that is gone.
				if (stale()) return;
				state.netpay.set(emp, r.message || { error: __("No result returned") });
				state.netopen.add(emp);
				render();
			},
			error() {
				if (stale()) return;
				state.netpay.set(emp, { error: __("Could not compute - see Error Log, or try again.") });
				render();
			},
			always() {
				state.netpay_busy.delete(emp);
				$btn.prop("disabled", false);
				// Not after a failed reload: that would replace its error message.
				if (state.data) render();
			},
		});
	});

	// ------------------------------------------------- pay acknowledgement
	//
	// The month's Pay Acknowledgement Register is printed beforehand. When a
	// worker comes to the desk: Compute net pay (shown on screen), the worker
	// signs their row, HR clicks Signed -- which stores the net pay and the
	// figures at that moment (api/pay_acknowledgement.py). Not optional:
	// a Salary Slip cannot be submitted for a worker who has not signed.

	function load_ack_status(range) {
		state.ack = new Map();
		state.ack_register = null;
		frappe.call({
			method: "rapl_payroll_automation.api.pay_acknowledgement.get_row_status",
			args: { start_date: range.start, end_date: range.end },
			callback(r) {
				const m = r.message || {};
				state.ack_register = m.register || null;
				Object.entries(m.rows || {}).forEach(([emp, row]) => state.ack.set(emp, row));
				if (state.data) render();
			},
		});
	}

	function ack_controls(emp) {
		if (!state.ack_register) {
			return `<span class="ea-dim" title="${__("Create it with the Acknowledgement register button")}">${__("no register yet")}</span>`;
		}
		const row = state.ack.get(emp);
		if (!row) return `<span class="ea-late">${__("not on the register")}</span>`;
		const badge = {
			Signed: `<span class="indicator-pill green">${__("Signed")} ${format_currency(row.signed_net_pay)}</span>`,
			Disputed: `<span class="indicator-pill orange">${__("Disputed")}</span>`,
			Exempt: `<span class="indicator-pill gray">${__("Exempt")}</span>`,
		}[row.status] || `<span class="indicator-pill blue">${__("Not signed")}</span>`;
		const exempt = frappe.user.has_role("HR Manager")
			? `<button class="btn btn-xs btn-default ac-ack-exempt" data-employee="${esc_attr(emp)}">${__("Exempt")}</button>` : "";
		return `${badge}
			<button class="btn btn-xs btn-primary ac-ack-signed" data-employee="${esc_attr(emp)}">${__("Signed")}</button>
			<button class="btn btn-xs btn-default ac-ack-disputed" data-employee="${esc_attr(emp)}">${__("Disputed")}</button>
			${exempt}`;
	}

	function ack_group(btn) {
		const emp = String($(btn).attr("data-employee"));
		const g = state.data && state.data.groups.find((x) => x.employee === emp);
		if (!g) frappe.show_alert({ message: __("Reload the console and try again."), indicator: "orange" });
		return [emp, g];
	}

	$body.on("click", ".ac-ack-signed", function (e) {
		e.stopPropagation();
		const [emp, g] = ack_group(this);
		if (!g) return;
		if (state.pending.size) {
			frappe.msgprint(__("Save or discard your attendance changes first: the worker signs for saved figures."));
			return;
		}
		const range = loaded_period();
		const shown = (state.netpay.get(emp) || {}).net_pay;
		frappe.confirm(
			__("Has {0} checked their row on the sheet and seen the net pay {1} on screen, and signed?",
				[frappe.utils.escape_html(g.employee_name || emp), format_currency(shown)]),
			() => frappe.call({
				method: "rapl_payroll_automation.api.pay_acknowledgement.mark_signed",
				args: {
					employee: emp, start_date: range.start, end_date: range.end,
					overtime: ov(emp, "amount", g.entry.ot_amount) || 0,
					late_mark: ov(emp, "late_amount", g.entry.late_amount) || 0,
					advance: advance_total(g),
				},
				freeze: true,
				callback(r) {
					const m = r.message || {};
					state.ack.set(emp, { status: "Signed", signed_net_pay: m.net_pay, correction: m.correction });
					render();
					if (Math.abs(flt(m.net_pay) - flt(shown)) > 0.005) {
						frappe.msgprint({
							title: __("Net pay changed"),
							indicator: "red",
							message: __("Net pay is now {0}, not {1} as computed earlier (something changed in between). This is the amount saved as signed for: make sure the worker has seen it.",
								[format_currency(m.net_pay), format_currency(shown)])
								+ (m.correction ? `<br><br>${__("Also write")}: <b>${frappe.utils.escape_html(m.correction)}</b>` : ""),
						});
					} else if (m.correction) {
						frappe.msgprint({
							title: __("Overwrite the printed figures"),
							indicator: "orange",
							message: __("The figures changed since the sheet was printed. Overwrite them on {0}'s row and have the worker initial the change:", [frappe.utils.escape_html(g.employee_name || emp)])
								+ `<br><br><b>${frappe.utils.escape_html(m.correction)}</b>`,
						});
					} else {
						frappe.show_alert({ message: __("Signed for {0}", [format_currency(m.net_pay)]), indicator: "green" });
					}
				},
			})
		);
	});

	$body.on("click", ".ac-ack-disputed", function (e) {
		e.stopPropagation();
		const [emp, g] = ack_group(this);
		if (!g) return;
		const range = loaded_period();
		frappe.prompt(
			{ fieldname: "note", fieldtype: "Small Text", reqd: 1, label: __("What does the worker dispute?") },
			(v) => frappe.call({
				method: "rapl_payroll_automation.api.pay_acknowledgement.mark_disputed",
				args: { employee: emp, start_date: range.start, end_date: range.end, note: v.note },
				callback() {
					const row = state.ack.get(emp) || {};
					state.ack.set(emp, Object.assign({}, row, { status: "Disputed" }));
					render();
					frappe.show_alert({ message: __("Marked Disputed. Fix it here, then click Signed once the worker signs."), indicator: "orange" }, 8);
				},
			}),
			__("Disputed: {0}", [g.employee_name || emp]),
			__("Save")
		);
	});

	$body.on("click", ".ac-ack-exempt", function (e) {
		e.stopPropagation();
		const [emp, g] = ack_group(this);
		if (!g) return;
		const range = loaded_period();
		frappe.prompt(
			{ fieldname: "reason", fieldtype: "Small Text", reqd: 1, label: __("Why can this worker not sign? (e.g. left on 28 Oct)") },
			(v) => frappe.call({
				method: "rapl_payroll_automation.api.pay_acknowledgement.mark_exempt",
				args: { employee: emp, start_date: range.start, end_date: range.end, reason: v.reason },
				callback() {
					const row = state.ack.get(emp) || {};
					state.ack.set(emp, Object.assign({}, row, { status: "Exempt" }));
					render();
				},
			}),
			__("Exempt from signing: {0}", [g.employee_name || emp]),
			__("Save")
		);
	});

	// ------------------------------------------------- hand-added deductions
	//
	// A penalty / canteen / damage deduction for this month. Saved at once as a
	// submitted Additional Salary (api/console_deductions.py) with a required
	// reason, then net pay is recomputed. Locked once the worker has signed for
	// the month or the salary slip is submitted.

	function recompute_pay(emp) {
		state.netpay.delete(emp);
		state.netver.set(emp, (state.netver.get(emp) || 0) + 1);
		render();
		const $btn = $body.find(".ac-netpay").filter(function () {
			return String($(this).attr("data-employee")) === emp;
		});
		if ($btn.length) $btn.first().trigger("click");
	}

	function draft_slip_note(r) {
		const slip = r && r.message && r.message.draft_slip;
		if (slip) {
			frappe.msgprint(__("A draft salary slip ({0}) already exists for this month. Open it and save it again so it includes this change.",
				[`<a href="/app/salary-slip/${encodeURIComponent(slip)}" target="_blank">${frappe.utils.escape_html(slip)}</a>`]));
		}
	}

	function deduction_dialog(emp, g, components) {
		if (!components.length) {
			frappe.msgprint(__("There is no Deduction component to use. Create one in Salary Component (Type: Deduction), e.g. Penalty, with its account."));
			return;
		}
		const range = loaded_period();
		const d = new frappe.ui.Dialog({
			title: __("Deduction for {0} ({1})", [g.employee_name || emp, month_label(range)]),
			fields: [
				{ fieldname: "salary_component", fieldtype: "Select", label: __("Component"), reqd: 1,
					options: components.map((c) => c.name), default: components[0].name },
				{ fieldname: "amount", fieldtype: "Currency", label: __("Amount"), reqd: 1, non_negative: 1 },
				{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1,
					description: __("The worker may ask why. Be specific, e.g. 'Broke the drill bit on 12 Dec'.") },
			],
			primary_action_label: __("Deduct"),
			primary_action(v) {
				if (flt(v.amount) <= 0) {
					frappe.msgprint(__("Enter an amount above zero."));
					return;
				}
				d.get_primary_btn().prop("disabled", true);
				frappe.call({
					method: "rapl_payroll_automation.api.console_deductions.add_deduction",
					args: { employee: emp, start_date: range.start, end_date: range.end,
						salary_component: v.salary_component, amount: v.amount, reason: v.reason },
					freeze: true,
					callback(r) {
						d.hide();
						frappe.show_alert({ message: __("Deducted {0} ({1})", [format_currency(v.amount), v.salary_component]), indicator: "green" });
						draft_slip_note(r);
						recompute_pay(emp);
					},
					always() { d.get_primary_btn().prop("disabled", false); },
				});
			},
		});
		d.show();
	}

	function month_label(range) {
		return frappe.datetime.str_to_obj(range.start).toLocaleDateString(undefined, { month: "long", year: "numeric" });
	}

	$body.on("click", ".ac-ded-add", function (e) {
		e.stopPropagation();
		const emp = String($(this).attr("data-employee"));
		const g = state.data && state.data.groups.find((x) => x.employee === emp);
		if (!g) {
			frappe.show_alert({ message: __("Reload the console and try again."), indicator: "orange" });
			return;
		}
		if (state.ded_components) {
			deduction_dialog(emp, g, state.ded_components);
			return;
		}
		frappe.call({
			method: "rapl_payroll_automation.api.console_deductions.get_deduction_components",
			callback(r) {
				state.ded_components = r.message || [];
				deduction_dialog(emp, g, state.ded_components);
			},
		});
	});

	$body.on("click", ".ac-held-release", function (e) {
		e.stopPropagation();
		const emp = String($(this).attr("data-employee"));
		const held = flt($(this).attr("data-held"));
		const g = state.data && state.data.groups.find((x) => x.employee === emp);
		const range = loaded_period();
		const d = new frappe.ui.Dialog({
			title: __("Release held salary – {0} ({1})", [(g && g.employee_name) || emp, month_label(range)]),
			fields: [
				{ fieldtype: "HTML", options: `<p class="text-muted small">${__("Still held from earlier months: {0}", [format_currency(held)])}</p>` },
				{ fieldname: "amount", fieldtype: "Currency", label: __("Amount to pay back this month"), reqd: 1, default: held },
				{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1,
					description: __("e.g. 'Tool kit returned on 10 Jan'") },
			],
			primary_action_label: __("Release"),
			primary_action(v) {
				if (flt(v.amount) <= 0 || flt(v.amount) > held) {
					frappe.msgprint(__("Enter an amount from 1 up to {0}.", [format_currency(held)]));
					return;
				}
				d.get_primary_btn().prop("disabled", true);
				frappe.call({
					method: "rapl_payroll_automation.api.console_deductions.release_withheld",
					args: { employee: emp, start_date: range.start, end_date: range.end, amount: v.amount, reason: v.reason },
					freeze: true,
					callback(r) {
						d.hide();
						frappe.show_alert({ message: __("Released {0}", [format_currency(v.amount)]), indicator: "green" });
						draft_slip_note(r);
						recompute_pay(emp);
					},
					always() { d.get_primary_btn().prop("disabled", false); },
				});
			},
		});
		d.show();
	});

	$body.on("click", ".ac-ded-cancel", function (e) {
		e.stopPropagation();
		e.preventDefault();
		const emp = String($(this).attr("data-employee"));
		const name = String($(this).attr("data-name"));
		const range = loaded_period();
		const d = ((state.netpay.get(emp) || {}).manual_deductions || []).find((x) => x.name === name) || {};
		frappe.confirm(
			__("Cancel {0} of {1}?", [frappe.utils.escape_html(d.component || name), format_currency(d.amount || 0)]),
			() => frappe.call({
				method: "rapl_payroll_automation.api.console_deductions.cancel_deduction",
				args: { name, start_date: range.start, end_date: range.end },
				freeze: true,
				callback(r) {
					frappe.show_alert({ message: __("Deduction cancelled"), indicator: "orange" });
					draft_slip_note(r);
					recompute_pay(emp);
				},
			})
		);
	});

	// ------------------------------------------------- printable pay statement
	// The worker's whole month (every day) + the full Compute net pay
	// breakdown, for HR's file or to hand over. Nothing is stored.

	function pay_statement_html(d) {
		const e = frappe.utils.escape_html;
		const money = (v) => format_currency(v);
		const p = d.pay || {};
		const att = d.attendance || {};
		const day_rows = (d.days || []).map((x) => {
			const off = ["WO", "H", ""].includes(x.code);
			const bad = ["A", "HD", "NR"].includes(x.code);
			return `<tr class="${off ? "off" : ""}">
				<td>${e(frappe.datetime.str_to_user(x.date))}</td><td>${e(x.day)}</td>
				<td class="st${bad ? " bad" : ""}">${e(x.code)}</td><td>${e(x.in)}</td><td>${e(x.out)}</td>
				<td>${e(x.hours)}</td><td>${e(x.ot)}</td><td class="lm">${e(x.late)}</td>
				<td class="note">${e(x.note)}</td></tr>`;
		}).join("");
		const lines = (rows) => (rows || []).map((r) =>
			`<tr><td>${e(r.component)}</td><td class="amt">${money(r.amount)}</td></tr>`).join("");
		const bands = (att.bands || []).map((b) =>
			`<span class="band">${e(b.label)}: <b>${b.count || 0}</b></span>`).join("");
		const net = p.rounded_total || p.net_pay;
		return `<!DOCTYPE html><html><head><meta charset="utf-8"><title>${e(d.employee_name || d.employee)} - ${e(d.month_label)}</title>
<style>
	@page { size: A4 portrait; margin: 10mm; }
	body { font-family: Arial, sans-serif; font-size: 11px; color: #111; margin: 0; }
	h2 { font-size: 15px; margin: 0 0 2px; }
	.sub { color: #555; margin-bottom: 6px; }
	table { width: 100%; border-collapse: collapse; }
	.meta td { padding: 2px 4px; }
	.days th, .days td { border: 1px solid #999; padding: 1px 4px; text-align: center; }
	.days th { background: #eee; }
	.days tr.off td { background: #f4f4f4; color: #666; }
	.days td.bad { font-weight: bold; }
	.days td.lm { font-weight: bold; color: #b45309; }
	.days td.note { text-align: left; }
	.summary { margin: 6px 0; padding: 5px 8px; border: 1px solid #999; }
	.summary span { margin-right: 14px; }
	.band { background: #fbe3c6; padding: 1px 6px; border-radius: 3px; }
	.pay td { vertical-align: top; padding: 2px 4px; width: 50%; }
	.lines td { border-bottom: 1px solid #ddd; padding: 2px 4px; }
	.lines td.amt { text-align: right; }
	.tot td { font-weight: bold; border-top: 1px solid #333; }
	.net { margin-top: 6px; border: 2px solid #111; padding: 6px 10px; font-size: 14px; }
	.net b { font-size: 18px; }
	.foot { margin-top: 8px; font-size: 9px; color: #555; display: flex; justify-content: space-between; }
	.warn { margin-top: 6px; color: #b91c1c; font-size: 10px; }
</style></head><body>
	<h2>${e(d.company || "")}</h2>
	<div class="sub">Attendance &amp; Pay Statement &mdash; <b>${e(d.month_label)}</b>${p.month_in_progress ? " (month in progress: figures so far)" : ""}</div>
	<table class="meta"><tr>
		<td><b>${e(d.employee)}</b> &middot; ${e(d.employee_name || "")}</td>
		<td>${e(d.designation || "")}${d.department ? " &middot; " + e(d.department) : ""}</td>
		<td style="text-align:right">${e(frappe.datetime.str_to_user(d.start_date))} &ndash; ${e(frappe.datetime.str_to_user(d.end_date))}</td>
	</tr></table>
	<table class="days" style="margin-top:4px">
		<tr><th>Date</th><th>Day</th><th>Status</th><th>In</th><th>Out</th><th>Hours</th><th>OT</th><th>Late</th><th>Note</th></tr>
		${day_rows}
	</table>
	<div class="summary">
		<span>Present: <b>${att.present}</b>${att.half_days ? ` (${att.half_days} HD)` : ""}</span>
		<span>Absent: <b>${att.absent}</b></span>
		<span>Late marks: <b>${att.late_marks || 0}</b></span> ${bands}
		<span style="margin-left:14px">OT: <b>${e(att.ot || "0:00")}</b></span>
	</div>
	<table class="pay"><tr>
		<td><b>Earnings</b><table class="lines">${lines(p.earnings)}
			<tr class="tot"><td>Gross</td><td class="amt">${money(p.gross_pay)}</td></tr></table></td>
		<td><b>Deductions</b><table class="lines">${lines(p.deductions)}
			<tr class="tot"><td>Total deductions</td><td class="amt">${money(p.total_deduction)}</td></tr></table></td>
	</tr></table>
	<div class="net">Paid days: <b style="font-size:14px">${flt(p.payment_days)}</b> of ${flt(p.total_working_days)}
		<span style="float:right">Net pay: <b>${money(net)}</b></span></div>
	${(p.setup_warnings || []).length ? `<div class="warn">${(p.setup_warnings || []).map(e).join("<br>")}</div>` : ""}
	<div class="foot">
		<span>P present · A absent · HD half day · L leave · WO weekly off · H holiday · NR no record · Late = late-mark band</span>
		<span>Printed ${e(frappe.datetime.now_datetime())} by ${e(frappe.session.user_fullname || frappe.session.user)}</span>
	</div>
	<script>window.onload = function () { window.print(); };<\/script>
</body></html>`;
	}

	$body.on("click", ".ac-pay-print", function (e) {
		e.stopPropagation();
		const emp = String($(this).attr("data-employee"));
		const g = state.data && state.data.groups.find((x) => x.employee === emp);
		if (!g) return;
		if (state.pending.size) {
			frappe.msgprint(__("Save or discard your attendance changes first: the print shows saved attendance."));
			return;
		}
		const win = window.open("", "_blank");   // now, while the click still counts (pop-up blockers)
		const range = loaded_period();
		frappe.call({
			method: "rapl_payroll_automation.api.pay_statement.get_pay_statement",
			args: {
				employee: emp, start_date: range.start, end_date: range.end,
				overtime: ov(emp, "amount", g.entry.ot_amount) || 0,
				late_mark: ov(emp, "late_amount", g.entry.late_amount) || 0,
				advance: advance_total(g),
			},
			freeze: true,
			freeze_message: __("Preparing the statement..."),
			callback(r) {
				if (!r.message) { if (win) win.close(); return; }
				const html = pay_statement_html(r.message);
				if (win) {
					win.document.open();
					win.document.write(html);
					win.document.close();
				} else {
					frappe.msgprint(__("Allow pop-ups for this site to print."));
				}
			},
			error() { if (win) win.close(); },
		});
	});

	$body.on("click", ".ac-pay-toggle", function (e) {
		e.stopPropagation();
		const emp = String($(this).closest(".ac-netpay-bar").attr("data-employee"));
		if (state.netopen.has(emp)) state.netopen.delete(emp);
		else state.netopen.add(emp);
		render();
	});

	$body.on("change", ".ac-visit", function () {
		const $tr = $(this).closest("tr");
		const name = $tr.data("name");
		const att = find_attendance(name);
		if (!att) return;
		const entry = state.pending.get(name) || { name, modified: att.modified };
		const visit = $(this).val() || "";
		if (visit === (att.attendance_type || "")) delete entry.custom_attendance_type;
		else entry.custom_attendance_type = visit;
		if (Object.keys(entry).filter((k) => k !== "name" && k !== "modified").length === 0) {
			state.pending.delete(name);
			$tr.removeClass("ac-dirty");
		} else {
			state.pending.set(name, entry);
			$tr.addClass("ac-dirty");
		}
		render_footer();
	});

	$body.on("change", ".ac-day-ot, .ac-day-band", function () {
		const $tr = $(this).closest("tr");
		const name = $tr.data("name");
		const att = find_attendance(name);
		if (!att) return;
		const entry = state.pending.get(name) || { name, modified: att.modified };
		if ($(this).hasClass("ac-day-ot")) {
			const v = String($(this).val() || "").trim();
			// Blank resets this day to automatic; a value pins it.
			if (v !== "" && seconds_from_hhmm(v) === null) {
				frappe.show_alert({ message: __("Use H:MM, e.g. 2:30"), indicator: "orange" });
				$(this).val("");
				return;
			}
			// Typed back exactly what was shown: not a change. The display drops
			// seconds, so treating it as one would turn a pinned 4:43:48 into
			// 4:43:00 (or pin an automatic day) without anyone meaning to.
			if (v !== "" && seconds_from_hhmm(v) === seconds_from_hhmm(day_ot_hhmm_saved(att))) {
				delete entry.custom_overtime_hours;
				if (Object.keys(entry).filter((k) => k !== "name" && k !== "modified").length === 0) {
					state.pending.delete(name);
					$tr.removeClass("ac-dirty");
				} else {
					state.pending.set(name, entry);
				}
				render_footer();
				return;
			}
			entry.custom_overtime_hours = v === "" ? "" : seconds_from_hhmm(v) / 3600;
		} else {
			const v = $(this).val();
			// "" resets to automatic; "__none__" pins a cleared band.
			entry.custom_late_mark_band = v === "__auto__" ? "" : v;
		}
		state.pending.set(name, entry);
		$tr.addClass("ac-dirty");
		render_footer();
	});

	// "H:MM" or whole hours only. Anything else is null -- the callers refuse
	// it. ("abc" used to become 0, i.e. a hand-pinned zero; "2.30" became 2:18.)
	function seconds_from_hhmm(v) {
		const t = String(v === undefined || v === null ? "" : v).trim();
		const m = /^(\d{1,3})(?::([0-5]\d))?$/.exec(t);
		if (!m) return null;
		return parseInt(m[1], 10) * 3600 + (m[2] ? parseInt(m[2], 10) * 60 : 0);
	}

	$body.on("change", ".ac-in, .ac-out, .ac-status", function () {
		const $tr = $(this).closest("tr");
		const name = $tr.data("name");
		if (!name) return;
		const att = find_attendance(name);
		if (!att) return;

		const entry = state.pending.get(name) || { name, modified: att.modified };
		const $in = $tr.find(".ac-in");
		const $out = $tr.find(".ac-out");
		const $status = $tr.find(".ac-status");

		// Send ONLY what changed. The boxes show HH:MM without seconds, so
		// resending an untouched punch stored 22:43:48 as 22:43:00 -- moving
		// overtime by up to 59 s and possibly a late mark across a band edge.
		// The server leaves any field that is not sent exactly as it is.
		const in_now = combine($tr, $in.val());
		const out_now = combine($tr, $out.val());
		if (norm_hhmm(in_now) !== norm_hhmm(hhmm(att.in_time))) entry.in_time = in_now;
		else delete entry.in_time;
		if (norm_hhmm(out_now) !== norm_hhmm(hhmm(att.out_time))) entry.out_time = out_now;
		else delete entry.out_time;
		if ($status.length && $status.val() !== att.status) entry.status = $status.val();
		else delete entry.status;
		if (Object.keys(entry).filter((k) => k !== "name" && k !== "modified").length === 0) {
			state.pending.delete(name);
			$tr.removeClass("ac-dirty");
			render_footer();
			return;
		}

		state.pending.set(name, entry);
		$tr.addClass("ac-dirty");
		render_footer();
	});

	function combine($tr, time_value) {
		// Deliberately returns the bare "HH:MM". The server combines it with
		// the record's own attendance_date, so the browser never builds a
		// datetime and cannot get the date wrong.
		return time_value ? String(time_value).trim() : null;
	}

	function find_attendance(name) {
		for (const g of state.data.groups) {
			for (const row of g.rows) {
				if (row.attendance && row.attendance.name === name) return row.attendance;
			}
		}
		return null;
	}

	function find_row(name) {
		return row_for(name);
	}

	// Days that can be selected: every attendance record (draft or submitted)
	// of one employee, or of everyone loaded -- collapsed employees included.
	function selectable_names(g) {
		const groups = g ? [g] : ((state.data && state.data.groups) || []);
		const out = [];
		groups.forEach((grp) => (grp.rows || []).forEach((row) => {
			const att = row.attendance;
			if (att && att.name && att.docstatus !== 2) out.push(att.name);
		}));
		return out;
	}

	function set_selected(names, on) {
		names.forEach((n) => (on ? state.selected.add(n) : state.selected.delete(n)));
		render();   // also redraws the bulk bar
	}

	$body.on("change", ".ac-pick-all", function () {
		set_selected(selectable_names(), this.checked);
	});

	$body.on("change", ".ac-pick-emp", function (e) {
		e.stopPropagation();
		const emp = String($(this).attr("data-employee"));
		const g = state.data && state.data.groups.find((x) => x.employee === emp);
		if (g) set_selected(selectable_names(g), this.checked);
	});

	$body.on("change", ".ac-pick", function () {
		const name = $(this).closest("tr").data("name");
		if (!name) return;
		if (this.checked) state.selected.add(name);
		else state.selected.delete(name);
		render_bulk();
	});

	// ---------------------------------------------------------------- bulk

	function render_bulk() {
		const $bar = $body.find(".ac-bulk");
		if (!state.selected.size) return $bar.hide().empty();
		$bar.show().html(`
			<span class="ac-bulk-count">${__("{0} selected", [state.selected.size])}</span>
			<span>${__("Set out time")}</span>
			<input class="ac-bulk-out" placeholder="18:00" style="width:70px">
			<span>${__("Status")}</span>
			<select class="ac-bulk-status" style="width:auto">
				<option value="">${__("Leave unchanged")}</option>
				${["Present", "Absent", "Half Day"].map((o) => `<option>${o}</option>`).join("")}
			</select>
			<button class="btn btn-xs ac-bulk-apply">${__("Apply to selected")}</button>
			<button class="btn btn-xs ac-recalc">${__("Recalculate")}</button>
			<button class="btn btn-xs ac-clear-sel">${__("Clear")}</button>
		`);
	}

	$body.on("click", ".ac-clear-sel", () => { state.selected.clear(); render(); });

	$body.on("click", ".ac-bulk-apply", function () {
		const out = $body.find(".ac-bulk-out").val();
		const st = $body.find(".ac-bulk-status").val();
		if (!out && !st) return frappe.msgprint(__("Nothing to set."));

		state.selected.forEach((name) => {
			const att = find_attendance(name);
			if (!att) return;
			const entry = state.pending.get(name) || { name, modified: att.modified };
			// Only real changes (an unchanged out time would lose its seconds),
			// and never a status change on a day decided by leave.
			if (out && norm_hhmm(out) !== norm_hhmm(hhmm(att.out_time))) entry.out_time = String(out).trim();
			if (st && st !== att.status && !att.genuine_leave) entry.status = st;
			if (Object.keys(entry).filter((k) => k !== "name" && k !== "modified").length === 0) return;
			state.pending.set(name, entry);
		});
		render();
	});

	function row_for(name) {
		for (const g of state.data.groups) {
			for (const row of g.rows) {
				if (row.attendance && row.attendance.name === name) return row;
			}
		}
		return null;
	}

	$body.on("click", ".ac-recalc", function () {
		const names = Array.from(state.selected);
		// Recalculate stamps a new "modified"; a pending edit on the same row
		// would then be rejected as "changed by someone else".
		const clash = names.filter((n) => state.pending.has(n));
		if (clash.length) {
			return frappe.msgprint(__("Apply or discard the {0} unsaved row(s) in your selection first.", [clash.length]));
		}
		const run = (confirm_processed) => frappe.call({
			method: "rapl_payroll_automation.api.attendance_console.recalculate",
			args: { names: JSON.stringify(names), confirm_processed },
			freeze: true,
			callback(r) {
				const res = r.message || {};
				const needs = (res.failed || []).filter((f) => f.needs_confirmation);
				if (needs.length && !confirm_processed) {
					return frappe.confirm(
						needs.map((f) => frappe.utils.escape_html(f.error)).join("<br><br>") +
							"<br><br><b>" + __("Recalculate anyway?") + "</b>",
						() => run(1),
						() => { report(res); do_load(loaded_period(), state.loaded_employee); }
					);
				}
				report(res);
				do_load(loaded_period(), state.loaded_employee);
			},
		});
		run(0);
	});

	// ---------------------------------------------------------------- create

	$body.on("click", ".ac-create", function () {
		const $tr = $(this).closest("tr");
		const employee = String($tr.attr("data-employee"));
		const date = String($tr.attr("data-date"));

		const d = new frappe.ui.Dialog({
			title: __("Create attendance"),
			fields: [
				{ fieldname: "info", fieldtype: "HTML",
				  options: `<p class="text-muted">${employee} &middot; ${frappe.datetime.str_to_user(date)}</p>` },
				{ fieldname: "status", label: __("Status"), fieldtype: "Select",
				  options: ["Present", "Absent", "Half Day", "Work From Home"], default: "Present" },
				{ fieldname: "in_time", label: __("In"), fieldtype: "Data",
				  description: __("24-hour, e.g. 09:33") },
				{ fieldname: "out_time", label: __("Out"), fieldtype: "Data",
				  description: __("24-hour, e.g. 18:04") },
			],
			primary_action_label: __("Create"),
			primary_action(values) {
				d.hide();
				frappe.call({
					method: "rapl_payroll_automation.api.attendance_console.create_attendance",
					args: {
						// Bare "HH:MM" -- the server combines it with
						// attendance_date. Building the datetime here was the
						// source of silently-created records with no punches.
						rows: JSON.stringify([{
							employee,
							attendance_date: date,
							status: values.status,
							in_time: values.in_time || null,
							out_time: values.out_time || null,
						}]),
					},
					freeze: true,
					callback(r) {
						const res = r.message || {};
						(res.created || []).forEach((c) => {
							if ((values.in_time || values.out_time) && !c.in_time && !c.out_time) {
								frappe.msgprint({
									title: __("Created without punch times"),
									indicator: "orange",
									message: __("The times were not saved. Check the format is HH:MM."),
								});
							}
							if (c.status_changed) {
								frappe.msgprint(
									__("Created as {0} instead of what you chose &mdash; an approved Leave Application covers this day.", [c.status])
								);
							}
						});
						(res.failed || []).forEach((f) => frappe.msgprint({
							title: __("Could not create"), indicator: "red", message: frappe.utils.escape_html(f.error || ""),
						}));
						do_load(loaded_period(), state.loaded_employee);
					},
				});
			},
		});
		d.show();
	});

	// ---------------------------------------------------------------- apply

	function render_footer() {
		const $foot = $body.find(".ac-foot");
		const count = state.pending.size;
		const loaded = state.data ? state.data.loaded_at : null;

		if (!state.data) return $foot.hide();
		const ovs = state.overrides.size;
		$foot.show().html(`
			<span class="${count ? "ac-dirty-text" : "ea-dim"}">${count ? __("{0} unsaved", [count]) : __("No unsaved changes")}</span>
			${ovs ? `<span class="ac-dirty-text">${__("{0} manual override(s)", [ovs])}</span>` : ""}
			<span class="ea-dim">${loaded ? __("Loaded {0}", [loaded.slice(11, 16)]) : ""}</span>
			<span style="flex:1"></span>
			<button class="btn btn-xs ac-draft-ot">${__("OT draft")}</button>
			<button class="btn btn-xs ac-draft-lm">${__("Late mark draft")}</button>
			<button class="btn btn-xs ac-draft-adv">${__("Advance draft")}</button>
			<button class="btn btn-xs ac-discard" ${count ? "" : "disabled"}>${__("Discard")}</button>
			<button class="btn btn-xs btn-primary ac-apply" ${count ? "" : "disabled"}>${__("Apply changes")}</button>
		`);
	}

	$body.on("click", ".ac-discard", () => {
		frappe.confirm(__("Discard {0} unsaved change(s)?", [state.pending.size]), () => {
			state.pending.clear();
			render();
		});
	});

	$body.on("click", ".ac-apply", () => apply(0));

	function apply(confirm_processed) {
		const changes = Array.from(state.pending.values());
		if (!changes.length) return;
		frappe.call({
			method: "rapl_payroll_automation.api.attendance_console.apply_edits",
			args: { changes: JSON.stringify(changes), confirm_processed },
			freeze: true,
			freeze_message: __("Applying..."),
			callback(r) {
				const res = r.message || {};
				(res.applied || []).forEach((a) => state.pending.delete(a.name));

				// Rows the server refused because that employee's OT or Late
				// Mark is already submitted for the period. Correcting them now
				// will not reach payroll -- get_employees() skips anyone already
				// paid -- so the user is told before it happens, not after.
				const needs = (res.failed || []).filter((f) => f.needs_confirmation);
				if (needs.length && !confirm_processed) {
					frappe.confirm(
						needs.map((f) => frappe.utils.escape_html(f.error)).join("<br><br>") +
							"<br><br><b>" + __("Edit anyway?") + "</b>",
						() => apply(1),
						() => { report(res); do_load(loaded_period(), state.loaded_employee); }
					);
					return;
				}
				report(res);
				do_load(loaded_period(), state.loaded_employee);
			},
		});
	}

	function report(res) {
		const applied = (res.applied || []).length;
		const failed = res.failed || [];
		if (!failed.length) {
			frappe.show_alert({ message: __("{0} record(s) updated", [applied]), indicator: "green" });
			return;
		}
		frappe.msgprint({
			title: __("{0} applied, {1} failed", [applied, failed.length]),
			indicator: "orange",
			message: failed.map((f) => `<div><b>${frappe.utils.escape_html(f.name || "")}</b> &mdash; ${frappe.utils.escape_html(f.error || "")}</div>`).join(""),
		});
	}

	// ---------------------------------------------------------------- drafts

	function make_draft(kind) {
		if (state.data && state.data.month_in_progress && !state._draft_ok) {
			return frappe.confirm(
				__("This month is not finished. The draft will only include what has been recorded up to today. Continue?"),
				() => { state._draft_ok = true; make_draft(kind); state._draft_ok = false; }
			);
		}
		if (state.pending.size) {
			return frappe.msgprint(
				__("Apply your {0} unsaved change(s) first &mdash; the draft is built from what is saved.", [state.pending.size])
			);
		}
		const range = loaded_period();

		// With an Employee filter: that employee. Without one: null, so the
		// server takes the whole eligible workforce -- NOT just the rows on
		// screen, which under the default "Needs attention" view would leave
		// out everyone without a flag. Overridden employees are always added
		// on top by the server.
		// The employee the grid was LOADED for, not the live filter box.
		const filtered = state.loaded_employee;
		const loaded = filtered ? [filtered] : [];

		// Manual overrides are keyed by employee; passing those employees
		// explicitly is also what lets an OT figure entered by hand survive for
		// someone whose Employee.custom_ot is off.
		// Amounts the Console DERIVED (from typed hours/rate or counts) are not
		// sent: the server recomputes them from those same inputs, so a stale
		// derived figure can never reach the draft. Typed amounts are sent.
		const overrides = {};
		state.overrides.forEach((v, k) => {
			const c = Object.assign({}, v);
			const g = (state.data.groups || []).find((x) => x.employee === k);
			// ...together with the inputs it was priced from, so the server
			// recomputes the SAME figure: without the hours, an employee the
			// Console showed with 0 OT (Employee: OT off) got full punch OT at
			// the typed rate, and a kept draft row used its old stored hours.
			if (c._amount_auto && !("ot_hours_hhmm" in c) && g) c.ot_hours_hhmm = g.entry.ot_hours_hhmm;
			if (c._late_auto && g) {
				(state.data.bands || []).forEach((b, i) => {
					const f = `band_${i + 1}_count`;
					if (!(f in c)) c[f] = g.entry.band_counts[b.label] || 0;
				});
				if (!("per_day_rate" in c)) c.per_day_rate = g.entry.per_day_rate;
			}
			if (c._amount_auto) delete c.amount;
			if (c._late_auto) delete c.late_amount;
			delete c._amount_auto;
			delete c._late_auto;
			overrides[k] = c;
		});

		frappe.call({
			method: "rapl_payroll_automation.api.attendance_console.create_processing_draft",
			args: {
				kind,
				start_date: range.start,
				end_date: range.end,
				employees: loaded.length ? JSON.stringify(loaded) : null,
				overrides: Object.keys(overrides).length ? JSON.stringify(overrides) : null,
			},
			freeze: true,
			callback(r) {
				const res = r.message;
				if (!res) return;
				const errors = (res.result && res.result.errors) || [];
				const overridden = res.overridden || [];
				frappe.msgprint({
					title: res.reused ? __("Draft refreshed") : __("Draft created"),
					indicator: "blue",
					message:
						// get_form_link encodes the name: drafts can be named "... #1", and an
						// unencoded "#" made the link open the FIRST draft of the month.
						`<p><a href="${frappe.utils.get_form_link(res.doctype, res.name)}" target="_blank">${frappe.utils.escape_html(res.name)}</a></p>` +
						`<p class="text-muted">${__("Rows: {0} &rarr; {1}", [res.rows_before, res.rows_after])}` +
						(res.filtered ? ` &middot; ${__("filtered")}` : "") +
						(overridden.length ? ` &middot; ${__("{0} manual override(s) applied", [overridden.length])}` : "") +
						"</p>" +
						(res.reused && res.kept_rows
							? `<p class="text-muted">${__("{0} row(s) already in this draft were kept as they were, not recalculated. To rebuild them from current attendance, delete those rows (or the draft) and create it again.", [res.kept_rows])}</p>`
							: "") +
						(errors.length
							? `<div class="text-muted">${errors.map((e) => frappe.utils.escape_html(e)).join("<br>")}</div>`
							: ""),
				});
			},
		});
	}

	$body.on("click", ".ac-draft-adv", () => {
		const picked = [];
		(state.data.groups || []).forEach((g) => {
			(state.adv.get(g.employee) || new Set()).forEach((a) => picked.push(a));
		});
		if (!picked.length) return frappe.msgprint(__("No advances selected."));
		frappe.confirm(
			__("Create {0} draft recovery record(s)?", [picked.length]),
			() => frappe.call({
				method: "rapl_payroll_automation.api.attendance_console.create_advance_drafts",
				// Dated on the period end so the recovery lands in THIS month's slip.
				args: { advances: JSON.stringify(picked), payroll_date: loaded_period().end },
				freeze: true,
				callback(r) {
					const res = r.message || {};
					frappe.msgprint({
						title: __("{0} created, {1} failed",
								  [(res.created || []).length, (res.failed || []).length]),
						indicator: (res.failed || []).length ? "orange" : "green",
						message:
							(res.created || []).map((c) =>
								`<div><a href="${encodeURI(c.route)}" target="_blank">${frappe.utils.escape_html(c.name)}</a> &mdash; ${frappe.utils.escape_html(c.advance)} ${format_currency(c.amount)}</div>`).join("") +
							(res.failed || []).map((f) =>
								`<div class="text-muted">${frappe.utils.escape_html(f.advance || "")}: ${frappe.utils.escape_html(f.error || "")}</div>`).join(""),
					});
					do_load(loaded_period(), state.loaded_employee);
				},
			})
		);
	});

	$body.on("click", ".ac-draft-ot", () => make_draft("overtime"));
	$body.on("click", ".ac-draft-lm", () => make_draft("late_mark"));
};

// Half-up to 2 decimals on the SHORTEST decimal form of the number -- the
// same digits Python's repr() gives -- so it matches the server's
// round_half_up (Decimal(repr(x))) exactly. The Number.EPSILON trick does not:
// 7398 s / 3600 = 2.055 -> 2.05 with EPSILON, 2.06 on the server.
function round2_half_up(x) {
	x = Number(x) || 0;
	const sign = x < 0 ? -1 : 1;
	const str = String(Math.abs(x));
	if (str.includes("e")) return Math.round(x * 100) / 100;
	const [int_part, frac = ""] = str.split(".");
	let cents = parseInt(int_part + (frac + "00").slice(0, 2), 10);
	if ((frac[2] || "0") >= "5") cents += 1;
	return (sign * cents) / 100;
}

// Late marks are deductions for absence: to paise first (so 646.9999999 is
// 647.00), then DOWN to the rupee -- payroll_math.round_down_deduction.
function deduction_down(x) {
	const v = round2_half_up(x);
	return v > 0 ? Math.floor(v) : 0;
}
