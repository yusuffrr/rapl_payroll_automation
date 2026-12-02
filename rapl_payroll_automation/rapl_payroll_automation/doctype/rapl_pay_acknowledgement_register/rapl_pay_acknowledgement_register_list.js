// Copyright (c) 2026, RAPL and contributors

frappe.listview_settings["RAPL Pay Acknowledgement Register"] = {
	add_fields: ["docstatus", "pending_count", "disputed_count"],
	get_indicator(doc) {
		if (doc.docstatus === 1) return [__("Signed and filed"), "green", "docstatus,=,1"];
		if (doc.docstatus === 2) return [__("Cancelled"), "red", "docstatus,=,2"];
		if (doc.disputed_count) return [__("Disputes open"), "orange", "disputed_count,>,0"];
		return [__("Signing in progress"), "blue", "docstatus,=,0"];
	},
};
