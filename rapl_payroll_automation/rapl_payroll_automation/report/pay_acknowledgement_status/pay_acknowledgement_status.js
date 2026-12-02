// Copyright (c) 2026, RAPL and contributors

frappe.query_reports["Pay Acknowledgement Status"] = {
	filters: [
		{
			fieldname: "month",
			label: __("Any date in the month"),
			fieldtype: "Date",
			default: frappe.datetime.add_months(frappe.datetime.month_start(), -1),
			reqd: 1,
		},
		{ fieldname: "employee", label: __("Employee"), fieldtype: "Link", options: "Employee" },
		{
			fieldname: "state",
			label: __("Acknowledgement"),
			fieldtype: "Select",
			options: ["", "Changed after signing", "Disputed", "Pending", "Signed", "Exempt"],
		},
	],
	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (column.fieldname === "state" && data) {
			const colour = {
				"Signed": "green", "Disputed": "orange", "Changed after signing": "red",
				"Pending": "blue", "Exempt": "gray",
			}[data.state];
			if (colour) value = `<span class="indicator-pill ${colour}">${value}</span>`;
		}
		return value;
	},
};
